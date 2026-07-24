"""Seal and replay private candidate evidence outside Agent-visible workspaces."""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import io
import json
import os
import shutil
import stat
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from agent_memory_lab.models.candidate_evidence import (
    AttemptCandidateEvidence,
    CandidateEvidenceRetention,
    CandidateEvidenceRetentionClass,
    CandidatePatchArtifact,
    CandidateReplayResult,
    CandidateSnapshotArtifact,
)
from agent_memory_lab.models.evaluation import TestOutcome
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.run_records.source_seal import verify_run_record_source

_FORMAT_VERSION = 1
_EXCLUDED_CONTROL_PATHS = (PurePosixPath(".git"),)
_TEST_OUTCOME_VALUES = frozenset(outcome.value for outcome in TestOutcome)


class CandidateEvidenceError(RuntimeError):
    """Candidate evidence could not be safely sealed."""


class CandidateEvidenceVerificationError(ValueError):
    """Candidate evidence is unsafe, malformed, or no longer matches its seal."""


@dataclass(frozen=True)
class SealedAttemptCandidateEvidence:
    evidence: AttemptCandidateEvidence
    previous_evidence: AttemptCandidateEvidence | None
    recorded_correctness: str | None
    recorded_test_outcome_counts: tuple[tuple[str, int], ...]


class CandidateEvidenceSecretFilter(Protocol):
    def filter_text(self, text: str) -> str: ...

    def reject_bytes(self, content: bytes) -> None: ...

    def reject_bytes_since(self, content: bytes, *, after_generation: int) -> int: ...

    def candidate_evidence_seal(self) -> AbstractContextManager[None]: ...


@dataclass(frozen=True)
class _TreeEntry:
    path: PurePosixPath
    kind: str
    mode: int
    content: bytes | None
    secret_scan_generation: int = field(default=0, compare=False, repr=False)

    @property
    def content_sha256(self) -> str | None:
        return None if self.content is None else hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class _PositionCaptureState:
    task_position: int
    last_attempt_number: int
    baseline_revision: str
    task_entry: tuple[_TreeEntry, ...]
    last_evaluator: tuple[_TreeEntry, ...]


