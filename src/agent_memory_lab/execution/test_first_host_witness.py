"""Bounded host observations of three test-first workspace endpoints.

This module does not freeze a workspace, execute a checker, or establish its
meaning.  Its deadline checks are cooperative between ordinary filesystem calls.
Private manifests and file contents never appear in the returned summaries.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import threading
from dataclasses import asdict, dataclass
from typing import Callable

from agent_memory_lab.workspace.manager import WorkspaceManager


CHECKER_RELATIVE_PATH = ".aml-public-contract-checker.py"
_SCOPE = (
    "endpoint_observation_of_path_kind_mode_and_content_only; "
    "git_and_declared_cache_directories_excluded; "
    "not_frozen_not_quiescent_not_semantic_not_complete_metadata; "
    "cooperative_deadline_not_hard_syscall_interruption"
)
_SPEC = {
    "schema": "rsi-memory-v1.test-first-host-witness-spec/v1",
    "checker_relative_path": CHECKER_RELATIVE_PATH,
    "excluded_directory_names": [
        ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ],
    "max_entries": 100000,
    "max_file_bytes": 16 * 1024 * 1024,
    "max_total_file_bytes": 256 * 1024 * 1024,
    "max_checker_bytes": 64 * 1024,
    "max_directory_depth": 128,
    "scope": _SCOPE,
}


def _canonical(value: object) -> bytes:
    return json.dumps(value, allow_nan=False, ensure_ascii=True,
                      sort_keys=True, separators=(",", ":")).encode("ascii")


_SPEC_BYTES = _canonical(_SPEC)
TEST_FIRST_HOST_WITNESS_SPEC_SHA256 = hashlib.sha256(_SPEC_BYTES).hexdigest()


def test_first_host_witness_spec() -> dict:
    """Return a fresh copy of the sole admitted task-agnostic observation spec."""

    return json.loads(_SPEC_BYTES)


class TestFirstHostWitnessError(RuntimeError):
    """A safe reason code, never a candidate path or filesystem exception text."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class TestFirstHostWitnessSummary:
    schema: str
    spec_sha256: str
    scope: str
    attempt_id: str
    stage: str
    deadline_monotonic: float
    started_monotonic: float
    ended_monotonic: float
    manifest_sha256: str
    entry_count: int
    file_count: int
    total_file_bytes: int
    checker_sha256: str | None
    checker_bytes: int | None
    checker_mode: int | None
    baseline_checker_absent: bool
    author_only_checker_added: bool | None
    final_checker_matches_author: bool | None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class _Entry:
    kind: str
    mode: int
    byte_count: int
    sha256: str | None


