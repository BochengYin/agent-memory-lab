"""Versioned evaluation-driven learning loop.

This module deliberately sits above provider sessions and evaluators.  It owns the
three-diagnostic control flow, exact evaluation reuse, the final capture-only phase,
and the decision to continue after an ordinary unsolved CodingTask.  Provider and
container adapters remain responsible for enforcing the phase grants described by
the evidence returned here.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Protocol, TypeAlias

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    CandidateCompleted,
    DiagnosticControlStep,
    DiagnosticControlStepStatus,
    DiagnosticStopBlocked,
    DiagnosticStopLifecycleEvidence,
    DiagnosticStopped,
    LearningDiagnosticHandle,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseStopEvidence,
    TrustedProgressEvent,
    validate_trusted_progress_completion,
)
from agent_memory_lab.experiment_orchestrator.attempt_continuation import (
    AttemptCandidateState,
    AttemptContinuationController,
    EvaluateFresh,
    PriorEvaluationState,
    ReusePriorEvaluation,
    StopForConsecutiveUnchanged,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningProtocolManifest,
)
from agent_memory_lab.models.learning_evidence import (
    EvaluationReuseEvidence,
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
    ReusedTiming,
    TimingEvidence,
)
from agent_memory_lab.models.learning_execution import LearningPartialReason
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartitionStatus,
    StructuredDiagnosticFeedback,
)
from agent_memory_lab.models.learning_plan import LearningRunPlan, learning_run_plan_sha256
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LEARNING_CAPTURE_PROMPT_TEMPLATE,
    LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
    LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
    LearningEvaluationPolicy,
    LearningPhaseEffort,
    LearningPhasePolicy,
)
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256 as _require_sha256,
    require_positive_integer as _require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import PhaseDeadlinePolicy


class LearningTaskVerdict(str, Enum):
    SOLVED = "solved"
    UNSOLVED = "unsolved"


class LearningPositionStopReason(str, Enum):
    TARGET_AND_REGRESSION_PASSED = "target_and_regression_passed"
    MAX_DIAGNOSTIC_ATTEMPTS = "max_diagnostic_attempts"
    CONSECUTIVE_UNCHANGED_LIMIT = "consecutive_unchanged_limit"


class LearningSignalObservation(str, Enum):
    OBSERVED = "observed"
    NOT_OBSERVED = "not_observed"
    UNKNOWN = "unknown"


class _LearningPositionFailure(RuntimeError):
    failure_code = LearningPartialReason.LEARNING_POSITION_FAILED

    def __init__(
        self,
        *,
        attempts: tuple[LearningAttemptEvidence, ...] = (),
        active_candidate: CandidateDiagnosticEvidence | None = None,
        diagnostic_stop: AgentPhaseStopEvidence | None = None,
        diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None = None,
        diagnostic_stop_identity: LearningDiagnosticStopIdentity | None = None,
        capture: LearningCaptureEvidence | None = None,
    ) -> None:
        self.attempts = attempts
        self.active_candidate = active_candidate
        self.diagnostic_stop = diagnostic_stop
        self.diagnostic_stop_lifecycle = diagnostic_stop_lifecycle
        self.diagnostic_stop_identity = diagnostic_stop_identity
        self.capture = capture
        super().__init__(self.failure_code)


class _CandidateLineageInvalid(_LearningPositionFailure):
    failure_code = LearningPartialReason.CANDIDATE_LINEAGE_INVALID


class _CaptureEvidenceInvalid(_LearningPositionFailure):
    failure_code = LearningPartialReason.CAPTURE_EVIDENCE_INVALID


class _EvaluationInfrastructureFailure(_LearningPositionFailure):
    failure_code = LearningPartialReason.EVALUATION_INFRASTRUCTURE_FAILURE


class _DiagnosticLivenessStopped(_LearningPositionFailure):
    failure_code = LearningPartialReason.DIAGNOSTIC_LIVENESS_STOPPED


class _DiagnosticStopBlocked(_LearningPositionFailure):
    failure_code = LearningPartialReason.DIAGNOSTIC_STOP_BLOCKED


@dataclass(frozen=True)
class LearningPositionOpenRequest:
    run_id: str
    scenario_id: str
    coding_agent_id: str
    variant_id: str
    mechanism_id: str
    coding_task_id: str
    task_position: int
    prior_capture_ids: tuple[str, ...]
    prior_memory_state_sha256: str | None

    def __post_init__(self) -> None:
        for name in (
            "run_id",
            "scenario_id",
            "coding_agent_id",
            "variant_id",
            "mechanism_id",
            "coding_task_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        _require_positive_integer("task_position", self.task_position)
        if type(self.prior_capture_ids) is not tuple:
            raise ValueError("prior_capture_ids must be a tuple")
        for capture_id in self.prior_capture_ids:
            validate_stable_identifier("prior_capture_id", capture_id)
        if len(self.prior_capture_ids) != len(set(self.prior_capture_ids)):
            raise ValueError("prior_capture_ids must be unique")
        if self.prior_memory_state_sha256 is not None:
            _require_sha256(
                "prior_memory_state_sha256",
                self.prior_memory_state_sha256,
            )
        if self.prior_capture_ids and self.prior_memory_state_sha256 is None:
            raise ValueError(
                "prior capture ids require a durable memory-state commitment"
            )


@dataclass(frozen=True)
class LearningPublishedFeedback:
    """Durable identity around the canonical safe structured feedback payload."""

    feedback_id: str
    payload: StructuredDiagnosticFeedback
    projection_timing: MeasuredTiming | ReusedTiming

    def __post_init__(self) -> None:
        validate_stable_identifier("feedback_id", self.feedback_id)
        if type(self.payload) is not StructuredDiagnosticFeedback:
            raise ValueError("payload must be exact StructuredDiagnosticFeedback")
        if self.payload.task_passed:
            raise ValueError("passing evaluations do not publish diagnostic feedback")
        if type(self.projection_timing) not in (MeasuredTiming, ReusedTiming):
            raise ValueError("published feedback requires measured or reused projection timing")

    @property
    def rendered_text(self) -> str:
        return self.payload.rendered_text

    @property
    def source_attempt_id(self) -> str:
        return self.payload.source_attempt_id

    @property
    def task_position(self) -> int:
        return self.payload.task_position


@dataclass(frozen=True)
class LearningDiagnosticAttemptRequest:
    attempt_id: str
    task_position: int
    attempt_number: int
    input_feedback: LearningPublishedFeedback | None
    phase_policy: LearningPhasePolicy

    def __post_init__(self) -> None:
        validate_stable_identifier("attempt_id", self.attempt_id)
        _require_positive_integer("task_position", self.task_position)
        _require_positive_integer("attempt_number", self.attempt_number)
        if self.input_feedback is not None and type(
            self.input_feedback
        ) is not LearningPublishedFeedback:
            raise ValueError("input_feedback must be LearningPublishedFeedback or None")
        if type(self.phase_policy) is not LearningPhasePolicy:
            raise ValueError("phase_policy must be a LearningPhasePolicy")


@dataclass(frozen=True)
class CandidateDiagnosticEvidence:
    attempt_id: str
    task_position: int
    attempt_number: int
    agent_session_id: str
    provider_session_generation: int
    memory_state_at_session_start_sha256: str | None
    candidate_evidence_id: str
    delta_base_tree_sha256: str
    evaluator_snapshot_tree_sha256: str
    candidate_snapshot_frozen: bool
    agent_write_grant_revoked: bool
    semantic_commitment: EvaluationSemanticCommitment
    timing: MeasuredTiming
    reasoning_effort: LearningPhaseEffort
    absolute_timeout_seconds: int
    no_progress_timeout_seconds: int | None
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    memory_use_observed: bool = False
    recalled_capture_ids: tuple[str, ...] = ()
    applied_capture_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("attempt_id", "agent_session_id", "candidate_evidence_id"):
            validate_stable_identifier(name, getattr(self, name))
        _require_positive_integer(
            "provider_session_generation",
            self.provider_session_generation,
        )
        if self.memory_state_at_session_start_sha256 is not None:
            _require_sha256(
                "memory_state_at_session_start_sha256",
                self.memory_state_at_session_start_sha256,
            )
        _require_positive_integer("task_position", self.task_position)
        _require_positive_integer("attempt_number", self.attempt_number)
        _require_sha256(
            "delta_base_tree_sha256",
            self.delta_base_tree_sha256,
        )
        _require_sha256(
            "evaluator_snapshot_tree_sha256",
            self.evaluator_snapshot_tree_sha256,
        )
        if self.candidate_snapshot_frozen is not True:
            raise ValueError("candidate completion requires a frozen snapshot")
        if self.agent_write_grant_revoked is not True:
            raise ValueError("candidate completion requires the Agent write grant revoked")
        if type(self.semantic_commitment) is not EvaluationSemanticCommitment:
            raise ValueError("semantic_commitment must be EvaluationSemanticCommitment")
        if type(self.timing) is not MeasuredTiming:
            raise ValueError("diagnostic Agent timing must be MeasuredTiming")
        if type(self.reasoning_effort) is not LearningPhaseEffort:
            raise ValueError("reasoning_effort must be a LearningPhaseEffort")
        _require_positive_integer("absolute_timeout_seconds", self.absolute_timeout_seconds)
        if self.no_progress_timeout_seconds is not None:
            _require_positive_integer(
                "no_progress_timeout_seconds",
                self.no_progress_timeout_seconds,
            )
        if type(self.trusted_progress_events) is not tuple or any(
            type(event) is not TrustedProgressEvent
            for event in self.trusted_progress_events
        ):
            raise ValueError(
                "trusted_progress_events must contain TrustedProgressEvent values"
            )
        if type(self.memory_use_observed) is not bool:
            raise ValueError("memory_use_observed must be a bool")
        for name in ("recalled_capture_ids", "applied_capture_ids"):
            values = getattr(self, name)
            if type(values) is not tuple:
                raise ValueError(f"{name} must be a tuple")
            for capture_id in values:
                validate_stable_identifier("capture_id", capture_id)
            if len(values) != len(set(values)):
                raise ValueError(f"{name} must be unique")
        if not self.memory_use_observed and (
            self.recalled_capture_ids or self.applied_capture_ids
        ):
            raise ValueError("unobserved memory use cannot contain capture ids")
        if not set(self.applied_capture_ids).issubset(self.recalled_capture_ids):
            raise ValueError("applied capture ids must first be recalled")


def validate_candidate_diagnostic_liveness(
    candidate: CandidateDiagnosticEvidence,
) -> None:
    """Validate only supervisor-owned timing after adapter evidence is replaced."""

    if type(candidate) is not CandidateDiagnosticEvidence:
        raise ValueError("candidate must use exact diagnostic evidence")
    absolute_deadline = (
        candidate.timing.started_monotonic + candidate.absolute_timeout_seconds
    )
    if candidate.no_progress_timeout_seconds is None:
        if candidate.trusted_progress_events:
            raise ValueError("trusted progress requires a declared no-progress timeout")
        if candidate.timing.ended_monotonic >= absolute_deadline:
            raise ValueError("candidate completion must precede the absolute deadline")
        return
    validate_trusted_progress_completion(
        candidate.trusted_progress_events,
        started_monotonic=candidate.timing.started_monotonic,
        completed_monotonic=candidate.timing.ended_monotonic,
        absolute_deadline_monotonic=absolute_deadline,
        no_progress_timeout_seconds=candidate.no_progress_timeout_seconds,
    )


@dataclass(frozen=True)
class DiagnosticEvaluationEvidence:
    evaluation_id: str
    source_attempt_id: str
    task_position: int
    evaluator_snapshot_tree_sha256: str
    target_passed: bool
    regression_passed: bool
    infrastructure_failure: bool
    semantic_commitment: EvaluationSemanticCommitment
    timing: MeasuredTiming
    feedback_payload: StructuredDiagnosticFeedback | None
    feedback_projection_timing: MeasuredTiming | NotRunTiming

    def __post_init__(self) -> None:
        for name in ("evaluation_id", "source_attempt_id"):
            validate_stable_identifier(name, getattr(self, name))
        _require_positive_integer("task_position", self.task_position)
        _require_sha256(
            "evaluator_snapshot_tree_sha256",
            self.evaluator_snapshot_tree_sha256,
        )
        if type(self.semantic_commitment) is not EvaluationSemanticCommitment:
            raise ValueError("semantic_commitment must be EvaluationSemanticCommitment")
        for name in ("target_passed", "regression_passed", "infrastructure_failure"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.infrastructure_failure and (self.target_passed or self.regression_passed):
            raise ValueError("infrastructure failure cannot claim a partition passed")
        if type(self.timing) is not MeasuredTiming:
            raise ValueError("executed evaluation timing must be MeasuredTiming")
        if self.passed or self.infrastructure_failure:
            if self.feedback_payload is not None or type(
                self.feedback_projection_timing
            ) is not NotRunTiming:
                raise ValueError(
                    "passing or infrastructure evaluation must record feedback as not run"
                )
            expected_reason = (
                NotRunReasonCode.INFRASTRUCTURE_FAILURE
                if self.infrastructure_failure
                else NotRunReasonCode.TASK_PASSED
            )
            if self.feedback_projection_timing.reason_code != expected_reason:
                raise ValueError("feedback NotRunTiming reason drifted from evaluation")
        else:
            if type(self.feedback_payload) is not StructuredDiagnosticFeedback or type(
                self.feedback_projection_timing
            ) is not MeasuredTiming:
                raise ValueError(
                    "failed evaluation requires projected feedback and measured timing"
                )
            if (
                self.feedback_payload.source_attempt_id != self.source_attempt_id
                or self.feedback_payload.task_position != self.task_position
                or self.feedback_payload.partition_verdicts[0].status
                is not (
                    EvaluationPartitionStatus.PASS
                    if self.target_passed
                    else EvaluationPartitionStatus.FAIL
                )
                or self.feedback_payload.partition_verdicts[1].status
                is not (
                    EvaluationPartitionStatus.PASS
                    if self.regression_passed
                    else EvaluationPartitionStatus.FAIL
                )
            ):
                raise ValueError("projected feedback drifted from evaluation verdicts")

    @property
    def passed(self) -> bool:
        return (
            not self.infrastructure_failure
            and self.target_passed
            and self.regression_passed
        )


@dataclass(frozen=True)
class LearningCaptureReadOnlyWorkspaceLease:
    """Harness-issued capability contract active before capture Agent start."""

    policy_id: str
    lease_id: str
    enforcement_evidence_id: str
    capture_id: str
    task_position: int
    agent_session_id: str
    candidate_tree_sha256: str
    candidate_write_grant_revoked: bool
    candidate_workspace_read_only: bool

    def __post_init__(self) -> None:
        for name in (
            "policy_id",
            "lease_id",
            "enforcement_evidence_id",
            "capture_id",
            "agent_session_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if self.policy_id != LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID:
            raise ValueError("capture workspace lease policy is not supported")
        if self.lease_id != f"capture-read-only-lease:{self.capture_id}":
            raise ValueError("capture workspace lease id is not canonical")
        if self.enforcement_evidence_id != (
            f"capture-read-only-enforcement:{self.capture_id}"
        ):
            raise ValueError("capture workspace enforcement evidence id is not canonical")
        _require_positive_integer("task_position", self.task_position)
        _require_sha256("candidate_tree_sha256", self.candidate_tree_sha256)
        if self.candidate_write_grant_revoked is not True:
            raise ValueError("capture lease requires the candidate write grant revoked")
        if self.candidate_workspace_read_only is not True:
            raise ValueError("capture lease requires a read-only candidate workspace")


@dataclass(frozen=True)
class LearningCaptureRequest:
    capture_id: str
    task_position: int
    source_attempt_id: str
    source_feedback_id: str
    feedback: LearningPublishedFeedback
    phase_policy: LearningPhasePolicy
    read_only_workspace_lease: LearningCaptureReadOnlyWorkspaceLease

    def __post_init__(self) -> None:
        for name in ("capture_id", "source_attempt_id", "source_feedback_id"):
            validate_stable_identifier(name, getattr(self, name))
        _require_positive_integer("task_position", self.task_position)
        if type(self.feedback) is not LearningPublishedFeedback:
            raise ValueError("feedback must be LearningPublishedFeedback")
        if (
            self.feedback.feedback_id != self.source_feedback_id
            or self.feedback.source_attempt_id != self.source_attempt_id
            or self.feedback.task_position != self.task_position
        ):
            raise ValueError("capture feedback identity drifted")
        if type(self.phase_policy) is not LearningPhasePolicy:
            raise ValueError("phase_policy must be a LearningPhasePolicy")
        if type(
            self.read_only_workspace_lease
        ) is not LearningCaptureReadOnlyWorkspaceLease:
            raise ValueError(
                "read_only_workspace_lease must be a LearningCaptureReadOnlyWorkspaceLease"
            )
        if (
            self.read_only_workspace_lease.capture_id != self.capture_id
            or self.read_only_workspace_lease.task_position != self.task_position
        ):
            raise ValueError("capture workspace lease identity drifted from request")

    @property
    def input_text(self) -> str:
        return LEARNING_CAPTURE_PROMPT_TEMPLATE.format(
            feedback=self.feedback.rendered_text,
        )


@dataclass(frozen=True)
class LearningCaptureEvidence:
    """Capture-only phase evidence; it is intentionally not an Attempt."""

    capture_id: str
    task_position: int
    source_attempt_id: str
    source_feedback_id: str
    agent_session_id: str
    read_only_workspace_lease_id: str
    read_only_workspace_enforcement_evidence_id: str
    read_only_workspace_lease_activated_before_agent: bool
    candidate_write_capability_absent_throughout: bool
    candidate_write_attempt_count: int
    read_only_workspace_lease_closed: bool
    candidate_tree_before_sha256: str
    candidate_tree_after_sha256: str
    memory_before_sha256: str
    memory_after_sha256: str
    timing: MeasuredTiming
    reasoning_effort: LearningPhaseEffort
    absolute_timeout_seconds: int
    grant_revoked: bool
    process_reaped: bool
    streams_drained: bool

    def __post_init__(self) -> None:
        for name in (
            "capture_id",
            "source_attempt_id",
            "source_feedback_id",
            "agent_session_id",
            "read_only_workspace_lease_id",
            "read_only_workspace_enforcement_evidence_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        _require_positive_integer("task_position", self.task_position)
        for name in (
            "candidate_tree_before_sha256",
            "candidate_tree_after_sha256",
            "memory_before_sha256",
            "memory_after_sha256",
        ):
            _require_sha256(name, getattr(self, name))
        if self.candidate_tree_before_sha256 != self.candidate_tree_after_sha256:
            raise ValueError("capture-only phase must leave the candidate tree unchanged")
        if self.read_only_workspace_lease_id != (
            f"capture-read-only-lease:{self.capture_id}"
        ):
            raise ValueError("capture evidence lease id is not canonical")
        if self.read_only_workspace_enforcement_evidence_id != (
            f"capture-read-only-enforcement:{self.capture_id}"
        ):
            raise ValueError("capture enforcement evidence id is not canonical")
        if self.read_only_workspace_lease_activated_before_agent is not True:
            raise ValueError("capture read-only lease must activate before Agent start")
        if self.candidate_write_capability_absent_throughout is not True:
            raise ValueError(
                "capture must lack candidate write capability for the entire phase"
            )
        if type(self.candidate_write_attempt_count) is not int or (
            self.candidate_write_attempt_count != 0
        ):
            raise ValueError("capture read-only lease must observe zero write attempts")
        if self.read_only_workspace_lease_closed is not True:
            raise ValueError("capture read-only workspace lease must be closed")
        if type(self.timing) is not MeasuredTiming:
            raise ValueError("capture timing must be MeasuredTiming")
        if type(self.reasoning_effort) is not LearningPhaseEffort:
            raise ValueError("reasoning_effort must be a LearningPhaseEffort")
        _require_positive_integer("absolute_timeout_seconds", self.absolute_timeout_seconds)
        for name in ("grant_revoked", "process_reaped", "streams_drained"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if not (self.grant_revoked and self.process_reaped and self.streams_drained):
            raise ValueError("capture close barrier must be complete")

    @property
    def memory_write_observed(self) -> bool:
        """Whether the harness-observed durable memory state changed during capture."""

        return self.memory_before_sha256 != self.memory_after_sha256


@dataclass(frozen=True)
class LearningPositionCloseEvidence:
    task_position: int
    agent_session_id: str
    terminal_memory_state_sha256: str
    agent_phase_close_completed: bool
    agent_write_grant_revoked: bool
    agent_process_stopped: bool
    agent_process_reaped: bool
    agent_streams_drained: bool
    finalization_completed: bool
    memory_cleanup_completed: bool
    environment_closed: bool
    credential_state_destroyed: bool
    isolation_proven: bool
    diagnostic_stop_lifecycle_reused: bool
    timing: MeasuredTiming
    agent_phase_close_timing: MeasuredTiming | ReusedTiming
    finalization_timing: MeasuredTiming
    memory_cleanup_timing: MeasuredTiming
    environment_close_timing: MeasuredTiming
    credential_destruction_evidence_id: str
    isolation_evidence_id: str

    def __post_init__(self) -> None:
        _require_positive_integer("task_position", self.task_position)
        validate_stable_identifier("agent_session_id", self.agent_session_id)
        _require_sha256(
            "terminal_memory_state_sha256",
            self.terminal_memory_state_sha256,
        )
        for name in (
            "agent_phase_close_completed",
            "agent_write_grant_revoked",
            "agent_process_stopped",
            "agent_process_reaped",
            "agent_streams_drained",
            "finalization_completed",
            "memory_cleanup_completed",
            "environment_closed",
            "credential_state_destroyed",
            "isolation_proven",
            "diagnostic_stop_lifecycle_reused",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if type(self.timing) is not MeasuredTiming:
            raise ValueError("position close timing must be MeasuredTiming")
        remaining_phase_timings = (
            self.finalization_timing,
            self.memory_cleanup_timing,
            self.environment_close_timing,
        )
        if any(
            type(timing) is not MeasuredTiming
            for timing in remaining_phase_timings
        ):
            raise ValueError("remaining lifecycle close phases require MeasuredTiming")
        if self.diagnostic_stop_lifecycle_reused:
            if type(self.agent_phase_close_timing) is not ReusedTiming:
                raise ValueError("reused Agent close requires ReusedTiming")
            measured_phase_timings = remaining_phase_timings
        else:
            if type(self.agent_phase_close_timing) is not MeasuredTiming:
                raise ValueError("executed Agent close requires MeasuredTiming")
            measured_phase_timings = (
                self.agent_phase_close_timing,
                *remaining_phase_timings,
            )
        all_phase_evidence_ids = (
            self.agent_phase_close_timing.evidence_id,
            *(timing.evidence_id for timing in remaining_phase_timings),
        )
        if len(set(all_phase_evidence_ids)) != len(all_phase_evidence_ids):
            raise ValueError("lifecycle close timing evidence ids must be unique")
        if any(
            timing.clock_domain_id != self.timing.clock_domain_id
            for timing in measured_phase_timings
        ):
            raise ValueError("lifecycle phase timing clock domain drifted")
        if (
            measured_phase_timings[0].started_monotonic
            != self.timing.started_monotonic
            or measured_phase_timings[-1].ended_monotonic
            != self.timing.ended_monotonic
        ):
            raise ValueError("measured close phases must exactly cover aggregate timing")
        for previous, current in zip(
            measured_phase_timings,
            measured_phase_timings[1:],
        ):
            if current.started_monotonic != previous.ended_monotonic:
                raise ValueError(
                    "lifecycle close phase timings must be contiguous and ordered"
                )
        for name in (
            "credential_destruction_evidence_id",
            "isolation_evidence_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if len(_close_evidence_identity_ids(self)) != len(
            set(_close_evidence_identity_ids(self))
        ):
            raise ValueError("close evidence identities must be unique")

    @property
    def agent_phase_close_safe(self) -> bool:
        return all(
            (
                self.agent_phase_close_completed,
                self.agent_write_grant_revoked,
                self.agent_process_stopped,
                self.agent_process_reaped,
                self.agent_streams_drained,
            )
        )

    @property
    def remaining_close_safe(self) -> bool:
        return all(
            (
                self.finalization_completed,
                self.memory_cleanup_completed,
                self.environment_closed,
                self.credential_state_destroyed,
                self.isolation_proven,
            )
        )

    @property
    def continuation_safe(self) -> bool:
        return self.agent_phase_close_safe and self.remaining_close_safe


def _agent_close_facts_from_lifecycle(
    lifecycle: DiagnosticStopLifecycleEvidence,
) -> tuple[bool, bool, bool, bool, bool]:
    if type(lifecycle) is not DiagnosticStopLifecycleEvidence:
        raise ValueError("diagnostic lifecycle must be exact typed evidence")
    status_by_step = {step.step: step.status for step in lifecycle.steps}
    return (
        lifecycle.completed,
        status_by_step[DiagnosticControlStep.REVOKE]
        is DiagnosticControlStepStatus.COMPLETED,
        status_by_step[DiagnosticControlStep.STOP]
        is DiagnosticControlStepStatus.COMPLETED,
        status_by_step[DiagnosticControlStep.REAP]
        is DiagnosticControlStepStatus.COMPLETED,
        status_by_step[DiagnosticControlStep.DRAIN]
        is DiagnosticControlStepStatus.COMPLETED,
    )


def _agent_close_facts(
    close: LearningPositionCloseEvidence,
) -> tuple[bool, bool, bool, bool, bool]:
    return (
        close.agent_phase_close_completed,
        close.agent_write_grant_revoked,
        close.agent_process_stopped,
        close.agent_process_reaped,
        close.agent_streams_drained,
    )


def _close_evidence_identity_ids(
    close: LearningPositionCloseEvidence,
) -> tuple[str, ...]:
    """Return every independently sealed identity owned by one position close."""

    return (
        close.timing.evidence_id,
        close.agent_phase_close_timing.evidence_id,
        close.finalization_timing.evidence_id,
        close.memory_cleanup_timing.evidence_id,
        close.environment_close_timing.evidence_id,
        close.credential_destruction_evidence_id,
        close.isolation_evidence_id,
    )


@dataclass(frozen=True)
class LearningAttemptEvidence:
    attempt_id: str
    task_position: int
    attempt_number: int
    candidate: CandidateDiagnosticEvidence
    evaluation: DiagnosticEvaluationEvidence | None
    evaluation_reuse: EvaluationReuseEvidence | None
    feedback: LearningPublishedFeedback | None
    feedback_projection_timing: TimingEvidence

    def __post_init__(self) -> None:
        validate_stable_identifier("attempt_id", self.attempt_id)
        _require_positive_integer("task_position", self.task_position)
        _require_positive_integer("attempt_number", self.attempt_number)
        if type(self.candidate) is not CandidateDiagnosticEvidence:
            raise ValueError("candidate must be CandidateDiagnosticEvidence")
        if (
            self.candidate.attempt_id != self.attempt_id
            or self.candidate.task_position != self.task_position
            or self.candidate.attempt_number != self.attempt_number
        ):
            raise ValueError("Attempt identity drifted from candidate evidence")
        if (self.evaluation is None) == (self.evaluation_reuse is None):
            raise ValueError("Attempt evidence requires exactly one evaluation mode")
        if self.evaluation is not None:
            if type(self.evaluation) is not DiagnosticEvaluationEvidence:
                raise ValueError("evaluation must be DiagnosticEvaluationEvidence")
            if (
                self.evaluation.source_attempt_id != self.attempt_id
                or self.evaluation.task_position != self.task_position
                or self.evaluation.evaluator_snapshot_tree_sha256
                != self.candidate.evaluator_snapshot_tree_sha256
                or self.evaluation.semantic_commitment
                != self.candidate.semantic_commitment
            ):
                raise ValueError("fresh evaluation drifted from candidate evidence")
        if self.evaluation_reuse is not None:
            if type(self.evaluation_reuse) is not EvaluationReuseEvidence:
                raise ValueError("evaluation_reuse must be EvaluationReuseEvidence")
            if (
                self.evaluation_reuse.current_attempt_id != self.attempt_id
                or self.evaluation_reuse.task_position != self.task_position
                or self.evaluation_reuse.current_attempt_number != self.attempt_number
                or self.evaluation_reuse.current_candidate_tree_sha256
                != self.candidate.evaluator_snapshot_tree_sha256
                or self.evaluation_reuse.current_semantic_commitment
                != self.candidate.semantic_commitment
            ):
                raise ValueError("evaluation reuse drifted from current candidate evidence")
        if self.feedback is not None and type(self.feedback) is not LearningPublishedFeedback:
            raise ValueError("feedback must be LearningPublishedFeedback or None")
        if type(self.feedback_projection_timing) not in (
            MeasuredTiming,
            ReusedTiming,
            NotRunTiming,
        ):
            raise ValueError("feedback_projection_timing must be typed timing evidence")
        if self.feedback is None:
            if type(self.feedback_projection_timing) is not NotRunTiming:
                raise ValueError("missing feedback requires NotRunTiming")
            if self.evaluation is None or not (
                self.evaluation.passed or self.evaluation.infrastructure_failure
            ):
                raise ValueError("only pass or infrastructure evaluation may omit feedback")
            if (
                self.evaluation.feedback_payload is not None
                or self.evaluation.feedback_projection_timing
                != self.feedback_projection_timing
            ):
                raise ValueError("not-run feedback evidence drifted from fresh evaluation")
        elif self.feedback.projection_timing != self.feedback_projection_timing:
            raise ValueError("published feedback timing drifted from Attempt evidence")
        elif (
            self.feedback.source_attempt_id != self.attempt_id
            or self.feedback.task_position != self.task_position
        ):
            raise ValueError("published feedback identity drifted from Attempt evidence")
        elif self.evaluation is not None and (
            self.evaluation.passed
            or self.evaluation.infrastructure_failure
            or self.evaluation.feedback_payload != self.feedback.payload
            or self.evaluation.feedback_projection_timing
            != self.feedback_projection_timing
        ):
            raise ValueError("fresh projected feedback drifted from evaluation evidence")
        elif self.evaluation_reuse is not None and type(
            self.feedback_projection_timing
        ) is not ReusedTiming:
            raise ValueError("reused evaluation requires reused feedback projection timing")

    @property
    def passed(self) -> bool:
        """Whether this Attempt's effective evaluator verdict was green."""

        return self.evaluation is not None and self.evaluation.passed