class CandidateEvidenceStore:
    """Deep module that owns capture, filtering, sealing, and artifact layout."""

    def __init__(
        self,
        recorder_root: Path,
        *,
        secret_filter: CandidateEvidenceSecretFilter,
        retention_class: CandidateEvidenceRetentionClass = (
            CandidateEvidenceRetentionClass.DIAGNOSTIC_90_DAYS
        ),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(recorder_root, Path):
            raise TypeError("recorder_root must be a Path")
        self._recorder_root = Path(os.path.abspath(recorder_root))
        self._secret_filter = secret_filter
        if type(retention_class) is not CandidateEvidenceRetentionClass:
            raise TypeError("retention_class must be a CandidateEvidenceRetentionClass")
        self._retention_class = retention_class
        self._clock = clock or (lambda: datetime.now(UTC))
        self._artifact_root = self._recorder_root / "private-candidate-evidence"
        self._capture_state: _PositionCaptureState | None = None
        self._recorder_root.mkdir(parents=True, exist_ok=True)
        _validate_owned_directory(self._recorder_root)
        _ensure_private_directory(self._artifact_root)

    def seal_attempt(
        self,
        *,
        task_position: int,
        attempt_number: int,
        attempt_id: str,
        baseline_revision: str,
        task_entry_snapshot: Path,
        previous_snapshot: Path,
        evaluator_snapshot: Path,
    ) -> AttemptCandidateEvidence:
        """Seal one task baseline plus delta and cumulative patch before cleanup."""

        with self._secret_filter.candidate_evidence_seal():
            return self._seal_attempt_under_registry_lease(
                task_position=task_position,
                attempt_number=attempt_number,
                attempt_id=attempt_id,
                baseline_revision=baseline_revision,
                task_entry_snapshot=task_entry_snapshot,
                previous_snapshot=previous_snapshot,
                evaluator_snapshot=evaluator_snapshot,
            )

    def _seal_attempt_under_registry_lease(
        self,
        *,
        task_position: int,
        attempt_number: int,
        attempt_id: str,
        baseline_revision: str,
        task_entry_snapshot: Path,
        previous_snapshot: Path,
        evaluator_snapshot: Path,
    ) -> AttemptCandidateEvidence:
        """Capture under an append-only secret-registry generation lease."""

        for name, value in (("task_position", task_position), ("attempt_number", attempt_number)):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        for name, value in (("attempt_id", attempt_id), ("baseline_revision", baseline_revision)):
            if type(value) is not str or not value:
                raise ValueError(f"{name} must be a non-empty string")

        state = self._capture_state
        if state is not None and state.task_position == task_position:
            if (
                state.last_attempt_number != attempt_number - 1
                or state.baseline_revision != baseline_revision
            ):
                raise CandidateEvidenceError(
                    "candidate evidence Attempts must be captured in order"
                )
            task_entry = state.task_entry
            previous = state.last_evaluator
        else:
            if state is not None and state.task_position > task_position:
                raise CandidateEvidenceError(
                    "candidate evidence positions must be captured in order"
                )
            task_entry = _read_tree(
                task_entry_snapshot,
                self._secret_filter,
                trusted_entries=(None if state is None else state.last_evaluator),
            )
            previous = (
                task_entry
                if attempt_number == 1
                else _read_tree(previous_snapshot, self._secret_filter)
            )
        evaluator = _read_tree(
            evaluator_snapshot,
            self._secret_filter,
            trusted_entries=previous,
        )
        task_entry_tree = _tree_sha256(task_entry)
        previous_tree = _tree_sha256(previous)
        evaluator_tree = _tree_sha256(evaluator)

        position_root = self._artifact_root / f"position-{task_position}"
        attempt_root = position_root / f"attempt-{attempt_number}"
        _ensure_private_directory(position_root)
        _ensure_private_directory(attempt_root)

        snapshot_content = _encode_snapshot(task_entry, tree_sha256=task_entry_tree)
        snapshot_path = position_root / "task-entry.snapshot.json.gz"
        snapshot_artifact = self._seal_shared_snapshot(
            snapshot_path,
            snapshot_content,
            tree_sha256=task_entry_tree,
        )
        delta = self._seal_patch(
            attempt_root / "attempt-delta.patch.json.gz",
            base=previous,
            result=evaluator,
            base_tree_sha256=previous_tree,
            result_tree_sha256=evaluator_tree,
        )
        cumulative = self._seal_patch(
            attempt_root / "task-cumulative.patch.json.gz",
            base=task_entry,
            result=evaluator,
            base_tree_sha256=task_entry_tree,
            result_tree_sha256=evaluator_tree,
        )
        _seal_private_directory(attempt_root)
        sealed_at = self._clock()
        retention = CandidateEvidenceRetention(
            retention_class=self._retention_class,
            sealed_at_utc=sealed_at,
            expires_at_utc=(
                None
                if self._retention_class is CandidateEvidenceRetentionClass.FORMAL_INDEFINITE
                else sealed_at + timedelta(days=90)
            ),
        )
        evidence = AttemptCandidateEvidence(
            schema_version=1,
            task_position=task_position,
            attempt_number=attempt_number,
            attempt_id=attempt_id,
            baseline_revision=baseline_revision,
            excluded_control_paths=_EXCLUDED_CONTROL_PATHS,
            retention=retention,
            task_entry_snapshot=snapshot_artifact,
            attempt_delta=delta,
            task_cumulative=cumulative,
            evaluator_snapshot_tree_sha256=evaluator_tree,
        )
        self._capture_state = _PositionCaptureState(
            task_position=task_position,
            last_attempt_number=attempt_number,
            baseline_revision=baseline_revision,
            task_entry=task_entry,
            last_evaluator=evaluator,
        )
        return evidence

    def _seal_shared_snapshot(
        self,
        path: Path,
        content: bytes,
        *,
        tree_sha256: str,
    ) -> CandidateSnapshotArtifact:
        digest = hashlib.sha256(content).hexdigest()
        if os.path.lexists(path):
            _verify_sealed_artifact(path, digest, len(content))
        else:
            _write_sealed_artifact(path, content)
        return CandidateSnapshotArtifact(
            relative_path=_relative_artifact_path(path, self._recorder_root),
            sha256=digest,
            byte_count=len(content),
            tree_sha256=tree_sha256,
        )

    def _seal_patch(
        self,
        path: Path,
        *,
        base: tuple[_TreeEntry, ...],
        result: tuple[_TreeEntry, ...],
        base_tree_sha256: str,
        result_tree_sha256: str,
    ) -> CandidatePatchArtifact:
        changed_paths, changes = _diff_trees(base, result)
        content = _encode_patch(
            changes,
            base_tree_sha256=base_tree_sha256,
            result_tree_sha256=result_tree_sha256,
        )
        _write_sealed_artifact(path, content)
        return CandidatePatchArtifact(
            relative_path=_relative_artifact_path(path, self._recorder_root),
            sha256=hashlib.sha256(content).hexdigest(),
            byte_count=len(content),
            base_tree_sha256=base_tree_sha256,
            result_tree_sha256=result_tree_sha256,
            changed_paths=changed_paths,
        )


def replay_candidate_evidence(
    *,
    evidence_root: Path,
    evidence: AttemptCandidateEvidence,
    previous_evidence: AttemptCandidateEvidence | None = None,
    destination: Path,
) -> CandidateReplayResult:
    """Reconstruct one evaluator candidate and verify both retained patch chains."""

    if not isinstance(evidence_root, Path) or not isinstance(destination, Path):
        raise TypeError("evidence_root and destination must be Path values")
    if type(evidence) is not AttemptCandidateEvidence:
        raise TypeError("evidence must be AttemptCandidateEvidence")
    if previous_evidence is not None and type(previous_evidence) is not AttemptCandidateEvidence:
        raise TypeError("previous_evidence must be AttemptCandidateEvidence or None")
    if os.path.lexists(destination):
        raise CandidateEvidenceVerificationError("replay destination must not already exist")

    baseline_content = _read_replay_artifact(
        evidence_root,
        evidence.task_entry_snapshot.relative_path,
        evidence.task_entry_snapshot.sha256,
        evidence.task_entry_snapshot.byte_count,
    )
    baseline = _decode_snapshot(baseline_content)
    if _tree_sha256(baseline) != evidence.task_entry_snapshot.tree_sha256:
        raise CandidateEvidenceVerificationError("task-entry snapshot tree hash mismatch")
    cumulative_content = _read_replay_artifact(
        evidence_root,
        evidence.task_cumulative.relative_path,
        evidence.task_cumulative.sha256,
        evidence.task_cumulative.byte_count,
    )
    cumulative_result = _apply_patch(
        baseline,
        cumulative_content,
        expected_artifact=evidence.task_cumulative,
    )
    if _tree_sha256(cumulative_result) != evidence.evaluator_snapshot_tree_sha256:
        raise CandidateEvidenceVerificationError("task cumulative replay tree hash mismatch")

    delta_content = _read_replay_artifact(
        evidence_root,
        evidence.attempt_delta.relative_path,
        evidence.attempt_delta.sha256,
        evidence.attempt_delta.byte_count,
    )
    if evidence.attempt_number == 1:
        if previous_evidence is not None:
            raise CandidateEvidenceVerificationError(
                "first Attempt must not have previous candidate evidence"
            )
        delta_base = baseline
    else:
        if previous_evidence is None:
            raise CandidateEvidenceVerificationError(
                "previous Attempt candidate evidence is required"
            )
        delta_base = _tree_from_previous_evidence(
            evidence_root=evidence_root,
            evidence=evidence,
            previous_evidence=previous_evidence,
        )
    delta_result = _apply_patch(
        delta_base,
        delta_content,
        expected_artifact=evidence.attempt_delta,
    )
    if _tree_sha256(delta_result) != evidence.evaluator_snapshot_tree_sha256:
        raise CandidateEvidenceVerificationError("Attempt delta replay tree hash mismatch")

    _materialize_tree(destination, cumulative_result)
    return CandidateReplayResult(
        task_position=evidence.task_position,
        attempt_number=evidence.attempt_number,
        attempt_delta_verified=True,
        task_cumulative_verified=True,
        evaluator_snapshot_tree_sha256=evidence.evaluator_snapshot_tree_sha256,
    )


def load_sealed_attempt_candidate_evidence(
    *,
    run_record_file: Path,
    expected_source_seal: RunRecordSourceSeal,
    task_position: int,
    attempt_number: int,
) -> tuple[SealedAttemptCandidateEvidence, str]:
    """Load one Attempt only from a fully source- and summary-commitment-verified journal."""

    verified = verify_run_record_source(run_record_file, expected_source_seal)
    try:
        envelopes = [
            json.loads(line) for line in verified.encoded_records.decode("utf-8").splitlines()
        ]
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CandidateEvidenceVerificationError(
            "verified run records could not be decoded for candidate replay"
        ) from None
    evidence_by_number: dict[int, list[dict[str, Any]]] = {}
    attempts_by_number: dict[int, list[dict[str, Any]]] = {}
    partial_attempts_by_number: dict[int, list[dict[str, Any]]] = {}
    for envelope in envelopes:
        if not isinstance(envelope, dict):
            continue
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("task_position") != task_position:
            continue
        payload_type = envelope.get("payload_type")
        if payload_type == "AttemptCandidateEvidence":
            recorded_attempt_number = payload.get("attempt_number")
            target = evidence_by_number
        elif payload_type == "AttemptRecord":
            recorded_attempt_number = payload.get("attempt_number")
            target = attempts_by_number
        elif payload_type == "PartialAttemptRecord":
            recorded_attempt_number = payload.get("attempt_number")
            target = partial_attempts_by_number
        else:
            continue
        if isinstance(recorded_attempt_number, bool) or not isinstance(
            recorded_attempt_number, int
        ):
            raise CandidateEvidenceVerificationError("Attempt number is invalid")
        target.setdefault(recorded_attempt_number, []).append(payload)
    matches = evidence_by_number.get(attempt_number, [])
    if len(matches) != 1:
        linked = attempts_by_number.get(attempt_number, []) + partial_attempts_by_number.get(
            attempt_number, []
        )
        if len(linked) == 1 and linked[0].get("candidate_evidence") is None:
            raise CandidateEvidenceVerificationError(
                "requested Attempt predates retained candidate evidence"
            )
        raise CandidateEvidenceVerificationError(
            "sealed records must contain exactly one requested candidate evidence record"
        )
    evidence = _decode_attempt_evidence(matches[0])
    if evidence.task_position != task_position or evidence.attempt_number != attempt_number:
        raise CandidateEvidenceVerificationError(
            "candidate evidence identity does not match replay request"
        )
    previous_evidence = None
    if attempt_number > 1:
        previous_matches = evidence_by_number.get(attempt_number - 1, [])
        if len(previous_matches) != 1:
            raise CandidateEvidenceVerificationError(
                "sealed records must contain exactly one previous candidate evidence record"
            )
        previous_evidence = _decode_attempt_evidence(previous_matches[0])
        if (
            previous_evidence.task_position != task_position
            or previous_evidence.attempt_number != attempt_number - 1
        ):
            raise CandidateEvidenceVerificationError(
                "previous candidate evidence identity does not match replay request"
            )
    linked = attempts_by_number.get(attempt_number, []) + partial_attempts_by_number.get(
        attempt_number, []
    )
    if len(linked) > 1:
        raise CandidateEvidenceVerificationError(
            "candidate evidence has multiple terminal Attempt records"
        )
    correctness = None
    counts: dict[str, int] = {}
    if linked:
        linked_payload = linked[0]
        linked_value = linked_payload.get("candidate_evidence")
        if (
            linked_payload.get("attempt_id") != evidence.attempt_id
            or linked_value is None
            or _decode_attempt_evidence(linked_value) != evidence
        ):
            raise CandidateEvidenceVerificationError(
                "candidate evidence does not match its terminal Attempt record"
            )
        evaluation = linked_payload.get("evaluation")
        if evaluation is not None:
            if not isinstance(evaluation, dict):
                raise CandidateEvidenceVerificationError("Attempt evaluation is invalid")
            private_result = evaluation.get("private_result")
            if not isinstance(private_result, dict):
                raise CandidateEvidenceVerificationError("Attempt private result is unavailable")
            correctness = private_result.get("correctness")
            if correctness not in {"pass", "fail", "infrastructure_failure"}:
                raise CandidateEvidenceVerificationError("Attempt correctness verdict is invalid")
            snapshot = private_result.get("snapshot")
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("observations"), list):
                raise CandidateEvidenceVerificationError("Attempt observations are unavailable")
            counts = {"FAIL": 0, "PASS": 0}
            for observation in snapshot["observations"]:
                if not isinstance(observation, dict) or not isinstance(
                    observation.get("outcome"), str
                ):
                    raise CandidateEvidenceVerificationError("Attempt observation is invalid")
                outcome = observation["outcome"]
                if outcome not in _TEST_OUTCOME_VALUES:
                    raise CandidateEvidenceVerificationError(
                        "Attempt observation outcome is invalid"
                    )
                counts[outcome] = counts.get(outcome, 0) + 1
    return (
        SealedAttemptCandidateEvidence(
            evidence=evidence,
            previous_evidence=previous_evidence,
            recorded_correctness=correctness,
            recorded_test_outcome_counts=tuple(sorted(counts.items())),
        ),
        verified.summary_commitment.summary_semantic_sha256,
    )


