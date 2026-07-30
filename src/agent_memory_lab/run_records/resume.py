"""Verify and narrowly reopen durable raw run-record prefixes.

The terminal summary verifier remains the authority for completed record sources.  This
module handles the earlier seam where raw run lifecycle evidence is already sealed but
experiment-level disposition, audit, and summary finalization have not happened yet.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import stat
import sys
import threading
import types
import uuid
import weakref
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from itertools import product
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, Protocol, Union, get_args, get_origin, get_type_hints, runtime_checkable

from agent_memory_lab.authentication.models import (
    CredentialSecretGeneration,
    CredentialSecretRegistrationEvidence,
)
from agent_memory_lab.models.audit import MemoryAuditVerdict
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    NotReached,
    RunAbort,
)
from agent_memory_lab.models.run_record_canonical import persisted_dataclass_fields
from agent_memory_lab.models.run_records import (
    BenchmarkRunSummaryCommitment,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
    RunRecordPayload,
)
from agent_memory_lab.models.tool_mediator import AuthoritativeToolDescriptor
from agent_memory_lab.run_records.encoding import encode_run_record_envelope
from agent_memory_lab.run_records.secret_filtering import (
    ExactValueRunRecordSecretFilter,
    filter_run_record_envelope,
)
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal


class RawRunRecordPrefixError(ValueError):
    """A raw records prefix is unsafe, non-canonical, drifted, or not finalizable."""


@dataclass(frozen=True)
class VerifiedRawRunRecordPrefix:
    """Typed canonical records bound to the exact safely read source bytes."""

    source_seal: RunRecordSourceSeal
    envelopes: tuple[RunRecordEnvelope, ...] = field(repr=False)
    encoded_records: bytes = field(repr=False, compare=False)


@runtime_checkable
class BenchmarkRunFinalizationRecorder(Protocol):
    """Small summary-production seam shared by live and reopened recorders."""

    @property
    def envelopes(self) -> tuple[RunRecordEnvelope, ...]:
        ...

    def record_summary_commitment(
        self,
        commitment: BenchmarkRunSummaryCommitment,
    ) -> None:
        ...


@dataclass(frozen=True)
class _SourceFileIdentity:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int
    link_count: int
    size: int
    modified_at_ns: int
    changed_at_ns: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _SourceFileIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
            link_count=metadata.st_nlink,
            size=metadata.st_size,
            modified_at_ns=metadata.st_mtime_ns,
            changed_at_ns=metadata.st_ctime_ns,
        )


@dataclass(frozen=True)
class _SourceDirectoryIdentity:
    """Stable directory authority; child-list metadata may change during finalization."""

    device: int
    inode: int
    file_type: int
    mode: int
    owner: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _SourceDirectoryIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
        )


class _PrefixIdentityGuard(Protocol):
    """Keep the pathname-to-descriptor binding stable for one opened prefix."""

    def require_exact(
        self,
        descriptor: int,
        expected: _SourceFileIdentity,
    ) -> None:
        ...

    def require_unchanged(
        self,
        descriptor: int,
        expected: _SourceFileIdentity,
    ) -> None:
        ...

    def require_current(
        self,
        descriptor: int,
        *,
        expected_size: int,
    ) -> _SourceFileIdentity:
        ...

    def close(self) -> None:
        ...


@dataclass
class _PathPrefixIdentityGuard:
    path: Path

    def require_exact(self, descriptor: int, expected: _SourceFileIdentity) -> None:
        _require_exact_identity(self.path, descriptor, expected)

    def require_unchanged(self, descriptor: int, expected: _SourceFileIdentity) -> None:
        _require_unchanged_open_file(self.path, descriptor, expected)

    def require_current(
        self,
        descriptor: int,
        *,
        expected_size: int,
    ) -> _SourceFileIdentity:
        return _require_current_open_file(
            self.path,
            descriptor,
            expected_size=expected_size,
        )

    def close(self) -> None:
        return


@dataclass(frozen=True)
class _PinnedDirectory:
    descriptor: int
    identity: _SourceDirectoryIdentity
    entry_name: str | None


class _RootedPrefixIdentityGuard:
    """Own a root-anchored openat chain until verification/finalization ends."""

    def __init__(
        self,
        *,
        directories: tuple[_PinnedDirectory, ...],
        file_name: str,
    ) -> None:
        self._directories = directories
        self._file_name = file_name
        self._closed = False

    @property
    def parent_descriptor(self) -> int:
        if self._closed:
            raise RawRunRecordPrefixError("records ancestor chain is closed")
        return self._directories[-1].descriptor

    def require_exact(self, descriptor: int, expected: _SourceFileIdentity) -> None:
        self._require_file_binding(
            descriptor,
            expected=expected,
            message="records.jsonl identity changed during rooted read",
            directory_message="records ancestor identity changed during rooted read",
        )

    def require_unchanged(self, descriptor: int, expected: _SourceFileIdentity) -> None:
        self._require_file_binding(
            descriptor,
            expected=expected,
            message="records.jsonl rooted identity changed after finalizer initialization",
            directory_message=("records ancestor identity changed after finalizer initialization"),
        )

    def require_current(
        self,
        descriptor: int,
        *,
        expected_size: int,
    ) -> _SourceFileIdentity:
        self._require_directory_chain("records ancestor identity changed during append")
        try:
            descriptor_identity = _SourceFileIdentity.from_metadata(os.fstat(descriptor))
            path_identity = _SourceFileIdentity.from_metadata(
                os.stat(
                    self._file_name,
                    dir_fd=self.parent_descriptor,
                    follow_symlinks=False,
                )
            )
        except OSError as error:
            raise RawRunRecordPrefixError(
                "records.jsonl rooted identity changed during append"
            ) from error
        if (
            descriptor_identity != path_identity
            or descriptor_identity.file_type != stat.S_IFREG
            or descriptor_identity.owner != os.geteuid()
            or descriptor_identity.link_count != 1
            or descriptor_identity.mode != 0o600
            or descriptor_identity.size != expected_size
        ):
            raise RawRunRecordPrefixError("records.jsonl rooted identity changed during append")
        self._require_directory_chain("records ancestor identity changed during append")
        return descriptor_identity

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for directory in reversed(self._directories):
            with suppress(OSError):
                os.close(directory.descriptor)

    def _require_file_binding(
        self,
        descriptor: int,
        *,
        expected: _SourceFileIdentity,
        message: str,
        directory_message: str,
    ) -> None:
        self._require_directory_chain(directory_message)
        try:
            descriptor_identity = _SourceFileIdentity.from_metadata(os.fstat(descriptor))
            path_identity = _SourceFileIdentity.from_metadata(
                os.stat(
                    self._file_name,
                    dir_fd=self.parent_descriptor,
                    follow_symlinks=False,
                )
            )
        except OSError as error:
            raise RawRunRecordPrefixError(message) from error
        if descriptor_identity != expected or path_identity != expected:
            raise RawRunRecordPrefixError(message)
        self._require_directory_chain(directory_message)

    def _require_directory_chain(self, message: str) -> None:
        if self._closed:
            raise RawRunRecordPrefixError(message)
        try:
            for index, directory in enumerate(self._directories):
                descriptor_identity = _SourceDirectoryIdentity.from_metadata(
                    os.fstat(directory.descriptor)
                )
                if descriptor_identity != directory.identity:
                    raise RawRunRecordPrefixError(message)
                if index == 0:
                    continue
                parent = self._directories[index - 1]
                assert directory.entry_name is not None
                path_identity = _SourceDirectoryIdentity.from_metadata(
                    os.stat(
                        directory.entry_name,
                        dir_fd=parent.descriptor,
                        follow_symlinks=False,
                    )
                )
                if path_identity != directory.identity:
                    raise RawRunRecordPrefixError(message)
        except RawRunRecordPrefixError:
            raise
        except OSError as error:
            raise RawRunRecordPrefixError(message) from error


@dataclass(frozen=True)
class _OpenedPrefix:
    descriptor: int
    identity: _SourceFileIdentity
    verified: VerifiedRawRunRecordPrefix
    guard: _PrefixIdentityGuard


_PAYLOAD_TYPES = {
    payload_type.__name__: payload_type for payload_type in get_args(RunRecordPayload)
}
_ENVELOPE_FIELDS = {
    "schema_version",
    "record_id",
    "sequence_number",
    "recorded_at_utc",
    "task_position",
    "payload_type",
    "payload",
}


def seal_raw_run_record_prefix(
    path: Path,
    *,
    max_byte_count: int | None = None,
) -> VerifiedRawRunRecordPrefix:
    """Safely derive the first durable commitment for one canonical raw prefix.

    ``max_byte_count`` is an optional caller-owned protocol ceiling.  The source is
    rejected from descriptor metadata before its bytes are loaded, and the same
    ceiling remains enforced while reading in case the file races that first check.
    """

    opened = _open_verified_prefix(
        path,
        None,
        for_append=False,
        max_byte_count=max_byte_count,
    )
    try:
        return opened.verified
    finally:
        _close_opened_prefix(opened)


def verify_raw_run_record_prefix(
    path: Path,
    expected: RunRecordSourceSeal,
) -> VerifiedRawRunRecordPrefix:
    """Verify exact prefix bytes and strictly decode every canonical payload graph.

    Unlike :func:`verify_run_record_source`, this function neither requires nor relies on
    a terminal summary commitment as proof of finalization.  Its caller supplies the
    independently committed exact prefix seal.
    """

    opened = _open_verified_prefix(path, expected, for_append=False)
    try:
        return opened.verified
    finally:
        _close_opened_prefix(opened)


def reopen_raw_run_record_prefix(
    path: Path,
    expected: RunRecordSourceSeal,
    *,
    clock: Callable[[], datetime] | None = None,
    record_id_factory: Callable[[], str] | None = None,
) -> ReopenedRunRecordFinalizer:
    """Hold a verified raw prefix open for disposition/audit/commitment appends only."""

    opened = _open_verified_prefix(path, expected, for_append=True)
    try:
        _validate_finalizable_raw_prefix(opened.verified.envelopes)
        return ReopenedRunRecordFinalizer(
            path=path,
            opened=opened,
            clock=clock,
            record_id_factory=record_id_factory,
        )
    except BaseException:
        _close_opened_prefix(opened)
        raise


def verify_rooted_raw_run_record_prefix(
    artifact_root: Path,
    relative_path: Path,
    expected: RunRecordSourceSeal,
) -> VerifiedRawRunRecordPrefix:
    """Verify a prefix through a pinned, no-follow artifact-root directory chain."""

    opened = _open_rooted_verified_prefix(
        artifact_root,
        relative_path,
        expected,
        for_append=False,
    )
    try:
        return opened.verified
    finally:
        _close_opened_prefix(opened)


def seal_rooted_raw_run_record_prefix(
    artifact_root: Path,
    relative_path: Path,
    *,
    max_byte_count: int | None = None,
) -> VerifiedRawRunRecordPrefix:
    """Derive a first commitment through a pinned, no-follow artifact-root chain."""

    opened = _open_rooted_verified_prefix(
        artifact_root,
        relative_path,
        None,
        for_append=False,
        max_byte_count=max_byte_count,
    )
    try:
        return opened.verified
    finally:
        _close_opened_prefix(opened)


def archive_rooted_run_tree(
    artifact_root: Path,
    *,
    run_id: str,
    archive_namespace: str,
    allow_missing_source: bool = False,
) -> PurePosixPath:
    """Move one run tree below a pinned artifact root without following or replacing."""

    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if (
        type(run_id) is not str
        or not run_id
        or run_id in {".", ".."}
        or "/" in run_id
        or "\\" in run_id
        or "\x00" in run_id
    ):
        raise ValueError("run_id must be one normalized path component")
    if archive_namespace not in {"paused-runs", "blocked-runs"}:
        raise ValueError("archive_namespace must be paused-runs or blocked-runs")
    if type(allow_missing_source) is not bool:
        raise TypeError("allow_missing_source must be a bool")
    return _archive_rooted_run_tree(
        artifact_root,
        run_id=run_id,
        archive_namespace=archive_namespace,
        allow_missing_source=allow_missing_source,
    )


def read_rooted_bounded_run_record_bytes(
    artifact_root: Path,
    relative_path: Path,
    *,
    max_byte_count: int,
) -> bytes | None:
    """Read stable bounded record bytes, returning ``None`` only for a missing file."""

    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if not isinstance(relative_path, Path):
        raise TypeError("relative_path must be a Path")
    if (
        relative_path.is_absolute()
        or not relative_path.parts
        or any(part in {"", ".", ".."} or "\x00" in part for part in relative_path.parts)
    ):
        raise RawRunRecordPrefixError(
            "records.jsonl rooted path must be a normalized relative path"
        )
    if (
        isinstance(max_byte_count, bool)
        or not isinstance(max_byte_count, int)
        or max_byte_count <= 0
    ):
        raise ValueError("max_byte_count must be a positive integer")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise RawRunRecordPrefixError(
            "rooted records read requires O_DIRECTORY and O_NOFOLLOW"
        )
    guard = _open_rooted_directory_guard(
        artifact_root,
        relative_path.parts[:-1],
        file_name=relative_path.parts[-1],
        no_follow=no_follow,
        directory=directory,
    )
    descriptor: int | None = None
    try:
        try:
            before = os.stat(
                relative_path.parts[-1],
                dir_fd=guard.parent_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return None
        identity = _SourceFileIdentity.from_metadata(before)
        if (
            identity.file_type != stat.S_IFREG
            or identity.owner != os.geteuid()
            or identity.link_count != 1
            or identity.mode != 0o600
        ):
            raise RawRunRecordPrefixError("records.jsonl has an unsafe rooted identity")
        if identity.size > max_byte_count:
            raise RawRunRecordPrefixError("records.jsonl exceeds the protocol byte limit")
        descriptor = os.open(
            relative_path.parts[-1],
            os.O_RDONLY
            | no_follow
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0),
            dir_fd=guard.parent_descriptor,
        )
        if _SourceFileIdentity.from_metadata(os.fstat(descriptor)) != identity:
            raise RawRunRecordPrefixError("records.jsonl identity changed while opening")
        encoded = _read_descriptor_bytes(
            descriptor,
            max_byte_count=max_byte_count,
        )
        guard.require_exact(descriptor, identity)
        return encoded
    except RawRunRecordPrefixError:
        raise
    except OSError as error:
        raise RawRunRecordPrefixError(
            "records.jsonl could not be read through its pinned artifact root"
        ) from error
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)
        guard.close()


def reopen_rooted_raw_run_record_prefix(
    artifact_root: Path,
    relative_path: Path,
    expected: RunRecordSourceSeal,
    *,
    clock: Callable[[], datetime] | None = None,
    record_id_factory: Callable[[], str] | None = None,
) -> ReopenedRunRecordFinalizer:
    """Verify and reopen a prefix through one pinned artifact-root directory chain.

    Every ancestor is opened relative to its already-pinned parent with
    ``O_DIRECTORY | O_NOFOLLOW``.  The returned finalizer owns the complete directory
    chain and checks its identities before and after every append and again on close.
    """

    opened = _open_rooted_verified_prefix(
        artifact_root,
        relative_path,
        expected,
        for_append=True,
    )
    try:
        _validate_finalizable_raw_prefix(opened.verified.envelopes)
        return ReopenedRunRecordFinalizer(
            path=artifact_root.joinpath(*relative_path.parts),
            opened=opened,
            clock=clock,
            record_id_factory=record_id_factory,
        )
    except BaseException:
        _close_opened_prefix(opened)
        raise


def require_restorable_run_abort_prefix(
    records: tuple[RunRecordEnvelope, ...],
    abort: RunAbort,
) -> None:
    """Require a structurally finalizable abort and its exact excluded disposition."""

    if type(records) is not tuple or any(
        type(record) is not RunRecordEnvelope for record in records
    ):
        raise TypeError("records must contain exact RunRecordEnvelope values")
    if type(abort) is not RunAbort:
        raise TypeError("abort must be an exact RunAbort")
    abort_records = tuple(record for record in records if record.payload is abort)
    if len(abort_records) != 1:
        raise RawRunRecordPrefixError("restored RunAbort must be the exact terminal record")
    _validate_finalizable_raw_prefix(records)
    required_disposition = _required_abort_disposition(records, abort)
    dispositions = tuple(
        record.payload
        for record in records
        if type(record.payload) is BenchmarkRunDisposition
    )
    if (
        required_disposition is None
        or len(dispositions) != 1
        or dispositions[0] is not required_disposition
    ):
        raise RawRunRecordPrefixError(
            "restored RunAbort disposition does not exactly match its excluded incident"
        )


class ReopenedRunRecordFinalizer:
    """Append-only finalization handle that cannot resume Attempt or CodingTask work."""

    def __init__(
        self,
        *,
        path: Path,
        opened: _OpenedPrefix,
        clock: Callable[[], datetime] | None,
        record_id_factory: Callable[[], str] | None,
    ) -> None:
        self._path = path
        self._guard = opened.guard
        self._descriptor: int | None = opened.descriptor
        self._identity = opened.identity
        self._envelopes = list(opened.verified.envelopes)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._record_id_factory = record_id_factory or (lambda: str(uuid.uuid4()))
        self._secret_filter = ExactValueRunRecordSecretFilter(())
        self._lock = threading.Lock()
        self._persistence_failed = False
        self._audit: MemoryAuditVerdict | None = None
        self._commitment: BenchmarkRunSummaryCommitment | None = None
        self._raw_terminal = next(
            record.payload
            for record in self._envelopes
            if type(record.payload)
            in {CompletedBenchmarkRun, FailedAt, FailedBetweenPositions, RunAbort}
        )
        self._required_abort_disposition = _required_abort_disposition(
            tuple(self._envelopes), self._raw_terminal
        )
        recorded_dispositions = tuple(
            record.payload
            for record in self._envelopes
            if type(record.payload) is BenchmarkRunDisposition
        )
        self._disposition = None if not recorded_dispositions else recorded_dispositions[0]
        self._descriptor_finalizer = weakref.finalize(
            self,
            _close_prefix_resources,
            opened.descriptor,
            opened.guard,
        )

    @property
    def envelopes(self) -> tuple[RunRecordEnvelope, ...]:
        with self._lock:
            return tuple(self._envelopes)

    def record_disposition(self, disposition: BenchmarkRunDisposition) -> None:
        if type(disposition) is not BenchmarkRunDisposition:
            raise TypeError("disposition must be a BenchmarkRunDisposition")
        with self._lock:
            self._ensure_writable_locked()
            if self._disposition is not None:
                raise RawRunRecordPrefixError("BenchmarkRunDisposition is already recorded")
            if type(self._raw_terminal) is RunAbort:
                if disposition is BenchmarkRunDisposition.SCORED:
                    raise RawRunRecordPrefixError("RunAbort requires an excluded disposition")
                if (
                    self._required_abort_disposition is not None
                    and disposition is not self._required_abort_disposition
                ):
                    raise RawRunRecordPrefixError(
                        "RunAbort incident requires "
                        f"{self._required_abort_disposition.value} disposition"
                    )
            self._persist_locked(disposition)
            self._disposition = disposition

    def record_memory_audit(self, verdict: MemoryAuditVerdict) -> None:
        if type(verdict) is not MemoryAuditVerdict:
            raise TypeError("verdict must be a MemoryAuditVerdict")
        with self._lock:
            self._ensure_writable_locked()
            if self._disposition is None:
                raise RawRunRecordPrefixError("MemoryAudit requires a sealed disposition")
            if self._audit is not None:
                raise RawRunRecordPrefixError("MemoryAuditVerdict is already recorded")
            if verdict.disposition is not self._disposition:
                raise RawRunRecordPrefixError(
                    "MemoryAudit disposition must match the sealed run disposition"
                )
            self._persist_locked(verdict)
            self._audit = verdict

    def record_summary_commitment(
        self,
        commitment: BenchmarkRunSummaryCommitment,
    ) -> None:
        if type(commitment) is not BenchmarkRunSummaryCommitment:
            raise TypeError("commitment must be a BenchmarkRunSummaryCommitment")
        with self._lock:
            self._ensure_writable_locked()
            if self._commitment is not None:
                raise RawRunRecordPrefixError("BenchmarkRunSummaryCommitment is already recorded")
            if self._disposition is None:
                raise RawRunRecordPrefixError("summary commitment requires a sealed disposition")
            if self._audit is None:
                raise RawRunRecordPrefixError("summary commitment requires a sealed MemoryAudit")
            prefix = build_run_record_source_seal(tuple(self._envelopes))
            if (
                commitment.prefix_sha256 != prefix.sha256
                or commitment.prefix_byte_count != prefix.byte_count
                or commitment.prefix_record_count != prefix.record_count
            ):
                raise RawRunRecordPrefixError(
                    "summary commitment prefix does not match current run records"
                )
            self._persist_locked(commitment)
            self._commitment = commitment

    def close(self) -> None:
        with self._lock:
            descriptor = self._descriptor
            if descriptor is None:
                return
            try:
                self._guard.require_unchanged(descriptor, self._identity)
            finally:
                self._descriptor = None
                if self._descriptor_finalizer.alive:
                    self._descriptor_finalizer()

    def __enter__(self) -> ReopenedRunRecordFinalizer:
        return self

    def __exit__(self, _type: object, _value: object, _traceback: object) -> None:
        self.close()

    def _ensure_writable_locked(self) -> None:
        if self._descriptor is None:
            raise RawRunRecordPrefixError("reopened run-record finalizer is closed")
        if self._persistence_failed:
            raise RawRunRecordPrefixError(
                "record persistence failed; finalizer rejects every later append"
            )
        if self._commitment is not None:
            raise RawRunRecordPrefixError("summary commitment rejects every later record append")

    def _persist_locked(self, payload: RunRecordPayload) -> None:
        self._ensure_writable_locked()
        descriptor = self._descriptor
        assert descriptor is not None
        record_id = self._record_id_factory()
        if record_id in {record.record_id for record in self._envelopes}:
            raise RawRunRecordPrefixError("run record ids must remain unique")
        candidate = RunRecordEnvelope(
            schema_version=1,
            record_id=record_id,
            sequence_number=len(self._envelopes) + 1,
            recorded_at_utc=self._clock(),
            task_position=None,
            payload=payload,
        )
        try:
            envelope = filter_run_record_envelope(candidate, self._secret_filter)
            if envelope is None:
                raise RawRunRecordPrefixError("run record secret inspection failed")
            encoded = encode_run_record_envelope(envelope)
            self._guard.require_unchanged(descriptor, self._identity)
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
            self._identity = self._guard.require_current(
                descriptor,
                expected_size=self._identity.size + len(encoded),
            )
            self._envelopes.append(envelope)
        except BaseException:
            self._persistence_failed = True
            self._descriptor = None
            if self._descriptor_finalizer.alive:
                with suppress(OSError):
                    self._descriptor_finalizer()
            raise


def _open_verified_prefix(
    path: Path,
    expected: RunRecordSourceSeal | None,
    *,
    for_append: bool,
    max_byte_count: int | None = None,
) -> _OpenedPrefix:
    if not isinstance(path, Path):
        raise TypeError("path must be a Path")
    if expected is not None and type(expected) is not RunRecordSourceSeal:
        raise TypeError("expected must be a RunRecordSourceSeal or None")
    if max_byte_count is not None and (type(max_byte_count) is not int or max_byte_count <= 0):
        raise ValueError("max_byte_count must be a positive integer or None")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise RawRunRecordPrefixError("records.jsonl verification requires O_NOFOLLOW")
    try:
        before = path.lstat()
    except OSError as error:
        raise RawRunRecordPrefixError("records.jsonl cannot be inspected") from error
    if stat.S_ISLNK(before.st_mode):
        raise RawRunRecordPrefixError("records.jsonl must not be a symbolic link")
    if not stat.S_ISREG(before.st_mode):
        raise RawRunRecordPrefixError("records.jsonl must be a regular file")

    guard = _PathPrefixIdentityGuard(path)
    descriptor: int | None = None
    try:
        access = os.O_RDWR | os.O_APPEND if for_append else os.O_RDONLY
        descriptor = os.open(
            path,
            access | no_follow | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0),
        )
        result = _verify_opened_prefix_descriptor(
            descriptor=descriptor,
            before=_SourceFileIdentity.from_metadata(before),
            expected=expected,
            for_append=for_append,
            guard=guard,
            max_byte_count=max_byte_count,
        )
        descriptor = None
        return result
    except RawRunRecordPrefixError:
        raise
    except OSError as error:
        raise RawRunRecordPrefixError(
            "records.jsonl could not be read without following links"
        ) from error
    finally:
        if descriptor is not None:
            _close_prefix_resources(descriptor, guard)


def _open_rooted_verified_prefix(
    artifact_root: Path,
    relative_path: Path,
    expected: RunRecordSourceSeal | None,
    *,
    for_append: bool,
    max_byte_count: int | None = None,
) -> _OpenedPrefix:
    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if not isinstance(relative_path, Path):
        raise TypeError("relative_path must be a Path")
    if expected is not None and type(expected) is not RunRecordSourceSeal:
        raise TypeError("expected must be a RunRecordSourceSeal or None")
    if max_byte_count is not None and (
        isinstance(max_byte_count, bool)
        or not isinstance(max_byte_count, int)
        or max_byte_count <= 0
    ):
        raise ValueError("max_byte_count must be a positive integer or None")
    if expected is not None and max_byte_count is not None:
        raise ValueError("max_byte_count cannot constrain an already committed source")
    if (
        relative_path.is_absolute()
        or not relative_path.parts
        or any(part in {"", ".", ".."} or "\x00" in part for part in relative_path.parts)
    ):
        raise RawRunRecordPrefixError(
            "records.jsonl rooted path must be a normalized relative path"
        )
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise RawRunRecordPrefixError(
            "rooted records verification requires O_DIRECTORY and O_NOFOLLOW"
        )

    guard = _open_rooted_directory_guard(
        artifact_root,
        relative_path.parts[:-1],
        file_name=relative_path.parts[-1],
        no_follow=no_follow,
        directory=directory,
    )
    descriptor: int | None = None
    try:
        try:
            before = os.stat(
                relative_path.parts[-1],
                dir_fd=guard.parent_descriptor,
                follow_symlinks=False,
            )
        except OSError as error:
            raise RawRunRecordPrefixError("records.jsonl cannot be inspected") from error
        if stat.S_ISLNK(before.st_mode):
            raise RawRunRecordPrefixError("records.jsonl must not be a symbolic link")
        if not stat.S_ISREG(before.st_mode):
            raise RawRunRecordPrefixError("records.jsonl must be a regular file")
        access = os.O_RDWR | os.O_APPEND if for_append else os.O_RDONLY
        descriptor = os.open(
            relative_path.parts[-1],
            access | no_follow | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0),
            dir_fd=guard.parent_descriptor,
        )
        result = _verify_opened_prefix_descriptor(
            descriptor=descriptor,
            before=_SourceFileIdentity.from_metadata(before),
            expected=expected,
            for_append=for_append,
            guard=guard,
            max_byte_count=max_byte_count,
        )
        descriptor = None
        return result
    except RawRunRecordPrefixError:
        raise
    except OSError as error:
        raise RawRunRecordPrefixError(
            "records.jsonl could not be read through its pinned artifact root"
        ) from error
    finally:
        if descriptor is not None:
            _close_prefix_resources(descriptor, guard)
        elif "result" not in locals():
            guard.close()


def _archive_rooted_run_tree(
    artifact_root: Path,
    *,
    run_id: str,
    archive_namespace: str,
    allow_missing_source: bool,
) -> PurePosixPath:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise RawRunRecordPrefixError(
            "run archive requires O_DIRECTORY and O_NOFOLLOW"
        )
    flags = os.O_RDONLY | directory | no_follow | getattr(os, "O_CLOEXEC", 0)
    opened: list[int] = []
    try:
        try:
            root_before = artifact_root.lstat()
        except OSError as error:
            raise RawRunRecordPrefixError("artifact root cannot be inspected") from error
        root_identity = _SourceDirectoryIdentity.from_metadata(root_before)
        _require_owner_controlled_directory(root_identity, label="artifact root")
        root_descriptor = os.open(artifact_root, flags)
        opened.append(root_descriptor)
        if _SourceDirectoryIdentity.from_metadata(os.fstat(root_descriptor)) != root_identity:
            raise RawRunRecordPrefixError("artifact root identity changed while opening")

        runs_descriptor, _ = _open_archive_child_directory(
            root_descriptor,
            "runs",
            flags=flags,
            create=False,
        )
        opened.append(runs_descriptor)
        source_descriptor: int | None
        source_identity: _SourceDirectoryIdentity | None
        try:
            source_descriptor, source_identity = _open_archive_child_directory(
                runs_descriptor,
                run_id,
                flags=flags,
                create=False,
            )
        except FileNotFoundError:
            if not allow_missing_source:
                raise RawRunRecordPrefixError("run archive source does not exist")
            source_descriptor = None
            source_identity = None
        else:
            opened.append(source_descriptor)

        namespace_descriptor, _ = _open_archive_child_directory(
            root_descriptor,
            archive_namespace,
            flags=flags,
            create=True,
        )
        opened.append(namespace_descriptor)
        destination_parent_descriptor, _ = _open_archive_child_directory(
            namespace_descriptor,
            run_id,
            flags=flags,
            create=True,
        )
        opened.append(destination_parent_descriptor)

        epoch = 1
        while True:
            destination_name = f"epoch-{epoch}"
            archived_descriptor: int
            if source_descriptor is None:
                try:
                    os.mkdir(
                        destination_name,
                        mode=0o700,
                        dir_fd=destination_parent_descriptor,
                    )
                except FileExistsError:
                    epoch += 1
                    continue
                destination_descriptor, _ = _open_archive_child_directory(
                    destination_parent_descriptor,
                    destination_name,
                    flags=flags,
                    create=False,
                )
                opened.append(destination_descriptor)
                os.fchmod(destination_descriptor, 0o700)
                _require_archive_directory_binding(
                    destination_parent_descriptor,
                    destination_name,
                    destination_descriptor,
                )
                os.fsync(destination_parent_descriptor)
                archived_descriptor = destination_descriptor
            else:
                assert source_identity is not None
                _require_archive_directory_binding(
                    runs_descriptor,
                    run_id,
                    source_descriptor,
                    expected=source_identity,
                )
                try:
                    _rename_directory_noreplace(
                        runs_descriptor,
                        run_id,
                        destination_parent_descriptor,
                        destination_name,
                    )
                except FileExistsError:
                    epoch += 1
                    continue
                destination_identity = _SourceDirectoryIdentity.from_metadata(
                    os.stat(
                        destination_name,
                        dir_fd=destination_parent_descriptor,
                        follow_symlinks=False,
                    )
                )
                if (
                    destination_identity != source_identity
                    or _SourceDirectoryIdentity.from_metadata(os.fstat(source_descriptor))
                    != source_identity
                ):
                    raise RawRunRecordPrefixError(
                        "run archive destination does not bind the pinned source tree"
                    )
                try:
                    os.stat(run_id, dir_fd=runs_descriptor, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise RawRunRecordPrefixError(
                        "run archive source name remained bound after rename"
                    )
                os.fsync(runs_descriptor)
                os.fsync(destination_parent_descriptor)
                archived_descriptor = source_descriptor

            records_descriptor, _ = _open_archive_child_directory(
                archived_descriptor,
                "records",
                flags=flags,
                create=True,
            )
            opened.append(records_descriptor)
            os.fsync(archived_descriptor)
            _require_archive_directory_binding(
                destination_parent_descriptor,
                destination_name,
                archived_descriptor,
            )
            break

        if _SourceDirectoryIdentity.from_metadata(artifact_root.lstat()) != root_identity:
            raise RawRunRecordPrefixError("artifact root binding changed during run archive")
        _require_archive_directory_binding(
            root_descriptor,
            archive_namespace,
            namespace_descriptor,
        )
        _require_archive_directory_binding(
            namespace_descriptor,
            run_id,
            destination_parent_descriptor,
        )
        return PurePosixPath(
            archive_namespace,
            run_id,
            f"epoch-{epoch}",
        )
    except RawRunRecordPrefixError:
        raise
    except FileNotFoundError:
        raise
    except OSError as error:
        raise RawRunRecordPrefixError(
            "run tree could not be archived through pinned directories"
        ) from error
    finally:
        for descriptor in reversed(opened):
            with suppress(OSError):
                os.close(descriptor)


def _open_archive_child_directory(
    parent_descriptor: int,
    name: str,
    *,
    flags: int,
    create: bool,
) -> tuple[int, _SourceDirectoryIdentity]:
    try:
        before = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent_descriptor)
        except FileExistsError:
            pass
        before = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
    identity = _SourceDirectoryIdentity.from_metadata(before)
    _require_owner_controlled_directory(identity, label="run archive ancestor")
    descriptor = os.open(name, flags, dir_fd=parent_descriptor)
    try:
        if _SourceDirectoryIdentity.from_metadata(os.fstat(descriptor)) != identity:
            raise RawRunRecordPrefixError(
                "run archive ancestor identity changed while opening"
            )
        # Persist the parent->child link even on a retry that observes an
        # already-created directory.  Only then may a deeper directory or the
        # source-tree rename depend on this ancestor.
        os.fsync(parent_descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, identity


def _require_archive_directory_binding(
    parent_descriptor: int,
    name: str,
    descriptor: int,
    *,
    expected: _SourceDirectoryIdentity | None = None,
) -> None:
    try:
        descriptor_identity = _SourceDirectoryIdentity.from_metadata(os.fstat(descriptor))
        path_identity = _SourceDirectoryIdentity.from_metadata(
            os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        )
    except OSError as error:
        raise RawRunRecordPrefixError("run archive ancestor binding changed") from error
    if expected is None:
        expected = descriptor_identity
    if descriptor_identity != expected or path_identity != expected:
        raise RawRunRecordPrefixError("run archive ancestor binding changed")
    _require_owner_controlled_directory(expected, label="run archive ancestor")


def _rename_directory_noreplace(
    source_descriptor: int,
    source_name: str,
    destination_descriptor: int,
    destination_name: str,
) -> None:
    """Atomically rename between pinned parents without replacing any destination."""

    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        operation = getattr(library, "renameatx_np", None)
        flag = 0x00000004  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        operation = getattr(library, "renameat2", None)
        flag = 0x00000001  # RENAME_NOREPLACE
    else:
        operation = None
        flag = 0
    if operation is None:
        raise RawRunRecordPrefixError(
            "run archive requires atomic no-replace rename support"
        )
    operation.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    )
    operation.restype = ctypes.c_int
    if operation(
        source_descriptor,
        os.fsencode(source_name),
        destination_descriptor,
        os.fsencode(destination_name),
        flag,
    ) == 0:
        return
    error_number = ctypes.get_errno()
    if error_number == errno.EEXIST:
        raise FileExistsError(error_number, os.strerror(error_number), destination_name)
    raise OSError(error_number, os.strerror(error_number), destination_name)


def _open_rooted_directory_guard(
    artifact_root: Path,
    ancestor_names: tuple[str, ...],
    *,
    file_name: str,
    no_follow: int,
    directory: int,
) -> _RootedPrefixIdentityGuard:
    directories: list[_PinnedDirectory] = []
    try:
        try:
            root_before = artifact_root.lstat()
        except OSError as error:
            raise RawRunRecordPrefixError("artifact root cannot be inspected") from error
        if stat.S_ISLNK(root_before.st_mode) or not stat.S_ISDIR(root_before.st_mode):
            raise RawRunRecordPrefixError("artifact root must be a real directory")
        root_descriptor = os.open(
            artifact_root,
            os.O_RDONLY | directory | no_follow | getattr(os, "O_CLOEXEC", 0),
        )
        try:
            root_identity = _SourceDirectoryIdentity.from_metadata(os.fstat(root_descriptor))
        except BaseException:
            os.close(root_descriptor)
            raise
        directories.append(_PinnedDirectory(root_descriptor, root_identity, None))
        if _SourceDirectoryIdentity.from_metadata(root_before) != root_identity:
            raise RawRunRecordPrefixError("artifact root identity changed while opening")
        _require_owner_controlled_directory(root_identity, label="artifact root")

        for ancestor_name in ancestor_names:
            parent_descriptor = directories[-1].descriptor
            before = os.stat(
                ancestor_name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            if stat.S_ISLNK(before.st_mode) or not stat.S_ISDIR(before.st_mode):
                raise RawRunRecordPrefixError("records ancestor must be a real directory")
            child_descriptor = os.open(
                ancestor_name,
                os.O_RDONLY | directory | no_follow | getattr(os, "O_CLOEXEC", 0),
                dir_fd=parent_descriptor,
            )
            try:
                child_identity = _SourceDirectoryIdentity.from_metadata(os.fstat(child_descriptor))
            except BaseException:
                os.close(child_descriptor)
                raise
            directories.append(_PinnedDirectory(child_descriptor, child_identity, ancestor_name))
            if _SourceDirectoryIdentity.from_metadata(before) != child_identity:
                raise RawRunRecordPrefixError("records ancestor identity changed while opening")
            _require_owner_controlled_directory(
                child_identity,
                label="records ancestor",
            )
        return _RootedPrefixIdentityGuard(
            directories=tuple(directories),
            file_name=file_name,
        )
    except RawRunRecordPrefixError:
        raise
    except OSError as error:
        raise RawRunRecordPrefixError("records ancestor could not be safely opened") from error
    finally:
        if sys.exc_info()[0] is not None:
            for pinned in reversed(directories):
                with suppress(OSError):
                    os.close(pinned.descriptor)


def _verify_opened_prefix_descriptor(
    *,
    descriptor: int,
    before: _SourceFileIdentity,
    expected: RunRecordSourceSeal | None,
    for_append: bool,
    guard: _PrefixIdentityGuard,
    max_byte_count: int | None,
) -> _OpenedPrefix:
    if for_append:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RawRunRecordPrefixError("records.jsonl is locked by another finalizer") from error
    identity = _SourceFileIdentity.from_metadata(os.fstat(descriptor))
    if identity.file_type != stat.S_IFREG:
        raise RawRunRecordPrefixError("records.jsonl must be a regular file")
    if identity.owner != os.geteuid():
        raise RawRunRecordPrefixError(
            "records.jsonl must be owned by the verification process user"
        )
    if identity.link_count != 1:
        raise RawRunRecordPrefixError("records.jsonl must not have hard-link aliases")
    if identity.mode != 0o600:
        raise RawRunRecordPrefixError("records.jsonl must use exact private mode 0600")
    if max_byte_count is not None and identity.size > max_byte_count:
        raise RawRunRecordPrefixError("records.jsonl exceeds the protocol byte limit")
    if expected is not None and identity.size != expected.byte_count:
        raise RawRunRecordPrefixError(
            "records.jsonl byte count does not match the expected prefix seal"
        )
    if before != identity:
        raise RawRunRecordPrefixError("records.jsonl identity changed while opening")
    guard.require_exact(descriptor, identity)
    encoded = (
        _read_descriptor_bytes(descriptor)
        if max_byte_count is None
        else _read_descriptor_bytes(
            descriptor,
            max_byte_count=max_byte_count,
        )
    )
    guard.require_exact(descriptor, identity)
    if expected is not None and len(encoded) != expected.byte_count:
        raise RawRunRecordPrefixError(
            "records.jsonl byte count does not match the expected prefix seal"
        )
    sha256 = hashlib.sha256(encoded).hexdigest()
    if expected is not None and sha256 != expected.sha256:
        raise RawRunRecordPrefixError(
            "records.jsonl sha256 does not match the expected prefix seal"
        )
    envelopes = _decode_canonical_envelopes(encoded)
    if expected is not None and len(envelopes) != expected.record_count:
        raise RawRunRecordPrefixError(
            "records.jsonl record count does not match the expected prefix seal"
        )
    guard.require_exact(descriptor, identity)
    source_seal = RunRecordSourceSeal(
        sha256=sha256,
        byte_count=len(encoded),
        record_count=len(envelopes),
    )
    verified = VerifiedRawRunRecordPrefix(
        source_seal=source_seal,
        envelopes=envelopes,
        encoded_records=encoded,
    )
    return _OpenedPrefix(descriptor, identity, verified, guard)


def _require_owner_controlled_directory(
    identity: _SourceDirectoryIdentity,
    *,
    label: str,
) -> None:
    if (
        identity.file_type != stat.S_IFDIR
        or identity.owner != os.geteuid()
        or identity.mode & 0o022
    ):
        raise RawRunRecordPrefixError(f"{label} must be an owner-controlled directory")


def _close_opened_prefix(opened: _OpenedPrefix) -> None:
    _close_prefix_resources(opened.descriptor, opened.guard)


def _close_prefix_resources(descriptor: int, guard: _PrefixIdentityGuard) -> None:
    try:
        with suppress(OSError):
            os.close(descriptor)
    finally:
        guard.close()


def _read_descriptor_bytes(
    descriptor: int,
    *,
    max_byte_count: int | None = None,
) -> bytes:
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    observed = 0
    while True:
        read_size = 1024 * 1024
        if max_byte_count is not None:
            read_size = min(read_size, max_byte_count - observed + 1)
        chunk = os.read(descriptor, read_size)
        if not chunk:
            return b"".join(chunks)
        observed += len(chunk)
        if max_byte_count is not None and observed > max_byte_count:
            raise RawRunRecordPrefixError("records.jsonl exceeds the protocol byte limit")
        chunks.append(chunk)


def _require_exact_identity(
    path: Path,
    descriptor: int,
    expected: _SourceFileIdentity,
) -> None:
    try:
        descriptor_identity = _SourceFileIdentity.from_metadata(os.fstat(descriptor))
        path_identity = _SourceFileIdentity.from_metadata(path.lstat())
    except OSError as error:
        raise RawRunRecordPrefixError("records.jsonl identity changed during read") from error
    if descriptor_identity != expected or path_identity != expected:
        raise RawRunRecordPrefixError("records.jsonl identity changed during read")


def _require_unchanged_open_file(
    path: Path,
    descriptor: int,
    expected: _SourceFileIdentity,
) -> None:
    try:
        descriptor_identity = _SourceFileIdentity.from_metadata(os.fstat(descriptor))
        path_identity = _SourceFileIdentity.from_metadata(path.lstat())
    except OSError as error:
        raise RawRunRecordPrefixError(
            "records.jsonl identity changed after finalizer initialization"
        ) from error
    if descriptor_identity != expected or path_identity != expected:
        raise RawRunRecordPrefixError(
            "records.jsonl identity changed after finalizer initialization"
        )


def _require_current_open_file(
    path: Path,
    descriptor: int,
    *,
    expected_size: int,
) -> _SourceFileIdentity:
    try:
        descriptor_identity = _SourceFileIdentity.from_metadata(os.fstat(descriptor))
        path_identity = _SourceFileIdentity.from_metadata(path.lstat())
    except OSError as error:
        raise RawRunRecordPrefixError("records.jsonl identity changed during append") from error
    if (
        descriptor_identity != path_identity
        or descriptor_identity.file_type != stat.S_IFREG
        or descriptor_identity.owner != os.geteuid()
        or descriptor_identity.link_count != 1
        or descriptor_identity.mode != 0o600
        or descriptor_identity.size != expected_size
    ):
        raise RawRunRecordPrefixError("records.jsonl identity changed during append")
    return descriptor_identity


def _decode_canonical_envelopes(encoded: bytes) -> tuple[RunRecordEnvelope, ...]:
    if not encoded.endswith(b"\n"):
        raise RawRunRecordPrefixError("records.jsonl must end with a final newline")
    raw_lines = tuple(line + b"\n" for line in encoded.split(b"\n")[:-1])
    if not raw_lines or any(line == b"\n" for line in raw_lines):
        raise RawRunRecordPrefixError("records.jsonl contains an empty JSONL record")
    envelopes: list[RunRecordEnvelope] = []
    record_ids: set[str] = set()
    for expected_sequence, raw_line in enumerate(raw_lines, start=1):
        try:
            value = json.loads(
                raw_line.decode("utf-8"),
                object_pairs_hook=_mapping_without_duplicate_keys,
                parse_constant=_reject_json_constant,
            )
            envelope = _decode_envelope(value, expected_sequence)
        except (UnicodeDecodeError, ValueError, TypeError) as error:
            if isinstance(error, RawRunRecordPrefixError):
                raise
            raise RawRunRecordPrefixError(
                f"record {expected_sequence} does not match the canonical schema: {error}"
            ) from error
        if envelope.record_id in record_ids:
            raise RawRunRecordPrefixError("records.jsonl record ids must be unique")
        try:
            canonical_line = encode_run_record_envelope(envelope)
        except (TypeError, ValueError) as error:
            raise RawRunRecordPrefixError(
                f"record {expected_sequence} is not in canonical JSONL form"
            ) from error
        if canonical_line != raw_line:
            raise RawRunRecordPrefixError(
                f"record {expected_sequence} is not in canonical JSONL form"
            )
        record_ids.add(envelope.record_id)
        envelopes.append(envelope)
    return tuple(envelopes)


def _mapping_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RawRunRecordPrefixError("records.jsonl objects must not contain duplicate keys")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise RawRunRecordPrefixError(f"non-finite JSON constant is forbidden: {value}")


def _decode_envelope(value: Any, expected_sequence: int) -> RunRecordEnvelope:
    if not isinstance(value, dict) or set(value) != _ENVELOPE_FIELDS:
        raise ValueError("RunRecordEnvelope fields do not match the canonical schema")
    payload_name = value["payload_type"]
    if type(payload_name) is not str or payload_name not in _PAYLOAD_TYPES:
        raise ValueError("RunRecordEnvelope contains an unknown payload_type")
    payload_candidates = _decode_candidates(value["payload"], _PAYLOAD_TYPES[payload_name])
    payload = _one_candidate(payload_candidates, f"{payload_name} payload")
    recorded_at = _one_candidate(
        _decode_candidates(value["recorded_at_utc"], datetime),
        "recorded_at_utc",
    )
    if type(value["sequence_number"]) is not int or (value["sequence_number"] != expected_sequence):
        raise ValueError("RunRecordEnvelope sequence numbers must be consecutive from one")
    return RunRecordEnvelope(
        schema_version=value["schema_version"],
        record_id=value["record_id"],
        sequence_number=value["sequence_number"],
        recorded_at_utc=recorded_at,
        task_position=value["task_position"],
        payload=payload,
    )


def _decode_candidates(value: Any, expected_type: Any) -> tuple[Any, ...]:
    origin = get_origin(expected_type)
    arguments = get_args(expected_type)
    if expected_type is CredentialSecretRegistrationEvidence:
        return (_decode_persisted_registration(value),)
    if origin in {Union, types.UnionType}:
        candidates: list[Any] = []
        for argument in arguments:
            try:
                candidates.extend(_decode_candidates(value, argument))
            except (TypeError, ValueError):
                continue
        return _unique_candidates(candidates)
    if expected_type is type(None):
        if value is not None:
            raise TypeError("expected null")
        return (None,)
    if expected_type is bool:
        if type(value) is not bool:
            raise TypeError("expected bool")
        return (value,)
    if expected_type is int:
        if type(value) is not int:
            raise TypeError("expected int")
        return (value,)
    if expected_type is float:
        if type(value) not in {int, float}:
            raise TypeError("expected finite number")
        return (value,)
    if expected_type is str:
        if type(value) is not str:
            raise TypeError("expected string")
        return (value,)
    if expected_type is datetime:
        if type(value) is not str:
            raise TypeError("expected datetime string")
        return (datetime.fromisoformat(value),)
    if isinstance(expected_type, type) and issubclass(expected_type, Enum):
        return (expected_type(value),)
    if isinstance(expected_type, type) and issubclass(expected_type, PurePath):
        if type(value) is not str:
            raise TypeError("expected path string")
        return (expected_type(value),)
    if origin is tuple:
        if type(value) is not list:
            raise TypeError("expected array for tuple")
        if len(arguments) == 2 and arguments[1] is Ellipsis:
            item_candidates = [_decode_candidates(item, arguments[0]) for item in value]
        else:
            if len(value) != len(arguments):
                raise ValueError("fixed tuple length does not match the canonical schema")
            item_candidates = [
                _decode_candidates(item, argument)
                for item, argument in zip(value, arguments, strict=True)
            ]
        return _unique_candidates(tuple(items) for items in product(*item_candidates))
    if origin is frozenset:
        if type(value) is not list or len(arguments) != 1:
            raise TypeError("expected array for frozenset")
        item_candidates = [_decode_candidates(item, arguments[0]) for item in value]
        candidates = []
        for items in product(*item_candidates):
            decoded = frozenset(items)
            if len(decoded) == len(items):
                candidates.append(decoded)
        return _unique_candidates(candidates)
    if isinstance(expected_type, type) and is_dataclass(expected_type):
        return _decode_dataclass_candidates(value, expected_type)
    raise TypeError(f"unsupported persisted record type: {expected_type!r}")


def _decode_dataclass_candidates(value: Any, expected_type: type[Any]) -> tuple[Any, ...]:
    if not isinstance(value, dict):
        raise TypeError(f"{expected_type.__name__} must be an object")
    persisted_fields = persisted_dataclass_fields(expected_type)
    expected_fields = {descriptor.name for descriptor in persisted_fields}
    if set(value) != expected_fields:
        raise ValueError(f"{expected_type.__name__} fields do not match the canonical schema")
    hints = _resolved_type_hints(expected_type)
    decoded_fields = [
        _decode_candidates(value[descriptor.name], hints[descriptor.name])
        for descriptor in persisted_fields
    ]
    candidates = []
    for field_values in product(*decoded_fields):
        arguments = {
            descriptor.name: field_value
            for descriptor, field_value in zip(
                persisted_fields,
                field_values,
                strict=True,
            )
        }
        try:
            candidates.append(expected_type(**arguments))
        except (TypeError, ValueError):
            continue
    if not candidates:
        raise ValueError(f"{expected_type.__name__} values violate the canonical schema")
    return _unique_candidates(candidates)


def _resolved_type_hints(record_type: type[Any]) -> dict[str, Any]:
    module_globals = dict(vars(sys.modules[record_type.__module__]))
    module_globals.setdefault("AuthoritativeToolDescriptor", AuthoritativeToolDescriptor)
    try:
        return get_type_hints(
            record_type,
            globalns=module_globals,
            localns=module_globals,
        )
    except (NameError, TypeError) as error:
        raise ValueError(
            f"{record_type.__name__} has an unresolved persisted type schema"
        ) from error


def _decode_persisted_registration(
    value: Any,
) -> CredentialSecretRegistrationEvidence:
    expected_fields = {
        "generation",
        "generation_id",
        "registered_value_count",
        "secret_registration_completed",
        "raw_owner_destroyed",
        "registration_context_sha256",
    }
    if not isinstance(value, dict) or set(value) != expected_fields:
        raise ValueError(
            "CredentialSecretRegistrationEvidence fields do not match the canonical schema"
        )
    generation = _one_candidate(
        _decode_candidates(value["generation"], CredentialSecretGeneration),
        "credential secret generation",
    )
    if value["secret_registration_completed"] is not True:
        raise ValueError("persisted secret registration must be complete")
    if value["raw_owner_destroyed"] is not True:
        raise ValueError("persisted secret registration must have destroyed its raw owner")
    return CredentialSecretRegistrationEvidence._registered(
        generation=generation,
        generation_id=value["generation_id"],
        registered_value_count=value["registered_value_count"],
        registration_context_sha256=value["registration_context_sha256"],
    )


def _unique_candidates(candidates: Any) -> tuple[Any, ...]:
    unique: list[Any] = []
    for candidate in candidates:
        if not any(
            type(candidate) is type(existing) and candidate == existing for existing in unique
        ):
            unique.append(candidate)
    return tuple(unique)


def _one_candidate(candidates: tuple[Any, ...], label: str) -> Any:
    if len(candidates) != 1:
        raise ValueError(f"{label} is absent or ambiguous in the canonical schema")
    return candidates[0]


def _validate_finalizable_raw_prefix(records: tuple[RunRecordEnvelope, ...]) -> None:
    if any(
        type(record.payload) in {MemoryAuditVerdict, BenchmarkRunSummaryCommitment}
        for record in records
    ):
        raise RawRunRecordPrefixError(
            "only an unfinalized raw prefix can be reopened for finalization"
        )
    terminal_records = tuple(
        record
        for record in records
        if type(record.payload)
        in {CompletedBenchmarkRun, FailedAt, FailedBetweenPositions, RunAbort}
    )
    if len(terminal_records) != 1:
        raise RawRunRecordPrefixError(
            "a finalizable raw prefix requires exactly one terminal run source"
        )
    terminal_record = terminal_records[0]
    terminal = terminal_record.payload
    disposition_records = tuple(
        record for record in records if type(record.payload) is BenchmarkRunDisposition
    )
    if disposition_records:
        if type(terminal) is not RunAbort or len(disposition_records) != 1:
            raise RawRunRecordPrefixError(
                "only RunAbort may carry one existing raw prefix disposition"
            )
        disposition_record = disposition_records[0]
        disposition = disposition_record.payload
        if (
            disposition_record.task_position is not None
            or disposition_record.sequence_number <= terminal_record.sequence_number
            or disposition is BenchmarkRunDisposition.SCORED
        ):
            raise RawRunRecordPrefixError(
                "RunAbort existing disposition does not match the raw terminal source"
            )
        required_disposition = _required_abort_disposition(records, terminal)
        if required_disposition is not None and disposition is not required_disposition:
            raise RawRunRecordPrefixError(
                "RunAbort existing disposition does not match its excluded incident"
            )
    reached_records = tuple(record for record in records if type(record.payload) is PositionReached)
    sealed_records = tuple(record for record in records if type(record.payload) is PositionSealed)
    if any(
        record.task_position != record.payload.task_position
        for record in (*reached_records, *sealed_records)
    ):
        raise RawRunRecordPrefixError("position marker envelope must match its payload position")
    reached = tuple(record.payload.task_position for record in reached_records)
    sealed = tuple(record.payload.task_position for record in sealed_records)
    if reached != tuple(range(1, len(reached) + 1)):
        raise RawRunRecordPrefixError(
            "raw prefix PositionReached markers must be consecutive from one"
        )
    if sealed != reached:
        raise RawRunRecordPrefixError(
            "a finalizable raw prefix requires every reached position to be sealed"
        )
    reached_sequence = {
        record.payload.task_position: record.sequence_number for record in reached_records
    }
    sealed_sequence = {
        record.payload.task_position: record.sequence_number for record in sealed_records
    }
    if any(
        record.sequence_number <= reached_sequence[record.payload.task_position]
        for record in sealed_records
    ):
        raise RawRunRecordPrefixError("PositionSealed must follow its PositionReached")
    if any(reached_sequence[position] <= sealed_sequence[position - 1] for position in reached[1:]):
        raise RawRunRecordPrefixError("each PositionReached must follow the prior PositionSealed")

    result_records = tuple(record for record in records if type(record.payload) is CodingTaskResult)
    results: dict[int, CodingTaskResult] = {}
    for record in result_records:
        result = record.payload
        if record.task_position != result.task_position or result.task_position in results:
            raise RawRunRecordPrefixError(
                "raw prefix CodingTaskResult positions must be exact and unique"
            )
        if type(result.outcome) is NotReached:
            raise RawRunRecordPrefixError("NotReached cannot be persisted after PositionReached")
        if (
            result.task_position not in reached_sequence
            or record.sequence_number <= reached_sequence[result.task_position]
            or record.sequence_number >= sealed_sequence[result.task_position]
        ):
            raise RawRunRecordPrefixError(
                "CodingTaskResult must be sealed inside its reached position journal"
            )
        results[result.task_position] = result

    if type(terminal) is RunAbort:
        if terminal_record.task_position != terminal.reached_task_position:
            raise RawRunRecordPrefixError(
                "RunAbort envelope position must match reached_task_position"
            )
        expected_result_positions = reached
        if terminal.reached_task_position is not None:
            if not reached or terminal.reached_task_position != reached[-1]:
                raise RawRunRecordPrefixError(
                    "reached RunAbort must target the last reached position"
                )
            if not (
                reached_sequence[terminal.reached_task_position]
                < terminal_record.sequence_number
                < sealed_sequence[terminal.reached_task_position]
            ):
                raise RawRunRecordPrefixError(
                    "reached RunAbort must be sealed inside its position journal"
                )
            expected_result_positions = reached[:-1]
        elif reached and terminal_record.sequence_number <= sealed_sequence[reached[-1]]:
            raise RawRunRecordPrefixError(
                "unreached RunAbort must follow the completed position prefix"
            )
        if tuple(results) != expected_result_positions:
            raise RawRunRecordPrefixError("RunAbort requires an exact completed CodingTask prefix")
        if any(type(result.outcome) is not Completed for result in results.values()):
            raise RawRunRecordPrefixError(
                "RunAbort requires completed results before its target position"
            )
    else:
        if terminal_record.task_position is not None:
            raise RawRunRecordPrefixError("BenchmarkRunOutcome must be a run-level record")
        if reached and terminal_record.sequence_number <= sealed_sequence[reached[-1]]:
            raise RawRunRecordPrefixError(
                "BenchmarkRunOutcome must follow the sealed position prefix"
            )
        if tuple(results) != reached:
            raise RawRunRecordPrefixError(
                "BenchmarkRunOutcome requires one result for every reached position"
            )
        if type(terminal) is CompletedBenchmarkRun and any(
            type(result.outcome) is not Completed for result in results.values()
        ):
            raise RawRunRecordPrefixError(
                "CompletedBenchmarkRun requires completed raw CodingTask results"
            )
        if type(terminal) is FailedAt and (
            not reached
            or terminal.task_position != reached[-1]
            or results[terminal.task_position].outcome != terminal.outcome
            or any(type(results[position].outcome) is not Completed for position in reached[:-1])
        ):
            raise RawRunRecordPrefixError("FailedAt must match the last reached CodingTask result")
        if type(terminal) is FailedBetweenPositions and (
            not reached
            or terminal.after_task_position != reached[-1]
            or terminal.before_task_position in reached
            or any(type(result.outcome) is not Completed for result in results.values())
        ):
            raise RawRunRecordPrefixError(
                "FailedBetweenPositions must follow the last sealed position"
            )


def _required_abort_disposition(
    records: tuple[RunRecordEnvelope, ...],
    terminal: object,
) -> BenchmarkRunDisposition | None:
    if type(terminal) is not RunAbort:
        return None
    terminal_record = next(record for record in records if record.payload is terminal)
    disposition_by_kind = {
        IncidentKind.INFRASTRUCTURE: BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        IncidentKind.BENCHMARK: BenchmarkRunDisposition.BENCHMARK_INVALID,
        IncidentKind.CONTAMINATION: BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
    }
    actor_by_kind = {
        IncidentKind.INFRASTRUCTURE: IncidentActor.INFRASTRUCTURE,
        IncidentKind.BENCHMARK: IncidentActor.BENCHMARK,
        IncidentKind.CONTAMINATION: IncidentActor.EXPERIMENT,
    }
    if terminal.reached_task_position is not None:
        position_incidents = tuple(
            record.payload
            for record in records
            if type(record.payload) is BenchmarkRunIncident
            and record.task_position == terminal.reached_task_position
            and record.sequence_number < terminal_record.sequence_number
        )
        excluded_incidents = tuple(
            incident
            for incident in position_incidents
            if incident.kind is not IncidentKind.PROTOCOL
        )
        if not excluded_incidents:
            raise RawRunRecordPrefixError("reached RunAbort requires a recorded excluded incident")
        relevant_incidents = tuple(
            incident
            for incident in excluded_incidents
            if incident.evidence_integrity is terminal.evidence_integrity
        )
        if not relevant_incidents:
            raise RawRunRecordPrefixError(
                "excluded incident and reached RunAbort evidence integrity must agree"
            )
    elif terminal.target_task_position is not None:
        relevant_incidents = tuple(
            record.payload
            for record in records
            if type(record.payload) is BenchmarkRunIncident
            and record.task_position is None
            and record.sequence_number == terminal_record.sequence_number - 1
            and record.payload.earliest_affected_task_position == terminal.target_task_position
        )
    else:
        relevant_incidents = ()
    required: set[BenchmarkRunDisposition] = set()
    for incident in relevant_incidents:
        if (
            incident.kind not in disposition_by_kind
            or incident.actor is not actor_by_kind[incident.kind]
        ):
            raise RawRunRecordPrefixError(
                "RunAbort incident kind and actor do not form an excluded disposition"
            )
        if incident.evidence_integrity is not terminal.evidence_integrity:
            raise RawRunRecordPrefixError(
                "RunAbort incident and terminal evidence integrity must agree"
            )
        required.add(disposition_by_kind[incident.kind])
    if len(required) > 1:
        raise RawRunRecordPrefixError(
            "RunAbort incidents require conflicting excluded dispositions"
        )
    return None if not required else required.pop()


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise RawRunRecordPrefixError("records.jsonl stopped accepting append bytes")
        remaining = remaining[written:]