def _validate_attempt_reuse_chain(
    attempts: tuple[LearningAttemptEvidence, ...],
) -> None:
    if attempts[0].evaluation is None:
        raise ValueError("the first diagnostic Attempt requires a fresh evaluation")
    for previous, current in zip(attempts, attempts[1:]):
        reuse = current.evaluation_reuse
        if reuse is None:
            continue
        source_evidence_id = (
            previous.evaluation.evaluation_id
            if previous.evaluation is not None
            else previous.evaluation_reuse.evidence_id
        )
        if (
            reuse.source_attempt_number != previous.attempt_number
            or reuse.source_attempt_id != previous.attempt_id
            or reuse.source_candidate_tree_sha256
            != previous.candidate.evaluator_snapshot_tree_sha256
            or reuse.source_semantic_commitment
            != previous.candidate.semantic_commitment
            or reuse.source_evaluation_evidence_id != source_evidence_id
        ):
            raise ValueError(
                "evaluation reuse must bind the immediately preceding Attempt evidence"
            )
        if (
            previous.feedback is None
            or current.feedback is None
            or type(current.feedback_projection_timing) is not ReusedTiming
            or current.feedback.payload.partition_verdicts
            != previous.feedback.payload.partition_verdicts
            or current.feedback_projection_timing.source_evidence_id
            != previous.feedback.projection_timing.evidence_id
        ):
            raise ValueError(
                "reused feedback must bind the immediately preceding feedback evidence"
            )