def _decode_attempt_evidence(value: Any) -> AttemptCandidateEvidence:
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "task_position",
        "attempt_number",
        "attempt_id",
        "baseline_revision",
        "excluded_control_paths",
        "retention",
        "task_entry_snapshot",
        "attempt_delta",
        "task_cumulative",
        "evaluator_snapshot_tree_sha256",
    }:
        raise CandidateEvidenceVerificationError(
            "candidate evidence fields do not match the schema"
        )
    try:
        return AttemptCandidateEvidence(
            schema_version=value["schema_version"],
            task_position=value["task_position"],
            attempt_number=value["attempt_number"],
            attempt_id=value["attempt_id"],
            baseline_revision=value["baseline_revision"],
            excluded_control_paths=tuple(
                PurePosixPath(path) for path in value["excluded_control_paths"]
            ),
            retention=_decode_retention(value["retention"]),
            task_entry_snapshot=_decode_snapshot_artifact(value["task_entry_snapshot"]),
            attempt_delta=_decode_patch_artifact(value["attempt_delta"]),
            task_cumulative=_decode_patch_artifact(value["task_cumulative"]),
            evaluator_snapshot_tree_sha256=value["evaluator_snapshot_tree_sha256"],
        )
    except (KeyError, TypeError, ValueError):
        raise CandidateEvidenceVerificationError("candidate evidence is invalid") from None


