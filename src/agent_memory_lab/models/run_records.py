"""Typed append-only RunRecorder envelope and position marker payloads."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from math import isfinite
from typing import TypeAlias, get_args

from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseClosePartialEvidence,
)
from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
)
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.candidate_evidence import AttemptCandidateEvidence
from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    GuardAssetDivergenceEvidence,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
    FinalizationEvidence,
)
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.lifecycle import LifecyclePhaseEvidence
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupRecord,
    validate_stable_identifier,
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
from agent_memory_lab.models.run_record_canonical import (
    is_canonical_persisted_record_graph,
)


@dataclass(frozen=True)
class PolicyResolutionRecord:
    """One stable run-level record of resolved suite policy values and verdicts."""

    policy_resolution_id: str
    policies: ResolvedPolicies

    def __post_init__(self) -> None:
        if type(self.policy_resolution_id) is not str or not self.policy_resolution_id:
            raise ValueError("policy_resolution_id must be a non-empty string")
        if type(self.policies) is not ResolvedPolicies:
            raise ValueError("policies must be ResolvedPolicies")


@dataclass(frozen=True)
class PositionReached:
    task_position: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")


@dataclass(frozen=True)
class PositionSealed:
    task_position: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")


class BenchmarkRunPauseSeam(str, Enum):
    """Lifecycle boundary at which one non-terminal run observed a global pause."""

    BEFORE_CODING_TASK = "before_coding_task"
    BEFORE_ATTEMPT = "before_attempt"
    AGENT_PHASE_CLOSE = "agent_phase_close"
    AFTER_AGENT_PHASE = "after_agent_phase"
    AFTER_ATTEMPT = "after_attempt"


@dataclass(frozen=True)
class BenchmarkRunPauseRequest:
    """Durable neutral observation written before partial-run cleanup begins."""

    benchmark_run_id: str
    seam: BenchmarkRunPauseSeam
    target_task_position: int
    completed_task_positions: tuple[int, ...]
    attempt_number: int | None = None
    agent_phase_evidence: AgentPhaseEvidence | None = None

    def __post_init__(self) -> None:
        validate_stable_identifier("benchmark_run_id", self.benchmark_run_id)
        if type(self.seam) is not BenchmarkRunPauseSeam:
            raise ValueError("seam must be a BenchmarkRunPauseSeam")
        if (
            isinstance(self.target_task_position, bool)
            or not isinstance(self.target_task_position, int)
            or self.target_task_position <= 0
        ):
            raise ValueError("target_task_position must be a positive integer")
        if self.completed_task_positions != tuple(range(1, self.target_task_position)):
            raise ValueError(
                "completed_task_positions must be the exact prefix before the pause target"
            )
        if self.attempt_number is not None and (
            isinstance(self.attempt_number, bool)
            or not isinstance(self.attempt_number, int)
            or self.attempt_number <= 0
        ):
            raise ValueError("attempt_number must be a positive integer or None")
        before_task = self.seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK
        before_attempt = self.seam is BenchmarkRunPauseSeam.BEFORE_ATTEMPT
        after_attempt = self.seam is BenchmarkRunPauseSeam.AFTER_ATTEMPT
        agent_boundary = self.seam in {
            BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
            BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
        }
        if before_task and (
            self.attempt_number is not None or self.agent_phase_evidence is not None
        ):
            raise ValueError("before-CodingTask pause cannot retain Attempt evidence")
        if (before_attempt or after_attempt) and (
            self.attempt_number is None or self.agent_phase_evidence is not None
        ):
            raise ValueError("Attempt-boundary pause requires only an Attempt number")
        if agent_boundary and self.attempt_number is None:
            raise ValueError("Agent-boundary pause requires an Attempt number")
        if (
            self.seam is BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE
            and self.agent_phase_evidence is not None
            and self.agent_phase_evidence.exit_reason is not AgentPhaseExitReason.EXCEPTION
        ):
            raise ValueError(
                "sealed active Agent pause evidence requires the frozen EXCEPTION "
                "process-stop reason"
            )
        if self.seam is BenchmarkRunPauseSeam.AFTER_AGENT_PHASE and (
            self.agent_phase_evidence is None
        ):
            raise ValueError("post-Agent pause must retain the already selected exit reason")
        if agent_boundary and self.agent_phase_evidence is not None:
            expected_suffix = f":attempt-{self.attempt_number}"
            if not self.agent_phase_evidence.attempt_id.endswith(expected_suffix):
                raise ValueError("Agent pause evidence does not match attempt_number")


@dataclass(frozen=True)
class BenchmarkRunPauseEvidence:
    """Neutral partial-run seal; it is neither a run outcome nor a disposition."""

    request: BenchmarkRunPauseRequest
    candidate_evidence: AttemptCandidateEvidence | None
    memory_cleanup_phase_evidence_id: str | None
    environment_close_phase_evidence_id: str | None
    memory_cleanup_complete: bool
    environment_closed: bool
    credential_state_destroyed: bool
    evidence_integrity: bool
    isolation_proven: bool

    def __post_init__(self) -> None:
        if type(self.request) is not BenchmarkRunPauseRequest:
            raise ValueError("request must be a BenchmarkRunPauseRequest")
        if (
            self.candidate_evidence is not None
            and type(self.candidate_evidence) is not AttemptCandidateEvidence
        ):
            raise ValueError("candidate_evidence must be AttemptCandidateEvidence or None")
        for name in (
            "memory_cleanup_complete",
            "environment_closed",
            "credential_state_destroyed",
            "evidence_integrity",
            "isolation_proven",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        before_task = self.seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK
        agent_boundary = self.seam in {
            BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
            BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
        }
        if not agent_boundary and self.candidate_evidence is not None:
            raise ValueError("only an Agent-boundary pause can retain candidate evidence")
        if self.candidate_evidence is not None and (
            self.candidate_evidence.task_position != self.target_task_position
            or self.candidate_evidence.attempt_number != self.attempt_number
            or self.request.agent_phase_evidence is None
            or self.candidate_evidence.attempt_id != self.request.agent_phase_evidence.attempt_id
        ):
            raise ValueError("pause candidate evidence identity does not match its Attempt")
        if agent_boundary and self.candidate_evidence is None and self.evidence_integrity:
            raise ValueError("trustworthy Agent-boundary pause requires partial candidate evidence")
        if before_task:
            if (
                self.memory_cleanup_phase_evidence_id is not None
                or self.environment_close_phase_evidence_id is not None
            ):
                raise ValueError("before-CodingTask pause cannot reference task cleanup")
            expected_isolation = (
                self.memory_cleanup_complete
                and self.environment_closed
                and self.credential_state_destroyed
                and self.evidence_integrity
            )
        else:
            if (
                not isinstance(self.memory_cleanup_phase_evidence_id, str)
                or not self.memory_cleanup_phase_evidence_id
                or not isinstance(self.environment_close_phase_evidence_id, str)
                or not self.environment_close_phase_evidence_id
            ):
                raise ValueError("reached pause requires cleanup and environment-close evidence")
            expected_isolation = (
                self.memory_cleanup_complete
                and self.environment_closed
                and self.credential_state_destroyed
                and self.evidence_integrity
            )
        if self.isolation_proven is not expected_isolation:
            raise ValueError("isolation_proven must equal the exact lifecycle evidence")

    @property
    def benchmark_run_id(self) -> str:
        return self.request.benchmark_run_id

    @property
    def seam(self) -> BenchmarkRunPauseSeam:
        return self.request.seam

    @property
    def target_task_position(self) -> int:
        return self.request.target_task_position

    @property
    def completed_task_positions(self) -> tuple[int, ...]:
        return self.request.completed_task_positions

    @property
    def attempt_number(self) -> int | None:
        return self.request.attempt_number


class EnvironmentResourceDisposition(str, Enum):
    NOT_CREATED = "not_created"
    DESTROYED = "destroyed"
    DESTRUCTION_UNPROVEN = "destruction_unproven"


class AgentPhaseCloseFailureKind(str, Enum):
    DEADLINE_EXCEEDED = "deadline_exceeded"
    OPERATION_FAILED = "operation_failed"


@dataclass(frozen=True)
class AgentPhaseClosePartialRecord:
    """Persist one validated close safe-prefix without claiming a terminal seal."""

    task_position: int
    policy_resolution_id: str
    failure_kind: AgentPhaseCloseFailureKind
    partial_evidence: AgentPhaseClosePartialEvidence
    evidence_segment_sealed: bool = False
    grant_revoked: bool = False
    raw_provider_data_persisted: bool = False

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if type(self.policy_resolution_id) is not str or not self.policy_resolution_id:
            raise ValueError("policy_resolution_id must be a non-empty string")
        if type(self.failure_kind) is not AgentPhaseCloseFailureKind:
            raise ValueError("failure_kind must be an AgentPhaseCloseFailureKind")
        if type(self.partial_evidence) is not AgentPhaseClosePartialEvidence:
            raise ValueError("partial_evidence must be AgentPhaseClosePartialEvidence")
        if self.partial_evidence.grant_state is not AttemptGrantState.REVOKING:
            raise ValueError("partial close record must retain REVOKING state")
        if self.failure_kind is AgentPhaseCloseFailureKind.DEADLINE_EXCEEDED:
            if (
                self.partial_evidence.close_ended_monotonic
                < self.partial_evidence.close_deadline_monotonic
            ):
                raise ValueError("deadline failure must reach the close deadline")
        elif (
            self.partial_evidence.close_ended_monotonic
            >= self.partial_evidence.close_deadline_monotonic
        ):
            raise ValueError("operation failure must precede the close deadline")
        if (
            self.evidence_segment_sealed is not False
            or self.grant_revoked is not False
            or self.raw_provider_data_persisted is not False
        ):
            raise ValueError("partial close records cannot claim terminal or raw evidence")

    @property
    def attempt_id(self) -> str:
        return self.partial_evidence.agent_phase.attempt_id

    @property
    def grant_id(self) -> str:
        return self.partial_evidence.agent_phase.grant_id

    @property
    def grant_state(self) -> AttemptGrantState:
        return self.partial_evidence.grant_state

    @property
    def completed_safe_prefix(self) -> tuple[str, ...]:
        return self.partial_evidence.operations

    @property
    def failed_operation(self) -> str:
        return self.partial_evidence.failed_operation


class EmergencyEnvironmentCleanupFailureKind(str, Enum):
    EVIDENCE_UNPROVEN = "evidence_unproven"
    OUTPUT_LIMIT_EXCEEDED = "output_limit_exceeded"
    TIMEOUT_EXPIRED = "timeout_expired"
    NON_ZERO_EXIT = "non_zero_exit"
    INVALID_ABSENCE_PROOF = "invalid_absence_proof"
    ENVIRONMENT_CLOSE_DEADLINE_EXPIRED = "environment_close_deadline_expired"
    CLEANUP_CONTROL_ERROR = "cleanup_control_error"


@dataclass(frozen=True)
class EmergencyEnvironmentCleanupAttemptEvidence:
    """Secret-free lifecycle evidence for one fixed emergency cleanup driver."""

    cleanup_id: str
    resource_absent: bool
    termination_requested: bool
    process_reaped: bool
    streams_drained: bool
    process_group_quiescent: bool
    failure_kind: EmergencyEnvironmentCleanupFailureKind | None

    def __post_init__(self) -> None:
        validate_stable_identifier("cleanup_id", self.cleanup_id)
        for name in (
            "resource_absent",
            "termination_requested",
            "process_reaped",
            "streams_drained",
            "process_group_quiescent",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.failure_kind is not None and type(self.failure_kind) is not (
            EmergencyEnvironmentCleanupFailureKind
        ):
            raise ValueError("failure_kind must be an allowlisted cleanup failure or None")
        if self.resource_absent != (self.failure_kind is None):
            raise ValueError("resource absence and cleanup failure must be exact complements")
        if self.resource_absent and (
            not self.process_reaped or not self.streams_drained or not self.process_group_quiescent
        ):
            raise ValueError("resource absence requires complete process lifecycle evidence")


@dataclass(frozen=True)
class EmergencyEnvironmentCleanupEvidence:
    """Durable run-level evidence from the independent emergency close clock."""

    evidence_id: str
    resolved_timeout_seconds: int
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    registered_cleanup_ids: tuple[str, ...]
    attempts: tuple[EmergencyEnvironmentCleanupAttemptEvidence, ...]
    clock_integrity: bool
    resource_cleanup_safe: bool
    batch_continuation_safe: bool

    def __post_init__(self) -> None:
        validate_stable_identifier("evidence_id", self.evidence_id)
        if type(self.resolved_timeout_seconds) is not int or self.resolved_timeout_seconds <= 0:
            raise ValueError("resolved_timeout_seconds must be a positive int")
        for name in ("started_monotonic", "deadline_monotonic", "ended_monotonic"):
            value = getattr(self, name)
            if type(value) not in {int, float} or not isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if self.deadline_monotonic != self.started_monotonic + self.resolved_timeout_seconds:
            raise ValueError("cleanup deadline must derive from its resolved timeout")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("cleanup cannot end before it starts")
        if type(self.registered_cleanup_ids) is not tuple:
            raise ValueError("registered_cleanup_ids must be a tuple")
        for cleanup_id in self.registered_cleanup_ids:
            validate_stable_identifier("registered cleanup id", cleanup_id)
        if len(set(self.registered_cleanup_ids)) != len(self.registered_cleanup_ids):
            raise ValueError("registered cleanup ids must be unique")
        if type(self.attempts) is not tuple or any(
            type(attempt) is not EmergencyEnvironmentCleanupAttemptEvidence
            for attempt in self.attempts
        ):
            raise ValueError("attempts must be emergency cleanup attempt evidence")
        if tuple(attempt.cleanup_id for attempt in self.attempts) != tuple(
            reversed(self.registered_cleanup_ids)
        ):
            raise ValueError("cleanup attempts must exactly cover registered ids in LIFO order")
        if type(self.clock_integrity) is not bool:
            raise ValueError("clock_integrity must be a bool")
        expected_resource_safety = (
            self.clock_integrity
            and self.ended_monotonic < self.deadline_monotonic
            and all(attempt.resource_absent for attempt in self.attempts)
        )
        if type(self.resource_cleanup_safe) is not bool or (
            self.resource_cleanup_safe is not expected_resource_safety
        ):
            raise ValueError("resource_cleanup_safe must equal exact cleanup evidence")
        if type(self.batch_continuation_safe) is not bool:
            raise ValueError("batch_continuation_safe must be a bool")
        if self.batch_continuation_safe and not self.resource_cleanup_safe:
            raise ValueError("batch continuation requires safe resource cleanup")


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
    candidate_evidence: AttemptCandidateEvidence | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if (
            isinstance(self.attempt_number, bool)
            or not isinstance(self.attempt_number, int)
            or self.attempt_number <= 0
        ):
            raise ValueError("attempt_number must be a positive integer")
        for name in ("attempt_id", "policy_resolution_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if self.input_feedback_source_attempt_id is not None and (
            type(self.input_feedback_source_attempt_id) is not str
            or not self.input_feedback_source_attempt_id
        ):
            raise ValueError("input_feedback_source_attempt_id must be a non-empty string or None")
        if type(self.phase_evidence) is not AgentPhaseEvidence:
            raise ValueError("phase_evidence must be AgentPhaseEvidence")
        if type(self.agent_result) is not AgentPhaseResult:
            raise ValueError("agent_result must be AgentPhaseResult")
        if type(self.evaluation) is not EvaluationExecutionResult:
            raise ValueError("evaluation must be EvaluationExecutionResult")
        if (
            self.published_feedback is not None
            and type(self.published_feedback) is not PublicFeedback
        ):
            raise ValueError("published_feedback must be PublicFeedback or None")
        if self.candidate_evidence is not None and (
            type(self.candidate_evidence) is not AttemptCandidateEvidence
            or self.candidate_evidence.task_position != self.task_position
            or self.candidate_evidence.attempt_number != self.attempt_number
            or self.candidate_evidence.attempt_id != self.attempt_id
        ):
            raise ValueError("candidate evidence identity does not match AttemptRecord")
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
    candidate_evidence: AttemptCandidateEvidence | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if (
            isinstance(self.attempt_number, bool)
            or not isinstance(self.attempt_number, int)
            or self.attempt_number <= 0
        ):
            raise ValueError("attempt_number must be a positive integer")
        for name in ("attempt_id", "policy_resolution_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if self.input_feedback_source_attempt_id is not None and (
            type(self.input_feedback_source_attempt_id) is not str
            or not self.input_feedback_source_attempt_id
        ):
            raise ValueError("input_feedback_source_attempt_id must be a non-empty string or None")
        if type(self.phase_evidence) is not AgentPhaseEvidence:
            raise ValueError("phase_evidence must be AgentPhaseEvidence")
        if type(self.agent_result) is not AgentPhaseResult:
            raise ValueError("agent_result must be AgentPhaseResult")
        if type(self.guard_asset_divergence) is not GuardAssetDivergenceEvidence:
            raise ValueError("guard_asset_divergence must be GuardAssetDivergenceEvidence")
        if self.candidate_evidence is not None and (
            type(self.candidate_evidence) is not AttemptCandidateEvidence
            or self.candidate_evidence.task_position != self.task_position
            or self.candidate_evidence.attempt_number != self.attempt_number
            or self.candidate_evidence.attempt_id != self.attempt_id
        ):
            raise ValueError("candidate evidence identity does not match partial Attempt")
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


@dataclass(frozen=True)
class BenchmarkRunSummaryCommitment:
    """Terminal binding from a record prefix to one summary semantic projection."""

    commitment_version: int
    prefix_sha256: str
    prefix_byte_count: int
    prefix_record_count: int
    summary_semantic_sha256: str

    def __post_init__(self) -> None:
        if (
            isinstance(self.commitment_version, bool)
            or not isinstance(self.commitment_version, int)
            or self.commitment_version != 1
        ):
            raise ValueError("commitment_version must be 1")
        for name in ("prefix_sha256", "summary_semantic_sha256"):
            value = getattr(self, name)
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise ValueError(f"{name} must be a lowercase SHA-256 hex digest")
        for name in ("prefix_byte_count", "prefix_record_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.prefix_byte_count < self.prefix_record_count:
            raise ValueError("prefix_byte_count cannot be smaller than prefix_record_count")


RunRecordPayload: TypeAlias = (
    PolicyResolutionRecord
    | PositionReached
    | PositionSealed
    | BenchmarkRunPauseRequest
    | BenchmarkRunPauseEvidence
    | AgentPhaseClosePartialRecord
    | CodingTaskResult
    | RunAbort
    | TerminalCodingTaskFailureEvent
    | BenchmarkRunIncident
    | AppliedMemorySetupRecord
    | EvaluationExecutionResult
    | AgentPhaseResult
    | AttemptCandidateEvidence
    | AttemptRecord
    | PartialAttemptRecord
    | FinalizationEvidence
    | MemoryAuditBoundaryEvidence
    | MemoryAuditVerdict
    | MemoryCleanupRecord
    | MemoryObservationEvidence
    | LifecyclePhaseEvidence
    | EmergencyEnvironmentCleanupEvidence
    | EnvironmentCloseEvidence
    | CompletedBenchmarkRun
    | FailedAt
    | FailedBetweenPositions
    | BenchmarkRunDisposition
    | ScenarioRegressionLedger
    | BenchmarkRunSummaryCommitment
)

_RUN_RECORD_PAYLOAD_TYPES = get_args(RunRecordPayload)


@dataclass(frozen=True)
class RunRecordEnvelope:
    schema_version: int
    record_id: str
    sequence_number: int
    recorded_at_utc: datetime
    task_position: int | None
    payload: RunRecordPayload

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("schema_version must be 1")
        if type(self.record_id) is not str or not self.record_id:
            raise ValueError("record_id must be a non-empty string")
        if (
            isinstance(self.sequence_number, bool)
            or not isinstance(self.sequence_number, int)
            or self.sequence_number <= 0
        ):
            raise ValueError("sequence_number must be a positive integer")
        if not isinstance(self.recorded_at_utc, datetime) or (
            self.recorded_at_utc.utcoffset() is None
            or self.recorded_at_utc.utcoffset().total_seconds() != 0
        ):
            raise ValueError("recorded_at_utc must be a timezone-aware UTC datetime")
        if self.task_position is not None and (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer or None")
        if type(self.payload) not in _RUN_RECORD_PAYLOAD_TYPES:
            raise ValueError("payload must be a canonical RunRecordPayload value")
        if not is_canonical_persisted_record_graph(self.payload):
            raise ValueError("RunRecordPayload must be deeply immutable and canonical")

    @property
    def payload_type(self) -> str:
        return type(self.payload).__name__