@dataclass(frozen=True)
class LearningPositionResult:
    task_position: int
    verdict: LearningTaskVerdict
    attempts: tuple[LearningAttemptEvidence, ...]
    first_green_attempt: int | None
    capture: LearningCaptureEvidence | None
    capture_timing: MeasuredTiming | NotRunTiming
    close_evidence: LearningPositionCloseEvidence
    stop_reason: LearningPositionStopReason

    def __post_init__(self) -> None:
        _require_positive_integer("task_position", self.task_position)
        if type(self.verdict) is not LearningTaskVerdict:
            raise ValueError("verdict must be a LearningTaskVerdict")
        if type(self.attempts) is not tuple or not self.attempts or any(
            type(attempt) is not LearningAttemptEvidence for attempt in self.attempts
        ):
            raise ValueError("attempts must be a non-empty tuple")
        if tuple(attempt.attempt_number for attempt in self.attempts) != tuple(
            range(1, len(self.attempts) + 1)
        ):
            raise ValueError("Attempt numbers must be consecutive from 1")
        if any(attempt.task_position != self.task_position for attempt in self.attempts):
            raise ValueError("Attempt task positions drifted from position result")
        if type(self.stop_reason) is not LearningPositionStopReason:
            raise ValueError("stop_reason must be a LearningPositionStopReason")
        if type(self.close_evidence) is not LearningPositionCloseEvidence:
            raise ValueError("close_evidence must be LearningPositionCloseEvidence")
        if self.close_evidence.task_position != self.task_position:
            raise ValueError("close evidence task position drifted")
        if self.capture is not None and (
            self.close_evidence.terminal_memory_state_sha256
            != self.capture.memory_after_sha256
        ):
            raise ValueError("capture terminal memory state drifted from position close")
        session_ids = {attempt.candidate.agent_session_id for attempt in self.attempts}
        if session_ids != {self.close_evidence.agent_session_id}:
            raise ValueError("Attempt and close evidence must use one position session")
        provider_session_generations = {
            attempt.candidate.provider_session_generation
            for attempt in self.attempts
        }
        if len(provider_session_generations) != 1:
            raise ValueError(
                "position Attempts must use one provider session generation"
            )
        memory_states_at_session_start = {
            attempt.candidate.memory_state_at_session_start_sha256
            for attempt in self.attempts
        }
        if len(memory_states_at_session_start) != 1:
            raise ValueError(
                "position Attempts must use one session-start memory state"
            )
        if self.close_evidence.diagnostic_stop_lifecycle_reused:
            raise ValueError("completed position cannot claim diagnostic lifecycle reuse")
        if not self.close_evidence.continuation_safe:
            raise ValueError("sealed position result requires continuation-safe close evidence")
        if any(
            attempt.evaluation is not None
            and attempt.evaluation.infrastructure_failure
            for attempt in self.attempts
        ):
            raise ValueError(
                "completed position cannot contain evaluator infrastructure failure"
            )
        if self.verdict is LearningTaskVerdict.SOLVED:
            if (
                self.stop_reason
                is not LearningPositionStopReason.TARGET_AND_REGRESSION_PASSED
            ):
                raise ValueError("solved position stop reason must record evaluator success")
            _require_positive_integer("first_green_attempt", self.first_green_attempt)
            if self.first_green_attempt != len(self.attempts):
                raise ValueError("first green Attempt must be the final executed Attempt")
            if not self.attempts[-1].passed or any(
                attempt.passed for attempt in self.attempts[:-1]
            ):
                raise ValueError("solved position must stop at its first green Attempt")
            if self.capture is not None:
                raise ValueError("solved positions cannot run final-failure capture")
            if type(self.capture_timing) is not NotRunTiming or (
                self.capture_timing.reason_code is not NotRunReasonCode.TASK_SOLVED
            ):
                raise ValueError("solved positions require task_solved NotRunTiming")
        else:
            if len(self.attempts) != (
                CANONICAL_LEARNING_V1_POLICY.max_diagnostic_attempts_per_coding_task
            ):
                raise ValueError("unsolved position requires three diagnostic Attempts")
            if self.stop_reason not in (
                LearningPositionStopReason.MAX_DIAGNOSTIC_ATTEMPTS,
                LearningPositionStopReason.CONSECUTIVE_UNCHANGED_LIMIT,
            ):
                raise ValueError("unsolved position has an invalid diagnostic stop reason")
            if self.first_green_attempt is not None:
                raise ValueError("unsolved positions cannot have first_green_attempt")
            if any(attempt.passed for attempt in self.attempts):
                raise ValueError("unsolved positions cannot contain a green Attempt")
            if type(self.capture) is not LearningCaptureEvidence:
                raise ValueError("unsolved positions require capture evidence")
            if self.capture_timing != self.capture.timing:
                raise ValueError("capture timing drifted from capture evidence")
            final_attempt = self.attempts[-1]
            if (
                self.capture.task_position != self.task_position
                or self.capture.agent_session_id != self.close_evidence.agent_session_id
                or self.capture.source_attempt_id != final_attempt.attempt_id
                or self.capture.candidate_tree_before_sha256
                != final_attempt.candidate.evaluator_snapshot_tree_sha256
                or final_attempt.feedback is None
                or self.capture.source_feedback_id != final_attempt.feedback.feedback_id
            ):
                raise ValueError("capture evidence drifted from final failed Attempt")
        _validate_attempt_reuse_chain(self.attempts)
        cutoff = CANONICAL_LEARNING_V1_POLICY.unchanged_candidate_limit
        cutoff_reached = all(
            attempt.evaluation_reuse is not None for attempt in self.attempts[-cutoff:]
        )
        if (
            self.stop_reason
            is LearningPositionStopReason.CONSECUTIVE_UNCHANGED_LIMIT
            and not cutoff_reached
        ):
            raise ValueError("unchanged stop reason requires the exact reuse cutoff")
        if (
            self.stop_reason is LearningPositionStopReason.MAX_DIAGNOSTIC_ATTEMPTS
            and cutoff_reached
        ):
            raise ValueError("max-attempt stop cannot conceal the unchanged reuse cutoff")

    @property
    def provider_session_generation(self) -> int:
        return self.attempts[0].candidate.provider_session_generation

    @property
    def memory_state_at_session_start_sha256(self) -> str | None:
        return self.attempts[0].candidate.memory_state_at_session_start_sha256