def _decode_snapshot_artifact(value: Any) -> CandidateSnapshotArtifact:
    if not isinstance(value, dict) or set(value) != {
        "relative_path",
        "sha256",
        "byte_count",
        "tree_sha256",
    }:
        raise CandidateEvidenceVerificationError("snapshot artifact fields are invalid")
    return CandidateSnapshotArtifact(
        relative_path=PurePosixPath(value["relative_path"]),
        sha256=value["sha256"],
        byte_count=value["byte_count"],
        tree_sha256=value["tree_sha256"],
    )


def _decode_retention(value: Any) -> CandidateEvidenceRetention:
    if not isinstance(value, dict) or set(value) != {
        "retention_class",
        "sealed_at_utc",
        "expires_at_utc",
        "prune_requires_encrypted_archive",
    }:
        raise CandidateEvidenceVerificationError("candidate retention fields are invalid")
    try:
        sealed_at = datetime.fromisoformat(value["sealed_at_utc"])
        expires_value = value["expires_at_utc"]
        expires_at = None if expires_value is None else datetime.fromisoformat(expires_value)
        return CandidateEvidenceRetention(
            retention_class=CandidateEvidenceRetentionClass(value["retention_class"]),
            sealed_at_utc=sealed_at,
            expires_at_utc=expires_at,
            prune_requires_encrypted_archive=value["prune_requires_encrypted_archive"],
        )
    except (TypeError, ValueError):
        raise CandidateEvidenceVerificationError("candidate retention is invalid") from None


def _decode_patch_artifact(value: Any) -> CandidatePatchArtifact:
    if not isinstance(value, dict) or set(value) != {
        "relative_path",
        "sha256",
        "byte_count",
        "base_tree_sha256",
        "result_tree_sha256",
        "changed_paths",
    }:
        raise CandidateEvidenceVerificationError("patch artifact fields are invalid")
    return CandidatePatchArtifact(
        relative_path=PurePosixPath(value["relative_path"]),
        sha256=value["sha256"],
        byte_count=value["byte_count"],
        base_tree_sha256=value["base_tree_sha256"],
        result_tree_sha256=value["result_tree_sha256"],
        changed_paths=tuple(PurePosixPath(path) for path in value["changed_paths"]),
    )


