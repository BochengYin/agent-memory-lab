"""Public, hash-only status models for evaluation-driven learning execution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal, TypeAlias

from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class LearningArtifactSeal:
    """An exact public commitment to non-empty artifact bytes."""

    sha256: str
    byte_count: int

    def __post_init__(self) -> None:
        require_lowercase_sha256("sha256", self.sha256)
        require_positive_integer("byte_count", self.byte_count)


@dataclass(frozen=True)
class LearningPositionCommitment:
    """Hash-only evidence commitment for one completed CodingTask position."""

    task_position: int
    evidence: LearningArtifactSeal

    def __post_init__(self) -> None:
        require_positive_integer("task_position", self.task_position)
        if type(self.evidence) is not LearningArtifactSeal:
            raise ValueError("evidence must be a LearningArtifactSeal")


@dataclass(frozen=True)
class LearningCompletedRunCommitment:
    """Hash-only evidence commitment for one completed learning BenchmarkRun."""

    run_id: str
    manifest_ordinal: int
    completed_positions: tuple[LearningPositionCommitment, ...]
    evidence: LearningArtifactSeal

    def __post_init__(self) -> None:
        validate_stable_identifier("run_id", self.run_id)
        require_positive_integer("manifest_ordinal", self.manifest_ordinal)
        if type(self.completed_positions) is not tuple or any(
            type(position) is not LearningPositionCommitment
            for position in self.completed_positions
        ):
            raise ValueError(
                "completed_positions must be a tuple of LearningPositionCommitment values"
            )
        if tuple(position.task_position for position in self.completed_positions) != tuple(
            range(1, len(self.completed_positions) + 1)
        ):
            raise ValueError("completed positions must be consecutive from position 1")
        if not self.completed_positions:
            raise ValueError("a completed run must contain completed positions")
        if type(self.evidence) is not LearningArtifactSeal:
            raise ValueError("evidence must be a LearningArtifactSeal")


def _validate_completed_runs(
    completed_runs: tuple[LearningCompletedRunCommitment, ...],
    *,
    allow_empty: bool,
) -> None:
    if type(completed_runs) is not tuple or any(
        type(run) is not LearningCompletedRunCommitment for run in completed_runs
    ):
        raise ValueError(
            "completed_runs must be a tuple of LearningCompletedRunCommitment values"
        )
    if not completed_runs and not allow_empty:
        raise ValueError("completed_runs must not be empty")
    run_ids = tuple(run.run_id for run in completed_runs)
    if len(run_ids) != len(set(run_ids)):
        raise ValueError("completed run ids must be unique")
    ordinals = tuple(run.manifest_ordinal for run in completed_runs)
    if ordinals != tuple(sorted(set(ordinals))):
        raise ValueError("completed runs must use canonical unique manifest order")


@dataclass(frozen=True)
class LearningExecutionCompleted:
    """All manifest runs are protocol-complete, without formal live admission."""

    manifest_source: LearningArtifactSeal
    completed_runs: tuple[LearningCompletedRunCommitment, ...]
    protocol_complete: Literal[True] = True
    memory_audit_completed: Literal[False] = False
    summary_generated: Literal[False] = False
    formal_score_allowed: Literal[False] = False
    formal_score_generated: Literal[False] = False

    def __post_init__(self) -> None:
        if type(self.manifest_source) is not LearningArtifactSeal:
            raise ValueError("manifest_source must be a LearningArtifactSeal")
        _validate_completed_runs(self.completed_runs, allow_empty=False)
        if self.protocol_complete is not True:
            raise ValueError("completed learning execution must be protocol complete")
        if self.memory_audit_completed is not False:
            raise ValueError("credential-free completion cannot claim MemoryAudit")
        if self.summary_generated is not False:
            raise ValueError("credential-free completion cannot claim a formal summary")
        if self.formal_score_allowed is not False:
            raise ValueError("credential-free completion cannot allow a formal score")
        if self.formal_score_generated is not False:
            raise ValueError("credential-free completion cannot generate a formal score")


class LearningPartialReason(str, Enum):
    """Fixed public reasons a learning execution ended before completion."""

    POSITION_OPEN_FAILED = "position_open_failed"
    CANDIDATE_LINEAGE_INVALID = "candidate_lineage_invalid"
    DIAGNOSTIC_LIVENESS_STOPPED = "diagnostic_liveness_stopped"
    DIAGNOSTIC_STOP_BLOCKED = "diagnostic_stop_blocked"
    EVALUATION_INFRASTRUCTURE_FAILURE = "evaluation_infrastructure_failure"
    CAPTURE_EVIDENCE_INVALID = "capture_evidence_invalid"
    POSITION_CLOSE_UNPROVEN = "position_close_unproven"
    LEARNING_POSITION_FAILED = "learning_position_failed"
    EXECUTION_INTERRUPTED = "execution_interrupted"


@dataclass(frozen=True)
class LearningPartialRunCommitment:
    """Hash-only prefix commitment for one lane's partially ended run."""

    run_id: str
    manifest_ordinal: int
    active_task_position: int
    completed_positions: tuple[LearningPositionCommitment, ...]
    evidence: LearningArtifactSeal

    def __post_init__(self) -> None:
        validate_stable_identifier("run_id", self.run_id)
        require_positive_integer("manifest_ordinal", self.manifest_ordinal)
        require_positive_integer("active_task_position", self.active_task_position)
        if type(self.completed_positions) is not tuple or any(
            type(position) is not LearningPositionCommitment
            for position in self.completed_positions
        ):
            raise ValueError(
                "completed_positions must be a tuple of LearningPositionCommitment values"
            )
        if tuple(position.task_position for position in self.completed_positions) != tuple(
            range(1, self.active_task_position)
        ):
            raise ValueError(
                "partial run positions must be the completed prefix before the active position"
            )
        if type(self.evidence) is not LearningArtifactSeal:
            raise ValueError("evidence must be a LearningArtifactSeal")