@dataclass(frozen=True)
class _UnsealedPositionResult:
    task_position: int
    verdict: LearningTaskVerdict
    attempts: tuple[LearningAttemptEvidence, ...]
    first_green_attempt: int | None
    capture: LearningCaptureEvidence | None
    capture_timing: MeasuredTiming | NotRunTiming
    stop_reason: LearningPositionStopReason


@dataclass(frozen=True)
class LearningDiagnosticStopIdentity:
    """Harness-owned identity of the in-flight Attempt stopped by supervision."""

    attempt_id: str
    task_position: int
    attempt_number: int
    agent_session_id: str
    provider_session_generation: int
    memory_state_at_session_start_sha256: str | None

    def __post_init__(self) -> None:
        validate_stable_identifier("attempt_id", self.attempt_id)
        validate_stable_identifier("agent_session_id", self.agent_session_id)
        _require_positive_integer("task_position", self.task_position)
        _require_positive_integer("attempt_number", self.attempt_number)
        _require_positive_integer(
            "provider_session_generation",
            self.provider_session_generation,
        )
        if self.memory_state_at_session_start_sha256 is not None:
            _require_sha256(
                "memory_state_at_session_start_sha256",
                self.memory_state_at_session_start_sha256,
            )


@dataclass(frozen=True)
class LearningActivePositionEvidence:
    """Trusted prefix retained when the active position cannot be sealed."""

    task_position: int
    attempts: tuple[LearningAttemptEvidence, ...]
    active_candidate: CandidateDiagnosticEvidence | None
    diagnostic_stop: AgentPhaseStopEvidence | None
    capture: LearningCaptureEvidence | None
    diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None = None
    diagnostic_stop_identity: LearningDiagnosticStopIdentity | None = None

    def __post_init__(self) -> None:
        _require_positive_integer("task_position", self.task_position)
        if type(self.attempts) is not tuple or any(
            type(attempt) is not LearningAttemptEvidence for attempt in self.attempts
        ):
            raise ValueError("partial attempts must contain LearningAttemptEvidence values")
        if tuple(attempt.attempt_number for attempt in self.attempts) != tuple(
            range(1, len(self.attempts) + 1)
        ) or any(
            attempt.task_position != self.task_position for attempt in self.attempts
        ):
            raise ValueError("partial Attempt evidence must be a consecutive position prefix")
        if self.attempts:
            _validate_attempt_reuse_chain(self.attempts)
        terminal_attempts = tuple(
            attempt
            for attempt in self.attempts
            if attempt.passed
            or (
                attempt.evaluation is not None
                and attempt.evaluation.infrastructure_failure
            )
        )
        if terminal_attempts and terminal_attempts[-1] is not self.attempts[-1]:
            raise ValueError("terminal evaluation Attempt must be final")
        if len(terminal_attempts) > 1:
            raise ValueError("terminal evaluation Attempt must be final")
        if terminal_attempts and any(
            evidence is not None
            for evidence in (
                self.active_candidate,
                self.diagnostic_stop,
                self.diagnostic_stop_lifecycle,
                self.diagnostic_stop_identity,
                self.capture,
            )
        ):
            raise ValueError("terminal evaluation cannot have follow-on work")
        if self.active_candidate is not None:
            if type(self.active_candidate) is not CandidateDiagnosticEvidence:
                raise ValueError(
                    "active_candidate must be CandidateDiagnosticEvidence or None"
                )
            if (
                self.active_candidate.task_position != self.task_position
                or self.active_candidate.attempt_number != len(self.attempts) + 1
            ):
                raise ValueError("active candidate must immediately follow sealed Attempts")
        if self.diagnostic_stop is not None and type(
            self.diagnostic_stop
        ) is not AgentPhaseStopEvidence:
            raise ValueError("diagnostic_stop must be AgentPhaseStopEvidence or None")
        if self.diagnostic_stop_lifecycle is not None and type(
            self.diagnostic_stop_lifecycle
        ) is not DiagnosticStopLifecycleEvidence:
            raise ValueError(
                "diagnostic_stop_lifecycle must be DiagnosticStopLifecycleEvidence or None"
            )
        if self.diagnostic_stop_identity is not None and type(
            self.diagnostic_stop_identity
        ) is not LearningDiagnosticStopIdentity:
            raise ValueError(
                "diagnostic_stop_identity must be LearningDiagnosticStopIdentity or None"
            )
        stop_parts_present = (
            self.diagnostic_stop is not None,
            self.diagnostic_stop_lifecycle is not None,
            self.diagnostic_stop_identity is not None,
        )
        if any(stop_parts_present) and not all(stop_parts_present):
            raise ValueError(
                "diagnostic stop, lifecycle, and identity evidence must coexist"
            )
        if (
            self.diagnostic_stop_lifecycle is not None
            and self.diagnostic_stop_identity is not None
            and self.diagnostic_stop_lifecycle.evidence_id
            != (
                "diagnostic-stop-lifecycle:"
                f"{self.diagnostic_stop_identity.attempt_id}"
            )
        ):
            raise ValueError(
                "diagnostic stop lifecycle is not bound to the canonical stop lifecycle id"
            )
        if self.diagnostic_stop is not None and self.active_candidate is not None:
            raise ValueError("a stopped diagnostic cannot seal a late candidate")
        if self.diagnostic_stop_identity is not None and (
            self.diagnostic_stop_identity.task_position != self.task_position
            or self.diagnostic_stop_identity.attempt_number != len(self.attempts) + 1
            or self.diagnostic_stop_identity.attempt_number
            > CANONICAL_LEARNING_V1_POLICY.max_diagnostic_attempts_per_coding_task
        ):
            raise ValueError(
                "diagnostic stop identity must immediately follow sealed Attempts"
            )
        if (
            self.diagnostic_stop is not None
            and self.diagnostic_stop_lifecycle is not None
            and (
                self.diagnostic_stop_lifecycle.aggregate_started_monotonic
                < self.diagnostic_stop.stopped_monotonic
                or self.diagnostic_stop_lifecycle.steps[0].started_monotonic
                < self.diagnostic_stop.stopped_monotonic
            )
        ):
            raise ValueError("diagnostic cleanup cannot start before the stop decision")
        if self.capture is not None:
            if type(self.capture) is not LearningCaptureEvidence or not self.attempts:
                raise ValueError("partial capture requires typed failed Attempt evidence")
            final_attempt = self.attempts[-1]
            if (
                self.capture.task_position != self.task_position
                or self.capture.source_attempt_id != final_attempt.attempt_id
                or self.capture.candidate_tree_before_sha256
                != final_attempt.candidate.evaluator_snapshot_tree_sha256
                or final_attempt.feedback is None
                or self.capture.source_feedback_id != final_attempt.feedback.feedback_id
            ):
                raise ValueError("partial capture drifted from final failed Attempt")
        if self.active_candidate is not None and self.capture is not None:
            raise ValueError("partial evidence cannot be in diagnostic and capture phases at once")
        if self.diagnostic_stop is not None and self.capture is not None:
            raise ValueError("partial evidence cannot be in stop and capture phases at once")
        candidate_evidence = tuple(
            attempt.candidate for attempt in self.attempts
        ) + (
            (self.active_candidate,) if self.active_candidate is not None else ()
        )
        agent_session_ids = {
            candidate.agent_session_id for candidate in candidate_evidence
        }
        if self.capture is not None:
            agent_session_ids.add(self.capture.agent_session_id)
        if self.diagnostic_stop_identity is not None:
            agent_session_ids.add(self.diagnostic_stop_identity.agent_session_id)
        if len(agent_session_ids) > 1:
            raise ValueError(
                "partial position evidence must use a single Agent session"
            )
        provider_session_generations = {
            candidate.provider_session_generation for candidate in candidate_evidence
        }
        memory_states_at_session_start = {
            candidate.memory_state_at_session_start_sha256
            for candidate in candidate_evidence
        }
        if self.diagnostic_stop_identity is not None:
            provider_session_generations.add(
                self.diagnostic_stop_identity.provider_session_generation
            )
            memory_states_at_session_start.add(
                self.diagnostic_stop_identity.memory_state_at_session_start_sha256
            )
        if len(provider_session_generations) > 1:
            raise ValueError(
                "partial position evidence must use one provider session generation"
            )
        if len(memory_states_at_session_start) > 1:
            raise ValueError(
                "partial position evidence must use one session-start memory state"
            )

    @property
    def agent_session_id(self) -> str | None:
        """Return the single bound position session, if a session produced evidence."""

        if self.attempts:
            return self.attempts[0].candidate.agent_session_id
        if self.active_candidate is not None:
            return self.active_candidate.agent_session_id
        if self.capture is not None:
            return self.capture.agent_session_id
        if self.diagnostic_stop_identity is not None:
            return self.diagnostic_stop_identity.agent_session_id
        return None

    @property
    def provider_session_generation(self) -> int | None:
        if self.attempts:
            return self.attempts[0].candidate.provider_session_generation
        if self.active_candidate is not None:
            return self.active_candidate.provider_session_generation
        if self.diagnostic_stop_identity is not None:
            return self.diagnostic_stop_identity.provider_session_generation
        return None

    @property
    def memory_state_at_session_start_sha256(self) -> str | None:
        if self.attempts:
            return self.attempts[0].candidate.memory_state_at_session_start_sha256
        if self.active_candidate is not None:
            return self.active_candidate.memory_state_at_session_start_sha256
        if self.diagnostic_stop_identity is not None:
            return self.diagnostic_stop_identity.memory_state_at_session_start_sha256
        return None


@dataclass(frozen=True)
class LearningSignalTrace:
    source_feedback_id: str
    capture_id: str
    source_task_position: int
    observed_task_position: int | None
    recalled_at_next_position: LearningSignalObservation
    applied_at_next_position: LearningSignalObservation
    observation_timing_evidence_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("source_feedback_id", "capture_id"):
            validate_stable_identifier(name, getattr(self, name))
        _require_positive_integer("source_task_position", self.source_task_position)
        if self.observed_task_position is not None:
            _require_positive_integer(
                "observed_task_position",
                self.observed_task_position,
            )
            if self.observed_task_position != self.source_task_position + 1:
                raise ValueError("learning reuse must be measured at position N+1")
        for name in (
            "recalled_at_next_position",
            "applied_at_next_position",
        ):
            if type(getattr(self, name)) is not LearningSignalObservation:
                raise ValueError(f"{name} must be a LearningSignalObservation")
        if (
            self.applied_at_next_position is LearningSignalObservation.OBSERVED
            and self.recalled_at_next_position is not LearningSignalObservation.OBSERVED
        ):
            raise ValueError("applied learning requires observed recall")
        if self.observed_task_position is None and (
            self.recalled_at_next_position is not LearningSignalObservation.UNKNOWN
            or self.applied_at_next_position is not LearningSignalObservation.UNKNOWN
        ):
            raise ValueError(
                "learning reuse cannot be observed without position N+1"
            )
        if type(self.observation_timing_evidence_ids) is not tuple:
            raise ValueError("observation_timing_evidence_ids must be a tuple")
        for evidence_id in self.observation_timing_evidence_ids:
            validate_stable_identifier("observation_timing_evidence_id", evidence_id)
        if len(self.observation_timing_evidence_ids) != len(
            set(self.observation_timing_evidence_ids)
        ):
            raise ValueError("observation timing evidence ids must be unique")
        if (self.observed_task_position is None) == bool(
            self.observation_timing_evidence_ids
        ):
            raise ValueError(
                "N+1 observation timing evidence must exactly match observation coverage"
            )