def _tree_from_previous_evidence(
    *,
    evidence_root: Path,
    evidence: AttemptCandidateEvidence,
    previous_evidence: AttemptCandidateEvidence,
) -> tuple[_TreeEntry, ...]:
    if (
        previous_evidence.task_position != evidence.task_position
        or previous_evidence.attempt_number != evidence.attempt_number - 1
        or previous_evidence.task_entry_snapshot != evidence.task_entry_snapshot
        or previous_evidence.baseline_revision != evidence.baseline_revision
    ):
        raise CandidateEvidenceVerificationError("previous Attempt evidence chain is invalid")
    baseline_content = _read_replay_artifact(
        evidence_root,
        evidence.task_entry_snapshot.relative_path,
        evidence.task_entry_snapshot.sha256,
        evidence.task_entry_snapshot.byte_count,
    )
    baseline = _decode_snapshot(baseline_content)
    previous_content = _read_replay_artifact(
        evidence_root,
        previous_evidence.task_cumulative.relative_path,
        previous_evidence.task_cumulative.sha256,
        previous_evidence.task_cumulative.byte_count,
    )
    previous = _apply_patch(
        baseline,
        previous_content,
        expected_artifact=previous_evidence.task_cumulative,
    )
    if not hmac.compare_digest(
        _tree_sha256(previous),
        evidence.attempt_delta.base_tree_sha256,
    ):
        raise CandidateEvidenceVerificationError("previous Attempt tree hash mismatch")
    return previous


def _read_tree(
    root: Path,
    secret_filter: CandidateEvidenceSecretFilter,
    *,
    trusted_entries: tuple[_TreeEntry, ...] | None = None,
) -> tuple[_TreeEntry, ...]:
    if not isinstance(root, Path):
        raise TypeError("snapshot roots must be Path values")
    try:
        root_metadata = root.lstat()
    except OSError as error:
        raise CandidateEvidenceError("candidate snapshot is unavailable") from error
    if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(root_metadata.st_mode):
        raise CandidateEvidenceError("candidate snapshot must be a real directory")
    entries: list[_TreeEntry] = []
    trusted_by_path = {
        entry.path: entry for entry in (() if trusted_entries is None else trusted_entries)
    }
    try:
        paths = sorted(root.rglob("*"), key=lambda path: path.relative_to(root).as_posix())
        for path in paths:
            relative = PurePosixPath(path.relative_to(root).as_posix())
            if relative.parts[0] == ".git":
                continue
            filtered_path = secret_filter.filter_text(relative.as_posix())
            if filtered_path != relative.as_posix():
                raise CandidateEvidenceError("candidate path required secret redaction")
            metadata = path.lstat()
            mode = stat.S_IMODE(metadata.st_mode)
            if stat.S_ISDIR(metadata.st_mode):
                entries.append(_TreeEntry(relative, "directory", mode, None))
            elif stat.S_ISREG(metadata.st_mode):
                content = _read_stable_file(path, metadata)
                trusted = trusted_by_path.get(relative)
                if trusted is not None and trusted.kind == "file" and trusted.content == content:
                    scan_generation = secret_filter.reject_bytes_since(
                        content,
                        after_generation=trusted.secret_scan_generation,
                    )
                    content = trusted.content
                else:
                    scan_generation = secret_filter.reject_bytes_since(
                        content,
                        after_generation=0,
                    )
                entries.append(
                    _TreeEntry(
                        relative,
                        "file",
                        mode,
                        content,
                        secret_scan_generation=scan_generation,
                    )
                )
            else:
                raise CandidateEvidenceError(
                    "candidate evidence cannot contain links or special files"
                )
    except CandidateEvidenceError:
        raise
    except Exception:
        raise CandidateEvidenceError("candidate evidence inspection failed") from None
    return tuple(entries)


def _read_stable_file(path: Path, expected: os.stat_result) -> bytes:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise CandidateEvidenceError("candidate evidence requires O_NOFOLLOW")
    descriptor = os.open(path, os.O_RDONLY | no_follow)
    try:
        opened = os.fstat(descriptor)
        if not _same_regular_file(expected, opened):
            raise CandidateEvidenceError("candidate file identity changed before capture")
        chunks = []
        while chunk := os.read(descriptor, 1024 * 1024):
            chunks.append(chunk)
        if not _same_regular_file(expected, os.fstat(descriptor)):
            raise CandidateEvidenceError("candidate file changed during capture")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _same_regular_file(expected: os.stat_result, observed: os.stat_result) -> bool:
    return (
        stat.S_ISREG(observed.st_mode)
        and expected.st_dev == observed.st_dev
        and expected.st_ino == observed.st_ino
        and expected.st_size == observed.st_size
        and expected.st_mtime_ns == observed.st_mtime_ns
        and expected.st_ctime_ns == observed.st_ctime_ns
    )


def _entry_json(entry: _TreeEntry, *, include_content: bool) -> dict[str, Any]:
    value: dict[str, Any] = {
        "path": entry.path.as_posix(),
        "kind": entry.kind,
        "mode": entry.mode,
        "content_sha256": entry.content_sha256,
    }
    if include_content:
        value["content_base64"] = (
            None if entry.content is None else base64.b64encode(entry.content).decode("ascii")
        )
    return value