@dataclass(frozen=True)
class LearningNotStartedRunSuffix:
    """One manifest run's exact consecutive CodingTask suffix that never started."""

    run_id: str
    manifest_ordinal: int
    task_positions: tuple[int, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("run_id", self.run_id)
        require_positive_integer("manifest_ordinal", self.manifest_ordinal)
        if type(self.task_positions) is not tuple or not self.task_positions:
            raise ValueError("task_positions must be a non-empty tuple")
        if any(type(position) is not int or position <= 0 for position in self.task_positions):
            raise ValueError("task_positions must contain positive integers")
        if self.task_positions != tuple(
            range(self.task_positions[0], self.task_positions[-1] + 1)
        ):
            raise ValueError("NotStarted task positions must form a consecutive suffix")


@dataclass(frozen=True)
class LearningExecutionPartial:
    """Public partial progress that can never authorize audit, summary, or score."""

    manifest_source: LearningArtifactSeal
    completed_runs: tuple[LearningCompletedRunCommitment, ...]
    partial_runs: tuple[LearningPartialRunCommitment, ...]
    remaining_not_started: tuple[LearningNotStartedRunSuffix, ...]
    reason: LearningPartialReason
    protocol_complete: Literal[False] = False
    memory_audit_completed: Literal[False] = False
    summary_generated: Literal[False] = False
    formal_score_allowed: Literal[False] = False
    formal_score_generated: Literal[False] = False

    def __post_init__(self) -> None:
        if type(self.manifest_source) is not LearningArtifactSeal:
            raise ValueError("manifest_source must be a LearningArtifactSeal")
        _validate_completed_runs(self.completed_runs, allow_empty=True)
        if type(self.partial_runs) is not tuple or any(
            type(run) is not LearningPartialRunCommitment
            for run in self.partial_runs
        ):
            raise ValueError(
                "partial_runs must contain LearningPartialRunCommitment values"
            )
        if type(self.remaining_not_started) is not tuple or any(
            type(suffix) is not LearningNotStartedRunSuffix
            for suffix in self.remaining_not_started
        ):
            raise ValueError(
                "remaining_not_started must contain LearningNotStartedRunSuffix values"
            )
        if type(self.reason) is not LearningPartialReason:
            raise ValueError("reason must be a LearningPartialReason")
        self._validate_manifest_partition()
        if self.protocol_complete is not False:
            raise ValueError("partial learning execution cannot be protocol complete")
        if self.memory_audit_completed is not False:
            raise ValueError("partial learning execution cannot complete MemoryAudit")
        if self.summary_generated is not False:
            raise ValueError("partial learning execution cannot generate a summary")
        if self.formal_score_allowed is not False:
            raise ValueError("partial learning execution cannot allow a formal score")
        if self.formal_score_generated is not False:
            raise ValueError("partial learning execution cannot generate a formal score")

    def _validate_manifest_partition(self) -> None:
        completed_ids = {run.run_id for run in self.completed_runs}
        partial_ids = tuple(run.run_id for run in self.partial_runs)
        partial_ordinals = tuple(run.manifest_ordinal for run in self.partial_runs)
        if len(partial_ids) != len(set(partial_ids)) or partial_ordinals != tuple(
            sorted(set(partial_ordinals))
        ):
            raise ValueError("partial runs must use canonical unique manifest order")
        if completed_ids & set(partial_ids):
            raise ValueError("partial runs cannot also be completed runs")
        suffix_ids = tuple(suffix.run_id for suffix in self.remaining_not_started)
        suffix_ordinals = tuple(
            suffix.manifest_ordinal for suffix in self.remaining_not_started
        )
        if (
            len(suffix_ids) != len(set(suffix_ids))
            or suffix_ordinals != tuple(sorted(set(suffix_ordinals)))
            or completed_ids & set(suffix_ids)
        ):
            raise ValueError("NotStarted suffix run ids must be unique after completed runs")
        if not self.partial_runs and not self.remaining_not_started:
            raise ValueError("partial learning status must retain unfinished manifest work")

        partial_by_id = {run.run_id: run for run in self.partial_runs}
        for suffix in self.remaining_not_started:
            partial = partial_by_id.get(suffix.run_id)
            if partial is None:
                if suffix.task_positions[0] != 1:
                    raise ValueError("a wholly NotStarted run must begin at position 1")
                continue
            if suffix.manifest_ordinal != partial.manifest_ordinal or (
                suffix.task_positions[0] != partial.active_task_position + 1
            ):
                raise ValueError(
                    "partial run NotStarted positions must follow its active position"
                )


LearningExecutionStatus: TypeAlias = LearningExecutionCompleted | LearningExecutionPartial