def _validate_completed_position_continuity(
    positions: tuple[LearningPositionResult, ...],
) -> tuple[set[str], set[int], str | None]:
    """Validate fresh position sessions and return the durable prefix context."""

    agent_session_ids: set[str] = set()
    provider_session_generations: set[int] = set()
    expected_memory_state_sha256: str | None = None
    for position in positions:
        session_id = position.close_evidence.agent_session_id
        if session_id in agent_session_ids:
            raise ValueError("each position requires a fresh Agent session")
        generation = position.provider_session_generation
        if generation in provider_session_generations:
            raise ValueError(
                "each position requires a fresh provider session generation"
            )
        if (
            position.memory_state_at_session_start_sha256
            != expected_memory_state_sha256
        ):
            raise ValueError("position durable memory continuity drifted")
        agent_session_ids.add(session_id)
        provider_session_generations.add(generation)
        expected_memory_state_sha256 = (
            position.close_evidence.terminal_memory_state_sha256
        )
    return (
        agent_session_ids,
        provider_session_generations,
        expected_memory_state_sha256,
    )


def _validate_close_evidence_registry(
    positions: tuple[LearningPositionResult, ...],
    *,
    active_close: LearningPositionCloseEvidence | None = None,
) -> None:
    """Reject reuse of any lifecycle proof identity across position sessions."""

    seen_evidence_ids: set[str] = set()
    closes = tuple(position.close_evidence for position in positions) + (
        (active_close,) if active_close is not None else ()
    )
    for close in closes:
        close_ids = _close_evidence_identity_ids(close)
        if len(close_ids) != len(set(close_ids)) or seen_evidence_ids.intersection(
            close_ids
        ):
            raise ValueError("close evidence identities must be globally unique")
        seen_evidence_ids.update(close_ids)


def _validate_ordered_capture_registry(
    positions: tuple[LearningPositionResult, ...],
    *,
    active_position: LearningActivePositionEvidence | None = None,
) -> tuple[str, ...]:
    """Reconstruct the closed, ordered set of captures available to candidates."""

    available_capture_ids: list[str] = []
    seen_capture_ids: set[str] = set()
    seen_lease_ids: set[str] = set()
    seen_enforcement_ids: set[str] = set()

    def validate_candidates(
        candidates: tuple[CandidateDiagnosticEvidence, ...],
    ) -> None:
        available_set = set(available_capture_ids)
        for candidate in candidates:
            for field_name in ("recalled_capture_ids", "applied_capture_ids"):
                references = getattr(candidate, field_name)
                if not set(references).issubset(available_set):
                    raise ValueError(
                        "candidate capture references must come from available prior "
                        "memory-written captures"
                    )
                canonical_order = tuple(
                    capture_id
                    for capture_id in available_capture_ids
                    if capture_id in references
                )
                if references != canonical_order:
                    raise ValueError(
                        "candidate capture references must follow available registry order"
                    )

    def register_capture(capture: LearningCaptureEvidence) -> None:
        if (
            capture.capture_id in seen_capture_ids
            or capture.read_only_workspace_lease_id in seen_lease_ids
            or capture.read_only_workspace_enforcement_evidence_id
            in seen_enforcement_ids
        ):
            raise ValueError("capture identities must be globally unique")
        seen_capture_ids.add(capture.capture_id)
        seen_lease_ids.add(capture.read_only_workspace_lease_id)
        seen_enforcement_ids.add(
            capture.read_only_workspace_enforcement_evidence_id
        )

    for position in positions:
        validate_candidates(
            tuple(attempt.candidate for attempt in position.attempts)
        )
        if position.capture is not None:
            register_capture(position.capture)
            if position.capture.memory_write_observed:
                available_capture_ids.append(position.capture.capture_id)

    if active_position is not None:
        active_candidates = tuple(
            attempt.candidate for attempt in active_position.attempts
        ) + (
            (active_position.active_candidate,)
            if active_position.active_candidate is not None
            else ()
        )
        validate_candidates(active_candidates)
        if active_position.capture is not None:
            register_capture(active_position.capture)

    return tuple(available_capture_ids)


@dataclass(frozen=True)
class LearningSequenceFinished:
    run_id: str
    run_plan_sha256: str
    positions: tuple[LearningPositionResult, ...]
    learning_traces: tuple[LearningSignalTrace, ...]
    protocol_complete: bool = True
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        validate_stable_identifier("run_id", self.run_id)
        _require_sha256("run_plan_sha256", self.run_plan_sha256)
        if type(self.positions) is not tuple or not self.positions or any(
            type(position) is not LearningPositionResult for position in self.positions
        ):
            raise ValueError("positions must be a non-empty tuple")
        if tuple(position.task_position for position in self.positions) != tuple(
            range(1, len(self.positions) + 1)
        ):
            raise ValueError("learning positions must be complete and consecutive")
        _validate_completed_position_continuity(self.positions)
        _validate_close_evidence_registry(self.positions)
        _validate_ordered_capture_registry(self.positions)
        if self.protocol_complete is not True:
            raise ValueError("finished learning sequence must be protocol-complete")
        if self.formal_score_allowed is not False:
            raise ValueError(
                "protocol completion alone cannot authorize formal scoring"
            )
        if type(self.learning_traces) is not tuple or any(
            type(trace) is not LearningSignalTrace for trace in self.learning_traces
        ):
            raise ValueError("learning_traces must contain LearningSignalTrace values")
        expected_capture_bindings = tuple(
            (
                position.capture.capture_id,
                position.capture.source_feedback_id,
                position.task_position,
            )
            for position in self.positions
            if position.capture is not None and position.capture.memory_write_observed
        )
        trace_bindings = tuple(
            (
                trace.capture_id,
                trace.source_feedback_id,
                trace.source_task_position,
            )
            for trace in self.learning_traces
        )
        if trace_bindings != expected_capture_bindings:
            raise ValueError("learning traces must exactly cover captured failure signals")
        if self.learning_traces != _derive_learning_signal_traces(self.positions):
            raise ValueError(
                "learning traces must be derived from position N+1 candidates"
            )


@dataclass(frozen=True)
class LearningSequencePartial:
    run_id: str
    run_plan_sha256: str
    completed_positions: tuple[LearningPositionResult, ...]
    active_task_position: int
    failure_code: LearningPartialReason
    close_evidence: LearningPositionCloseEvidence | None
    active_position_evidence: LearningActivePositionEvidence
    protocol_complete: bool = False
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        validate_stable_identifier("run_id", self.run_id)
        _require_sha256("run_plan_sha256", self.run_plan_sha256)
        if type(self.completed_positions) is not tuple:
            raise ValueError("completed_positions must be a tuple")
        if any(
            type(position) is not LearningPositionResult
            for position in self.completed_positions
        ) or tuple(
            position.task_position for position in self.completed_positions
        ) != tuple(range(1, len(self.completed_positions) + 1)):
            raise ValueError("completed_positions must be a consecutive sealed prefix")
        _require_positive_integer("active_task_position", self.active_task_position)
        if self.active_task_position != len(self.completed_positions) + 1:
            raise ValueError("active_task_position must follow the completed prefix")
        if type(self.failure_code) is not LearningPartialReason:
            raise ValueError("failure_code must be a LearningPartialReason")
        if self.close_evidence is not None and type(
            self.close_evidence
        ) is not LearningPositionCloseEvidence:
            raise ValueError("close_evidence must be LearningPositionCloseEvidence or None")
        if type(self.active_position_evidence) is not LearningActivePositionEvidence:
            raise ValueError(
                "active_position_evidence must be LearningActivePositionEvidence"
            )
        if self.active_position_evidence.task_position != self.active_task_position:
            raise ValueError("active partial evidence task position drifted")
        active = self.active_position_evidence
        stop_present = any(
            evidence is not None
            for evidence in (
                active.diagnostic_stop,
                active.diagnostic_stop_lifecycle,
                active.diagnostic_stop_identity,
            )
        )
        work_present = bool(
            active.attempts
            or active.active_candidate is not None
            or active.capture is not None
            or stop_present
        )
        if (
            active.capture is not None
            and self.failure_code is not LearningPartialReason.POSITION_CLOSE_UNPROVEN
        ):
            raise ValueError("completed capture evidence requires close failure")
        if (
            self.failure_code is LearningPartialReason.POSITION_OPEN_FAILED
            and work_present
        ):
            raise ValueError("position-open failure cannot contain work evidence")
        if (
            self.failure_code is LearningPartialReason.CANDIDATE_LINEAGE_INVALID
            and (active.capture is not None or stop_present)
        ):
            raise ValueError("candidate-lineage failure cannot contain capture or stop evidence")
        if self.failure_code is LearningPartialReason.CAPTURE_EVIDENCE_INVALID:
            attempts = active.attempts
            if (
                active.capture is not None
                or active.active_candidate is not None
                or stop_present
                or len(attempts)
                != CANONICAL_LEARNING_V1_POLICY.max_diagnostic_attempts_per_coding_task
                or any(
                    attempt.passed
                    or attempt.feedback is None
                    or (
                        attempt.evaluation is not None
                        and attempt.evaluation.infrastructure_failure
                    )
                    for attempt in attempts
                )
            ):
                raise ValueError(
                    "capture failure requires a complete failed Attempt prefix"
                )
        (
            prior_agent_session_ids,
            prior_provider_session_generations,
            expected_memory_state_sha256,
        ) = _validate_completed_position_continuity(self.completed_positions)
        _validate_close_evidence_registry(
            self.completed_positions,
            active_close=self.close_evidence,
        )
        _validate_ordered_capture_registry(
            self.completed_positions,
            active_position=self.active_position_evidence,
        )
        if self.close_evidence is not None and (
            self.close_evidence.task_position != self.active_task_position
        ):
            raise ValueError("partial close evidence task position drifted")
        if (
            self.close_evidence is not None
            and self.active_position_evidence.capture is not None
            and self.close_evidence.terminal_memory_state_sha256
            != self.active_position_evidence.capture.memory_after_sha256
        ):
            raise ValueError("partial capture terminal memory state drifted from close")
        active_agent_session_id = self.active_position_evidence.agent_session_id
        close_agent_session_id = (
            None
            if self.close_evidence is None
            else self.close_evidence.agent_session_id
        )
        observed_active_session_id = active_agent_session_id or close_agent_session_id
        if observed_active_session_id in prior_agent_session_ids:
            raise ValueError("active position requires a fresh Agent session")
        active_provider_session_generation = (
            self.active_position_evidence.provider_session_generation
        )
        if (
            active_provider_session_generation is not None
            and active_provider_session_generation
            in prior_provider_session_generations
        ):
            raise ValueError(
                "active position requires a fresh provider session generation"
            )
        if (
            active_agent_session_id is not None
            and self.active_position_evidence.memory_state_at_session_start_sha256
            != expected_memory_state_sha256
        ):
            raise ValueError("active position durable memory continuity drifted")
        if (
            self.close_evidence is not None
            and active_agent_session_id is not None
            and self.close_evidence.agent_session_id != active_agent_session_id
        ):
            raise ValueError("partial evidence drifted from the close session")
        stop_lifecycle = (
            self.active_position_evidence.diagnostic_stop_lifecycle
        )
        if self.close_evidence is not None:
            if self.close_evidence.diagnostic_stop_lifecycle_reused is not (
                stop_lifecycle is not None
            ):
                raise ValueError("partial close drifted from diagnostic lifecycle reuse")
            if stop_lifecycle is not None and (
                type(self.close_evidence.agent_phase_close_timing)
                is not ReusedTiming
                or self.close_evidence.agent_phase_close_timing.source_evidence_id
                != stop_lifecycle.evidence_id
            ):
                raise ValueError("partial close did not reuse the exact stop lifecycle")
            if stop_lifecycle is not None and _agent_close_facts(
                self.close_evidence
            ) != _agent_close_facts_from_lifecycle(stop_lifecycle):
                raise ValueError(
                    "partial close facts drifted from diagnostic stop lifecycle"
                )
        exact_blocked_close = (
            self.close_evidence is not None
            and stop_lifecycle is not None
            and not stop_lifecycle.completed
            and self.close_evidence.remaining_close_safe
            and _agent_close_facts(self.close_evidence)
            == _agent_close_facts_from_lifecycle(stop_lifecycle)
        )
        if exact_blocked_close and (
            self.failure_code is not LearningPartialReason.DIAGNOSTIC_STOP_BLOCKED
        ):
            raise ValueError(
                "exact blocked diagnostic lifecycle requires diagnostic-stop-blocked reason"
            )
        if (
            self.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN
            and self.close_evidence is not None
            and self.close_evidence.continuation_safe
        ):
            raise ValueError(
                "close-unproven reason requires unproven close evidence"
            )
        if (
            self.close_evidence is not None
            and not self.close_evidence.continuation_safe
            and self.failure_code is not LearningPartialReason.POSITION_CLOSE_UNPROVEN
            and not exact_blocked_close
        ):
            raise ValueError("unsafe close requires close-unproven reason")
        stop_identity = self.active_position_evidence.diagnostic_stop_identity
        if stop_identity is not None:
            expected_attempt_id = (
                f"{self.run_id}:task-{self.active_task_position}:"
                f"attempt-{len(self.active_position_evidence.attempts) + 1}"
            )
            if stop_identity.attempt_id != expected_attempt_id:
                raise ValueError("diagnostic stop identity is not the canonical stopped Attempt")
            if (
                self.close_evidence is not None
                and stop_identity.agent_session_id
                != self.close_evidence.agent_session_id
            ):
                raise ValueError("diagnostic stop identity drifted from the close session")
            if self.failure_code not in (
                LearningPartialReason.DIAGNOSTIC_LIVENESS_STOPPED,
                LearningPartialReason.DIAGNOSTIC_STOP_BLOCKED,
                LearningPartialReason.POSITION_CLOSE_UNPROVEN,
            ):
                raise ValueError("failure reason cannot conceal diagnostic stop evidence")
        attempts = self.active_position_evidence.attempts
        final_attempt = attempts[-1] if attempts else None
        final_infrastructure_failure = (
            final_attempt is not None
            and final_attempt.evaluation is not None
            and final_attempt.evaluation.infrastructure_failure
        )
        final_passed = final_attempt is not None and final_attempt.passed
        if final_infrastructure_failure and self.failure_code not in (
            LearningPartialReason.EVALUATION_INFRASTRUCTURE_FAILURE,
            LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        ):
            raise ValueError(
                "partial failure reason must bind terminal infrastructure failure"
            )
        if final_passed and (
            self.failure_code is not LearningPartialReason.POSITION_CLOSE_UNPROVEN
        ):
            raise ValueError("passing terminal Attempt requires close failure")
        if (
            self.failure_code
            is LearningPartialReason.EVALUATION_INFRASTRUCTURE_FAILURE
            and not final_infrastructure_failure
        ):
            raise ValueError(
                "evaluation infrastructure failure requires a terminal infrastructure failure"
            )
        if (
            self.close_evidence is None
            and work_present
            and self.failure_code is not LearningPartialReason.POSITION_CLOSE_UNPROVEN
        ):
            raise ValueError("started position work requires close evidence or close failure")
        if self.protocol_complete is not False:
            raise ValueError("partial learning sequence cannot be protocol-complete")
        if self.formal_score_allowed is not False:
            raise ValueError("partial learning sequence cannot allow formal scoring")
        if self.failure_code is LearningPartialReason.DIAGNOSTIC_LIVENESS_STOPPED:
            lifecycle = self.active_position_evidence.diagnostic_stop_lifecycle
            if (
                self.active_position_evidence.diagnostic_stop is None
                or lifecycle is None
                or not lifecycle.completed
            ):
                raise ValueError(
                    "diagnostic liveness stop requires a completed stop lifecycle"
                )
        if self.failure_code is LearningPartialReason.DIAGNOSTIC_STOP_BLOCKED:
            lifecycle = self.active_position_evidence.diagnostic_stop_lifecycle
            if (
                self.active_position_evidence.diagnostic_stop is None
                or lifecycle is None
                or lifecycle.completed
            ):
                raise ValueError(
                    "blocked diagnostic stop requires an unproven stop lifecycle"
                )