def _tree_sha256(entries: tuple[_TreeEntry, ...]) -> str:
    encoded = json.dumps(
        [_entry_json(entry, include_content=False) for entry in entries],
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _encode_snapshot(entries: tuple[_TreeEntry, ...], *, tree_sha256: str) -> bytes:
    return _compress_json(
        {
            "schema_version": _FORMAT_VERSION,
            "kind": "task_entry_snapshot",
            "excluded_control_paths": [str(path) for path in _EXCLUDED_CONTROL_PATHS],
            "tree_sha256": tree_sha256,
            "entries": [_entry_json(entry, include_content=True) for entry in entries],
        }
    )


def _decode_snapshot(content: bytes) -> tuple[_TreeEntry, ...]:
    value = _decode_compressed_json(content)
    if set(value) != {
        "schema_version",
        "kind",
        "excluded_control_paths",
        "tree_sha256",
        "entries",
    }:
        raise CandidateEvidenceVerificationError("snapshot fields do not match the schema")
    if (
        value["schema_version"] != _FORMAT_VERSION
        or value["kind"] != "task_entry_snapshot"
        or value["excluded_control_paths"] != [".git"]
    ):
        raise CandidateEvidenceVerificationError("snapshot contract is unsupported")
    entries = _decode_entries(value["entries"])
    if _tree_sha256(entries) != value["tree_sha256"]:
        raise CandidateEvidenceVerificationError("snapshot tree hash mismatch")
    return entries


def _diff_trees(
    base: tuple[_TreeEntry, ...],
    result: tuple[_TreeEntry, ...],
) -> tuple[tuple[PurePosixPath, ...], tuple[dict[str, Any], ...]]:
    base_by_path = {entry.path: entry for entry in base}
    result_by_path = {entry.path: entry for entry in result}
    changed_paths = tuple(
        sorted(
            (
                path
                for path in set(base_by_path) | set(result_by_path)
                if base_by_path.get(path) != result_by_path.get(path)
            ),
            key=str,
        )
    )
    changes = []
    for path in changed_paths:
        entry = result_by_path.get(path)
        changes.append(
            {
                "path": path.as_posix(),
                "operation": "delete" if entry is None else "upsert",
                "entry": None if entry is None else _entry_json(entry, include_content=True),
            }
        )
    return changed_paths, tuple(changes)


def _encode_patch(
    changes: tuple[dict[str, Any], ...],
    *,
    base_tree_sha256: str,
    result_tree_sha256: str,
) -> bytes:
    return _compress_json(
        {
            "schema_version": _FORMAT_VERSION,
            "kind": "candidate_patch",
            "excluded_control_paths": [str(path) for path in _EXCLUDED_CONTROL_PATHS],
            "base_tree_sha256": base_tree_sha256,
            "result_tree_sha256": result_tree_sha256,
            "changes": list(changes),
        }
    )


def _apply_patch(
    base: tuple[_TreeEntry, ...],
    content: bytes,
    *,
    expected_artifact: CandidatePatchArtifact,
) -> tuple[_TreeEntry, ...]:
    value = _decode_compressed_json(content)
    if set(value) != {
        "schema_version",
        "kind",
        "excluded_control_paths",
        "base_tree_sha256",
        "result_tree_sha256",
        "changes",
    }:
        raise CandidateEvidenceVerificationError("patch fields do not match the schema")
    if (
        value["schema_version"] != _FORMAT_VERSION
        or value["kind"] != "candidate_patch"
        or value["excluded_control_paths"] != [".git"]
    ):
        raise CandidateEvidenceVerificationError("patch contract is unsupported")
    base_tree_sha256 = _sha256(value["base_tree_sha256"])
    result_tree_sha256 = _sha256(value["result_tree_sha256"])
    if (
        not hmac.compare_digest(_tree_sha256(base), base_tree_sha256)
        or not hmac.compare_digest(
            expected_artifact.base_tree_sha256,
            base_tree_sha256,
        )
        or not hmac.compare_digest(
            expected_artifact.result_tree_sha256,
            result_tree_sha256,
        )
    ):
        raise CandidateEvidenceVerificationError("patch base tree hash mismatch")
    result = {entry.path: entry for entry in base}
    changes = value["changes"]
    if not isinstance(changes, list):
        raise CandidateEvidenceVerificationError("patch changes must be a list")
    observed_paths: list[PurePosixPath] = []
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"path", "operation", "entry"}:
            raise CandidateEvidenceVerificationError("patch change fields do not match the schema")
        path = _safe_path(change["path"])
        observed_paths.append(path)
        if change["operation"] == "delete" and change["entry"] is None:
            result.pop(path, None)
        elif change["operation"] == "upsert":
            entry = _decode_entry(change["entry"])
            if entry.path != path:
                raise CandidateEvidenceVerificationError("patch change path does not match entry")
            result[path] = entry
        else:
            raise CandidateEvidenceVerificationError("patch operation is invalid")
    if observed_paths != sorted(set(observed_paths), key=str):
        raise CandidateEvidenceVerificationError("patch changes must be sorted and unique")
    if tuple(observed_paths) != expected_artifact.changed_paths:
        raise CandidateEvidenceVerificationError(
            "patch changed paths do not match the sealed record"
        )
    entries = tuple(result[path] for path in sorted(result, key=str))
    _validate_tree(entries)
    if not hmac.compare_digest(_tree_sha256(entries), result_tree_sha256):
        raise CandidateEvidenceVerificationError("patch result tree hash mismatch")
    return entries


def _decode_entries(value: Any) -> tuple[_TreeEntry, ...]:
    if not isinstance(value, list):
        raise CandidateEvidenceVerificationError("snapshot entries must be a list")
    entries = tuple(_decode_entry(item) for item in value)
    if tuple(entry.path for entry in entries) != tuple(
        sorted({entry.path for entry in entries}, key=str)
    ):
        raise CandidateEvidenceVerificationError("snapshot entries must be sorted and unique")
    _validate_tree(entries)
    return entries


def _validate_tree(entries: tuple[_TreeEntry, ...]) -> None:
    entries_by_path = {entry.path: entry for entry in entries}
    for entry in entries:
        parent = entry.path.parent
        while parent.parts:
            parent_entry = entries_by_path.get(parent)
            if parent_entry is None:
                raise CandidateEvidenceVerificationError(
                    "candidate tree is missing an explicit parent directory"
                )
            if parent_entry.kind != "directory":
                raise CandidateEvidenceVerificationError("candidate tree contains a file ancestor")
            parent = parent.parent


