"""Public, hash-only status models for evaluation-driven learning execution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isfinite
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


class LearningPartialSubreason(str, Enum):
    """Allowlisted payload-free detail for one public Partial reason."""

    AGENT_PROCESS_FAILED = "agent_process_failed"
    AGENT_PROCESS_EXECUTION_FAILED = "agent_process_execution_failed"
    AGENT_PROCESS_OUTPUT_LIMIT_EXCEEDED = "agent_process_output_limit_exceeded"
    AGENT_PROCESS_MODEL_REQUEST_LIMIT_EXHAUSTED = "agent_process_model_request_limit_exhausted"
    AGENT_PROCESS_DEADLINE_EXCEEDED = "agent_process_deadline_exceeded"
    AGENT_PROCESS_OBSERVATION_FAILED = "agent_process_observation_failed"
    AGENT_PROCESS_EXECUTION_AND_OBSERVATION_FAILED = (
        "agent_process_execution_and_observation_failed"
    )
    AGENT_PROCESS_GATEWAY_OBSERVER_LOOP_FAILED = "agent_process_gateway_observer_loop_failed"
    AGENT_PROCESS_GATEWAY_OBSERVER_STOP_UNPROVEN = "agent_process_gateway_observer_stop_unproven"
    AGENT_PROCESS_GATEWAY_FINAL_DRAIN_FAILED = "agent_process_gateway_final_drain_failed"
    AGENT_PROCESS_SESSION_PROJECTOR_FINISH_FAILED = "agent_process_session_projector_finish_failed"
    AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_FAILED = (
        "agent_process_gateway_control_transport_failed"
    )
    AGENT_PROCESS_GATEWAY_CONTROL_PROTOCOL_FAILED = "agent_process_gateway_control_protocol_failed"
    AGENT_PROCESS_GATEWAY_ACTIVATION_POISONED = "agent_process_gateway_activation_poisoned"
    AGENT_PROCESS_GATEWAY_ACTIVITY_PROJECTION_FAILED = (
        "agent_process_gateway_activity_projection_failed"
    )
    AGENT_PROCESS_GATEWAY_OBSERVATION_UNCLASSIFIED_FAILED = (
        "agent_process_gateway_observation_unclassified_failed"
    )
    AGENT_ADAPTER_TRANSPORT_FAILED = "agent_adapter_transport_failed"
    AGENT_ADAPTER_SESSION_CONTINUITY_FAILED = "agent_adapter_session_continuity_failed"
    AGENT_ADAPTER_OUTPUT_PARSE_FAILED = "agent_adapter_output_parse_failed"
    AGENT_ADAPTER_EVENT_SCHEMA_INVALID = "agent_adapter_event_schema_invalid"
    AGENT_ADAPTER_SESSION_IDENTITY_INVALID = "agent_adapter_session_identity_invalid"
    AGENT_ADAPTER_TOOL_ACTION_SCHEMA_INVALID = "agent_adapter_tool_action_schema_invalid"
    AGENT_ADAPTER_RESULT_CARDINALITY_INVALID = "agent_adapter_result_cardinality_invalid"
    AGENT_ADAPTER_RESULT_STATUS_INVALID = "agent_adapter_result_status_invalid"
    AGENT_ADAPTER_MODEL_TURN_COUNT_INVALID = "agent_adapter_model_turn_count_invalid"
    AGENT_ADAPTER_OTHER_FAILED = "agent_adapter_other_failed"
    AGENT_SESSION_TURN_FAILED = "agent_session_turn_failed"
    DIAGNOSTIC_AGENT_EXECUTION_UNCLASSIFIED = "diagnostic_agent_execution_unclassified"
    DIAGNOSTIC_NO_PROGRESS_TIMEOUT = "diagnostic_no_progress_timeout"
    DIAGNOSTIC_ABSOLUTE_TIMEOUT = "diagnostic_absolute_timeout"
    AGENT_PHASE_CLOSE_RESPONSE_STREAM_INCOMPLETE = (
        "agent_phase_close_response_stream_incomplete"
    )
    LEARNING_SESSION_ADMISSION_MISMATCH = "learning_session_admission_mismatch"
    CREDENTIAL_SOURCE_NOT_READY = "credential_source_not_ready"
    TOOL_OR_HOOK_ADMISSION_FAILED = "tool_or_hook_admission_failed"
    DOCKER_ENVIRONMENT_OPEN_FAILED = "docker_environment_open_failed"
    GATEWAY_IDENTITY_INVALID = "gateway_identity_invalid"
    GATEWAY_DEPLOYMENT_FAILED = "gateway_deployment_failed"
    GATEWAY_DEPLOYMENT_CLEANUP_UNPROVEN = "gateway_deployment_cleanup_unproven"
    AGENT_ENVIRONMENT_CONSTRUCTION_FAILED = "agent_environment_construction_failed"
    AGENT_ENVIRONMENT_CONSTRUCTION_CLEANUP_UNPROVEN = (
        "agent_environment_construction_cleanup_unproven"
    )
    CREDENTIAL_MATERIALIZATION_FAILED = "credential_materialization_failed"
    ENVIRONMENT_OPEN_UNCLASSIFIED = "environment_open_unclassified"
    PRISTINE_BUNDLE_DIVERGED = "pristine_bundle_diverged"
    PROTECTED_VISIBLE_SURFACE_DIVERGED = "protected_visible_surface_diverged"
    PROTECTED_CANDIDATE_SURFACE_DIVERGED = "protected_candidate_surface_diverged"
    WORKSPACE_PROTOCOL_DIVERGED = "workspace_protocol_diverged"
    WORKSPACE_MUTATION_REFUSED = "workspace_mutation_refused"
    FILESYSTEM_OPERATION_FAILED = "filesystem_operation_failed"
    SNAPSHOT_CONTRACT_FAILED = "snapshot_contract_failed"
    MOUNT_DETACH_FAILED = "mount_detach_failed"
    RECONCILIATION_HARNESS_FAILED = "reconciliation_harness_failed"
    RECONCILIATION_MECHANISM_FAILED = "reconciliation_mechanism_failed"
    RECONCILIATION_PROTOCOL_DIVERGENCE = "reconciliation_protocol_divergence"
    RECONCILIATION_UNAVAILABLE = "reconciliation_unavailable"
    MEMORY_CLEANUP_DEADLINE_EXCEEDED = "deadline_exceeded"
    CAPTURE_MEMORY_STATE_MISMATCH = "capture_memory_state_mismatch"


LEARNING_DIAGNOSTIC_AGENT_FAILURE_SUBREASONS = frozenset(
    reason
    for reason in LearningPartialSubreason
    if reason.value.startswith("agent_process_")
    or reason.value.startswith("agent_adapter_")
    or reason is LearningPartialSubreason.AGENT_SESSION_TURN_FAILED
    or reason is LearningPartialSubreason.DIAGNOSTIC_AGENT_EXECUTION_UNCLASSIFIED
)

LEARNING_ENVIRONMENT_OPEN_FAILURE_SUBREASONS = frozenset(
    (
        LearningPartialSubreason.LEARNING_SESSION_ADMISSION_MISMATCH,
        LearningPartialSubreason.CREDENTIAL_SOURCE_NOT_READY,
        LearningPartialSubreason.TOOL_OR_HOOK_ADMISSION_FAILED,
        LearningPartialSubreason.DOCKER_ENVIRONMENT_OPEN_FAILED,
        LearningPartialSubreason.GATEWAY_IDENTITY_INVALID,
        LearningPartialSubreason.GATEWAY_DEPLOYMENT_FAILED,
        LearningPartialSubreason.GATEWAY_DEPLOYMENT_CLEANUP_UNPROVEN,
        LearningPartialSubreason.AGENT_ENVIRONMENT_CONSTRUCTION_FAILED,
        LearningPartialSubreason.AGENT_ENVIRONMENT_CONSTRUCTION_CLEANUP_UNPROVEN,
        LearningPartialSubreason.CREDENTIAL_MATERIALIZATION_FAILED,
        LearningPartialSubreason.ENVIRONMENT_OPEN_UNCLASSIFIED,
    )
)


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
class LearningTimingProjection:
    """Payload-free aggregate of exact typed timing evidence."""

    measured_count: int
    measured_seconds: float
    reused_count: int
    not_run_count: int

    def __post_init__(self) -> None:
        for name in ("measured_count", "reused_count", "not_run_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if (
            isinstance(self.measured_seconds, bool)
            or not isinstance(self.measured_seconds, (int, float))
            or not isfinite(self.measured_seconds)
            or self.measured_seconds < 0
        ):
            raise ValueError("measured_seconds must be a finite non-negative number")
        if self.measured_count == 0 and self.measured_seconds != 0:
            raise ValueError("unmeasured timing cannot claim measured seconds")


@dataclass(frozen=True)
class LearningRunObservabilityProjection:
    """Allowlisted per-run counts and timing aggregates for public status."""

    diagnostic_attempt_count: int
    fresh_evaluation_count: int
    reused_evaluation_count: int
    capture_attempt_count: int
    memory_write_observed_count: int
    n_plus_1_recall_opportunity_count: int
    n_plus_1_recall_observed_count: int
    n_plus_1_application_opportunity_count: int
    n_plus_1_application_observed_count: int
    agent_timing: LearningTimingProjection
    evaluation_timing: LearningTimingProjection
    capture_timing: LearningTimingProjection
    cleanup_timing: LearningTimingProjection
    partial_reason: LearningPartialReason | None = None
    partial_subreason: LearningPartialSubreason | None = None

    def __post_init__(self) -> None:
        count_fields = (
            "diagnostic_attempt_count",
            "fresh_evaluation_count",
            "reused_evaluation_count",
            "capture_attempt_count",
            "memory_write_observed_count",
            "n_plus_1_recall_opportunity_count",
            "n_plus_1_recall_observed_count",
            "n_plus_1_application_opportunity_count",
            "n_plus_1_application_observed_count",
        )
        for name in count_fields:
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        for name in (
            "agent_timing",
            "evaluation_timing",
            "capture_timing",
            "cleanup_timing",
        ):
            if type(getattr(self, name)) is not LearningTimingProjection:
                raise ValueError(f"{name} must be a LearningTimingProjection")
        if (
            self.fresh_evaluation_count
            + self.reused_evaluation_count
            + self.evaluation_timing.not_run_count
            != self.diagnostic_attempt_count
        ):
            raise ValueError("evaluation modes and NotRun evidence must cover diagnostic Attempts")
        if (
            self.evaluation_timing.measured_count != self.fresh_evaluation_count
            or self.evaluation_timing.reused_count != self.reused_evaluation_count
        ):
            raise ValueError("evaluation timing types drifted from evaluation counts")
        if self.capture_timing.measured_count != self.capture_attempt_count:
            raise ValueError("capture timing must exactly cover capture attempts")
        if self.memory_write_observed_count > self.capture_attempt_count:
            raise ValueError("memory writes cannot exceed capture attempts")
        if not (
            self.n_plus_1_recall_observed_count
            <= self.n_plus_1_recall_opportunity_count
            <= self.memory_write_observed_count
        ):
            raise ValueError("N+1 recall counts are inconsistent")
        if not (
            self.n_plus_1_application_observed_count
            <= self.n_plus_1_application_opportunity_count
            <= self.memory_write_observed_count
        ):
            raise ValueError("N+1 application counts are inconsistent")
        if (
            self.n_plus_1_application_opportunity_count != self.n_plus_1_recall_opportunity_count
            or self.n_plus_1_application_observed_count > self.n_plus_1_recall_observed_count
        ):
            raise ValueError("N+1 application must be bounded by recall")
        if (
            self.partial_reason is not None
            and type(self.partial_reason) is not LearningPartialReason
        ):
            raise ValueError("partial_reason must be an allowlisted LearningPartialReason or None")
        if (
            self.partial_subreason is not None
            and type(self.partial_subreason) is not LearningPartialSubreason
        ):
            raise ValueError("partial_subreason must be allowlisted or None")
        if self.partial_reason is None and self.partial_subreason is not None:
            raise ValueError("completed observability cannot carry a Partial subreason")


@dataclass(frozen=True)
class LearningCompletedRunCommitment:
    """Hash-only evidence commitment for one completed learning BenchmarkRun."""

    run_id: str
    manifest_ordinal: int
    completed_positions: tuple[LearningPositionCommitment, ...]
    evidence: LearningArtifactSeal
    observability: LearningRunObservabilityProjection | None = None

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
        if self.observability is not None and (
            type(self.observability) is not LearningRunObservabilityProjection
            or self.observability.partial_reason is not None
        ):
            raise ValueError(
                "completed run observability must be exact and cannot carry a Partial reason"
            )


def _validate_completed_runs(
    completed_runs: tuple[LearningCompletedRunCommitment, ...],
    *,
    allow_empty: bool,
) -> None:
    if type(completed_runs) is not tuple or any(
        type(run) is not LearningCompletedRunCommitment for run in completed_runs
    ):
        raise ValueError("completed_runs must be a tuple of LearningCompletedRunCommitment values")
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
    POSITION_WORKSPACE_MATERIALIZATION_FAILED = "position_workspace_materialization_failed"
    POSITION_MEMORY_SETUP_FAILED = "position_memory_setup_failed"
    POSITION_ENVIRONMENT_OPEN_FAILED = "position_environment_open_failed"
    POSITION_AGENT_SESSION_START_FAILED = "position_agent_session_start_failed"
    POSITION_TASK_ENTRY_FAILED = "position_task_entry_failed"
    POSITION_ADAPTER_HANDOFF_FAILED = "position_adapter_handoff_failed"
    POSITION_OPEN_CLEANUP_UNPROVEN = "position_open_cleanup_unproven"
    CANDIDATE_LINEAGE_INVALID = "candidate_lineage_invalid"
    CANDIDATE_SNAPSHOT_FAILED = "candidate_snapshot_failed"
    CANDIDATE_TREE_HASH_FAILED = "candidate_tree_hash_failed"
    CANDIDATE_EVIDENCE_PROJECTION_FAILED = "candidate_evidence_projection_failed"
    DIAGNOSTIC_ABSOLUTE_TIMEOUT_STOPPED = "diagnostic_absolute_timeout_stopped"
    DIAGNOSTIC_NO_PROGRESS_STOPPED = "diagnostic_no_progress_stopped"
    # Historical aggregate retained for decoding already-sealed v3 evidence.
    DIAGNOSTIC_LIVENESS_STOPPED = "diagnostic_liveness_stopped"
    DIAGNOSTIC_STOP_BLOCKED = "diagnostic_stop_blocked"
    DIAGNOSTIC_AGENT_EXECUTION_FAILED = "diagnostic_agent_execution_failed"
    DIAGNOSTIC_INFRASTRUCTURE_FAILURE = "diagnostic_infrastructure_failure"
    EVALUATION_INFRASTRUCTURE_FAILURE = "evaluation_infrastructure_failure"
    EVALUATION_OPERATION_FAILED = "evaluation_operation_failed"
    CAPTURE_DEADLINE_STOPPED = "capture_deadline_stopped"
    CAPTURE_STOP_BLOCKED = "capture_stop_blocked"
    CAPTURE_OPERATION_FAILED = "capture_operation_failed"
    CAPTURE_EVIDENCE_INVALID = "capture_evidence_invalid"
    POSITION_CLOSE_UNPROVEN = "position_close_unproven"
    LEARNING_POSITION_FAILED = "learning_position_failed"
    EXECUTION_INTERRUPTED = "execution_interrupted"


LEARNING_POSITION_OPEN_FAILURE_REASONS = frozenset(
    (
        LearningPartialReason.POSITION_OPEN_FAILED,
        LearningPartialReason.POSITION_WORKSPACE_MATERIALIZATION_FAILED,
        LearningPartialReason.POSITION_MEMORY_SETUP_FAILED,
        LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED,
        LearningPartialReason.POSITION_AGENT_SESSION_START_FAILED,
        LearningPartialReason.POSITION_TASK_ENTRY_FAILED,
        LearningPartialReason.POSITION_ADAPTER_HANDOFF_FAILED,
        LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN,
    )
)


LEARNING_CAPTURE_FAILURE_REASONS = frozenset(
    (
        LearningPartialReason.CAPTURE_DEADLINE_STOPPED,
        LearningPartialReason.CAPTURE_STOP_BLOCKED,
        LearningPartialReason.CAPTURE_OPERATION_FAILED,
        LearningPartialReason.CAPTURE_EVIDENCE_INVALID,
    )
)


@dataclass(frozen=True)
class LearningPartialRunCommitment:
    """Hash-only prefix commitment for one lane's partially ended run."""

    run_id: str
    manifest_ordinal: int
    active_task_position: int
    completed_positions: tuple[LearningPositionCommitment, ...]
    evidence: LearningArtifactSeal
    observability: LearningRunObservabilityProjection | None = None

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
        if self.observability is not None and (
            type(self.observability) is not LearningRunObservabilityProjection
            or self.observability.partial_reason is None
        ):
            raise ValueError("partial run observability must carry an allowlisted Partial reason")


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
        if self.task_positions != tuple(range(self.task_positions[0], self.task_positions[-1] + 1)):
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
            type(run) is not LearningPartialRunCommitment for run in self.partial_runs
        ):
            raise ValueError("partial_runs must contain LearningPartialRunCommitment values")
        if type(self.remaining_not_started) is not tuple or any(
            type(suffix) is not LearningNotStartedRunSuffix for suffix in self.remaining_not_started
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
        suffix_ordinals = tuple(suffix.manifest_ordinal for suffix in self.remaining_not_started)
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
                raise ValueError("partial run NotStarted positions must follow its active position")


LearningExecutionStatus: TypeAlias = LearningExecutionCompleted | LearningExecutionPartial