LearningSequenceResult: TypeAlias = LearningSequenceFinished | LearningSequencePartial


@dataclass(frozen=True)
class LearningSequenceMetrics:
    run_id: str
    scenario_id: str
    coding_agent_id: str
    variant_id: str
    mechanism_id: str
    completed_position_count: int
    solved_position_count: int
    unsolved_position_count: int
    infrastructure_failure_count: int
    capture_attempt_count: int
    memory_written_count: int
    captured_signal_count: int
    recalled_at_next_position_count: int
    applied_at_next_position_count: int
    formal_score_allowed: bool


class LearningPositionSession(Protocol):
    session_id: str
    provider_session_generation: int

    def start_diagnostic_attempt(
        self,
        request: LearningDiagnosticAttemptRequest,
    ) -> LearningDiagnosticHandle[CandidateDiagnosticEvidence]: ...

    def run_learning_capture(
        self,
        request: LearningCaptureRequest,
    ) -> LearningCaptureEvidence: ...

    def close(
        self,
        diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None = None,
    ) -> LearningPositionCloseEvidence:
        """Close once; a supplied lifecycle must be reused, never re-executed."""
        ...


class LearningPositionSessionFactory(Protocol):
    def open_position(self, request: LearningPositionOpenRequest) -> LearningPositionSession: ...


class LearningDiagnosticEvaluator(Protocol):
    def evaluate(self, candidate: CandidateDiagnosticEvidence) -> DiagnosticEvaluationEvidence: ...