def _decode_entry(value: Any) -> _TreeEntry:
    if not isinstance(value, dict) or set(value) != {
        "path",
        "kind",
        "mode",
        "content_sha256",
        "content_base64",
    }:
        raise CandidateEvidenceVerificationError("tree entry fields do not match the schema")
    path = _safe_path(value["path"])
    kind = value["kind"]
    mode = value["mode"]
    if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 0o7777:
        raise CandidateEvidenceVerificationError("tree entry mode is invalid")
    if kind == "directory" and value["content_base64"] is None:
        content = None
        if value["content_sha256"] is not None:
            raise CandidateEvidenceVerificationError("directory cannot have a content hash")
    elif kind == "file" and isinstance(value["content_base64"], str):
        try:
            content = base64.b64decode(value["content_base64"], validate=True)
        except (ValueError, TypeError):
            raise CandidateEvidenceVerificationError(
                "file content is not canonical base64"
            ) from None
        if not hmac.compare_digest(
            hashlib.sha256(content).hexdigest(),
            _sha256(value["content_sha256"]),
        ):
            raise CandidateEvidenceVerificationError("file content hash mismatch")
    else:
        raise CandidateEvidenceVerificationError("tree entry kind is invalid")
    return _TreeEntry(path, kind, mode, content)


def _materialize_tree(destination: Path, entries: tuple[_TreeEntry, ...]) -> None:
    _validate_tree(entries)
    destination.mkdir(parents=False, mode=0o700)
    try:
        for entry in entries:
            target = destination.joinpath(*entry.path.parts)
            if entry.kind == "directory":
                target.mkdir(parents=False, mode=0o700)
            else:
                if target.parent != destination and not target.parent.is_dir():
                    raise CandidateEvidenceVerificationError(
                        "candidate tree parent directory is unavailable"
                    )
                descriptor = os.open(
                    target,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                try:
                    _write_all(descriptor, entry.content or b"")
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        for entry in reversed(entries):
            mode_without_writes = entry.mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
            replay_mode = (
                mode_without_writes | stat.S_IRUSR | stat.S_IXUSR
                if entry.kind == "directory"
                else mode_without_writes | stat.S_IRUSR
            )
            destination.joinpath(*entry.path.parts).chmod(replay_mode)
        destination.chmod(0o500)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def _compress_json(value: dict[str, Any]) -> bytes:
    encoded = json.dumps(
        value,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    compressed = io.BytesIO()
    with gzip.GzipFile(
        filename="",
        mode="wb",
        compresslevel=9,
        fileobj=compressed,
        mtime=0,
    ) as stream:
        stream.write(encoded)
    return compressed.getvalue()


def _decode_compressed_json(content: bytes) -> dict[str, Any]:
    try:
        value = json.loads(gzip.decompress(content))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise CandidateEvidenceVerificationError("candidate artifact encoding is invalid") from None
    if not isinstance(value, dict):
        raise CandidateEvidenceVerificationError("candidate artifact must contain an object")
    return value


def _write_sealed_artifact(path: Path, content: bytes) -> None:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise CandidateEvidenceError("candidate evidence requires O_NOFOLLOW")
    descriptor: int | None = None
    try:
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow,
            0o400,
        )
        _write_all(descriptor, content)
        os.fsync(descriptor)
        os.fchmod(descriptor, 0o400)
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        path_metadata = path.lstat()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_dev != path_metadata.st_dev
            or metadata.st_ino != path_metadata.st_ino
            or stat.S_IMODE(path_metadata.st_mode) != 0o400
        ):
            raise CandidateEvidenceError("candidate artifact identity changed while sealing")
    except CandidateEvidenceError:
        raise
    except Exception:
        raise CandidateEvidenceError("candidate artifact could not be sealed") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
    _fsync_directory(path.parent)


def _read_sealed_artifact(path: Path, expected_sha256: str, expected_size: int) -> bytes:
    content = _read_private_regular_file(path)
    if len(content) != expected_size:
        raise CandidateEvidenceVerificationError("candidate artifact size mismatch")
    if not hmac.compare_digest(hashlib.sha256(content).hexdigest(), expected_sha256):
        raise CandidateEvidenceVerificationError("candidate artifact hash mismatch")
    return content


