"""Cancellable supervision for one learning diagnostic Agent phase.

The Agent handle starts work asynchronously and publishes only harness-owned
events.  This module owns both diagnostic deadlines and the stop lifecycle, so
a synchronous provider call that never returns cannot hold the scheduler
hostage.  Candidate payloads stay opaque to avoid coupling this execution seam
to the experiment evidence model.
"""

from __future__ import annotations

import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from math import isclose, isfinite
from queue import Empty, Queue
from threading import Event, Lock, Thread
from typing import Generic, Protocol, TypeAlias, TypeVar

from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseLivenessController,
    AgentPhaseStopEvidence,
    TrustedProgressEvent,
    TrustedProgressKind,
    validate_trusted_progress_completion,
)
from agent_memory_lab.model_gateway import AgentPhaseCloseFailureReason
from agent_memory_lab.models.evaluation import (
    CandidateSurfaceDiagnostic,
    candidate_surface_diagnostic_projection,
)
from agent_memory_lab.models.memory import validate_stable_identifier

CandidateT = TypeVar("CandidateT")
LEARNING_DIAGNOSTIC_CLOCK_DOMAIN_ID = "learning-diagnostic-supervisor-monotonic"
LEARNING_DIAGNOSTIC_SUPERVISION_CHECKPOINT_INTERVAL_SECONDS = 60.0


def _require_finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _require_positive_seconds(name: str, value: object) -> float:
    seconds = _require_finite(name, value)
    if seconds <= 0:
        raise ValueError(f"{name} must be positive")
    return seconds


class DiagnosticControlStep(str, Enum):
    """The fixed fail-closed lifecycle after a diagnostic deadline."""

    REVOKE = "revoke"
    STOP = "stop"
    REAP = "reap"
    DRAIN = "drain"


class DiagnosticControlStepStatus(str, Enum):
    COMPLETED = "completed"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    OPERATION_FAILED = "operation_failed"
    COMPLETION_UNPROVEN = "completion_unproven"


class DiagnosticAgentCloseFailureCategory(str, Enum):
    """Payload-free terminal category from the underlying Agent close barrier."""

    DEADLINE_EXCEEDED = "deadline_exceeded"
    OPERATION_FAILED = "operation_failed"


class DiagnosticAgentCloseOperation(str, Enum):
    """Fixed production Agent close operation names safe for public traces."""

    GRANT_REVOKE_STARTED = "grant_revoke_started"
    AGENT_PROCESSES_STOPPED = "agent_processes_stopped"
    INFLIGHT_REQUESTS_CANCELLED = "inflight_requests_cancelled"
    STREAMS_DRAINED = "streams_drained"
    QUIESCENCE_OBSERVED = "quiescence_observed"
    BEFORE_USAGE_SEAL_COMPLETED = "before_usage_seal_completed"
    USAGE_SEALED = "usage_sealed"
    GRANT_REVOKED = "grant_revoked"


@dataclass(frozen=True)
class DiagnosticAgentCloseFailureObservation:
    """Allowlisted safe-prefix detail for an unproven diagnostic revoke."""

    category: DiagnosticAgentCloseFailureCategory
    failed_operation: DiagnosticAgentCloseOperation
    failure_reason: AgentPhaseCloseFailureReason | None
    completed_operation_count: int

    def __post_init__(self) -> None:
        if type(self.category) is not DiagnosticAgentCloseFailureCategory:
            raise ValueError("category must be a diagnostic Agent close category")
        if type(self.failed_operation) is not DiagnosticAgentCloseOperation:
            raise ValueError("failed_operation must be an allowlisted close operation")
        if (
            self.failure_reason is not None
            and type(self.failure_reason) is not AgentPhaseCloseFailureReason
        ):
            raise ValueError("failure_reason must be allowlisted or None")
        if type(self.completed_operation_count) is not int or self.completed_operation_count < 0:
            raise ValueError("completed_operation_count must be a non-negative int")


class DiagnosticExecutionFailureKind(str, Enum):
    """Payload-free ownership class for a pre-deadline diagnostic failure."""

    AGENT_EXECUTION = "agent_execution"
    CANDIDATE_EVIDENCE = "candidate_evidence"
    CANDIDATE_SNAPSHOT = "candidate_snapshot"
    CANDIDATE_TREE_HASH = "candidate_tree_hash"
    CANDIDATE_PROJECTION = "candidate_projection"
    INFRASTRUCTURE = "infrastructure"


class DiagnosticCandidateSnapshotFailureReason(str, Enum):
    """Payload-free source-boundary reason for snapshot creation failure."""

    PRISTINE_BUNDLE_DIVERGED = "pristine_bundle_diverged"
    PROTECTED_VISIBLE_SURFACE_DIVERGED = "protected_visible_surface_diverged"
    PROTECTED_CANDIDATE_SURFACE_DIVERGED = "protected_candidate_surface_diverged"
    WORKSPACE_PROTOCOL_DIVERGED = "workspace_protocol_diverged"
    WORKSPACE_MUTATION_REFUSED = "workspace_mutation_refused"
    FILESYSTEM_OPERATION_FAILED = "filesystem_operation_failed"
    SNAPSHOT_CONTRACT_FAILED = "snapshot_contract_failed"


class DiagnosticCandidateEvidenceFailure(RuntimeError):
    """Payload-free candidate-sealing substage failure from the source boundary."""

    def __init__(
        self,
        failure_kind: DiagnosticExecutionFailureKind,
        *,
        candidate_snapshot_failure_reason: (DiagnosticCandidateSnapshotFailureReason | None) = None,
        candidate_surface_diagnostic: CandidateSurfaceDiagnostic | None = None,
    ) -> None:
        if failure_kind not in (
            DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
            DiagnosticExecutionFailureKind.CANDIDATE_TREE_HASH,
            DiagnosticExecutionFailureKind.CANDIDATE_PROJECTION,
        ):
            raise ValueError("failure_kind must identify a candidate-sealing substage")
        if candidate_snapshot_failure_reason is not None and (
            failure_kind is not DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
            or type(candidate_snapshot_failure_reason)
            is not DiagnosticCandidateSnapshotFailureReason
        ):
            raise ValueError("candidate snapshot reason requires a candidate snapshot failure")
        self.failure_kind = failure_kind
        self.candidate_snapshot_failure_reason = candidate_snapshot_failure_reason
        _validate_candidate_surface_diagnostic(
            candidate_surface_diagnostic, failure_kind, candidate_snapshot_failure_reason)
        self.candidate_surface_diagnostic = candidate_surface_diagnostic
        super().__init__(failure_kind.value)


def _validate_candidate_surface_diagnostic(value, failure_kind, reason) -> None:
    if value is not None and (
        failure_kind is not DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
        or reason is not DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED
        or candidate_surface_diagnostic_projection(value) is None
    ):
        raise ValueError("candidate surface diagnostic requires typed protected candidate snapshot failure")


class DiagnosticActivitySource(str, Enum):
    """Harness-owned sources allowed to publish payload-free activity."""

    AGENT_PROCESS = "agent_process"
    AGENT_SESSION = "agent_session"
    MODEL_GATEWAY = "model_gateway"
    TOOL_MEDIATOR = "tool_mediator"
    HOOK_DISPATCH = "hook_dispatch"
    AGENT_ADAPTER = "agent_adapter"
    SUPERVISOR = "supervisor"