def _identity(metadata: os.stat_result) -> tuple:
    # These fields detect changes during this read; they are not retained as a
    # cross-endpoint claim about inode, ownership, timestamps, or hardlink graphs.
    return (metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_uid,
            metadata.st_gid, metadata.st_nlink, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


class TestFirstHostWitness:
    def __init__(self, *, workspace: WorkspaceManager, clock: Callable[[], float],
                 frozen_spec: dict) -> None:
        if type(workspace) is not WorkspaceManager or not callable(clock):
            raise TestFirstHostWitnessError("invalid_workspace_or_clock")
        try:
            valid_spec = type(frozen_spec) is dict and _canonical(frozen_spec) == _SPEC_BYTES
        except (TypeError, ValueError):
            valid_spec = False
        if not valid_spec:
            raise TestFirstHostWitnessError("unsupported_frozen_spec")
        if not all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")):
            raise TestFirstHostWitnessError("required_filesystem_flags_unavailable")
        self._workspace, self._clock = workspace, clock
        self._attempt_id: str | None = None
        self._deadline: float | None = None
        self._last_clock: float | None = None
        self._next_stage = 0
        self._failed, self._busy = False, False
        self._lock = threading.Lock()
        self._baseline: dict[str, _Entry] | None = None
        self._author_checker: _Entry | None = None

    def bind_phase(self, attempt_id: str, deadline_monotonic: float) -> None:
        with self._lock:
            try:
                if (self._failed or self._attempt_id is not None or self._busy
                        or type(attempt_id) is not str or not attempt_id.strip()
                        or type(deadline_monotonic) not in (int, float)
                        or not math.isfinite(deadline_monotonic)):
                    raise TestFirstHostWitnessError("phase_binding_rejected")
                self._attempt_id, self._deadline = attempt_id, float(deadline_monotonic)
                self._check_deadline()
            except BaseException:
                self._failed = True
                raise

    def _check_deadline(self) -> float:
        try:
            observed = self._clock()
        except BaseException:
            raise TestFirstHostWitnessError("clock_observation_failed") from None
        if (type(observed) not in (int, float) or not math.isfinite(observed)
                or (self._last_clock is not None and observed < self._last_clock)):
            raise TestFirstHostWitnessError("invalid_clock_observation")
        self._last_clock = float(observed)
        if self._deadline is None or observed >= self._deadline:
            raise TestFirstHostWitnessError("shared_phase_deadline_exhausted")
        return float(observed)

    def observe(self, stage: str, attempt_id: str) -> TestFirstHostWitnessSummary:
        with self._lock:
            if (self._failed or self._busy or self._attempt_id is None
                    or attempt_id != self._attempt_id or type(attempt_id) is not str
                    or self._next_stage >= 3
                    or stage != ("baseline", "after_author", "final")[self._next_stage]):
                self._failed = True
                raise TestFirstHostWitnessError("observation_order_or_identity_rejected")
            self._busy = True
        try:
            started = self._check_deadline()
            entries, file_count, byte_count = self._scan()
            checker = entries.get(CHECKER_RELATIVE_PATH)
            if stage == "baseline":
                if checker is not None:
                    raise TestFirstHostWitnessError("baseline_checker_already_exists")
                self._baseline = entries
            elif stage == "after_author":
                if (checker is None or checker.kind != "regular-file"
                        or self._baseline is None
                        or set(entries) != set(self._baseline) | {CHECKER_RELATIVE_PATH}
                        or any(entries[path] != value for path, value in self._baseline.items())):
                    raise TestFirstHostWitnessError("author_changed_more_than_checker")
                self._author_checker = checker
            elif checker is None or checker != self._author_checker:
                raise TestFirstHostWitnessError("final_checker_changed_or_missing")
            rows = [{"path": path, **asdict(entries[path])} for path in sorted(entries)]
            digest = hashlib.sha256(_canonical(rows)).hexdigest()
            ended = self._check_deadline()
            summary = TestFirstHostWitnessSummary(
                schema="rsi-memory-v1.test-first-host-witness-summary/v1",
                spec_sha256=TEST_FIRST_HOST_WITNESS_SPEC_SHA256, scope=_SCOPE,
                attempt_id=attempt_id, stage=stage, deadline_monotonic=self._deadline,
                started_monotonic=started, ended_monotonic=ended,
                manifest_sha256=digest, entry_count=len(entries), file_count=file_count,
                total_file_bytes=byte_count,
                checker_sha256=None if checker is None else checker.sha256,
                checker_bytes=None if checker is None else checker.byte_count,
                checker_mode=None if checker is None else checker.mode,
                baseline_checker_absent=True,
                author_only_checker_added=None if stage == "baseline" else True,
                final_checker_matches_author=True if stage == "final" else None,
            )
            with self._lock:
                if self._failed:
                    raise TestFirstHostWitnessError("witness_previously_failed")
                self._next_stage += 1
            return summary
        except BaseException as error:
            with self._lock:
                self._failed = True
            if isinstance(error, TestFirstHostWitnessError):
                raise
            raise TestFirstHostWitnessError("filesystem_observation_failed") from None
        finally:
            with self._lock:
                self._busy = False

    def _scan(self) -> tuple[dict[str, _Entry], int, int]:
        self._check_deadline()
        root = self._workspace.candidate_source
        expected_root = root.lstat()
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
        entries: dict[str, _Entry] = {}
        file_count = total_bytes = 0

        def record(path: str, entry: _Entry) -> None:
            if path in entries:
                raise TestFirstHostWitnessError("duplicate_observed_path")
            if len(entries) >= _SPEC["max_entries"]:
                raise TestFirstHostWitnessError("entry_bound_exceeded")
            entries[path] = entry

        def walk(directory_fd: int, relative: str, depth: int) -> None:
            nonlocal file_count, total_bytes
            self._check_deadline()
            if depth > _SPEC["max_directory_depth"]:
                raise TestFirstHostWitnessError("directory_depth_bound_exceeded")
            before = os.fstat(directory_fd)
            with os.scandir(directory_fd) as children:
                for child in children:
                    self._check_deadline()
                    name = child.name
                    metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    if stat.S_ISDIR(metadata.st_mode) and name in _SPEC["excluded_directory_names"]:
                        continue
                    path = name if not relative else relative + "/" + name
                    mode = stat.S_IMODE(metadata.st_mode)
                    if stat.S_ISDIR(metadata.st_mode):
                        record(path, _Entry("directory", mode, 0, None))
                        child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                                           | os.O_NONBLOCK, dir_fd=directory_fd)
                        try:
                            if _identity(metadata) != _identity(os.fstat(child_fd)):
                                raise TestFirstHostWitnessError("directory_changed_during_observation")
                            walk(child_fd, path, depth + 1)
                            if _identity(metadata) != _identity(os.stat(
                                    name, dir_fd=directory_fd, follow_symlinks=False)):
                                raise TestFirstHostWitnessError("directory_changed_during_observation")
                        finally:
                            os.close(child_fd)
                    elif stat.S_ISREG(metadata.st_mode):
                        limit = (_SPEC["max_checker_bytes"] if path == CHECKER_RELATIVE_PATH
                                 else _SPEC["max_file_bytes"])
                        if metadata.st_size > limit:
                            raise TestFirstHostWitnessError("file_byte_bound_exceeded")
                        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                             dir_fd=directory_fd)
                        try:
                            opened = os.fstat(descriptor)
                            if (not stat.S_ISREG(opened.st_mode)
                                    or _identity(opened) != _identity(metadata)):
                                raise TestFirstHostWitnessError("file_changed_during_observation")
                            if path == CHECKER_RELATIVE_PATH and opened.st_nlink != 1:
                                raise TestFirstHostWitnessError("checker_must_have_one_link")
                            digest, size = hashlib.sha256(), 0
                            while True:
                                self._check_deadline()
                                chunk = os.read(descriptor, 64 * 1024)
                                if not chunk:
                                    break
                                size += len(chunk)
                                total_bytes += len(chunk)
                                if size > limit or total_bytes > _SPEC["max_total_file_bytes"]:
                                    raise TestFirstHostWitnessError("file_byte_bound_exceeded")
                                digest.update(chunk)
                            if (size != metadata.st_size
                                    or _identity(os.fstat(descriptor)) != _identity(metadata)
                                    or _identity(os.stat(name, dir_fd=directory_fd,
                                                         follow_symlinks=False)) != _identity(metadata)):
                                raise TestFirstHostWitnessError("file_changed_during_observation")
                        finally:
                            os.close(descriptor)
                        file_count += 1
                        record(path, _Entry("regular-file", mode, size, digest.hexdigest()))
                    else:
                        raise TestFirstHostWitnessError("link_or_special_file_rejected")
            if _identity(before) != _identity(os.fstat(directory_fd)):
                raise TestFirstHostWitnessError("directory_changed_during_observation")

        try:
            if (not stat.S_ISDIR(expected_root.st_mode)
                    or _identity(expected_root) != _identity(os.fstat(root_fd))):
                raise TestFirstHostWitnessError("workspace_root_changed_during_observation")
            record(".", _Entry("directory", stat.S_IMODE(expected_root.st_mode), 0, None))
            walk(root_fd, "", 0)
            if _identity(expected_root) != _identity(root.lstat()):
                raise TestFirstHostWitnessError("workspace_root_changed_during_observation")
        finally:
            os.close(root_fd)
        self._check_deadline()
        return entries, file_count, total_bytes
