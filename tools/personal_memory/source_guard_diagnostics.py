"""Payload-free observation of the unchanged, pinned candidate-tree guard.

This module does not import the production runtime, hash a candidate, inspect a
workspace, follow a candidate link, or alter a guard decision.  Source pin checks
read only explicitly supplied, frozen public Python modules.  Compilation is
used to compare code objects; the compiled module is never executed.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys
import time
from types import CodeType, FunctionType
from typing import Callable, Sequence, TypeVar


SCHEMA = "personal-memory/source-guard-diagnostics/v1"
FROZEN_GUARD_SOURCE_SHA256 = (
    "a9fa1eecbf0ed26af8bbca22c918c99019f22455229ec8c4d8e68aab3f747777"
)
PHASES = frozenset({
    "public_base_checkout_hash",
    "candidate_initial_hash_after_roles",
    "candidate_expected_hash_before_evaluator",
    "candidate_post_evaluator_rehash",
    "unknown",
})
_SOURCE_LIMIT = 4 * 1024 * 1024
_RECEIPT_LIMIT = 16 * 1024
_T = TypeVar("_T")

# Lines belong to the exact source pin above.  Two different checks intentionally
# share one message; their substages require a verified real traceback line.
_GUARD_SITES = {
    1758: ("ValueError", "candidate tree root must be a real directory",
           "ROOT_NOT_REAL_DIRECTORY", "root_validation"),
    1777: ("LearningProductionSourceError",
           "candidate snapshot contains a link or special file",
           "LINK_OR_SPECIAL_ENTRY", "entry_type_check"),
    1789: ("LearningProductionSourceError", "candidate file changed while hashing",
           "FILE_CHANGED_WHILE_HASHING", "opened_identity_check"),
    1798: ("LearningProductionSourceError", "candidate file changed while hashing",
           "FILE_CHANGED_WHILE_HASHING", "post_read_metadata_check"),
}


@dataclass(frozen=True)
class PhaseSite:
    """One explicitly registered, source-pinned production callsite."""

    phase: str
    code: CodeType
    line: int
    source_path: Path
    source_sha256: str


def _digest(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(
        char in "0123456789abcdef" for char in value
    )


def _read_public_source(path: Path) -> bytes:
    """Read a bounded ordinary source file, without following its final link."""
    if type(path) not in (Path, type(Path())) or not hasattr(os, "O_NOFOLLOW"):
        raise ValueError("unverified public source")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _SOURCE_LIMIT:
            raise ValueError("unverified public source")
        chunks = []
        size = 0
        while chunk := os.read(descriptor, 65536):
            size += len(chunk)
            if size > _SOURCE_LIMIT:
                raise ValueError("unverified public source")
            chunks.append(chunk)
        after = os.fstat(descriptor)
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(before, key) != getattr(after, key) for key in fields):
            raise ValueError("unverified public source")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _nested_codes(code: CodeType):
    yield code
    for value in code.co_consts:
        if isinstance(value, CodeType):
            yield from _nested_codes(value)


def _code_is_pinned(code: CodeType, path: Path, expected: str) -> bool:
    if type(code) is not CodeType or not _digest(expected):
        return False
    try:
        raw = _read_public_source(path)
        if sha256(raw).hexdigest() != expected:
            return False
        tree = ast.parse(raw, filename=code.co_filename)
        module = compile(tree, code.co_filename, "exec", dont_inherit=True,
                         optimize=sys.flags.optimize)
        matches = [item for item in _nested_codes(module)
                   if item.co_qualname == code.co_qualname
                   and item.co_firstlineno == code.co_firstlineno]
        if len(matches) != 1:
            return False
        expected_code = matches[0]
        return (code == expected_code
                and code.co_filename == expected_code.co_filename
                and code.co_linetable == expected_code.co_linetable
                and code.co_exceptiontable == expected_code.co_exceptiontable)
    except Exception:
        # No exception text, path or source contents enter diagnostic evidence.
        return False


def _write_exclusive(output: Path, raw: bytes) -> None:
    """Create a private durable receipt; refuse links in every output component."""
    if (not isinstance(output, Path) or not output.is_absolute()
            or ".." in output.parts or not output.name
            or len(raw) > _RECEIPT_LIMIT or not hasattr(os, "O_NOFOLLOW")):
        raise ValueError("invalid diagnostic destination")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(output.anchor, directory_flags)
    descriptor = None
    try:
        for part in output.parent.parts[1:]:
            following = os.open(part, directory_flags, dir_fd=parent)
            os.close(parent)
            parent = following
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(output.name, flags, 0o600, dir_fd=parent)
        os.fchmod(descriptor, 0o600)
        remaining = memoryview(raw)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError("incomplete diagnostic write")
            remaining = remaining[written:]
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        os.fsync(parent)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


class SourceGuardObserver:
    """Bind trusted code once, then expose ``observe(operation, *, output)``.

    ``phase_sites`` must use actual imported code objects and independently
    pinned source/line registrations.  Missing, conflicting or unverified sites
    yield ``unknown``.  No candidate root is inferred from stack locals; only an
    optional pre-established case identity digest can be retained.

    Normal calls return unchanged and create no receipt.  Every failing call
    re-raises the same exception object, including when capture or writing fails.
    ``last_capture`` contains only safe metadata for the caller's own closure.
    """

    def __init__(self, *, guard: Callable, guard_error_type: type[BaseException],
                 guard_source_path: Path, guard_source_sha256: str,
                 phase_sites: Sequence[PhaseSite] = (),
                 case_identity_sha256: str | None = None):
        self._code = guard.__code__ if type(guard) is FunctionType else None
        self._guard_error_type = guard_error_type
        self._guard_pin = bool(
            self._code is not None and self._code.co_name == "candidate_tree_sha256"
            and guard_source_sha256 == FROZEN_GUARD_SOURCE_SHA256
            and _code_is_pinned(self._code, guard_source_path, guard_source_sha256)
            and guard.__globals__.get("LearningProductionSourceError") is guard_error_type
            and isinstance(guard_error_type, type)
            and guard_error_type.__name__ == "LearningProductionSourceError"
        )
        self._phase_sites = []
        for site in tuple(phase_sites)[:64]:
            if type(site) is not PhaseSite:
                continue
            valid = (site.phase in PHASES and site.phase != "unknown"
                     and type(site.line) is int and site.line > 0
                     and _code_is_pinned(site.code, site.source_path, site.source_sha256))
            self._phase_sites.append((site, valid))
        self._case_identity = case_identity_sha256 if _digest(case_identity_sha256) else None
        self.last_capture: dict[str, object] | None = None

    def _classify(self, error: BaseException) -> dict[str, object]:
        frames = []
        current = error.__traceback__
        while current is not None:
            frames.append((current.tb_frame.f_code, current.tb_lineno))
            current = current.tb_next
        origin = [(code, line) for code, line in frames if code is self._code]
        reason, substage, error_type = "UNCLASSIFIED", "unknown", "UNCLASSIFIED"
        if self._guard_pin and len(origin) == 1:
            entry = _GUARD_SITES.get(origin[0][1])
            if entry is not None:
                name, message, projected_reason, projected_substage = entry
                exact_type = ValueError if name == "ValueError" else self._guard_error_type
                if (type(error) is exact_type and len(error.args) == 1
                        and type(error.args[0]) is str and error.args[0] == message):
                    reason, substage, error_type = projected_reason, projected_substage, name

        phases = set()
        unverified_match = False
        if reason != "UNCLASSIFIED":
            for site, valid in self._phase_sites:
                if any(code is site.code and line == site.line for code, line in frames):
                    if valid:
                        phases.add(site.phase)
                    else:
                        unverified_match = True
        phase = next(iter(phases)) if len(phases) == 1 and not unverified_match else "unknown"
        return {
            "schema": SCHEMA,
            "scope": "local_research_only_guard_metadata",
            "reason": reason,
            "guard_substage": substage,
            "error_type": error_type,
            "phase": phase,
            "phase_evidence": "verified_exact_code_and_line" if phase != "unknown" else "unknown",
            "guard_source_sha256": FROZEN_GUARD_SOURCE_SHA256,
            "guard_code_and_source_pin_match": self._guard_pin,
            "case_identity_sha256": self._case_identity,
            "source_root_identity_sha256": None,
            "entry_identity": None,
            "target": None,
            "regression": None,
            "original_exception_rethrown": True,
            "observer_modified_candidate": False,
            "observer_retried_candidate_tree_hash": False,
            "observer_copied_candidate_tree": False,
            "observer_read_or_copied_symlink_target": False,
            "raw_exception_message_path_locals_or_content_recorded": False,
            "observed_monotonic_ns": time.monotonic_ns(),
        }

    def observe(self, operation: Callable[[], _T], *, output: Path) -> _T:
        self.last_capture = None
        try:
            return operation()
        except BaseException as original:
            try:
                document = self._classify(original)
                raw = (json.dumps(document, ensure_ascii=True, allow_nan=False,
                                  sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
                _write_exclusive(output, raw)
                self.last_capture = {
                    "capture_status": "written", "reason": document["reason"],
                    "phase": document["phase"], "receipt_sha256": sha256(raw).hexdigest(),
                }
            except BaseException:
                self.last_capture = {"capture_status": "failed", "reason": "UNCLASSIFIED",
                                     "phase": "unknown", "receipt_sha256": None}
            raise