class DiagnosticActivityKind(str, Enum):
    """Allowlisted activity kinds; none carries provider or candidate payloads."""

    AGENT_PROCESS_STARTED = "agent_process_started"
    AGENT_PROCESS_RUNNING_OBSERVED = "agent_process_running_observed"
    AGENT_PROCESS_OUTPUT_OBSERVED = "agent_process_output_observed"
    AGENT_PROCESS_STDOUT_OBSERVED = "agent_process_stdout_observed"
    AGENT_PROCESS_STDERR_OBSERVED = "agent_process_stderr_observed"
    AGENT_PROCESS_EXIT_ZERO_OBSERVED = "agent_process_exit_zero_observed"
    AGENT_PROCESS_EXIT_NONZERO_OBSERVED = "agent_process_exit_nonzero_observed"
    AGENT_PROCESS_MODEL_REQUEST_LIMIT_EXHAUSTED = "agent_process_model_request_limit_exhausted"
    AGENT_PROCESS_COMPLETED = "agent_process_completed"
    AGENT_PROCESS_FAILED = "agent_process_failed"
    AGENT_PROCESS_EXECUTION_FAILED = "agent_process_execution_failed"
    AGENT_PROCESS_OUTPUT_LIMIT_EXCEEDED = "agent_process_output_limit_exceeded"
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
    AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_TIMEOUT = (
        "agent_process_gateway_control_transport_timeout"
    )
    AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_INVOCATION_FAILED = (
        "agent_process_gateway_control_transport_invocation_failed"
    )
    AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_NONZERO_EXIT = (
        "agent_process_gateway_control_transport_nonzero_exit"
    )
    AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_UNCLASSIFIED = (
        "agent_process_gateway_control_transport_unclassified"
    )
    AGENT_PROCESS_GATEWAY_CONTROL_OUTPUT_INVALID = (
        "agent_process_gateway_control_output_invalid"
    )
    AGENT_PROCESS_GATEWAY_RESPONSE_SCHEMA_INVALID = (
        "agent_process_gateway_response_schema_invalid"
    )
    AGENT_PROCESS_GATEWAY_PROGRESS_EVIDENCE_UNSAFE = (
        "agent_process_gateway_progress_evidence_unsafe"
    )
    AGENT_PROCESS_GATEWAY_PROGRESS_EVIDENCE_INVALID = (
        "agent_process_gateway_progress_evidence_invalid"
    )
    AGENT_PROCESS_GATEWAY_CONTROL_PROTOCOL_UNCLASSIFIED = (
        "agent_process_gateway_control_protocol_unclassified"
    )
    AGENT_PROCESS_GATEWAY_ACTIVATION_POISONED = "agent_process_gateway_activation_poisoned"
    AGENT_PROCESS_GATEWAY_ACTIVITY_PROJECTION_FAILED = (
        "agent_process_gateway_activity_projection_failed"
    )
    AGENT_PROCESS_GATEWAY_OBSERVATION_UNCLASSIFIED_FAILED = (
        "agent_process_gateway_observation_unclassified_failed"
    )
    AGENT_SESSION_INITIALIZED = "agent_session_initialized"
    AGENT_SESSION_ASSISTANT_MESSAGE_OBSERVED = "agent_session_assistant_message_observed"
    AGENT_SESSION_TURN_STARTED = "agent_session_turn_started"
    AGENT_SESSION_TURN_COMPLETED = "agent_session_turn_completed"
    AGENT_SESSION_TURN_FAILED = "agent_session_turn_failed"
    AGENT_SESSION_TOOL_USE_OBSERVED = "agent_session_tool_use_observed"
    AGENT_SESSION_TOOL_RESULT_OBSERVED = "agent_session_tool_result_observed"
    AGENT_SESSION_TOOL_ITEM_STARTED = "agent_session_tool_item_started"
    AGENT_SESSION_TOOL_ITEM_UPDATED = "agent_session_tool_item_updated"
    AGENT_SESSION_TOOL_ITEM_COMPLETED = "agent_session_tool_item_completed"
    AGENT_SESSION_REASONING_ACTIVITY_OBSERVED = "agent_session_reasoning_activity_observed"
    AGENT_SESSION_HOOK_RESPONSE_OBSERVED = "agent_session_hook_response_observed"
    AGENT_SESSION_RESULT_OBSERVED = "agent_session_result_observed"
    AGENT_SESSION_RESULT_SUCCESS_OBSERVED = "agent_session_result_success_observed"
    AGENT_SESSION_RESULT_MAX_TURNS_OBSERVED = "agent_session_result_max_turns_observed"
    AGENT_SESSION_RESULT_EXECUTION_ERROR_OBSERVED = "agent_session_result_execution_error_observed"
    AGENT_SESSION_RESULT_BUDGET_EXCEEDED_OBSERVED = "agent_session_result_budget_exceeded_observed"
    AGENT_SESSION_RESULT_STRUCTURED_OUTPUT_ERROR_OBSERVED = (
        "agent_session_result_structured_output_error_observed"
    )
    AGENT_SESSION_RESULT_OTHER_ERROR_OBSERVED = "agent_session_result_other_error_observed"
    AGENT_SESSION_UNRECOGNIZED_EVENT_OBSERVED = "agent_session_unrecognized_event_observed"
    AGENT_SESSION_MALFORMED_EVENT_OBSERVED = "agent_session_malformed_event_observed"
    AGENT_SESSION_OVERSIZED_EVENT_OBSERVED = "agent_session_oversized_event_observed"
    MODEL_REQUEST_ADMITTED = "model_request_admitted"
    MODEL_RESPONSE_STARTED = "model_response_started"
    MODEL_RESPONSE_ACTIVITY = "model_response_activity"
    MODEL_RESPONSE_COMPLETED = "model_response_completed"
    # Historical aggregate retained for decoding older activity evidence.
    MODEL_RESPONSE_FAILED = "model_response_failed"
    MODEL_RESPONSE_FAILED_AUTHENTICATION = "model_response_failed_authentication"
    MODEL_RESPONSE_FAILED_RATE_LIMITED = "model_response_failed_rate_limited"
    MODEL_RESPONSE_FAILED_CLIENT = "model_response_failed_client"
    MODEL_RESPONSE_FAILED_SERVER = "model_response_failed_server"
    MODEL_RESPONSE_FAILED_UPSTREAM_TRANSPORT = (
        "model_response_failed_upstream_transport"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE = (
        "model_response_failed_stream_incomplete"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_AGENT_CLOSED = (
        "model_response_failed_stream_incomplete_agent_closed"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_PROVIDER_ERROR = (
        "model_response_failed_stream_incomplete_provider_error"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_PROVIDER_CLOSED = (
        "model_response_failed_stream_incomplete_provider_closed"
    )
    MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_UNCLASSIFIED = (
        "model_response_failed_stream_incomplete_unclassified"
    )
    MODEL_RESPONSE_FAILED_PROVIDER_STREAM = "model_response_failed_provider_stream"
    MODEL_RESPONSE_FAILED_CONTRACT_INCOMPLETE = (
        "model_response_failed_contract_incomplete"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET = (
        "model_response_transport_error_connection_reset"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_TIMEOUT = (
        "model_response_transport_error_connection_timeout"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_REFUSED = (
        "model_response_transport_error_connection_refused"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_NETWORK_UNREACHABLE = (
        "model_response_transport_error_network_unreachable"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_DNS_FAILED = (
        "model_response_transport_error_dns_failed"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_TLS_FAILED = (
        "model_response_transport_error_tls_failed"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_STREAM_PREMATURE_CLOSE = (
        "model_response_transport_error_stream_premature_close"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_REQUEST_ABORTED = (
        "model_response_transport_error_request_aborted"
    )
    MODEL_RESPONSE_TRANSPORT_ERROR_UNCLASSIFIED = (
        "model_response_transport_error_unclassified"
    )
    MODEL_RESPONSE_CONTRACT_INCOMPLETE_EMPTY = (
        "model_response_contract_incomplete_empty"
    )
    MODEL_RESPONSE_CONTRACT_INCOMPLETE_UNRECOGNIZED = (
        "model_response_contract_incomplete_unrecognized"
    )
    MODEL_RESPONSE_FAILED_OTHER = "model_response_failed_other"
    MODEL_RESPONSE_CANCELLED = "model_response_cancelled"
    AUTHORITATIVE_TOOL_ACTION_STARTED = "authoritative_tool_action_started"
    AUTHORITATIVE_TOOL_ACTION_COMPLETED = "authoritative_tool_action_completed"
    AUTHORITATIVE_TOOL_ACTION_FAILED = "authoritative_tool_action_failed"
    HOOK_DISPATCH_COMPLETED = "hook_dispatch_completed"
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
    SUPERVISOR_CHECKPOINT = "supervisor_checkpoint"


_ACTIVITY_SOURCE = {
    DiagnosticActivityKind.AGENT_PROCESS_STARTED: DiagnosticActivitySource.AGENT_PROCESS,
    DiagnosticActivityKind.AGENT_PROCESS_RUNNING_OBSERVED: (DiagnosticActivitySource.AGENT_PROCESS),
    DiagnosticActivityKind.AGENT_PROCESS_OUTPUT_OBSERVED: (DiagnosticActivitySource.AGENT_PROCESS),
    DiagnosticActivityKind.AGENT_PROCESS_STDOUT_OBSERVED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_STDERR_OBSERVED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_EXIT_ZERO_OBSERVED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_EXIT_NONZERO_OBSERVED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_MODEL_REQUEST_LIMIT_EXHAUSTED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_COMPLETED: DiagnosticActivitySource.AGENT_PROCESS,
    DiagnosticActivityKind.AGENT_PROCESS_FAILED: DiagnosticActivitySource.AGENT_PROCESS,
    DiagnosticActivityKind.AGENT_PROCESS_EXECUTION_FAILED: (DiagnosticActivitySource.AGENT_PROCESS),
    DiagnosticActivityKind.AGENT_PROCESS_OUTPUT_LIMIT_EXCEEDED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_DEADLINE_EXCEEDED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_OBSERVATION_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_EXECUTION_AND_OBSERVATION_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVER_LOOP_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVER_STOP_UNPROVEN: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_FINAL_DRAIN_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_SESSION_PROJECTOR_FINISH_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_PROTOCOL_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    **{
        kind: DiagnosticActivitySource.AGENT_PROCESS
        for kind in (
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_TIMEOUT,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_INVOCATION_FAILED,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_NONZERO_EXIT,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_UNCLASSIFIED,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_OUTPUT_INVALID,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_RESPONSE_SCHEMA_INVALID,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_PROGRESS_EVIDENCE_UNSAFE,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_PROGRESS_EVIDENCE_INVALID,
            DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_PROTOCOL_UNCLASSIFIED,
        )
    },
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_ACTIVATION_POISONED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_ACTIVITY_PROJECTION_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVATION_UNCLASSIFIED_FAILED: (
        DiagnosticActivitySource.AGENT_PROCESS
    ),
    **{
        kind: DiagnosticActivitySource.AGENT_SESSION
        for kind in (
            DiagnosticActivityKind.AGENT_SESSION_INITIALIZED,
            DiagnosticActivityKind.AGENT_SESSION_ASSISTANT_MESSAGE_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_TURN_STARTED,
            DiagnosticActivityKind.AGENT_SESSION_TURN_COMPLETED,
            DiagnosticActivityKind.AGENT_SESSION_TURN_FAILED,
            DiagnosticActivityKind.AGENT_SESSION_TOOL_USE_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_TOOL_RESULT_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_STARTED,
            DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_UPDATED,
            DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_COMPLETED,
            DiagnosticActivityKind.AGENT_SESSION_REASONING_ACTIVITY_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_HOOK_RESPONSE_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_SUCCESS_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_MAX_TURNS_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_EXECUTION_ERROR_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_BUDGET_EXCEEDED_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_STRUCTURED_OUTPUT_ERROR_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_RESULT_OTHER_ERROR_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_UNRECOGNIZED_EVENT_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_MALFORMED_EVENT_OBSERVED,
            DiagnosticActivityKind.AGENT_SESSION_OVERSIZED_EVENT_OBSERVED,
        )
    },
    DiagnosticActivityKind.MODEL_REQUEST_ADMITTED: DiagnosticActivitySource.MODEL_GATEWAY,
    DiagnosticActivityKind.MODEL_RESPONSE_STARTED: DiagnosticActivitySource.MODEL_GATEWAY,
    DiagnosticActivityKind.MODEL_RESPONSE_ACTIVITY: DiagnosticActivitySource.MODEL_GATEWAY,
    DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED: DiagnosticActivitySource.MODEL_GATEWAY,
    DiagnosticActivityKind.MODEL_RESPONSE_FAILED: DiagnosticActivitySource.MODEL_GATEWAY,
    **{
        kind: DiagnosticActivitySource.MODEL_GATEWAY
        for kind in (
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_AUTHENTICATION,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_RATE_LIMITED,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_CLIENT,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_SERVER,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_UPSTREAM_TRANSPORT,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_AGENT_CLOSED,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_PROVIDER_ERROR,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_PROVIDER_CLOSED,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_UNCLASSIFIED,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_PROVIDER_STREAM,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_CONTRACT_INCOMPLETE,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_TIMEOUT,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_REFUSED,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_NETWORK_UNREACHABLE,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_DNS_FAILED,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_TLS_FAILED,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_STREAM_PREMATURE_CLOSE,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_REQUEST_ABORTED,
            DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_UNCLASSIFIED,
            DiagnosticActivityKind.MODEL_RESPONSE_CONTRACT_INCOMPLETE_EMPTY,
            DiagnosticActivityKind.MODEL_RESPONSE_CONTRACT_INCOMPLETE_UNRECOGNIZED,
            DiagnosticActivityKind.MODEL_RESPONSE_FAILED_OTHER,
        )
    },
    DiagnosticActivityKind.MODEL_RESPONSE_CANCELLED: DiagnosticActivitySource.MODEL_GATEWAY,
    DiagnosticActivityKind.AUTHORITATIVE_TOOL_ACTION_STARTED: (
        DiagnosticActivitySource.TOOL_MEDIATOR
    ),
    DiagnosticActivityKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED: (
        DiagnosticActivitySource.TOOL_MEDIATOR
    ),
    DiagnosticActivityKind.AUTHORITATIVE_TOOL_ACTION_FAILED: (
        DiagnosticActivitySource.TOOL_MEDIATOR
    ),
    DiagnosticActivityKind.HOOK_DISPATCH_COMPLETED: DiagnosticActivitySource.HOOK_DISPATCH,
    **{
        kind: DiagnosticActivitySource.AGENT_ADAPTER
        for kind in (
            DiagnosticActivityKind.AGENT_ADAPTER_TRANSPORT_FAILED,
            DiagnosticActivityKind.AGENT_ADAPTER_SESSION_CONTINUITY_FAILED,
            DiagnosticActivityKind.AGENT_ADAPTER_OUTPUT_PARSE_FAILED,
            DiagnosticActivityKind.AGENT_ADAPTER_EVENT_SCHEMA_INVALID,
            DiagnosticActivityKind.AGENT_ADAPTER_SESSION_IDENTITY_INVALID,
            DiagnosticActivityKind.AGENT_ADAPTER_TOOL_ACTION_SCHEMA_INVALID,
            DiagnosticActivityKind.AGENT_ADAPTER_RESULT_CARDINALITY_INVALID,
            DiagnosticActivityKind.AGENT_ADAPTER_RESULT_STATUS_INVALID,
            DiagnosticActivityKind.AGENT_ADAPTER_MODEL_TURN_COUNT_INVALID,
            DiagnosticActivityKind.AGENT_ADAPTER_OTHER_FAILED,
        )
    },
    DiagnosticActivityKind.SUPERVISOR_CHECKPOINT: DiagnosticActivitySource.SUPERVISOR,
}
_ACTIVITY_TRUSTED_PROGRESS = {
    DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED: (TrustedProgressKind.MODEL_RESPONSE_COMPLETED),
    DiagnosticActivityKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED: (
        TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED
    ),
    DiagnosticActivityKind.AGENT_SESSION_TOOL_RESULT_OBSERVED: (
        TrustedProgressKind.AGENT_SESSION_TOOL_COMPLETED
    ),
    DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_COMPLETED: (
        TrustedProgressKind.AGENT_SESSION_TOOL_COMPLETED
    ),
    DiagnosticActivityKind.AGENT_PROCESS_COMPLETED: (TrustedProgressKind.AGENT_PROCESS_COMPLETED),
}


def activity_source_for_kind(
    kind: DiagnosticActivityKind,
) -> DiagnosticActivitySource:
    """Return the fixed payload-free source for a learning Agent activity kind."""

    if type(kind) is not DiagnosticActivityKind:
        raise ValueError("kind must be a DiagnosticActivityKind")
    return _ACTIVITY_SOURCE[kind]


def trusted_progress_kind_for_activity(
    kind: DiagnosticActivityKind,
) -> TrustedProgressKind | None:
    """Project only harness-owned semantic completions into trusted progress."""

    if type(kind) is not DiagnosticActivityKind:
        raise ValueError("kind must be a DiagnosticActivityKind")
    return _ACTIVITY_TRUSTED_PROGRESS.get(kind)


@dataclass(frozen=True)
class DiagnosticActivityObservation:
    """Supervisor-stamped, payload-free evidence about one live diagnostic event."""

    sequence_number: int
    source_sequence_number: int
    observed_monotonic: float
    source: DiagnosticActivitySource
    kind: DiagnosticActivityKind
    trusted_progress_sequence_number: int | None
    gateway_request_sequence_number: int | None = None

    def __post_init__(self) -> None:
        for name in ("sequence_number", "source_sequence_number"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive int")
        _require_finite("observed_monotonic", self.observed_monotonic)
        if type(self.source) is not DiagnosticActivitySource:
            raise ValueError("source must be a DiagnosticActivitySource")
        if type(self.kind) is not DiagnosticActivityKind:
            raise ValueError("kind must be a DiagnosticActivityKind")
        if self.source is not _ACTIVITY_SOURCE[self.kind]:
            raise ValueError("activity source does not match its kind")
        _validate_gateway_request_sequence_number(self.source, self.gateway_request_sequence_number)
        progress_kind = _ACTIVITY_TRUSTED_PROGRESS.get(self.kind)
        if progress_kind is None:
            if self.trusted_progress_sequence_number is not None:
                raise ValueError("untrusted activity cannot name trusted progress")
        elif (
            type(self.trusted_progress_sequence_number) is not int
            or self.trusted_progress_sequence_number <= 0
        ):
            raise ValueError("trusted completion activity must name trusted progress")


def _validate_gateway_request_sequence_number(
    source: DiagnosticActivitySource, value: int | None,
) -> None:
    if value is not None and (
        source is not DiagnosticActivitySource.MODEL_GATEWAY
        or type(value) is not int or value <= 0
    ):
        raise ValueError("gateway request sequence requires a model-gateway positive int")


def validate_diagnostic_activity_trace(
    observations: tuple[DiagnosticActivityObservation, ...],
    *,
    started_monotonic: float,
    ended_monotonic: float,
    trusted_progress_events: tuple[TrustedProgressEvent, ...],
) -> None:
    if type(observations) is not tuple or any(
        type(item) is not DiagnosticActivityObservation for item in observations
    ):
        raise ValueError("activity_observations must contain DiagnosticActivityObservation values")
    if tuple(item.sequence_number for item in observations) != tuple(
        range(1, len(observations) + 1)
    ):
        raise ValueError("activity observation sequence must be consecutive")
    prior_by_source: dict[DiagnosticActivitySource, int] = {}
    for item in observations:
        if not started_monotonic <= item.observed_monotonic <= ended_monotonic:
            raise ValueError("activity observation lies outside the diagnostic interval")
        prior = prior_by_source.get(item.source, 0)
        if item.source_sequence_number <= prior:
            raise ValueError("activity source sequence must increase")
        prior_by_source[item.source] = item.source_sequence_number
    trusted_by_sequence = {event.sequence_number: event for event in trusted_progress_events}
    for item in observations:
        linked_sequence = item.trusted_progress_sequence_number
        if linked_sequence is None:
            continue
        linked = trusted_by_sequence.get(linked_sequence)
        expected_kind = _ACTIVITY_TRUSTED_PROGRESS.get(item.kind)
        if (
            linked is None
            or expected_kind is None
            or linked.kind is not expected_kind
            or linked.observed_monotonic != item.observed_monotonic
        ):
            raise ValueError("activity observations do not match trusted progress")


@dataclass(frozen=True)
class DiagnosticControlCompletion:
    """Typed proof returned by one asynchronous lifecycle operation."""

    step: DiagnosticControlStep

    def __post_init__(self) -> None:
        if type(self.step) is not DiagnosticControlStep:
            raise ValueError("step must be a DiagnosticControlStep")


class DiagnosticControlOperation(Protocol):
    """An already-started control operation with a bounded wait API."""

    def wait(self, timeout_seconds: float) -> DiagnosticControlCompletion | None:
        """Return typed completion, or ``None`` when completion is unproven."""


@dataclass(frozen=True)
class DiagnosticControlStepEvidence:
    step: DiagnosticControlStep
    status: DiagnosticControlStepStatus
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    agent_close_failure: DiagnosticAgentCloseFailureObservation | None = None

    def __post_init__(self) -> None:
        if type(self.step) is not DiagnosticControlStep:
            raise ValueError("step must be a DiagnosticControlStep")
        if type(self.status) is not DiagnosticControlStepStatus:
            raise ValueError("status must be a DiagnosticControlStepStatus")
        started = _require_finite("started_monotonic", self.started_monotonic)
        deadline = _require_finite("deadline_monotonic", self.deadline_monotonic)
        ended = _require_finite("ended_monotonic", self.ended_monotonic)
        if deadline <= started:
            raise ValueError("control deadline must follow its start")
        if ended < started:
            raise ValueError("control end cannot precede its start")
        if self.status is DiagnosticControlStepStatus.DEADLINE_EXCEEDED:
            if ended < deadline:
                raise ValueError("deadline-exceeded control evidence must reach its deadline")
        elif ended >= deadline:
            raise ValueError("non-deadline control evidence must end strictly before deadline")
        if (
            self.agent_close_failure is not None
            and type(self.agent_close_failure) is not DiagnosticAgentCloseFailureObservation
        ):
            raise ValueError("agent_close_failure must be payload-free typed evidence or None")
        if self.agent_close_failure is not None and (
            self.step is not DiagnosticControlStep.REVOKE
            or self.status is DiagnosticControlStepStatus.COMPLETED
        ):
            raise ValueError("Agent close failure detail is valid only for an unproven revoke")


@dataclass(frozen=True)
class DiagnosticStopLifecycleEvidence:
    """Allowlisted evidence for all four cleanup attempts, in protocol order."""

    steps: tuple[DiagnosticControlStepEvidence, ...]
    evidence_id: str
    aggregate_started_monotonic: float
    aggregate_deadline_monotonic: float

    def __post_init__(self) -> None:
        validate_stable_identifier("evidence_id", self.evidence_id)
        expected = tuple(DiagnosticControlStep)
        if type(self.steps) is not tuple or any(
            type(item) is not DiagnosticControlStepEvidence for item in self.steps
        ):
            raise ValueError("steps must contain exact DiagnosticControlStepEvidence values")
        if tuple(item.step for item in self.steps) != expected:
            raise ValueError("lifecycle steps must be revoke, stop, reap, then drain")
        aggregate_started = _require_finite(
            "aggregate_started_monotonic",
            self.aggregate_started_monotonic,
        )
        aggregate_deadline = _require_finite(
            "aggregate_deadline_monotonic",
            self.aggregate_deadline_monotonic,
        )
        if aggregate_deadline <= aggregate_started:
            raise ValueError("aggregate close deadline must follow its start")
        if self.steps[0].started_monotonic < aggregate_started:
            raise ValueError("revoke cannot start before the aggregate close interval")
        aggregate_budget = aggregate_deadline - aggregate_started
        for item in self.steps:
            step_budget = item.deadline_monotonic - item.started_monotonic
            if not isclose(
                step_budget * len(expected),
                aggregate_budget,
                rel_tol=0.0,
                abs_tol=1e-9,
            ):
                raise ValueError(
                    "control step budget must be one quarter of aggregate close budget"
                )
            if (
                item.status is DiagnosticControlStepStatus.COMPLETED
                and item.ended_monotonic >= aggregate_deadline
            ):
                raise ValueError("completed control step must precede the aggregate close deadline")
        previous_end: float | None = None
        for item in self.steps:
            if previous_end is not None and item.started_monotonic < previous_end:
                raise ValueError("lifecycle control intervals must not overlap")
            previous_end = item.ended_monotonic

    @property
    def completed(self) -> bool:
        return all(item.status is DiagnosticControlStepStatus.COMPLETED for item in self.steps)


@dataclass(frozen=True)
class CandidateCompleted(Generic[CandidateT]):
    """A candidate completed strictly before both diagnostic deadlines."""

    candidate: CandidateT
    clock_domain_id: str
    started_monotonic: float
    completed_monotonic: float
    absolute_deadline_monotonic: float
    inactivity_deadline_monotonic: float
    trusted_progress_events: tuple[TrustedProgressEvent, ...]
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _require_finite("started_monotonic", self.started_monotonic)
        completed = _require_finite("completed_monotonic", self.completed_monotonic)
        absolute = _require_finite("absolute_deadline_monotonic", self.absolute_deadline_monotonic)
        inactivity = _require_finite(
            "inactivity_deadline_monotonic", self.inactivity_deadline_monotonic
        )
        if not (started <= completed < min(absolute, inactivity)):
            raise ValueError("candidate completion must precede both diagnostic deadlines")
        if type(self.trusted_progress_events) is not tuple or any(
            type(item) is not TrustedProgressEvent for item in self.trusted_progress_events
        ):
            raise ValueError("trusted progress must contain exact TrustedProgressEvent values")
        last_progress = (
            self.trusted_progress_events[-1].observed_monotonic
            if self.trusted_progress_events
            else started
        )
        validate_trusted_progress_completion(
            self.trusted_progress_events,
            started_monotonic=started,
            completed_monotonic=completed,
            absolute_deadline_monotonic=absolute,
            no_progress_timeout_seconds=inactivity - last_progress,
            expected_inactivity_deadline_monotonic=inactivity,
        )
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=started,
            ended_monotonic=completed,
            trusted_progress_events=self.trusted_progress_events,
        )


@dataclass(frozen=True)
class DiagnosticExecutionFailed:
    """A payload-free diagnostic failure observed before either deadline."""

    clock_domain_id: str
    started_monotonic: float
    failed_monotonic: float
    absolute_deadline_monotonic: float
    inactivity_deadline_monotonic: float
    failure_kind: DiagnosticExecutionFailureKind = DiagnosticExecutionFailureKind.INFRASTRUCTURE
    candidate_snapshot_failure_reason: DiagnosticCandidateSnapshotFailureReason | None = None
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()
    candidate_surface_diagnostic: CandidateSurfaceDiagnostic | None = None

    def __post_init__(self) -> None:
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _require_finite("started_monotonic", self.started_monotonic)
        failed = _require_finite("failed_monotonic", self.failed_monotonic)
        absolute = _require_finite(
            "absolute_deadline_monotonic",
            self.absolute_deadline_monotonic,
        )
        inactivity = _require_finite(
            "inactivity_deadline_monotonic",
            self.inactivity_deadline_monotonic,
        )
        if not started <= failed < min(absolute, inactivity):
            raise ValueError("diagnostic failure must precede both deadlines")
        if type(self.failure_kind) is not DiagnosticExecutionFailureKind:
            raise ValueError("failure_kind must be a DiagnosticExecutionFailureKind")
        if self.candidate_snapshot_failure_reason is not None and (
            self.failure_kind is not DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
            or type(self.candidate_snapshot_failure_reason)
            is not DiagnosticCandidateSnapshotFailureReason
        ):
            raise ValueError("candidate snapshot reason requires a candidate snapshot failure")
        _validate_candidate_surface_diagnostic(
            self.candidate_surface_diagnostic, self.failure_kind, self.candidate_snapshot_failure_reason)
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=started,
            ended_monotonic=failed,
            trusted_progress_events=self.trusted_progress_events,
        )


@dataclass(frozen=True)
class DiagnosticStopped:
    """The deadline fired and the Agent was fully revoked, stopped, and drained."""

    stop_evidence: AgentPhaseStopEvidence
    lifecycle: DiagnosticStopLifecycleEvidence
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        if type(self.stop_evidence) is not AgentPhaseStopEvidence:
            raise ValueError("stop_evidence must be exact AgentPhaseStopEvidence")
        if type(self.lifecycle) is not DiagnosticStopLifecycleEvidence:
            raise ValueError("lifecycle must be exact DiagnosticStopLifecycleEvidence")
        if not self.lifecycle.completed:
            raise ValueError("DiagnosticStopped requires a completed stop lifecycle")
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=self.stop_evidence.started_monotonic,
            ended_monotonic=self.stop_evidence.stopped_monotonic,
            trusted_progress_events=self.trusted_progress_events,
        )


@dataclass(frozen=True)
class DiagnosticStopBlocked:
    """A deadline fired, but at least one cleanup operation is unproven."""

    stop_evidence: AgentPhaseStopEvidence
    lifecycle: DiagnosticStopLifecycleEvidence
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        if type(self.stop_evidence) is not AgentPhaseStopEvidence:
            raise ValueError("stop_evidence must be exact AgentPhaseStopEvidence")
        if type(self.lifecycle) is not DiagnosticStopLifecycleEvidence:
            raise ValueError("lifecycle must be exact DiagnosticStopLifecycleEvidence")
        if self.lifecycle.completed:
            raise ValueError("DiagnosticStopBlocked requires an unproven lifecycle step")
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=self.stop_evidence.started_monotonic,
            ended_monotonic=self.stop_evidence.stopped_monotonic,
            trusted_progress_events=self.trusted_progress_events,
        )


DiagnosticSupervisionResult: TypeAlias = (
    CandidateCompleted[CandidateT]
    | DiagnosticExecutionFailed
    | DiagnosticStopped
    | DiagnosticStopBlocked
)


@dataclass(frozen=True)
class _CandidateEvent(Generic[CandidateT]):
    candidate: CandidateT
    observed_monotonic: float


@dataclass(frozen=True)
class _ProgressEvent:
    event: TrustedProgressEvent


@dataclass(frozen=True)
class _ActivityEvent:
    observation: DiagnosticActivityObservation
    trusted_progress: TrustedProgressEvent | None


@dataclass(frozen=True)
class _FailedEvent:
    observed_monotonic: float
    failure_kind: DiagnosticExecutionFailureKind
    candidate_snapshot_failure_reason: DiagnosticCandidateSnapshotFailureReason | None
    candidate_surface_diagnostic: CandidateSurfaceDiagnostic | None = None


_SupervisorEvent: TypeAlias = (
    _CandidateEvent[object] | _ProgressEvent | _ActivityEvent | _FailedEvent
)


class DiagnosticEventSink(Generic[CandidateT]):
    """Thread-safe, timestamping ingress exposed to the asynchronous handle.

    There is intentionally no stdout, text, raw-log, or heartbeat payload method.
    An allowlisted, rate-limited output-observed fact may enter the activity trace,
    but it cannot enter the trusted liveness chain or extend inactivity.
    """

    def __init__(
        self,
        *,
        events: Queue[_SupervisorEvent],
        monotonic_clock: Callable[[], float],
        started_monotonic: float,
    ) -> None:
        self._events = events
        self._clock = monotonic_clock
        self._started = started_monotonic
        self._lock = Lock()
        self._closed = False
        self._last_observed = started_monotonic
        self._next_progress_sequence = 1
        self._next_activity_sequence = 1
        self._last_source_sequence: dict[DiagnosticActivitySource, int] = {}

    def trusted_progress(self, kind: TrustedProgressKind) -> bool:
        """Publish one trusted control-plane event, stamped by the supervisor clock."""

        if type(kind) is not TrustedProgressKind:
            raise ValueError("kind must be a TrustedProgressKind")
        with self._lock:
            if self._closed:
                return False
            observed = self._observe_clock()
            event = TrustedProgressEvent(
                sequence_number=self._next_progress_sequence,
                observed_monotonic=observed,
                kind=kind,
            )
            self._next_progress_sequence += 1
            self._events.put(_ProgressEvent(event))
            return True

    def observe_activity(
        self,
        kind: DiagnosticActivityKind,
        *,
        source_sequence_number: int,
        gateway_request_sequence_number: int | None = None,
    ) -> bool:
        """Publish allowlisted activity; only semantic completions extend liveness."""

        if type(kind) is not DiagnosticActivityKind:
            raise ValueError("kind must be a DiagnosticActivityKind")
        if type(source_sequence_number) is not int or source_sequence_number <= 0:
            raise ValueError("source_sequence_number must be a positive int")
        source = _ACTIVITY_SOURCE[kind]
        _validate_gateway_request_sequence_number(source, gateway_request_sequence_number)
        with self._lock:
            if self._closed:
                return False
            prior = self._last_source_sequence.get(source, 0)
            if source_sequence_number <= prior:
                raise ValueError("activity source sequence must strictly increase")
            observed = self._observe_clock()
            progress_kind = _ACTIVITY_TRUSTED_PROGRESS.get(kind)
            trusted_progress = None
            trusted_sequence = None
            if progress_kind is not None:
                trusted_sequence = self._next_progress_sequence
                trusted_progress = TrustedProgressEvent(
                    sequence_number=trusted_sequence,
                    observed_monotonic=observed,
                    kind=progress_kind,
                )
                self._next_progress_sequence += 1
            observation = DiagnosticActivityObservation(
                sequence_number=self._next_activity_sequence,
                source_sequence_number=source_sequence_number,
                observed_monotonic=observed,
                source=source,
                kind=kind,
                trusted_progress_sequence_number=trusted_sequence,
                gateway_request_sequence_number=gateway_request_sequence_number,
            )
            self._next_activity_sequence += 1
            self._last_source_sequence[source] = source_sequence_number
            self._events.put(_ActivityEvent(observation, trusted_progress))
            return True

    def candidate_completed(self, candidate: CandidateT) -> bool:
        """Queue an opaque candidate; final acceptance belongs to the supervisor."""

        with self._lock:
            if self._closed:
                return False
            observed = self._observe_clock()
            self._events.put(_CandidateEvent(candidate, observed))
            return True

    def candidate_failed(
        self,
        failure_kind: DiagnosticExecutionFailureKind = (
            DiagnosticExecutionFailureKind.INFRASTRUCTURE
        ),
        *,
        candidate_snapshot_failure_reason: (DiagnosticCandidateSnapshotFailureReason | None) = None,
        candidate_surface_diagnostic: CandidateSurfaceDiagnostic | None = None,
    ) -> bool:
        """Queue a payload-free terminal failure for immediate arbitration."""

        if type(failure_kind) is not DiagnosticExecutionFailureKind:
            raise ValueError("failure_kind must be a DiagnosticExecutionFailureKind")
        if candidate_snapshot_failure_reason is not None and (
            failure_kind is not DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
            or type(candidate_snapshot_failure_reason)
            is not DiagnosticCandidateSnapshotFailureReason
        ):
            raise ValueError("candidate snapshot reason requires a candidate snapshot failure")
        _validate_candidate_surface_diagnostic(
            candidate_surface_diagnostic, failure_kind, candidate_snapshot_failure_reason)
        with self._lock:
            if self._closed:
                return False
            observed = self._observe_clock()
            self._events.put(
                _FailedEvent(
                    observed,
                    failure_kind,
                    candidate_snapshot_failure_reason,
                    candidate_surface_diagnostic,
                )
            )
            return True

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _observe_clock(self) -> float:
        observed = _require_finite("event observed_monotonic", self._clock())
        if observed < self._started or observed < self._last_observed:
            raise ValueError("diagnostic event clock moved backwards")
        self._last_observed = observed
        return observed


class LearningDiagnosticHandle(Protocol[CandidateT]):
    """Adapter for an Agent invocation and its isolated cleanup controls.

    ``start_async`` must return after starting the Agent in a separate execution
    context.  In particular, it must not wait for a synchronous provider call.
    It may publish candidate completion only after the harness has frozen the
    evaluator snapshot and revoked that Agent invocation's candidate write grant.
    Each ``begin_*`` method must start that operation without waiting for its
    completion and return a waitable proof handle.
    """

    def start_async(self, events: DiagnosticEventSink[CandidateT]) -> None:
        ...

    def begin_revoke(self) -> DiagnosticControlOperation:
        ...

    def begin_stop(self) -> DiagnosticControlOperation:
        ...

    def begin_reap(self) -> DiagnosticControlOperation:
        ...

    def begin_drain(self) -> DiagnosticControlOperation:
        ...


class _QueueEventWaiter:
    def wait(
        self,
        events: Queue[_SupervisorEvent],
        timeout_seconds: float,
    ) -> _SupervisorEvent | None:
        try:
            return events.get(timeout=timeout_seconds)
        except Empty:
            return None


class DiagnosticEventWaiter(Protocol):
    """Injectable wait seam used by deterministic clock tests."""

    def wait(
        self,
        events: Queue[_SupervisorEvent],
        timeout_seconds: float,
    ) -> _SupervisorEvent | None:
        ...


class LearningDiagnosticSupervisor:
    """Own the event race, deadlines, and exactly-once stop lifecycle."""

    def __init__(
        self,
        *,
        monotonic_clock: Callable[[], float] = time.monotonic,
        event_waiter: DiagnosticEventWaiter | None = None,
        clock_domain_id: str = LEARNING_DIAGNOSTIC_CLOCK_DOMAIN_ID,
    ) -> None:
        validate_stable_identifier("clock_domain_id", clock_domain_id)
        self._clock = monotonic_clock
        self._event_waiter = event_waiter or _QueueEventWaiter()
        self._clock_domain_id = clock_domain_id

    def supervise(
        self,
        handle: LearningDiagnosticHandle[CandidateT],
        *,
        absolute_timeout_seconds: int,
        no_progress_timeout_seconds: int,
        control_operation_timeout_seconds: float,
        stop_lifecycle_evidence_id: str,
        activity_observer: Callable[[DiagnosticActivityObservation], None] | None = None,
        control_observer: Callable[[DiagnosticControlStepEvidence], None] | None = None,
        supervision_checkpoint_interval_seconds: float | None = None,
    ) -> DiagnosticSupervisionResult[CandidateT]:
        """Run until an admissible candidate or a fully attempted stop lifecycle."""

        control_timeout = _require_positive_seconds(
            "control_operation_timeout_seconds", control_operation_timeout_seconds
        )
        validate_stable_identifier(
            "stop_lifecycle_evidence_id",
            stop_lifecycle_evidence_id,
        )
        if activity_observer is not None and not callable(activity_observer):
            raise ValueError("activity_observer must be callable or None")
        if control_observer is not None and not callable(control_observer):
            raise ValueError("control_observer must be callable or None")
        checkpoint_interval = (
            None
            if supervision_checkpoint_interval_seconds is None
            else _require_positive_seconds(
                "supervision_checkpoint_interval_seconds",
                supervision_checkpoint_interval_seconds,
            )
        )
        started = _require_finite("started_monotonic", self._clock())
        liveness = AgentPhaseLivenessController(
            started_monotonic=started,
            absolute_timeout_seconds=absolute_timeout_seconds,
            no_progress_timeout_seconds=no_progress_timeout_seconds,
        )
        queue: Queue[_SupervisorEvent] = Queue()
        sink: DiagnosticEventSink[CandidateT] = DiagnosticEventSink(
            events=queue,
            monotonic_clock=self._clock,
            started_monotonic=started,
        )
        handle.start_async(sink)
        accepted_progress: list[TrustedProgressEvent] = []
        accepted_activity: list[DiagnosticActivityObservation] = []
        checkpoint_source_sequence = 0
        next_checkpoint = None if checkpoint_interval is None else started + checkpoint_interval

        while True:
            observed_now = _require_finite("now_monotonic", self._clock())
            stop = liveness.stop_evidence(now_monotonic=observed_now)
            if stop is not None:
                raced = self._resolve_deadline_race(
                    queue,
                    sink=sink,
                    liveness=liveness,
                    accepted_progress=accepted_progress,
                    accepted_activity=accepted_activity,
                    started_monotonic=started,
                    activity_observer=activity_observer,
                )
                if type(raced) in (CandidateCompleted, DiagnosticExecutionFailed):
                    return raced
                if raced is None:
                    continue
                return self._stop(
                    handle,
                    sink=sink,
                    stop_evidence=raced,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                    control_operation_timeout_seconds=control_timeout,
                    stop_lifecycle_evidence_id=stop_lifecycle_evidence_id,
                    control_observer=control_observer,
                )
            if next_checkpoint is not None and observed_now >= next_checkpoint:
                checkpoint_source_sequence += 1
                sink.observe_activity(
                    DiagnosticActivityKind.SUPERVISOR_CHECKPOINT,
                    source_sequence_number=checkpoint_source_sequence,
                )
                assert checkpoint_interval is not None
                while next_checkpoint <= observed_now:
                    next_checkpoint += checkpoint_interval
                continue
            next_deadline = min(
                liveness.absolute_deadline_monotonic,
                liveness.inactivity_deadline_monotonic,
            )
            next_wakeup = (
                next_deadline if next_checkpoint is None else min(next_deadline, next_checkpoint)
            )
            event = self._event_waiter.wait(queue, next_wakeup - observed_now)
            if event is None:
                continue
            event_time = (
                event.event.observed_monotonic
                if type(event) is _ProgressEvent
                else event.observation.observed_monotonic
                if type(event) is _ActivityEvent
                else event.observed_monotonic
            )
            stop = liveness.stop_evidence(now_monotonic=event_time)
            if stop is not None:
                return self._stop(
                    handle,
                    sink=sink,
                    stop_evidence=stop,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                    control_operation_timeout_seconds=control_timeout,
                    stop_lifecycle_evidence_id=stop_lifecycle_evidence_id,
                    control_observer=control_observer,
                )
            if type(event) is _ProgressEvent:
                liveness.observe(event.event)
                accepted_progress.append(event.event)
                continue
            if type(event) is _ActivityEvent:
                accepted_activity.append(event.observation)
                if activity_observer is not None:
                    activity_observer(event.observation)
                if event.trusted_progress is not None:
                    liveness.observe(event.trusted_progress)
                    accepted_progress.append(event.trusted_progress)
                continue
            if type(event) is _FailedEvent:
                sink.close()
                return DiagnosticExecutionFailed(
                    clock_domain_id=self._clock_domain_id,
                    started_monotonic=started,
                    failed_monotonic=event.observed_monotonic,
                    absolute_deadline_monotonic=liveness.absolute_deadline_monotonic,
                    inactivity_deadline_monotonic=liveness.inactivity_deadline_monotonic,
                    failure_kind=event.failure_kind,
                    candidate_snapshot_failure_reason=(event.candidate_snapshot_failure_reason),
                    candidate_surface_diagnostic=event.candidate_surface_diagnostic,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                )
            if type(event) is not _CandidateEvent:  # pragma: no cover - private queue invariant
                raise RuntimeError("diagnostic event queue contained an unknown event")
            sink.close()
            return CandidateCompleted(
                candidate=event.candidate,
                clock_domain_id=self._clock_domain_id,
                started_monotonic=started,
                completed_monotonic=event.observed_monotonic,
                absolute_deadline_monotonic=liveness.absolute_deadline_monotonic,
                inactivity_deadline_monotonic=liveness.inactivity_deadline_monotonic,
                trusted_progress_events=tuple(accepted_progress),
                activity_observations=tuple(accepted_activity),
            )

    def _resolve_deadline_race(
        self,
        events: Queue[_SupervisorEvent],
        *,
        sink: DiagnosticEventSink[CandidateT],
        liveness: AgentPhaseLivenessController,
        accepted_progress: list[TrustedProgressEvent],
        accepted_activity: list[DiagnosticActivityObservation],
        started_monotonic: float,
        activity_observer: Callable[[DiagnosticActivityObservation], None] | None,
    ) -> CandidateCompleted[CandidateT] | DiagnosticExecutionFailed | AgentPhaseStopEvidence | None:
        """Atomically admit pre-deadline queued events before closing the ingress."""

        with sink._lock:
            while True:
                try:
                    event = events.get_nowait()
                except Empty:
                    break
                event_time = (
                    event.event.observed_monotonic
                    if type(event) is _ProgressEvent
                    else event.observation.observed_monotonic
                    if type(event) is _ActivityEvent
                    else event.observed_monotonic
                )
                stop = liveness.stop_evidence(now_monotonic=event_time)
                if stop is not None:
                    sink._closed = True
                    return stop
                if type(event) is _ProgressEvent:
                    liveness.observe(event.event)
                    accepted_progress.append(event.event)
                    continue
                if type(event) is _ActivityEvent:
                    accepted_activity.append(event.observation)
                    if activity_observer is not None:
                        activity_observer(event.observation)
                    if event.trusted_progress is not None:
                        liveness.observe(event.trusted_progress)
                        accepted_progress.append(event.trusted_progress)
                    continue
                if type(event) is _FailedEvent:
                    sink._closed = True
                    return DiagnosticExecutionFailed(
                        clock_domain_id=self._clock_domain_id,
                        started_monotonic=started_monotonic,
                        failed_monotonic=event.observed_monotonic,
                        absolute_deadline_monotonic=(liveness.absolute_deadline_monotonic),
                        inactivity_deadline_monotonic=(liveness.inactivity_deadline_monotonic),
                        failure_kind=event.failure_kind,
                        candidate_snapshot_failure_reason=(event.candidate_snapshot_failure_reason),
                        candidate_surface_diagnostic=event.candidate_surface_diagnostic,
                        trusted_progress_events=tuple(accepted_progress),
                        activity_observations=tuple(accepted_activity),
                    )
                if type(event) is not _CandidateEvent:  # pragma: no cover
                    raise RuntimeError("diagnostic event queue contained an unknown event")
                sink._closed = True
                return CandidateCompleted(
                    candidate=event.candidate,
                    clock_domain_id=self._clock_domain_id,
                    started_monotonic=started_monotonic,
                    completed_monotonic=event.observed_monotonic,
                    absolute_deadline_monotonic=liveness.absolute_deadline_monotonic,
                    inactivity_deadline_monotonic=liveness.inactivity_deadline_monotonic,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                )
            now = _require_finite("deadline arbitration monotonic", self._clock())
            stop = liveness.stop_evidence(now_monotonic=now)
            if stop is not None:
                sink._closed = True
            return stop

    def _stop(
        self,
        handle: LearningDiagnosticHandle[CandidateT],
        *,
        sink: DiagnosticEventSink[CandidateT],
        stop_evidence: AgentPhaseStopEvidence,
        trusted_progress_events: tuple[TrustedProgressEvent, ...],
        activity_observations: tuple[DiagnosticActivityObservation, ...],
        control_operation_timeout_seconds: float,
        stop_lifecycle_evidence_id: str,
        control_observer: Callable[[DiagnosticControlStepEvidence], None] | None,
    ) -> DiagnosticStopped | DiagnosticStopBlocked:
        sink.close()
        observed_close_start = _require_finite(
            "aggregate close started_monotonic",
            self._clock(),
        )
        close_clock_rolled_back = observed_close_start < stop_evidence.stopped_monotonic
        aggregate_close_start = max(
            observed_close_start,
            stop_evidence.stopped_monotonic,
        )
        aggregate_close_deadline = aggregate_close_start + (4 * control_operation_timeout_seconds)
        starters: tuple[
            tuple[DiagnosticControlStep, Callable[[], DiagnosticControlOperation]], ...
        ] = (
            (DiagnosticControlStep.REVOKE, handle.begin_revoke),
            (DiagnosticControlStep.STOP, handle.begin_stop),
            (DiagnosticControlStep.REAP, handle.begin_reap),
            (DiagnosticControlStep.DRAIN, handle.begin_drain),
        )
        step_evidence: list[DiagnosticControlStepEvidence] = []
        for step, starter in starters:
            evidence = self._run_control_step(
                step,
                starter,
                timeout_seconds=control_operation_timeout_seconds,
                not_before_monotonic=(
                    step_evidence[-1].ended_monotonic if step_evidence else aggregate_close_start
                ),
                aggregate_deadline_monotonic=aggregate_close_deadline,
                aggregate_clock_unproven=(close_clock_rolled_back and not step_evidence),
            )
            step_evidence.append(evidence)
            if control_observer is not None:
                control_observer(evidence)
        lifecycle = DiagnosticStopLifecycleEvidence(
            tuple(step_evidence),
            stop_lifecycle_evidence_id,
            aggregate_started_monotonic=aggregate_close_start,
            aggregate_deadline_monotonic=aggregate_close_deadline,
        )
        if lifecycle.completed:
            return DiagnosticStopped(
                stop_evidence=stop_evidence,
                lifecycle=lifecycle,
                trusted_progress_events=trusted_progress_events,
                activity_observations=activity_observations,
            )
        return DiagnosticStopBlocked(
            stop_evidence=stop_evidence,
            lifecycle=lifecycle,
            trusted_progress_events=trusted_progress_events,
            activity_observations=activity_observations,
        )

    def _run_control_step(
        self,
        step: DiagnosticControlStep,
        start_operation: Callable[[], DiagnosticControlOperation],
        *,
        timeout_seconds: float,
        not_before_monotonic: float | None,
        aggregate_deadline_monotonic: float,
        aggregate_clock_unproven: bool,
    ) -> DiagnosticControlStepEvidence:
        observed_start = _require_finite("control started_monotonic", self._clock())
        prior_end = (
            None
            if not_before_monotonic is None
            else _require_finite(
                "control not_before_monotonic",
                not_before_monotonic,
            )
        )
        start_clock_rolled_back = prior_end is not None and observed_start < prior_end
        started = observed_start if prior_end is None else max(observed_start, prior_end)
        deadline = started + timeout_seconds
        aggregate_remaining_seconds = max(
            0.0,
            aggregate_deadline_monotonic - started,
        )
        bounded_wait_seconds = min(
            timeout_seconds,
            aggregate_remaining_seconds,
        )
        aggregate_wait_limited = bounded_wait_seconds < timeout_seconds
        finished = Event()
        outcome: list[object] = []
        agent_close_failures: list[DiagnosticAgentCloseFailureObservation] = []

        def invoke_and_wait() -> None:
            previous_signal_mask: set[signal.Signals] | None = None
            try:
                previous_signal_mask = signal.pthread_sigmask(
                    signal.SIG_BLOCK,
                    {signal.SIGALRM},
                )
                operation = start_operation()
                outcome.append(operation.wait(bounded_wait_seconds))
                failure = getattr(operation, "agent_close_failure", None)
                if type(failure) is DiagnosticAgentCloseFailureObservation:
                    agent_close_failures.append(failure)
            except BaseException:
                outcome.clear()
                outcome.append(_ControlOperationFailed())
            finally:
                if previous_signal_mask is not None:
                    try:
                        signal.pthread_sigmask(
                            signal.SIG_SETMASK,
                            previous_signal_mask,
                        )
                    except BaseException:
                        outcome.clear()
                        outcome.append(_ControlOperationFailed())
                finished.set()

        Thread(
            target=invoke_and_wait,
            name=f"learning-diagnostic-{step.value}",
            daemon=True,
        ).start()
        completed_in_time = finished.wait(bounded_wait_seconds)
        observed_end = _require_finite("control ended_monotonic", self._clock())
        end_clock_rolled_back = observed_end < observed_start or observed_end < started
        aggregate_deadline_reached = (
            started >= aggregate_deadline_monotonic or observed_end >= aggregate_deadline_monotonic
        )
        ended = max(started, observed_end)
        if not completed_in_time and aggregate_wait_limited:
            status = DiagnosticControlStepStatus.COMPLETION_UNPROVEN
        elif not completed_in_time:
            status = DiagnosticControlStepStatus.DEADLINE_EXCEEDED
            ended = max(ended, deadline)
        elif ended >= deadline:
            status = DiagnosticControlStepStatus.DEADLINE_EXCEEDED
        elif (
            start_clock_rolled_back
            or end_clock_rolled_back
            or aggregate_clock_unproven
            or aggregate_deadline_reached
        ):
            status = DiagnosticControlStepStatus.COMPLETION_UNPROVEN
        elif len(outcome) != 1 or type(outcome[0]) is _ControlOperationFailed:
            status = DiagnosticControlStepStatus.OPERATION_FAILED
        elif type(outcome[0]) is not DiagnosticControlCompletion or outcome[0].step is not step:
            status = DiagnosticControlStepStatus.COMPLETION_UNPROVEN
        else:
            status = DiagnosticControlStepStatus.COMPLETED
        return DiagnosticControlStepEvidence(
            step=step,
            status=status,
            started_monotonic=started,
            deadline_monotonic=deadline,
            ended_monotonic=ended,
            agent_close_failure=(
                agent_close_failures[0]
                if step is DiagnosticControlStep.REVOKE
                and status is not DiagnosticControlStepStatus.COMPLETED
                and len(agent_close_failures) == 1
                else None
            ),
        )


@dataclass(frozen=True)
class _ControlOperationFailed:
    pass