class LearningEvaluationRunner:
    """Run a complete sequence while treating ordinary Unsolved as non-fatal."""

    def __init__(
        self,
        *,
        protocol_manifest: LearningProtocolManifest,
        run_id: str,
        session_factory: LearningPositionSessionFactory,
        evaluator: LearningDiagnosticEvaluator,
        diagnostic_supervisor: LearningDiagnosticSupervisor | None = None,
    ) -> None:
        if type(protocol_manifest) is not LearningProtocolManifest:
            raise ValueError("protocol_manifest must be a LearningProtocolManifest")
        validate_stable_identifier("run_id", run_id)
        matching_runs = tuple(
            run for run in protocol_manifest.runs if run.run_id == run_id
        )
        if len(matching_runs) != 1:
            raise ValueError("run_id must identify exactly one manifest-bound learning run")
        self._policy = protocol_manifest.learning_policy
        self._phase_deadline_policy = protocol_manifest.phase_deadline_policy
        self._diagnostic_control_step_timeout_seconds = (
            protocol_manifest.diagnostic_control_step_timeout_seconds
        )
        self._run_plan = matching_runs[0]
        self._run_plan_sha256 = learning_run_plan_sha256(self._run_plan)
        self._session_factory = session_factory
        self._evaluator = evaluator
        if diagnostic_supervisor is not None and type(
            diagnostic_supervisor
        ) is not LearningDiagnosticSupervisor:
            raise ValueError(
                "diagnostic_supervisor must be a LearningDiagnosticSupervisor"
            )
        self._diagnostic_supervisor = (
            diagnostic_supervisor or LearningDiagnosticSupervisor()
        )

    def run(self) -> LearningSequenceResult:
        completed: list[LearningPositionResult] = []
        prior_capture_ids: list[str] = []
        prior_memory_state_sha256: str | None = None
        prior_session_ids: set[str] = set()
        prior_provider_session_generations: set[int] = set()
        for task_position in self._run_plan.task_positions:
            position_plan = self._run_plan.position(task_position)
            open_request = LearningPositionOpenRequest(
                run_id=self._run_plan.run_id,
                scenario_id=self._run_plan.scenario_id,
                coding_agent_id=self._run_plan.coding_agent_id,
                variant_id=self._run_plan.variant_id,
                mechanism_id=self._run_plan.mechanism_id,
                coding_task_id=position_plan.coding_task_id,
                task_position=task_position,
                prior_capture_ids=tuple(prior_capture_ids),
                prior_memory_state_sha256=prior_memory_state_sha256,
            )
            session: LearningPositionSession | None = None
            try:
                session = self._session_factory.open_position(open_request)
                validate_stable_identifier("session_id", session.session_id)
                _require_positive_integer(
                    "provider_session_generation",
                    session.provider_session_generation,
                )
                if session.session_id in prior_session_ids:
                    raise ValueError("each CodingTask position requires a fresh Agent session")
                if (
                    session.provider_session_generation
                    in prior_provider_session_generations
                ):
                    raise ValueError(
                        "each CodingTask position requires a fresh provider session generation"
                    )
                prior_session_ids.add(session.session_id)
                prior_provider_session_generations.add(
                    session.provider_session_generation
                )
            except (AttributeError, RuntimeError, TypeError, ValueError):
                close_evidence = None
                if session is not None:
                    try:
                        close_evidence = self._close_position_session(
                            session,
                            task_position,
                        )
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        pass
                failure_code = LearningPartialReason.POSITION_OPEN_FAILED
                if session is not None and (
                    close_evidence is None
                    or not close_evidence.continuation_safe
                ):
                    failure_code = LearningPartialReason.POSITION_CLOSE_UNPROVEN
                return LearningSequencePartial(
                    run_id=self._run_plan.run_id,
                    run_plan_sha256=self._run_plan_sha256,
                    completed_positions=tuple(completed),
                    active_task_position=task_position,
                    failure_code=failure_code,
                    close_evidence=close_evidence,
                    active_position_evidence=LearningActivePositionEvidence(
                        task_position=task_position,
                        attempts=(),
                        active_candidate=None,
                        diagnostic_stop=None,
                        capture=None,
                        diagnostic_stop_lifecycle=None,
                    ),
                )

            position_result: _UnsealedPositionResult | None = None
            failure_code: LearningPartialReason | None = None
            failure_evidence = LearningActivePositionEvidence(
                task_position=task_position,
                attempts=(),
                active_candidate=None,
                diagnostic_stop=None,
                capture=None,
                diagnostic_stop_lifecycle=None,
            )
            try:
                position_result = self._run_position(
                    session,
                    task_position,
                    allowed_prior_capture_ids=open_request.prior_capture_ids,
                    expected_prior_memory_state_sha256=(
                        open_request.prior_memory_state_sha256
                    ),
                )
            except _LearningPositionFailure as error:
                failure_code = error.failure_code
                failure_evidence = LearningActivePositionEvidence(
                    task_position=task_position,
                    attempts=error.attempts,
                    active_candidate=error.active_candidate,
                    diagnostic_stop=error.diagnostic_stop,
                    capture=error.capture,
                    diagnostic_stop_lifecycle=(
                        error.diagnostic_stop_lifecycle
                    ),
                    diagnostic_stop_identity=error.diagnostic_stop_identity,
                )
            except (RuntimeError, TypeError, ValueError):
                failure_code = LearningPartialReason.LEARNING_POSITION_FAILED

            try:
                close_evidence = self._close_position_session(
                    session,
                    task_position,
                    diagnostic_stop_lifecycle=(
                        failure_evidence.diagnostic_stop_lifecycle
                    ),
                )
            except (AttributeError, RuntimeError, TypeError, ValueError):
                active_evidence = (
                    _active_position_evidence(position_result)
                    if position_result is not None
                    else failure_evidence
                )
                return LearningSequencePartial(
                    run_id=self._run_plan.run_id,
                    run_plan_sha256=self._run_plan_sha256,
                    completed_positions=tuple(completed),
                    active_task_position=task_position,
                    failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
                    close_evidence=None,
                    active_position_evidence=active_evidence,
                )

            stop_lifecycle = failure_evidence.diagnostic_stop_lifecycle
            exact_blocked_cleanup = (
                failure_code is LearningPartialReason.DIAGNOSTIC_STOP_BLOCKED
                and stop_lifecycle is not None
                and not stop_lifecycle.completed
                and close_evidence.remaining_close_safe
                and _agent_close_facts(close_evidence)
                == _agent_close_facts_from_lifecycle(stop_lifecycle)
            )
            if not close_evidence.continuation_safe and not exact_blocked_cleanup:
                active_evidence = (
                    _active_position_evidence(position_result)
                    if position_result is not None
                    else failure_evidence
                )
                return LearningSequencePartial(
                    run_id=self._run_plan.run_id,
                    run_plan_sha256=self._run_plan_sha256,
                    completed_positions=tuple(completed),
                    active_task_position=task_position,
                    failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
                    close_evidence=close_evidence,
                    active_position_evidence=active_evidence,
                )
            if failure_code is not None or position_result is None:
                return LearningSequencePartial(
                    run_id=self._run_plan.run_id,
                    run_plan_sha256=self._run_plan_sha256,
                    completed_positions=tuple(completed),
                    active_task_position=task_position,
                    failure_code=(
                        failure_code or LearningPartialReason.LEARNING_POSITION_FAILED
                    ),
                    close_evidence=close_evidence,
                    active_position_evidence=failure_evidence,
                )

            sealed_result = LearningPositionResult(
                task_position=position_result.task_position,
                verdict=position_result.verdict,
                attempts=position_result.attempts,
                first_green_attempt=position_result.first_green_attempt,
                capture=position_result.capture,
                capture_timing=position_result.capture_timing,
                close_evidence=close_evidence,
                stop_reason=position_result.stop_reason,
            )
            completed.append(sealed_result)
            if sealed_result.capture is not None:
                if sealed_result.capture.memory_write_observed:
                    prior_capture_ids.append(sealed_result.capture.capture_id)
            prior_memory_state_sha256 = (
                sealed_result.close_evidence.terminal_memory_state_sha256
            )

        finished_positions = tuple(completed)
        return LearningSequenceFinished(
            self._run_plan.run_id,
            self._run_plan_sha256,
            finished_positions,
            _derive_learning_signal_traces(finished_positions),
        )

    def _close_position_session(
        self,
        session: LearningPositionSession,
        task_position: int,
        *,
        diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None = None,
    ) -> LearningPositionCloseEvidence:
        """Close an allocated session and validate its bounded lifecycle evidence."""

        close_evidence = (
            session.close()
            if diagnostic_stop_lifecycle is None
            else session.close(diagnostic_stop_lifecycle)
        )
        if type(close_evidence) is not LearningPositionCloseEvidence:
            raise ValueError("position close returned an untyped evidence value")
        if close_evidence.diagnostic_stop_lifecycle_reused is not (
            diagnostic_stop_lifecycle is not None
        ):
            raise ValueError("position close drifted from diagnostic lifecycle reuse")
        if diagnostic_stop_lifecycle is not None and (
            type(close_evidence.agent_phase_close_timing) is not ReusedTiming
            or close_evidence.agent_phase_close_timing.source_evidence_id
            != diagnostic_stop_lifecycle.evidence_id
        ):
            raise ValueError("position close did not reuse the exact diagnostic lifecycle")
        if diagnostic_stop_lifecycle is not None and _agent_close_facts(
            close_evidence
        ) != _agent_close_facts_from_lifecycle(diagnostic_stop_lifecycle):
            raise ValueError(
                "position close facts drifted from diagnostic stop lifecycle"
            )
        if (
            close_evidence.task_position != task_position
            or close_evidence.agent_session_id != session.session_id
        ):
            raise ValueError("position close evidence identity drifted")
        close_timeout = sum(
            (
                self._phase_deadline_policy.finalization_timeout_seconds,
                self._phase_deadline_policy.memory_cleanup_timeout_seconds,
                self._phase_deadline_policy.environment_close_timeout_seconds,
            )
        )
        if diagnostic_stop_lifecycle is None:
            close_timeout += (
                self._phase_deadline_policy.agent_phase_close_timeout_seconds
            )
        if close_evidence.timing.duration_seconds > close_timeout:
            raise ValueError("position close timing exceeds manifest lifecycle deadlines")
        phase_deadlines = (
            (
                close_evidence.finalization_timing,
                self._phase_deadline_policy.finalization_timeout_seconds,
            ),
            (
                close_evidence.memory_cleanup_timing,
                self._phase_deadline_policy.memory_cleanup_timeout_seconds,
            ),
            (
                close_evidence.environment_close_timing,
                self._phase_deadline_policy.environment_close_timeout_seconds,
            ),
        )
        if diagnostic_stop_lifecycle is None:
            phase_deadlines = (
                (
                    close_evidence.agent_phase_close_timing,
                    self._phase_deadline_policy.agent_phase_close_timeout_seconds,
                ),
                *phase_deadlines,
            )
        if any(
            timing.duration_seconds > deadline for timing, deadline in phase_deadlines
        ):
            raise ValueError(
                "position lifecycle phase timing exceeds its manifest deadline"
            )
        return close_evidence

    def _run_position(
        self,
        session: LearningPositionSession,
        task_position: int,
        *,
        allowed_prior_capture_ids: tuple[str, ...],
        expected_prior_memory_state_sha256: str | None,
    ) -> _UnsealedPositionResult:
        attempts: list[LearningAttemptEvidence] = []
        input_feedback: LearningPublishedFeedback | None = None
        prior_state: PriorEvaluationState | None = None
        prior_effective_evaluation: DiagnosticEvaluationEvidence | None = None
        unchanged_streak = 0
        stop_reason = LearningPositionStopReason.MAX_DIAGNOSTIC_ATTEMPTS
        continuation = AttemptContinuationController(
            consecutive_unchanged_cutoff=self._policy.unchanged_candidate_limit
        )

        for attempt_number in range(
            1,
            self._policy.max_diagnostic_attempts_per_coding_task + 1,
        ):
            attempt_id = (
                f"{self._run_plan.run_id}:task-{task_position}:attempt-{attempt_number}"
            )
            try:
                request = LearningDiagnosticAttemptRequest(
                    attempt_id=attempt_id,
                    task_position=task_position,
                    attempt_number=attempt_number,
                    input_feedback=input_feedback,
                    phase_policy=self._policy.diagnostic,
                )
                handle = session.start_diagnostic_attempt(request)
                no_progress_timeout = self._policy.diagnostic.no_progress_timeout_seconds
                if no_progress_timeout is None:  # pragma: no cover - policy invariant
                    raise ValueError("diagnostic policy lacks a no-progress timeout")
                supervision = self._diagnostic_supervisor.supervise(
                    handle,
                    absolute_timeout_seconds=(
                        self._policy.diagnostic.absolute_timeout_seconds
                    ),
                    no_progress_timeout_seconds=no_progress_timeout,
                    control_operation_timeout_seconds=(
                        self._diagnostic_control_step_timeout_seconds
                    ),
                    stop_lifecycle_evidence_id=(
                        f"diagnostic-stop-lifecycle:{attempt_id}"
                    ),
                )
                if type(supervision) is DiagnosticStopped:
                    raise _DiagnosticLivenessStopped(
                        attempts=tuple(attempts),
                        diagnostic_stop=supervision.stop_evidence,
                        diagnostic_stop_lifecycle=supervision.lifecycle,
                        diagnostic_stop_identity=LearningDiagnosticStopIdentity(
                            attempt_id=attempt_id,
                            task_position=task_position,
                            attempt_number=attempt_number,
                            agent_session_id=session.session_id,
                            provider_session_generation=(
                                session.provider_session_generation
                            ),
                            memory_state_at_session_start_sha256=(
                                expected_prior_memory_state_sha256
                            ),
                        ),
                    )
                if type(supervision) is DiagnosticStopBlocked:
                    raise _DiagnosticStopBlocked(
                        attempts=tuple(attempts),
                        diagnostic_stop=supervision.stop_evidence,
                        diagnostic_stop_lifecycle=supervision.lifecycle,
                        diagnostic_stop_identity=LearningDiagnosticStopIdentity(
                            attempt_id=attempt_id,
                            task_position=task_position,
                            attempt_number=attempt_number,
                            agent_session_id=session.session_id,
                            provider_session_generation=(
                                session.provider_session_generation
                            ),
                            memory_state_at_session_start_sha256=(
                                expected_prior_memory_state_sha256
                            ),
                        ),
                    )
                if type(supervision) is not CandidateCompleted:
                    raise ValueError("diagnostic supervisor returned an unknown result")
                candidate = replace(
                    supervision.candidate,
                    timing=MeasuredTiming(
                        evidence_id=f"diagnostic-supervisor:{attempt_id}",
                        clock_domain_id=supervision.clock_domain_id,
                        started_monotonic=supervision.started_monotonic,
                        ended_monotonic=supervision.completed_monotonic,
                        duration_seconds=(
                            supervision.completed_monotonic
                            - supervision.started_monotonic
                        ),
                    ),
                    trusted_progress_events=supervision.trusted_progress_events,
                )
                self._validate_candidate(
                    candidate,
                    session_id=session.session_id,
                    task_position=task_position,
                    attempt_number=attempt_number,
                    attempt_id=attempt_id,
                    allowed_prior_capture_ids=allowed_prior_capture_ids,
                    expected_provider_session_generation=(
                        session.provider_session_generation
                    ),
                    expected_prior_memory_state_sha256=(
                        expected_prior_memory_state_sha256
                    ),
                )
            except _LearningPositionFailure:
                raise
            except (RuntimeError, TypeError, ValueError) as error:
                raise _CandidateLineageInvalid(attempts=tuple(attempts)) from error

            evaluation: DiagnosticEvaluationEvidence | None = None
            reuse: EvaluationReuseEvidence | None = None
            try:
                decision = continuation.decide(
                    current=AttemptCandidateState(
                        coding_task_id=self._run_plan.position(task_position).coding_task_id,
                        task_position=task_position,
                        attempt_number=attempt_number,
                        attempt_id=attempt_id,
                        delta_base_tree_sha256=candidate.delta_base_tree_sha256,
                        evaluator_snapshot_tree_sha256=(
                            candidate.evaluator_snapshot_tree_sha256
                        ),
                        semantic_commitment=candidate.semantic_commitment,
                    ),
                    previous=prior_state,
                    previous_consecutive_unchanged=unchanged_streak,
                )
            except ValueError as error:
                raise _CandidateLineageInvalid(
                    attempts=tuple(attempts),
                    active_candidate=candidate,
                ) from error

            if type(decision) is EvaluateFresh:
                unchanged_streak = decision.consecutive_unchanged_candidates
                try:
                    evaluation = self._evaluator.evaluate(candidate)
                    self._validate_evaluation(evaluation, candidate)
                except (RuntimeError, TypeError, ValueError) as error:
                    raise _LearningPositionFailure(
                        attempts=tuple(attempts),
                        active_candidate=candidate,
                    ) from error
                if evaluation.infrastructure_failure:
                    infrastructure_attempt = LearningAttemptEvidence(
                        attempt_id=attempt_id,
                        task_position=task_position,
                        attempt_number=attempt_number,
                        candidate=candidate,
                        evaluation=evaluation,
                        evaluation_reuse=None,
                        feedback=None,
                        feedback_projection_timing=(
                            evaluation.feedback_projection_timing
                        ),
                    )
                    raise _EvaluationInfrastructureFailure(
                        attempts=(*attempts, infrastructure_attempt)
                    )
                effective_evaluation = evaluation
                evaluation_evidence_id = evaluation.evaluation_id
            elif type(decision) in (ReusePriorEvaluation, StopForConsecutiveUnchanged):
                if prior_effective_evaluation is None:
                    raise _CandidateLineageInvalid(
                        attempts=tuple(attempts),
                        active_candidate=candidate,
                    )
                reuse = decision.reuse_evidence
                unchanged_streak = decision.consecutive_unchanged_candidates
                effective_evaluation = prior_effective_evaluation
                evaluation_evidence_id = reuse.evidence_id
            else:  # pragma: no cover - closed typed union defense
                raise _CandidateLineageInvalid(
                    attempts=tuple(attempts),
                    active_candidate=candidate,
                )

            feedback = None
            feedback_projection_timing: TimingEvidence
            if not effective_evaluation.passed:
                if evaluation is not None:
                    if effective_evaluation.feedback_payload is None or type(
                        effective_evaluation.feedback_projection_timing
                    ) is not MeasuredTiming:
                        raise _LearningPositionFailure(attempts=tuple(attempts))
                    feedback_payload = effective_evaluation.feedback_payload
                    feedback_projection_timing = (
                        effective_evaluation.feedback_projection_timing
                    )
                else:
                    if input_feedback is None:
                        raise _CandidateLineageInvalid(attempts=tuple(attempts))
                    feedback_payload = StructuredDiagnosticFeedback(
                        source_attempt_id=attempt_id,
                        task_position=task_position,
                        partition_verdicts=input_feedback.payload.partition_verdicts,
                    )
                    feedback_projection_timing = ReusedTiming(
                        evidence_id=f"feedback-projection-reuse:{attempt_id}",
                        source_evidence_id=input_feedback.projection_timing.evidence_id,
                    )
                feedback = LearningPublishedFeedback(
                    feedback_id=f"feedback:{attempt_id}",
                    payload=feedback_payload,
                    projection_timing=feedback_projection_timing,
                )
            else:
                feedback_projection_timing = effective_evaluation.feedback_projection_timing

            attempts.append(
                LearningAttemptEvidence(
                    attempt_id=attempt_id,
                    task_position=task_position,
                    attempt_number=attempt_number,
                    candidate=candidate,
                    evaluation=evaluation,
                    evaluation_reuse=reuse,
                    feedback=feedback,
                    feedback_projection_timing=feedback_projection_timing,
                )
            )
            if effective_evaluation.passed:
                return _UnsealedPositionResult(
                    task_position=task_position,
                    verdict=LearningTaskVerdict.SOLVED,
                    attempts=tuple(attempts),
                    first_green_attempt=attempt_number,
                    capture=None,
                    capture_timing=NotRunTiming(
                        evidence_id=f"capture-not-run:{attempt_id}",
                        reason_code=NotRunReasonCode.TASK_SOLVED,
                    ),
                    stop_reason=(
                        LearningPositionStopReason.TARGET_AND_REGRESSION_PASSED
                    ),
                )

            prior_effective_evaluation = effective_evaluation
            prior_state = PriorEvaluationState(
                coding_task_id=self._run_plan.position(task_position).coding_task_id,
                task_position=task_position,
                attempt_number=attempt_number,
                attempt_id=attempt_id,
                evaluator_snapshot_tree_sha256=(
                    candidate.evaluator_snapshot_tree_sha256
                ),
                semantic_commitment=candidate.semantic_commitment,
                evaluation_evidence_id=evaluation_evidence_id,
                evaluation_completed=True,
                evaluation_scorable=True,
                infrastructure_failure=False,
            )
            input_feedback = feedback
            if type(decision) is StopForConsecutiveUnchanged:
                stop_reason = LearningPositionStopReason.CONSECUTIVE_UNCHANGED_LIMIT
                break

        if input_feedback is None:
            raise _LearningPositionFailure(attempts=tuple(attempts))
        final_attempt = attempts[-1]
        capture_id = f"{self._run_plan.run_id}:task-{task_position}:capture"
        try:
            read_only_workspace_lease = LearningCaptureReadOnlyWorkspaceLease(
                policy_id=LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
                lease_id=f"capture-read-only-lease:{capture_id}",
                enforcement_evidence_id=(
                    f"capture-read-only-enforcement:{capture_id}"
                ),
                capture_id=capture_id,
                task_position=task_position,
                agent_session_id=session.session_id,
                candidate_tree_sha256=(
                    final_attempt.candidate.evaluator_snapshot_tree_sha256
                ),
                candidate_write_grant_revoked=True,
                candidate_workspace_read_only=True,
            )
            capture_request = LearningCaptureRequest(
                capture_id=capture_id,
                task_position=task_position,
                source_attempt_id=final_attempt.attempt_id,
                source_feedback_id=input_feedback.feedback_id,
                feedback=input_feedback,
                phase_policy=self._policy.capture,
                read_only_workspace_lease=read_only_workspace_lease,
            )
            capture = session.run_learning_capture(capture_request)
            self._validate_capture(
                capture,
                session_id=session.session_id,
                task_position=task_position,
                capture_id=capture_id,
                source_attempt_id=final_attempt.attempt_id,
                source_feedback_id=input_feedback.feedback_id,
                expected_candidate_tree_sha256=(
                    final_attempt.candidate.evaluator_snapshot_tree_sha256
                ),
                read_only_workspace_lease=read_only_workspace_lease,
            )
        except (RuntimeError, TypeError, ValueError) as error:
            raise _CaptureEvidenceInvalid(attempts=tuple(attempts)) from error
        return _UnsealedPositionResult(
            task_position=task_position,
            verdict=LearningTaskVerdict.UNSOLVED,
            attempts=tuple(attempts),
            first_green_attempt=None,
            capture=capture,
            capture_timing=capture.timing,
            stop_reason=stop_reason,
        )

    def _validate_candidate(
        self,
        candidate: CandidateDiagnosticEvidence,
        *,
        session_id: str,
        task_position: int,
        attempt_number: int,
        attempt_id: str,
        allowed_prior_capture_ids: tuple[str, ...],
        expected_provider_session_generation: int,
        expected_prior_memory_state_sha256: str | None,
    ) -> None:
        if type(candidate) is not CandidateDiagnosticEvidence:
            raise ValueError("diagnostic phase returned untyped candidate evidence")
        if (
            candidate.agent_session_id != session_id
            or candidate.task_position != task_position
            or candidate.attempt_number != attempt_number
            or candidate.attempt_id != attempt_id
            or candidate.provider_session_generation
            != expected_provider_session_generation
            or candidate.memory_state_at_session_start_sha256
            != expected_prior_memory_state_sha256
        ):
            raise ValueError("diagnostic candidate identity drifted")
        policy = self._policy.diagnostic
        if (
            candidate.reasoning_effort is not policy.effort
            or candidate.absolute_timeout_seconds != policy.absolute_timeout_seconds
            or candidate.no_progress_timeout_seconds != policy.no_progress_timeout_seconds
        ):
            raise ValueError("diagnostic candidate evidence does not match manifest policy")
        validate_candidate_diagnostic_liveness(candidate)
        expected_semantics = self._run_plan.position(
            task_position
        ).evaluation_semantic_commitment
        if candidate.semantic_commitment != expected_semantics:
            raise ValueError("candidate evaluator semantics drifted from the manifest run plan")
        for field_name in ("recalled_capture_ids", "applied_capture_ids"):
            references = getattr(candidate, field_name)
            canonical_references = tuple(
                capture_id
                for capture_id in allowed_prior_capture_ids
                if capture_id in references
            )
            if references != canonical_references:
                raise ValueError(
                    "memory-use evidence references an unavailable capture or "
                    "violates registry order"
                )

    def _validate_evaluation(
        self,
        evaluation: DiagnosticEvaluationEvidence,
        candidate: CandidateDiagnosticEvidence,
    ) -> None:
        if type(evaluation) is not DiagnosticEvaluationEvidence:
            raise ValueError("evaluator returned untyped diagnostic evidence")
        if (
            evaluation.source_attempt_id != candidate.attempt_id
            or evaluation.task_position != candidate.task_position
            or evaluation.evaluator_snapshot_tree_sha256
            != candidate.evaluator_snapshot_tree_sha256
            or evaluation.semantic_commitment != candidate.semantic_commitment
        ):
            raise ValueError("diagnostic evaluation identity drifted")
        if (
            evaluation.timing.duration_seconds
            > self._phase_deadline_policy.evaluation_phase_timeout_seconds
        ):
            raise ValueError("evaluation timing exceeds the manifest phase deadline")

    def _validate_capture(
        self,
        capture: LearningCaptureEvidence,
        *,
        session_id: str,
        task_position: int,
        capture_id: str,
        source_attempt_id: str,
        source_feedback_id: str,
        expected_candidate_tree_sha256: str,
        read_only_workspace_lease: LearningCaptureReadOnlyWorkspaceLease,
    ) -> None:
        if type(capture) is not LearningCaptureEvidence:
            raise ValueError("capture phase returned untyped evidence")
        if type(
            read_only_workspace_lease
        ) is not LearningCaptureReadOnlyWorkspaceLease:
            raise ValueError("capture validation requires a typed read-only lease")
        if (
            capture.agent_session_id != session_id
            or capture.task_position != task_position
            or capture.capture_id != capture_id
            or capture.source_attempt_id != source_attempt_id
            or capture.source_feedback_id != source_feedback_id
        ):
            raise ValueError("capture evidence identity drifted")
        if (
            read_only_workspace_lease.agent_session_id != session_id
            or read_only_workspace_lease.capture_id != capture_id
            or read_only_workspace_lease.task_position != task_position
            or read_only_workspace_lease.candidate_tree_sha256
            != expected_candidate_tree_sha256
            or capture.read_only_workspace_lease_id
            != read_only_workspace_lease.lease_id
            or capture.read_only_workspace_enforcement_evidence_id
            != read_only_workspace_lease.enforcement_evidence_id
        ):
            raise ValueError("capture evidence drifted from its read-only workspace lease")
        if capture.candidate_tree_before_sha256 != expected_candidate_tree_sha256:
            raise ValueError("capture did not start from the final diagnostic candidate")
        policy = self._policy.capture
        if (
            capture.reasoning_effort is not policy.effort
            or capture.absolute_timeout_seconds != policy.absolute_timeout_seconds
        ):
            raise ValueError("capture evidence does not match manifest policy")
        if capture.timing.duration_seconds > policy.absolute_timeout_seconds:
            raise ValueError("capture timing exceeds the manifest absolute timeout")