def _read_replay_artifact(
    evidence_root: Path,
    relative_path: PurePosixPath,
    expected_sha256: str,
    expected_size: int,
) -> bytes:
    """Read a sealed artifact without following any path component."""

    if (
        type(relative_path) is not PurePosixPath
        or relative_path.is_absolute()
        or ".." in relative_path.parts
        or len(relative_path.parts) < 2
        or relative_path.parts[0] != "private-candidate-evidence"
    ):
        raise CandidateEvidenceVerificationError(
            "candidate artifact path escapes the private evidence root"
        )
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_flag = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory_flag is None:
        raise CandidateEvidenceVerificationError(
            "candidate replay requires O_NOFOLLOW and O_DIRECTORY"
        )
    descriptors: list[int] = []
    try:
        root_metadata = evidence_root.lstat()
        if (
            stat.S_ISLNK(root_metadata.st_mode)
            or not stat.S_ISDIR(root_metadata.st_mode)
            or root_metadata.st_uid != os.geteuid()
        ):
            raise CandidateEvidenceVerificationError(
                "candidate evidence root must be an owned real directory"
            )
        current = os.open(evidence_root, os.O_RDONLY | directory_flag | no_follow)
        descriptors.append(current)
        opened_root = os.fstat(current)
        if opened_root.st_dev != root_metadata.st_dev or opened_root.st_ino != root_metadata.st_ino:
            raise CandidateEvidenceVerificationError("candidate evidence root identity changed")
        for component in relative_path.parts[:-1]:
            current = os.open(
                component,
                os.O_RDONLY | directory_flag | no_follow,
                dir_fd=current,
            )
            descriptors.append(current)
            metadata = os.fstat(current)
            if (
                not stat.S_ISDIR(metadata.st_mode)
                or metadata.st_uid != os.geteuid()
                or stat.S_IMODE(metadata.st_mode) not in {0o500, 0o700}
            ):
                raise CandidateEvidenceVerificationError(
                    "candidate artifact parent is not private and sealed"
                )
        leaf = os.open(
            relative_path.parts[-1],
            os.O_RDONLY | no_follow,
            dir_fd=current,
        )
        descriptors.append(leaf)
        metadata = os.fstat(leaf)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) != 0o400
        ):
            raise CandidateEvidenceVerificationError(
                "candidate artifact must be private and sealed"
            )
        chunks = []
        while chunk := os.read(leaf, 1024 * 1024):
            chunks.append(chunk)
        after = os.fstat(leaf)
        if (
            after.st_dev != metadata.st_dev
            or after.st_ino != metadata.st_ino
            or after.st_size != metadata.st_size
        ):
            raise CandidateEvidenceVerificationError("candidate artifact changed during read")
        content = b"".join(chunks)
    except CandidateEvidenceVerificationError:
        raise
    except (IndexError, OSError, ValueError):
        raise CandidateEvidenceVerificationError(
            "candidate artifact path is unavailable or unsafe"
        ) from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
    if len(content) != expected_size:
        raise CandidateEvidenceVerificationError("candidate artifact size mismatch")
    if not hmac.compare_digest(hashlib.sha256(content).hexdigest(), expected_sha256):
        raise CandidateEvidenceVerificationError("candidate artifact hash mismatch")
    return content


def _read_private_regular_file(path: Path) -> bytes:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise CandidateEvidenceVerificationError("candidate replay requires O_NOFOLLOW")
    try:
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise CandidateEvidenceVerificationError("candidate artifact must be a real file")
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o400:
            raise CandidateEvidenceVerificationError(
                "candidate artifact must be private and sealed"
            )
        descriptor = os.open(path, os.O_RDONLY | no_follow)
        try:
            opened = os.fstat(descriptor)
            if opened.st_dev != metadata.st_dev or opened.st_ino != metadata.st_ino:
                raise CandidateEvidenceVerificationError("candidate artifact identity changed")
            chunks = []
            while chunk := os.read(descriptor, 1024 * 1024):
                chunks.append(chunk)
            if os.fstat(descriptor).st_size != metadata.st_size:
                raise CandidateEvidenceVerificationError("candidate artifact changed during read")
            return b"".join(chunks)
        finally:
            os.close(descriptor)
    except CandidateEvidenceVerificationError:
        raise
    except OSError:
        raise CandidateEvidenceVerificationError("candidate artifact is unavailable") from None


def _verify_sealed_artifact(path: Path, expected_sha256: str, expected_size: int) -> None:
    _read_sealed_artifact(path, expected_sha256, expected_size)


def _ensure_private_directory(path: Path) -> None:
    try:
        _validate_owned_directory(path.parent)
        with suppress(FileExistsError):
            path.mkdir(mode=0o700, parents=False, exist_ok=False)
        metadata = path.lstat()
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) != 0o700
        ):
            raise CandidateEvidenceError("candidate evidence directory must be private")
    except CandidateEvidenceError:
        raise
    except OSError:
        raise CandidateEvidenceError("candidate evidence directory is unavailable") from None


def _validate_owned_directory(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError:
        raise CandidateEvidenceError("candidate evidence parent directory is unavailable") from None
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
    ):
        raise CandidateEvidenceError("candidate evidence parent must be an owned directory")


def _seal_private_directory(path: Path) -> None:
    try:
        metadata = path.lstat()
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) != 0o700
        ):
            raise CandidateEvidenceError("candidate evidence directory changed before seal")
        path.chmod(0o500)
        sealed = path.lstat()
        if (
            sealed.st_dev != metadata.st_dev
            or sealed.st_ino != metadata.st_ino
            or stat.S_IMODE(sealed.st_mode) != 0o500
        ):
            raise CandidateEvidenceError("candidate evidence directory seal did not persist")
        _fsync_directory(path)
        _fsync_directory(path.parent)
    except CandidateEvidenceError:
        raise
    except OSError:
        raise CandidateEvidenceError("candidate evidence directory could not be sealed") from None


def _relative_artifact_path(path: Path, recorder_root: Path) -> PurePosixPath:
    return PurePosixPath(path.relative_to(recorder_root).as_posix())


def _safe_path(value: Any) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise CandidateEvidenceVerificationError("candidate path is invalid")
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.parts[0] == ".git":
        raise CandidateEvidenceVerificationError("candidate path escapes the evidence surface")
    return path


def _sha256(value: Any) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise CandidateEvidenceVerificationError("candidate artifact digest is invalid")
    return value


def _write_all(descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(descriptor, content[offset:])
        if written <= 0:
            raise OSError("candidate artifact write made no progress")
        offset += written


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
