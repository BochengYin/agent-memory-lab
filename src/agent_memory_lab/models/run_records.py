"""Typed append-only RunRecorder envelope and position marker payloads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import TypeAlias

from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
)
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    GuardAssetDivergenceEvidence,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    FinalizationEvidence,
)
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.lifecycle import LifecyclePhaseEvidence
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupRecord,
)
from agent_memory_lab.models.memory_observation import MemoryObservationEvidence
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    RunAbort,
    TerminalCodingTaskFailureEvent,
)
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.regressions import ScenarioRegressionLedger


@dataclass(frozen=True)
class PolicyResolutionRecord:
    """One stable run-level record of resolved suite policy values and verdicts."""

    policy_resolution_id: str
    policies: ResolvedPolicies

    def __post_init__(self) -> None:
        if not self.policy_resolution_id:
            raise ValueError("policy_resolution_id must not be empty")


@dataclass(frozen=True)
class PositionReached:
    task_position: int


@dataclass(frozen=True)
class PositionSealed:
    task_position: int


class EnvironmentResourceDisposition(str, Enum):
    NOT_CREATED = "not_created"
    DESTROYED = "destroyed"
    DESTRUCTION_UNPROVEN = "destruction_unproven"


@dataclass(frozen=True)
class EnvironmentCloseEvidence:
    task_position: int
    environment_closed: bool
    credential_state_destroyed: bool
    evidence_integrity: bool
    phase_evidence_id: str | None
    resource_disposition: EnvironmentResourceDisposition = EnvironmentResourceDisposition.DESTROYED

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be positive")
        for field_name in (
            "environment_closed",
            "credential_state_destroyed",
            "evidence_integrity",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise ValueError(f"{field_name} must be a bool")
        if not isinstance(self.resource_disposition, EnvironmentResourceDisposition):
            raise ValueError("resource_disposition must be an EnvironmentResourceDisposition")
        if self.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED:
            if (
                self.environment_closed
                or not self.credential_state_destroyed
                or not self.evidence_integrity
                or self.phase_evidence_id is not None
            ):
                raise ValueError(
                    "not-created resources require no close phase and no credential residue"
                )
            return
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("created resources require a non-empty phase_evidence_id")
        if self.resource_disposition is EnvironmentResourceDisposition.DESTROYED:
            if not (
                self.environment_closed
                and self.credential_state_destroyed
                and self.evidence_integrity
            ):
                raise ValueError("destroyed resources require complete trustworthy cleanup")
            return
        if self.environment_closed and self.credential_state_destroyed and self.evidence_integrity:
            raise ValueError("complete trustworthy cleanup must use destroyed disposition")


@dataclass(frozen=True)
class AttemptRecord:
    """One atomically durable Attempt evidence group."""

    task_position: int
    attempt_number: int
    attempt_id: str
    policy_resolution_id: str
    input_feedback_source_attempt_id: str | None
    phase_evidence: AgentPhaseEvidence
    agent_result: AgentPhaseResult
    evaluation: EvaluationExecutionResult
    published_feedback: PublicFeedback | None

    def __post_init__(self) -> None:
        if isinstance(self.task_position, bool) or self.task_position <= 0:
            raise ValueError("task_position must be positive")
        if isinstance(self.attempt_number, bool) or self.attempt_number <= 0:
            raise ValueError("attempt_number must be positive")
        for name in ("attempt_id", "policy_resolution_id"):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        if self.phase_evidence.attempt_id != self.attempt_id:
            raise ValueError("Agent phase evidence attempt id does not match AttemptRecord")
        if self.agent_result.attempt_id != self.attempt_id:
            raise ValueError("Agent result attempt id does not match AttemptRecord")
        deadline_exit = self.phase_evidence.exit_reason is AgentPhaseExitReason.DEADLINE
        timeout_termination = (
            self.agent_result.termination_reason is AgentPhaseTerminationReason.TIMEOUT
        )
        if deadline_exit != timeout_termination:
            raise ValueError("Agent deadline exit and timeout termination must agree")
        snapshot = self.evaluation.snapshot
        if (
            snapshot.phase is not EvaluationPhase.ATTEMPT
            or snapshot.task_position != self.task_position
            or snapshot.attempt_number != self.attempt_number
        ):
            raise ValueError("Attempt evaluation identity does not match AttemptRecord")
        if self.published_feedback is not None and (
            self.published_feedback.source_attempt_id != self.attempt_id
            or self.published_feedback.task_position != self.task_position
        ):
            raise ValueError("published feedback identity does not match AttemptRecord")
        if (
            self.published_feedback is not None
            and self.published_feedback.task_passed != self.evaluation.passed
        ):
            raise ValueError("published feedback verdict does not match Attempt evaluation")
        if self.evaluation.passed and self.published_feedback is not None:
            raise ValueError("a passing Attempt cannot publish continuation feedback")
        if (
            self.evaluation.infrastructure_failure_reason is not None
            and self.published_feedback is not None
        ):
            raise ValueError("infrastructure failure cannot publish PublicFeedback")


@dataclass(frozen=True)
class PartialAttemptRecord:
    """Sealed Agent evidence when evaluation cannot produce a trustworthy snapshot."""

    task_position: int
    attempt_number: int
    attempt_id: str
    policy_resolution_id: str
    input_feedback_source_attempt_id: str | None
    phase_evidence: AgentPhaseEvidence
    agent_result: AgentPhaseResult
    guard_asset_divergence: GuardAssetDivergenceEvidence

    def __post_init__(self) -> None:
        if isinstance(self.task_position, bool) or self.task_position <= 0:
            raise ValueError("task_position must be positive")
        if isinstance(self.attempt_number, bool) or self.attempt_number <= 0:
            raise ValueError("attempt_number must be positive")
        for name in ("attempt_id", "policy_resolution_id"):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        if self.phase_evidence.attempt_id != self.attempt_id:
            raise ValueError("Agent phase evidence attempt id does not match partial Attempt")
        if self.agent_result.attempt_id != self.attempt_id:
            raise ValueError("Agent result attempt id does not match partial Attempt")
        deadline_exit = self.phase_evidence.exit_reason is AgentPhaseExitReason.DEADLINE
        timeout_termination = (
            self.agent_result.termination_reason is AgentPhaseTerminationReason.TIMEOUT
        )
        if deadline_exit != timeout_termination:
            raise ValueError("Agent deadline exit and timeout termination must agree")


RunRecordPayload: TypeAlias = (
    PolicyResolutionRecord
    | PositionReached
    | PositionSealed
    | CodingTaskResult
    | RunAbort
    | TerminalCodingTaskFailureEvent
    | BenchmarkRunIncident
    | AppliedMemorySetupRecord
    | EvaluationExecutionResult
    | AgentPhaseResult
    | AttemptRecord
    | PartialAttemptRecord
    | FinalizationEvidence
    | MemoryAuditBoundaryEvidence
    | MemoryAuditVerdict
    | MemoryCleanupRecord
    | MemoryObservationEvidence
    | LifecyclePhaseEvidence
    | EnvironmentCloseEvidence
    | CompletedBenchmarkRun
    | FailedAt
    | FailedBetweenPositions
    | BenchmarkRunDisposition
    | ScenarioRegressionLedger
)


@dataclass(frozen=True)
class RunRecordEnvelope:
    schema_version: int
    record_id: str
    sequence_number: int
    recorded_at_utc: datetime
    task_position: int | None
    payload: RunRecordPayload

    @property
    def payload_type(self) -> str:
        return type(self.payload).__name__