def _active_position_evidence(
    result: _UnsealedPositionResult,
) -> LearningActivePositionEvidence:
    if type(result) is not _UnsealedPositionResult:
        raise TypeError("result must be an unsealed learning position")
    return LearningActivePositionEvidence(
        task_position=result.task_position,
        attempts=result.attempts,
        active_candidate=None,
        diagnostic_stop=None,
        capture=result.capture,
        diagnostic_stop_lifecycle=None,
    )


def _derive_learning_signal_traces(
    positions: tuple[LearningPositionResult, ...],
) -> tuple[LearningSignalTrace, ...]:
    by_position = {position.task_position: position for position in positions}
    traces: list[LearningSignalTrace] = []
    for source in positions:
        capture = source.capture
        if capture is None or not capture.memory_write_observed:
            continue
        observed_position = source.task_position + 1
        next_position = by_position.get(observed_position)
        if next_position is None:
            recalled = LearningSignalObservation.UNKNOWN
            applied = LearningSignalObservation.UNKNOWN
            observed_position_value = None
            observation_timing_evidence_ids = ()
        else:
            candidates = tuple(attempt.candidate for attempt in next_position.attempts)
            recalled = _reduce_memory_use_observation(
                candidates,
                capture_id=capture.capture_id,
                field_name="recalled_capture_ids",
            )
            applied = _reduce_memory_use_observation(
                candidates,
                capture_id=capture.capture_id,
                field_name="applied_capture_ids",
            )
            observed_position_value = observed_position
            observation_timing_evidence_ids = tuple(
                candidate.timing.evidence_id for candidate in candidates
            )
        traces.append(
            LearningSignalTrace(
                source_feedback_id=capture.source_feedback_id,
                capture_id=capture.capture_id,
                source_task_position=source.task_position,
                observed_task_position=observed_position_value,
                recalled_at_next_position=recalled,
                applied_at_next_position=applied,
                observation_timing_evidence_ids=observation_timing_evidence_ids,
            )
        )
    return tuple(traces)


def _reduce_memory_use_observation(
    candidates: tuple[CandidateDiagnosticEvidence, ...],
    *,
    capture_id: str,
    field_name: str,
) -> LearningSignalObservation:
    if any(capture_id in getattr(candidate, field_name) for candidate in candidates):
        return LearningSignalObservation.OBSERVED
    if candidates and all(candidate.memory_use_observed for candidate in candidates):
        return LearningSignalObservation.NOT_OBSERVED
    return LearningSignalObservation.UNKNOWN


def summarize_learning_sequence(
    run_plan: LearningRunPlan,
    result: LearningSequenceResult,
) -> LearningSequenceMetrics:
    if type(run_plan) is not LearningRunPlan:
        raise TypeError("run_plan must be a LearningRunPlan")
    if type(result) is not LearningSequenceFinished:
        raise ValueError("learning summary requires a complete learning sequence")
    if (
        result.run_id != run_plan.run_id
        or result.run_plan_sha256 != learning_run_plan_sha256(run_plan)
        or tuple(position.task_position for position in result.positions)
        != run_plan.task_positions
    ):
        raise ValueError("complete learning sequence drifted from its manifest run plan")
    solved = sum(
        position.verdict is LearningTaskVerdict.SOLVED for position in result.positions
    )
    unsolved = len(result.positions) - solved
    recalled = sum(
        trace.recalled_at_next_position is LearningSignalObservation.OBSERVED
        for trace in result.learning_traces
    )
    applied = sum(
        trace.applied_at_next_position is LearningSignalObservation.OBSERVED
        for trace in result.learning_traces
    )
    captures = tuple(
        position.capture
        for position in result.positions
        if position.capture is not None
    )
    memory_written = sum(capture.memory_write_observed for capture in captures)
    return LearningSequenceMetrics(
        run_id=run_plan.run_id,
        scenario_id=run_plan.scenario_id,
        coding_agent_id=run_plan.coding_agent_id,
        variant_id=run_plan.variant_id,
        mechanism_id=run_plan.mechanism_id,
        completed_position_count=len(result.positions),
        solved_position_count=solved,
        unsolved_position_count=unsolved,
        infrastructure_failure_count=0,
        capture_attempt_count=len(captures),
        memory_written_count=memory_written,
        captured_signal_count=memory_written,
        recalled_at_next_position_count=recalled,
        applied_at_next_position_count=applied,
        formal_score_allowed=False,
    )
