"""Payload-free live observations for one learning position close lifecycle."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite

from agent_memory_lab.models.learning_execution import LearningPartialSubreason


_MEMORY_CLEANUP_REASONS = frozenset(
    (
        LearningPartialSubreason.MOUNT_DETACH_FAILED,
        LearningPartialSubreason.RECONCILIATION_HARNESS_FAILED,
        LearningPartialSubreason.RECONCILIATION_MECHANISM_FAILED,
        LearningPartialSubreason.RECONCILIATION_PROTOCOL_DIVERGENCE,
        LearningPartialSubreason.RECONCILIATION_UNAVAILABLE,
        LearningPartialSubreason.MEMORY_CLEANUP_DEADLINE_EXCEEDED,
        LearningPartialSubreason.CAPTURE_MEMORY_STATE_MISMATCH,
    )
)


class LearningLifecycleStage(StrEnum):
    """Allowlisted close stages without provider, candidate, or evaluator detail."""

    POSITION_CLOSE = "position_close"
    AGENT_PHASE_CLOSE = "agent_phase_close"
    FINALIZATION = "finalization"
    MEMORY_CLEANUP = "memory_cleanup"
    ENVIRONMENT_CLOSE = "environment_close"
    CREDENTIAL_DESTRUCTION = "credential_destruction"
    ISOLATION = "isolation"


class LearningLifecycleStatus(StrEnum):
    """Fixed stage state used by the live journal."""

    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REUSED = "reused"
    NOT_RUN = "not_run"


@dataclass(frozen=True)
class LearningLifecycleObservation:
    """One host-stamped, payload-free lifecycle observation."""

    sequence_number: int
    observed_monotonic: float
    stage: LearningLifecycleStage
    status: LearningLifecycleStatus
    reason: LearningPartialSubreason | None = None

    def __post_init__(self) -> None:
        if type(self.sequence_number) is not int or self.sequence_number <= 0:
            raise ValueError("sequence_number must be a positive int")
        if (
            isinstance(self.observed_monotonic, bool)
            or not isinstance(self.observed_monotonic, (int, float))
            or not isfinite(self.observed_monotonic)
        ):
            raise ValueError("observed_monotonic must be finite")
        if type(self.stage) is not LearningLifecycleStage:
            raise ValueError("stage must be a LearningLifecycleStage")
        if type(self.status) is not LearningLifecycleStatus:
            raise ValueError("status must be a LearningLifecycleStatus")
        if self.reason is not None and type(self.reason) is not LearningPartialSubreason:
            raise ValueError("reason must be a LearningPartialSubreason or None")
        if self.reason is not None and not (
            self.stage is LearningLifecycleStage.MEMORY_CLEANUP
            and self.status is LearningLifecycleStatus.FAILED
            and self.reason in _MEMORY_CLEANUP_REASONS
        ):
            raise ValueError("reason is not allowlisted for this lifecycle stage and status")
        if self.status in (
            LearningLifecycleStatus.REUSED,
            LearningLifecycleStatus.NOT_RUN,
        ) and self.stage is not LearningLifecycleStage.AGENT_PHASE_CLOSE:
            raise ValueError("only Agent close may be reused or not run")
