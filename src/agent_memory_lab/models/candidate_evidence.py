"""Typed private candidate-state evidence retained outside mutable run workspaces."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import PurePosixPath

CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS = 120


def _require_sha256(name: str, value: str) -> None:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _require_private_artifact_path(path: PurePosixPath) -> None:
    required_root = PurePosixPath("private-candidate-evidence")
    if (
        type(path) is not PurePosixPath
        or path.is_absolute()
        or ".." in path.parts
        or not path.is_relative_to(required_root)
    ):
        raise ValueError(
            "candidate evidence artifact paths must stay under private-candidate-evidence"
        )


class CandidateEvidenceRetentionClass(str, Enum):
    FORMAL_INDEFINITE = "formal_indefinite"
    DIAGNOSTIC_90_DAYS = "diagnostic_90_days"


@dataclass(frozen=True)
class CandidateEvidenceRetention:
    retention_class: CandidateEvidenceRetentionClass
    sealed_at_utc: datetime
    expires_at_utc: datetime | None
    prune_requires_encrypted_archive: bool = True

    def __post_init__(self) -> None:
        if type(self.retention_class) is not CandidateEvidenceRetentionClass:
            raise ValueError("retention_class must be a CandidateEvidenceRetentionClass")
        if (
            not isinstance(self.sealed_at_utc, datetime)
            or self.sealed_at_utc.utcoffset() is None
            or self.sealed_at_utc.utcoffset().total_seconds() != 0
        ):
            raise ValueError("sealed_at_utc must be a timezone-aware UTC datetime")
        if type(self.prune_requires_encrypted_archive) is not bool:
            raise ValueError("prune_requires_encrypted_archive must be a bool")
        if not self.prune_requires_encrypted_archive:
            raise ValueError("candidate evidence cannot be pruned without encrypted archival")
        if self.retention_class is CandidateEvidenceRetentionClass.FORMAL_INDEFINITE:
            if self.expires_at_utc is not None:
                raise ValueError("formal candidate evidence must not expire")
        elif self.expires_at_utc != self.sealed_at_utc + timedelta(days=90):
            raise ValueError("diagnostic candidate evidence must retain exactly ninety days")


@dataclass(frozen=True)
class CandidateSnapshotArtifact:
    relative_path: PurePosixPath
    sha256: str
    byte_count: int
    tree_sha256: str

    def __post_init__(self) -> None:
        _require_private_artifact_path(self.relative_path)
        _require_sha256("sha256", self.sha256)
        _require_sha256("tree_sha256", self.tree_sha256)
        if isinstance(self.byte_count, bool) or not isinstance(self.byte_count, int):
            raise ValueError("byte_count must be a positive integer")
        if self.byte_count <= 0:
            raise ValueError("byte_count must be a positive integer")


@dataclass(frozen=True)
class CandidatePatchArtifact:
    relative_path: PurePosixPath
    sha256: str
    byte_count: int
    base_tree_sha256: str
    result_tree_sha256: str
    changed_paths: tuple[PurePosixPath, ...]

    def __post_init__(self) -> None:
        _require_private_artifact_path(self.relative_path)
        for name in ("sha256", "base_tree_sha256", "result_tree_sha256"):
            _require_sha256(name, getattr(self, name))
        if (
            isinstance(self.byte_count, bool)
            or not isinstance(self.byte_count, int)
            or self.byte_count <= 0
        ):
            raise ValueError("byte_count must be a positive integer")
        if type(self.changed_paths) is not tuple or any(
            type(path) is not PurePosixPath
            or path.is_absolute()
            or ".." in path.parts
            or not path.parts
            for path in self.changed_paths
        ):
            raise ValueError("changed_paths must contain safe relative POSIX paths")
        if self.changed_paths != tuple(sorted(set(self.changed_paths), key=str)):
            raise ValueError("changed_paths must be sorted and unique")


@dataclass(frozen=True)
class AttemptCandidateEvidence:
    """Private artifacts that reconstruct the exact product-source surface evaluated."""

    schema_version: int
    task_position: int
    attempt_number: int
    attempt_id: str
    baseline_revision: str
    excluded_control_paths: tuple[PurePosixPath, ...]
    retention: CandidateEvidenceRetention
    task_entry_snapshot: CandidateSnapshotArtifact
    attempt_delta: CandidatePatchArtifact
    task_cumulative: CandidatePatchArtifact
    evaluator_snapshot_tree_sha256: str

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("candidate evidence schema_version must be 1")
        for name in ("task_position", "attempt_number"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        for name in ("attempt_id", "baseline_revision"):
            value = getattr(self, name)
            if type(value) is not str or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if self.excluded_control_paths != (PurePosixPath(".git"),):
            raise ValueError("candidate evidence must exclude only deterministic Git control data")
        if type(self.retention) is not CandidateEvidenceRetention:
            raise ValueError("retention must be CandidateEvidenceRetention")
        if type(self.task_entry_snapshot) is not CandidateSnapshotArtifact:
            raise ValueError("task_entry_snapshot must be a CandidateSnapshotArtifact")
        if type(self.attempt_delta) is not CandidatePatchArtifact:
            raise ValueError("attempt_delta must be a CandidatePatchArtifact")
        if type(self.task_cumulative) is not CandidatePatchArtifact:
            raise ValueError("task_cumulative must be a CandidatePatchArtifact")
        _require_sha256(
            "evaluator_snapshot_tree_sha256",
            self.evaluator_snapshot_tree_sha256,
        )
        if self.task_cumulative.base_tree_sha256 != self.task_entry_snapshot.tree_sha256:
            raise ValueError("task cumulative patch must start from the task-entry tree")
        if self.task_cumulative.result_tree_sha256 != self.evaluator_snapshot_tree_sha256:
            raise ValueError("task cumulative patch must reconstruct the evaluator tree")
        if self.attempt_delta.result_tree_sha256 != self.evaluator_snapshot_tree_sha256:
            raise ValueError("Attempt delta must reconstruct the evaluator tree")


@dataclass(frozen=True)
class CandidateReplayResult:
    task_position: int
    attempt_number: int
    attempt_delta_verified: bool
    task_cumulative_verified: bool
    evaluator_snapshot_tree_sha256: str

    def __post_init__(self) -> None:
        for name in ("task_position", "attempt_number"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.attempt_delta_verified is not True:
            raise ValueError("attempt_delta_verified must be true")
        if self.task_cumulative_verified is not True:
            raise ValueError("task_cumulative_verified must be true")
        _require_sha256(
            "evaluator_snapshot_tree_sha256",
            self.evaluator_snapshot_tree_sha256,
        )
