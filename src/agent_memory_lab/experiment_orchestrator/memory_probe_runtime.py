"""Provider-backed probe adapter using the existing isolated Docker runtime.

This diagnostic adapter does not dispatch a learning-v1 manifest or claim its
admission. It re-admits frozen images, recompiles evaluation semantics, and uses
the same cancellable phase, read-only capture, gateway and cleanup boundaries.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import threading
import time
import traceback
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from agent_memory_lab.authentication import CodingTaskGatewayIdentity
from agent_memory_lab.cli.build_application import ExecutionEvaluatorCatalogBinding
from agent_memory_lab.execution.environment_cleanup import execute_environment_cleanup_commands
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    CandidateCompleted, DiagnosticActivityKind, DiagnosticActivityObservation, DiagnosticActivitySource,
    DiagnosticStopped, DiagnosticStopBlocked, LearningDiagnosticSupervisor,
    DiagnosticExecutionFailed, DiagnosticExecutionFailureKind, DiagnosticCandidateSnapshotFailureReason,
    DiagnosticCandidateEvidenceFailure,
    DiagnosticAgentCloseOperation,
)
from agent_memory_lab.models.evaluation import candidate_surface_diagnostic_projection
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationCompleted, LearningOperationPhase, LearningOperationStopped,
    LearningOperationSupervisor,
)
from agent_memory_lab.execution.learning_liveness import TrustedProgressEvent, TrustedProgressKind
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningDiagnosticOperation, ProductionLearningDiagnosticHandleAdapter,
)
from agent_memory_lab.execution.learning_production_source import (
    ProductionLearningPositionSource, ProductionLearningPositionSourceFactory,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningCaptureEvidence, LearningCaptureReadOnlyWorkspaceLease, LearningDiagnosticAttemptRequest,
    LearningPositionOpenFailed, LearningPositionOpenRequest, LearningPublishedFeedback,
)
from agent_memory_lab.experiment_orchestrator.learning_production_application import (
    load_frozen_learning_runtime, SCENARIO_STORE_PATH,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution, _write_json
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import (
    build_probe_run_plan, probe_policies, project_probe_catalog,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_capture import ProbeSuccessCaptureRequest
from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import (
    CAPTURE_MEMORY_SCOPE_ID, CAPTURE_RELATIVE_PATH, CAPTURE_WORKSPACE_PATH,
    MemoryProbeCaptureMechanism,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    SourceValidatedMemory, build_success_capture_prompt, read_success_capture,
    MemoryExposureEvent, make_memory_event,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory, build_transferable_capture_prompt, read_transferable_capture,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task
from agent_memory_lab.implementations.execution.production_docker import (
    LearningRunEnvironmentRequest, ProductionDockerExecutionEnvironmentRuntime,
)
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.interfaces.coding_agent import (
    CodingAgent, CodingTaskSession, CodingAgentError, AgentOutputParserError,
    AgentSessionContinuityError, AgentTransportError,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence, AgentPhaseUsageEvidence, AttemptGrantState, AuthoritativeGatewayCloseEvidence,
)
from agent_memory_lab.models.learning_production import ExternallySupervisedOpenAgentPhaseRequest
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.learning_protocol import LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID
from agent_memory_lab.models.learning_execution import (
    LEARNING_ENVIRONMENT_OPEN_FAILURE_SUBREASONS, LEARNING_POSITION_OPEN_FAILURE_REASONS,
    LearningPartialReason, LearningPartialSubreason,
)
from agent_memory_lab.models.learning_plan import learning_run_plan_payload
from agent_memory_lab.models.experiment import RuntimeContractPin
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
from agent_memory_lab.model_gateway.attempt_grant import (
    parse_gateway_model_runtime_observation_payload, AgentPhaseClosePartialEvidence,
    AgentPhaseCloseFailureReason,
)
from agent_memory_lab.models.run_records import AgentPhaseClosePartialRecord, AgentPhaseCloseFailureKind
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import FrozenPandasSelection


CAPTURE_FORMATS = ("original-card-v1", "transferable-lesson-v2")


def _capture_format(value: object) -> str:
    if type(value) is not str or value not in CAPTURE_FORMATS:
        raise ValueError("unsupported probe capture format")
    return value


def _probe_memory_event(memory, **facts):
    if type(memory) is FrozenPandasSelection:
        return memory.event(**facts)
    if type(memory) is TransferableLessonMemory:
        return MemoryExposureEvent(
            memory_id=memory.memory_id, content_sha256=memory.content_sha256,
            **{"occurred_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
               **facts},
        ).to_dict()
    return make_memory_event(memory, **facts).to_dict()


def _safe_exception_frames(error: BaseException) -> list[dict]:
    """Bounded code locations only: never source lines, locals, or messages."""
    return [{"file": Path(frame.f_code.co_filename).name,
             "function": frame.f_code.co_name, "line": line}
            for frame, line in list(traceback.walk_tb(error.__traceback__))[-24:]]


def _safe_position_open_failure(error: BaseException) -> dict[str, str]:
    """Export only exact, allowlisted position-open enums, never exception text."""
    if type(error) is not LearningPositionOpenFailed:
        return {}
    reason = error.failure_code
    if (type(reason) is not LearningPartialReason
            or reason not in LEARNING_POSITION_OPEN_FAILURE_REASONS
            or reason is LearningPartialReason.POSITION_OPEN_FAILED):
        return {}
    facts = {"position_open_failure_code": reason.value}
    subreason = error.position_environment_open_failure_reason
    if (reason is LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED
            and type(subreason) is LearningPartialSubreason
            and subreason in LEARNING_ENVIRONMENT_OPEN_FAILURE_SUBREASONS):
        facts["position_environment_open_failure_reason"] = subreason.value
    return facts


def _safe_diagnostic_activity_summary(result) -> dict | None:
    """Count control-plane enums and bounded request lineage, never quality/cleanup."""
    if type(result) not in (DiagnosticStopped, DiagnosticStopBlocked, DiagnosticExecutionFailed, CandidateCompleted):
        return None
    activity = result.activity_observations
    progress = result.trusted_progress_events
    if (type(activity) is not tuple or type(progress) is not tuple
            or any(type(item) is not DiagnosticActivityObservation
                   or type(item.kind) is not DiagnosticActivityKind for item in activity)
            or any(type(item) is not TrustedProgressEvent
                   or type(item.kind) is not TrustedProgressKind for item in progress)):
        return {"status": "unavailable", "reason": "activity_evidence_invalid"}
    try:
        for item in activity:
            replace(item)  # Recheck enum/source/ordinal fields before serializing.
    except (TypeError, ValueError):
        return {"status": "unavailable", "reason": "activity_evidence_invalid"}
    activity_counts = dict(sorted(Counter(item.kind.value for item in activity).items()))
    gateway = [item for item in activity if item.source is DiagnosticActivitySource.MODEL_GATEWAY]
    return {
        "schema": "memory-probe-v1.diagnostic-activity-summary/v1",
        "status": "observed",
        "activity_counts": activity_counts,
        "trusted_progress_counts": dict(sorted(Counter(item.kind.value for item in progress).items())),
        "result_success_observed": bool(activity_counts.get(
            DiagnosticActivityKind.AGENT_SESSION_RESULT_SUCCESS_OBSERVED.value, 0)),
        "process_exit_observed": any(activity_counts.get(kind.value, 0) for kind in (
            DiagnosticActivityKind.AGENT_PROCESS_EXIT_ZERO_OBSERVED,
            DiagnosticActivityKind.AGENT_PROCESS_EXIT_NONZERO_OBSERVED)),
        "gateway_event_count": len(gateway),
        "gateway_events_truncated": len(gateway) > 256,
        "gateway_events": [{"source_sequence_number": item.source_sequence_number,
            "gateway_request_sequence_number": item.gateway_request_sequence_number,
            "kind": item.kind.value, "observed_monotonic": item.observed_monotonic}
            for item in gateway[-256:]],
    }


def _safe_capture_operation_stop(result) -> dict | None:
    """Project typed capture control evidence, never operation/activity payloads."""
    if (type(result) is not LearningOperationStopped
            or result.phase is not LearningOperationPhase.CAPTURE):
        return None
    return {
        "phase": result.phase.value,
        "clock_domain_id": result.clock_domain_id,
        "started_monotonic": result.started_monotonic,
        "stopped_monotonic": result.stopped_monotonic,
        "deadline_monotonic": result.deadline_monotonic,
        "lifecycle": asdict(result.lifecycle),
    }


def _safe_diagnostic_failure_observation(position, operation, result, *, run_id: str,
        coding_task_id: str, session_id: str, attempt_id: str, task_position: int) -> dict | None:
    """Observe a typed failure and its owned callback without promoting proof.

    No message, provider output, candidate path, arbitrary safe_reason attribute,
    gateway usage or cleanup verdict is derived from exception/class metadata.
    """
    if type(result) is not DiagnosticExecutionFailed:
        return None
    facts = {"schema": "memory-probe-v1.diagnostic-failure-observation/v1",
        "failure_kind": (result.failure_kind.value
            if type(result.failure_kind) is DiagnosticExecutionFailureKind else None),
        "operation": {"status": "unavailable", "reason": "operation_identity_unproven"},
        "scope": "Typed failure/callback observation only; not gateway, candidate or cleanup evidence."}
    reason = result.candidate_snapshot_failure_reason
    if type(reason) is DiagnosticCandidateSnapshotFailureReason:
        facts["candidate_snapshot_failure_reason"] = reason.value
    if (type(position) is not ProductionLearningPositionSource
            or type(operation) is not DockerLearningDiagnosticOperation):
        return facts
    try:
        opened, request = position._request, operation._request
        if (position._active_diagnostic_operation is not operation
                or operation._environment is not position._task_environment
                or type(opened) is not LearningPositionOpenRequest
                or (opened.run_id, opened.coding_task_id, opened.task_position)
                   != (run_id, coding_task_id, task_position)
                or position.session_id != session_id
                or type(request) is not ExternallySupervisedOpenAgentPhaseRequest
                or request.learning_phase is not LearningWorkPhase.DIAGNOSTIC
                or request.attempt_id != attempt_id):
            return facts
        # candidate_failed publishes after this owned error is set but before
        # _done. This metadata is not terminal phase/gateway/cleanup proof.
        error = operation.error
        if not isinstance(error, BaseException):
            return facts
        observed = {"status": "observed", "exception_class": None,
            "exception_frames": [], "failure_stage": None,
            "close_failure": {"status": "unavailable", "reason": "typed_partial_close_unavailable"}}
        stage = operation.failure_observation_stage
        if stage in ("phase_open", "agent_callback", "phase_close", "phase_evidence",
                     "candidate_evidence", "completion_publish"):
            observed["failure_stage"] = stage
        cls = type(error)
        if ((cls.__module__ == "builtins" or cls.__module__.startswith("agent_memory_lab."))
                and cls.__name__.isidentifier() and len(cls.__name__) <= 96):
            observed["exception_class"] = cls.__name__
        # Traceback metadata is restricted to this trusted source tree. Test,
        # native/candidate and dynamic filenames/functions never enter the facts.
        source_root = Path(__file__).resolve().parents[2] / "agent_memory_lab"
        for frame, line in list(traceback.walk_tb(error.__traceback__))[-24:]:
            path, function = Path(frame.f_code.co_filename), frame.f_code.co_name
            if (path.resolve().is_relative_to(source_root) and function.isidentifier()
                    and len(function) <= 96):
                observed["exception_frames"].append({"file": path.name, "function": function, "line": line})
        if type(error) in (CodingAgentError, AgentOutputParserError,
                           AgentSessionContinuityError, AgentTransportError):
            safe_reason = error.safe_reason_code
            if type(safe_reason) is str and safe_reason in CodingAgentError._SAFE_REASON_CODES:
                observed["agent_adapter_safe_reason"] = safe_reason
        if (type(error) is DiagnosticCandidateEvidenceFailure
                and error.failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
                and error.candidate_snapshot_failure_reason
                    is DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED
                and result.failure_kind is error.failure_kind
                and result.candidate_snapshot_failure_reason is error.candidate_snapshot_failure_reason):
            diagnostic = getattr(error, "candidate_surface_diagnostic", None)
            projected = candidate_surface_diagnostic_projection(diagnostic)
            if projected is not None and result.candidate_surface_diagnostic is diagnostic:
                observed["candidate_surface_diagnostic"] = projected
        record = operation.agent_phase_close_partial_record
        if (type(record) is AgentPhaseClosePartialRecord and record.task_position == task_position
                and type(record.failure_kind) is AgentPhaseCloseFailureKind
                and type(record.partial_evidence) is AgentPhaseClosePartialEvidence):
            partial = record.partial_evidence
            binding = partial.agent_phase.binding
            if (binding.coding_task_id == coding_task_id and binding.attempt_id == attempt_id
                    and partial.failed_operation in {v.value for v in DiagnosticAgentCloseOperation}
                    and (partial.failure_reason is None
                         or type(partial.failure_reason) is AgentPhaseCloseFailureReason)):
                observed["close_failure"] = {"status": "observed", "category": record.failure_kind.value,
                    "failed_operation": partial.failed_operation,
                    "failure_reason": partial.failure_reason.value if partial.failure_reason is not None else None,
                    "completed_operation_count": len(partial.operations),
                    "scope": "Typed partial-close diagnosis only; terminal seal and cleanup unproven."}
        facts["operation"] = observed
    except Exception:
        # Optional observation must preserve the original failure and close path.
        pass
    return facts


def _observed_gateway_runtime(position) -> dict:
    return _observed_phase_gateway_runtime(getattr(position, "_last_phase_evidence", None))


def _observed_phase_gateway_runtime(phase) -> dict:
    close = getattr(phase, "authoritative_gateway_close", None)
    if close is None:
        return {"status": "unavailable"}
    observation = parse_gateway_model_runtime_observation_payload(
        json.loads(close.model_runtime_observation_canonical_json)
    )
    return {
        "status": "observed",
        "content_sha256": close.model_runtime_observation_content_sha256,
        "requested_model_id": observation.model_runtime.requested_model_id,
        "resolved_model_id": observation.model_runtime.resolved_model_id,
        "parameters": {p.name: p.value for p in observation.model_runtime.model_request_parameters},
        "inference_request_count": observation.inference_request_count,
        "inference_parameter_capture_complete": observation.inference_parameter_capture_complete,
        "input_tokens": close.input_tokens,
        "output_tokens": close.output_tokens,
        "model_request_count": close.model_request_count,
    }


def _observed_terminal_gateway_admission(close) -> dict:
    """Project bounded counters only; caller proves this exact operation's scope."""
    unknown = {"status": "unavailable", "reason": "terminal_policy_evidence_unproven"}
    if type(close) is not AuthoritativeGatewayCloseEvidence:
        return unknown
    try:
        from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy, AttemptGatewayPolicyEvidence
        close = replace(close)  # Recheck terminal seals, canonical bytes, hashes and totals.
        policy = AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
        evidence = AttemptGatewayPolicyEvidence.from_canonical_bytes(
            close.gateway_policy_evidence_canonical_json.encode(), policy=policy)
        def surface(value, declared):
            denials = Counter()
            for item in value.denials:
                denials[(item.category.value, item.response_status_code)] += item.count
            fields = ("received_request_count", "provider_request_count", "denied_request_count",
                "requests_without_status_count", "maximum_observed_concurrent_provider_requests",
                "maximum_observed_provider_requests_in_rate_window", "active_request_count_at_seal",
                "provider_429_response_count")
            return {**{name: getattr(value, name) for name in fields},
                "attempt_request_limit": declared.max_provider_requests_per_attempt,
                "concurrency_limit": declared.max_concurrent_provider_requests,
                "rate_requests": declared.rate.max_provider_requests,
                "rate_window_seconds": declared.rate.window_seconds,
                "rate_window_origin": declared.rate.window_origin.value,
                "denials": [{"category": category, "response_status_code": status, "count": count}
                    for (category, status), count in sorted(denials.items())],
                "status_counts": [{"status_code": item.status_code, "count": item.count} for item in value.status_counts],
                **{name: getattr(value, name).value for name in
                    ("request_limit_verdict", "concurrency_limit_verdict", "rate_limit_verdict")}}
        result = {"schema": "memory-probe-v1.terminal-gateway-admission/v1", "status": "observed",
            "evidence_source": "owned_terminal_authoritative_gateway_close",
            "attempt_id": close.attempt_id, "grant_id": close.grant_id, "coding_task_id": close.coding_task_id,
            "policy_sha256": close.attempt_gateway_policy_content_sha256,
            "policy_evidence_sha256": close.gateway_policy_evidence_content_sha256,
            "model": surface(evidence.model, policy.model), "oauth": surface(evidence.oauth, policy.oauth),
            "raw_headers_persisted": False, "raw_bodies_persisted": False, "raw_authorization_material_persisted": False,
            "scope": "Sealed admission counts; HTTP status totals mix local and upstream; upstream429 is not account-quota proof."}
        if len(json.dumps(result, sort_keys=True, allow_nan=False).encode()) > 16384:
            return {"status": "unavailable", "reason": "terminal_admission_summary_exceeds_bound"}
        return result
    except Exception:
        return unknown


def _sequence_terminal_gateway(phase, *, run_id, coding_task_id, session_id, task_position):
    """Bounded secret-free terminal data after the exact owned-operation checks.

    No process transcript, credential, header, request body, or provider text is
    retained. This new MEDIUM-sequence scope permits independent policy replay;
    it does not classify a stop or assert that the provider rejected a quota.
    """
    unknown = {"status": "unavailable", "reason": "sequence_terminal_unproven"}
    try:
        from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy
        from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import (
            MAX_PROVIDER_REQUESTS, SOLVER_SECONDS, CONCURRENCY, RATE_REQUESTS, RATE_WINDOW_SECONDS)
        phase = replace(phase)
        close = replace(phase.authoritative_gateway_close)
        policy = AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
        model = policy.model
        if (phase.resolved_agent_phase_timeout_seconds != SOLVER_SECONDS
                or type(model.max_provider_requests_per_attempt) is not int
                or model.max_provider_requests_per_attempt != MAX_PROVIDER_REQUESTS
                or model.max_concurrent_provider_requests != CONCURRENCY
                or model.rate.max_provider_requests != RATE_REQUESTS
                or model.rate.window_seconds != RATE_WINDOW_SECONDS):
            return unknown
        names = ("attempt_id", "grant_id", "evidence_segment_id", "grant_state",
            "evidence_segment_sealed", "environment_quiescent", "active_request_count_at_seal",
            "exit_reason", "resolved_agent_phase_timeout_seconds", "resolved_agent_phase_close_timeout_seconds",
            "agent_started_monotonic", "agent_deadline_monotonic", "agent_ended_monotonic",
            "close_started_monotonic", "close_deadline_monotonic", "close_ended_monotonic",
            "grant_state_transitions", "transcript_segment_sealed", "usage_segment_sealed",
            "streams_drained", "gateway_active_request_count_at_seal")
        result = {"schema": "rsi-memory-v1.sequence-terminal-gateway/v1", "status": "observed",
            "scope": "exact_owned_terminal_diagnostic_operation; secret_free_close_and_policy_replay_only",
            "run_id": run_id, "coding_task_id": coding_task_id, "task_position": task_position,
            "agent_session_id": session_id,
            "operation": {"type": "DockerLearningDiagnosticOperation", "terminal": True,
                "owned_active_operation": True},
            "phase": {name: getattr(phase, name) for name in names},
            "authoritative_close": asdict(close)}
        # Enum values and tuples become plain JSON types without any raw process
        # or arbitrary object fallback serializer.
        canonical = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        result = json.loads(canonical)
        result["content_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
        if len(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()) > 16384:
            return {"status": "unavailable", "reason": "sequence_terminal_exceeds_bound"}
        return result
    except Exception:
        return unknown


def _observed_stopped_gateway_runtime(position, operation, *, run_id: str,
        coding_task_id: str, session_id: str, attempt_id: str, task_position: int,
        include_sequence_terminal: bool = False) -> dict:
    """Recover sealed usage only from this owned session's exact stopped operation."""
    unavailable = {"status": "unavailable", "reason": "diagnostic_not_completed"}
    if (type(position) is not ProductionLearningPositionSource
            or type(operation) is not DockerLearningDiagnosticOperation):
        return unavailable
    try:
        environment = position._task_environment
        if (position._active_diagnostic_operation is not operation
                or operation._environment is not environment or not operation._done.is_set()):
            return unavailable
        opened = position._request
        phase_request = operation._request
        phase = operation.phase_evidence
        identity = environment._gateway_runtime.gateway_bundle.identity
        if (type(opened) is not LearningPositionOpenRequest
                or opened.run_id != run_id or opened.coding_task_id != coding_task_id
                or opened.task_position != task_position or position.session_id != session_id
                or type(phase_request) is not ExternallySupervisedOpenAgentPhaseRequest
                or phase_request.learning_phase is not LearningWorkPhase.DIAGNOSTIC
                or phase_request.attempt_id != attempt_id
                or type(phase) is not AgentPhaseEvidence or phase.attempt_id != attempt_id
                or type(identity) is not CodingTaskGatewayIdentity
                or identity.coding_task_id != coding_task_id
                or phase.resolved_agent_phase_timeout_seconds
                   != phase_request.attempt_policy.agent_phase_timeout_seconds
                or phase.resolved_agent_phase_close_timeout_seconds
                   != phase_request.phase_deadline_policy.agent_phase_close_timeout_seconds
                or phase.grant_state is not AttemptGrantState.REVOKED
                or any(flag is not True for flag in (
                    phase.evidence_segment_sealed, phase.environment_quiescent,
                    phase.transcript_segment_sealed, phase.usage_segment_sealed, phase.streams_drained))
                or phase.active_request_count_at_seal != 0
                or phase.gateway_active_request_count_at_seal != 0):
            return unavailable
        close = phase.authoritative_gateway_close
        if (type(close) is not AuthoritativeGatewayCloseEvidence
                or close.coding_task_id != coding_task_id
                or close.gateway_identity_id != identity.identity_id
                or close.provider is not identity.provider
                or close.attempt_id != attempt_id or close.grant_id != phase.grant_id
                or type(phase.model_usage) is not AgentPhaseUsageEvidence
                or phase.model_usage.usage_observed is not True
                or phase.model_usage.model_request_count != close.model_request_count
                or phase.model_usage.input_tokens != close.input_tokens
                or phase.model_usage.output_tokens != close.output_tokens
                or phase.model_usage.total_tokens != close.input_tokens + close.output_tokens):
            return unavailable
        # Re-run strict canonical/hash and terminal-close validation; no transcript is read.
        close = replace(close)
        observed = _observed_phase_gateway_runtime(phase)
        terminal = ({"sequence_terminal": _sequence_terminal_gateway(phase, run_id=run_id,
            coding_task_id=coding_task_id, session_id=session_id, task_position=task_position)}
            if include_sequence_terminal is True else {})
        return {**observed, **terminal, "evidence_source": "stopped_active_diagnostic_phase",
                "cache_read_input_tokens": close.cache_read_input_tokens,
                "cache_creation_input_tokens": close.cache_creation_input_tokens,
                "model_usage_event_count": close.model_usage_event_count,
                "model_cancelled_inflight_request_count": close.model_cancelled_inflight_request_count,
                "usage_scope": "sealed_gateway_observed_totals; not a complete billing claim",
                "gateway_admission": _observed_terminal_gateway_admission(close)}
    except Exception:
        # Optional metadata must not replace the original diagnostic disposition.
        return unavailable


class _PromptAgent(CodingAgent):
    """Supply exactly the frozen memory to both session start and first request."""
    def __init__(self, delegate: CodingAgent, memory_text: str):
        self.delegate, self.memory_text = delegate, memory_text

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        prompt = (request.initial_input + "\n\nPrior source experience follows. Verify its "
                  "scope against this task before using it; preserve existing behavior.\n"
                  + self.memory_text)
        session = self.delegate.start_coding_task_session(replace(request, initial_input=prompt))
        return _PromptSession(session, request.initial_input, prompt)


class _PromptSession(CodingTaskSession):
    def __init__(self, delegate, original: str, prompt: str):
        self.delegate, self.original, self.prompt = delegate, original, prompt
        self.first = True

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        if self.first:
            if request.input_text != self.original:
                raise ValueError("probe first request differs from the selected task")
            request = replace(request, input_text=self.prompt)
            self.first = False
        return self.delegate.run_agent_phase(request, transport)

    def finalize(self, request, transport):
        return self.delegate.finalize(request, transport)


class ProductionProbeBackend:
    def __init__(self, plan: ProbePlan, *, solver_image=None, scenario_store=None,
                 catalog_builder=None, allow_claude_probe: bool = False,
                 evaluation_cap_seconds: int = 180, profile_transform=None,
                 agent_wrapper=None, success_capture: bool = True,
                 scenario_loader=None, goal_control=None, diagnostic_idle_seconds: int = 120,
                 native_client_id: str | None = None,
                 capture_format: str = "original-card-v1", capture_strategy: str | None = None):
        self.capture_format = _capture_format(capture_format)
        if capture_strategy is not None:
            from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import validate_capture_strategy
            capture_strategy = validate_capture_strategy(capture_strategy, capture_format=self.capture_format)
            if (success_capture is not True or native_client_id != "codex01591-memory-v2"
                    or plan.agent_id != "codex" or plan.reader_effort != "medium"
                    or (plan.source_timeout_seconds, plan.reader_timeout_seconds,
                        plan.evaluation_timeout_seconds, plan.source_max_attempts,
                        plan.capture_timeout_seconds, plan.writer_effort) != (900, 900, 120, 1, 90, "low")):
                raise ValueError("derived-law capture requires its source-only fixed900 native plan")
        self.capture_strategy = capture_strategy
        if plan.agent_id != "codex" and not (plan.agent_id == "claude-code" and allow_claude_probe):
            raise ValueError("memory-probe-v1 currently verifies low/medium effort only for Codex")
        if native_client_id is not None:
            if native_client_id == "claude2185-lessons-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import require_plan
                require_plan(plan, client_id=native_client_id, success_capture=success_capture,
                             capture_format=capture_format)
            elif native_client_id == "codex01591-medium-sequence-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import client_plan_matches
                if (not client_plan_matches(native_client_id,plan.reader_effort) or plan.agent_id!="codex" or type(success_capture) is not bool
                        or capture_format!="transferable-lesson-v2" or capture_strategy is not None
                        or (plan.source_effort,plan.writer_effort)!=("medium","medium")
                        or any(type(v) is not int for v in (plan.source_timeout_seconds,plan.reader_timeout_seconds,plan.evaluation_timeout_seconds,plan.source_max_attempts,plan.capture_timeout_seconds))
                        or (plan.source_timeout_seconds,plan.reader_timeout_seconds,plan.evaluation_timeout_seconds,plan.source_max_attempts,plan.capture_timeout_seconds)!=(900,900,180,1,90)):
                    raise ValueError("newMEDsequence requires its exact900/MED90 plan")
            elif native_client_id == "codex01591-low-none-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import client_plan_matches
                if (not client_plan_matches(native_client_id, plan.reader_effort)
                        or plan.agent_id != "codex" or success_capture is not False):
                    raise ValueError("LOW native client requires its finite NONE diagnostic plan")
            elif native_client_id == "codex01591-memory-v2":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_memory import client_plan_matches
                if not client_plan_matches(native_client_id, plan.reader_effort) or plan.agent_id != "codex":
                    raise ValueError("native memory client requires its finite diagnostic plan")
            else:
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import none_client_plan_matches
                if (not none_client_plan_matches(native_client_id, plan.reader_effort)
                        or plan.agent_id != "codex" or success_capture is not False):
                    raise ValueError("native client opt-in requires the finite NONE-only diagnostic plan")
        self.native_client_id = native_client_id
        self.native_client_binding = None
        self.plan = plan
        self.diagnostic_idle_seconds = diagnostic_idle_seconds
        self.runtime = load_frozen_learning_runtime()
        self.spec = self.runtime.execution_environment_runtime.construction_spec
        self.agent_runtime = next(a for a in self.runtime.agents if a.coding_agent_id == plan.agent_id)
        self.profile = next(p for p in self.spec.gateway_profiles if p.coding_agent_id == plan.agent_id)
        # New probes may bind a stricter, separately hashed gateway. Historical
        # callers retain their original profiles and invocation behavior.
        if profile_transform is not None:
            self.profile = profile_transform(self.profile)
            if self.profile.coding_agent_id != plan.agent_id:
                raise ValueError("probe profile transform changed the agent identity")
            profiles = tuple(
                self.profile if p.coding_agent_id == plan.agent_id else p
                for p in self.spec.gateway_profiles)
            pins = tuple(sorted((RuntimeContractPin(p.profile_contract_id, p.profile_content_sha256)
                                 for p in profiles), key=lambda p: p.contract_id))
            attempt_pins = tuple(sorted((RuntimeContractPin(
                p.attempt_gateway_policy.policy_id, p.attempt_gateway_policy.canonical_sha256)
                for p in profiles), key=lambda p: p.contract_id))
            derivative = {
                "schema": "memory-probe-profile-derivative/v1",
                "parent": self.spec.declaration.configuration_sha256,
                "gateway_profiles": [asdict(pin) for pin in pins],
            }
            # Keep historical derivatives byte-identical when their policy did
            # not change; a changed policy must enter both declaration and hash.
            if attempt_pins != self.spec.declaration.attempt_gateway_policy_contracts:
                derivative["attempt_gateway_policies"] = [asdict(pin) for pin in attempt_pins]
            declaration = replace(self.spec.declaration, gateway_profile_contracts=pins,
                attempt_gateway_policy_contracts=attempt_pins,
                configuration_sha256=hashlib.sha256(json.dumps(
                    derivative, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
            self.spec = replace(self.spec, gateway_profiles=profiles, declaration=declaration)
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import CLIENT_MARKER, HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER
        if (any(marker in self.profile.sidecar_program.server_source for marker in (CLIENT_MARKER, HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER))
                and native_client_id is None):
            raise ValueError("this profile requires its separately admitted native client")
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import CLIENT_MARKER as CLAUDE_LESSON_MARKER
        if (CLAUDE_LESSON_MARKER in self.profile.sidecar_program.server_source
                and native_client_id != "claude2185-lessons-v1"):
            raise ValueError("Claude lesson profile requires its separately admitted reader client")
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import (
            CLIENT_MARKER as LOW_CLIENT_MARKER, BASE_MARKER as LOW_BASE_MARKER,
        )
        if (any(marker in self.profile.sidecar_program.server_source
                for marker in (LOW_CLIENT_MARKER, LOW_BASE_MARKER))
                and native_client_id != "codex01591-low-none-v1"):
            raise ValueError("LOW diagnostic profile requires its separately admitted native client")
        self.agent_wrapper = agent_wrapper
        self.success_capture = success_capture
        # A qualified diagnostic task environment may bind its public tool
        # instruction after verifying its image, catalog and qualification.
        self.public_solver_hint = None
        self.scenario_loader = scenario_loader or load_probe_task
        self.goal_control = goal_control
        self.scenario_store = scenario_store or SCENARIO_STORE_PATH
        self.catalog_builder = catalog_builder or project_probe_catalog
        self.evaluation_cap_seconds = evaluation_cap_seconds
        if solver_image is not None:
            # A separately admitted diagnostic image never relabels a frozen image.
            self.agent_runtime = replace(self.agent_runtime, image=solver_image)
            self.spec = replace(self.spec, agent_images=tuple(
                replace(binding, image=solver_image)
                if binding.coding_agent_id == plan.agent_id else binding
                for binding in self.spec.agent_images
            ))
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import BASE_MARKER as MED_SEQUENCE_BASE,CLIENT_MARKER as MED_SEQUENCE_CLIENT
        if any(m in self.profile.sidecar_program.server_source for m in (MED_SEQUENCE_BASE,MED_SEQUENCE_CLIENT)) and native_client_id!="codex01591-medium-sequence-v1":
            raise ValueError("marked MED sequence profile requires its exact client")
        if native_client_id is not None:
            if native_client_id == "claude2185-lessons-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import bind_claude_lesson_agent
                self.agent_runtime, self.native_client_binding = bind_claude_lesson_agent(
                    self.agent_runtime, self.profile, client_id=native_client_id,
                    success_capture=success_capture, reader_effort=plan.reader_effort,
                    capture_format=capture_format)
            elif native_client_id == "codex01591-medium-sequence-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import bind_medium_sequence_agent
                self.agent_runtime,self.native_client_binding=bind_medium_sequence_agent(self.agent_runtime,self.profile,client_id=native_client_id,success_capture=success_capture,reader_effort=plan.reader_effort,capture_format=capture_format)
            elif native_client_id == "codex01591-low-none-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import bind_low_none_client_agent
                self.agent_runtime, self.native_client_binding = bind_low_none_client_agent(
                    self.agent_runtime, self.profile, client_id=native_client_id,
                    success_capture=success_capture, reader_effort=plan.reader_effort)
            elif native_client_id == "codex01591-memory-v2":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_memory import bind_memory_client_agent
                self.agent_runtime, self.native_client_binding = bind_memory_client_agent(
                    self.agent_runtime, self.profile, client_id=native_client_id,
                    success_capture=success_capture, reader_effort=plan.reader_effort,
                    capture_format=capture_format,
                    **({"capture_strategy": capture_strategy} if capture_strategy is not None else {}))
            else:
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import bind_none_client_agent
                self.agent_runtime, self.native_client_binding = bind_none_client_agent(
                    self.agent_runtime, self.profile, client_id=native_client_id,
                    success_capture=success_capture, reader_effort=plan.reader_effort)
            self.spec = replace(self.spec, declaration=replace(self.spec.declaration,
                configuration_sha256=hashlib.sha256(json.dumps({
                    "schema": ("memory-probe-claude-lessons-runtime/v1"
                               if native_client_id == "claude2185-lessons-v1"
                               else "memory-probe-codex01591-none-runtime/v1"),
                    "parent": self.spec.declaration.configuration_sha256,
                    "native_client": self.native_client_binding,
                }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()))
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import require_context01441_runtime
        # Idle is installed by the stage runner after construction and checked
        # with the actual value at execute, before workspace/activation.
        require_context01441_runtime(self.profile, self.agent_runtime, plan=self.plan,
            success_capture=self.success_capture, native_client_id=self.native_client_id)
        # Existing provider source only; no enrollment or host credential discovery.
        self.runtime.execution_environment_runtime._build_project_oauth_keychain_store().require_ready(
            self.profile.provider
        )

    def execute(self, *, task: ProbeTask, run_id: str, source: bool,
                memory: SourceValidatedMemory | TransferableLessonMemory | FrozenPandasSelection | None,
                memory_text: str | None,
                work_root: Path, delivery=None, allow_source_memory: bool = False) -> ProbeExecution:
        success_capture = getattr(self, "success_capture", True)
        capture_format = _capture_format(getattr(self, "capture_format", "original-card-v1"))
        capture_strategy = getattr(self, "capture_strategy", None)
        strategy_descriptor = None
        if capture_strategy is not None:
            from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import (
                validate_capture_strategy, capture_strategy_descriptor,
            )
            capture_strategy = validate_capture_strategy(capture_strategy, capture_format=capture_format)
            if (source is not True or success_capture is not True
                    or getattr(self, "native_client_id", None) != "codex01591-memory-v2"
                    or self.plan.agent_id != "codex" or self.plan.reader_effort != "medium"
                    or self.plan.source_effort != "medium" or self.plan.writer_effort != "low"
                    or (self.plan.source_timeout_seconds, self.plan.reader_timeout_seconds,
                        self.plan.evaluation_timeout_seconds, self.plan.source_max_attempts,
                        self.plan.capture_timeout_seconds, self.diagnostic_idle_seconds) != (900, 900, 120, 1, 90, 800)):
                raise ValueError("derived-law capture may execute only for its admitted source phase")
            strategy_descriptor = capture_strategy_descriptor(capture_strategy)
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import CLIENT_MARKER as CLAUDE_LESSON_MARKER
        if (CLAUDE_LESSON_MARKER in getattr(getattr(getattr(self, "profile", None), "sidecar_program", None), "server_source", "")
                and getattr(self, "native_client_id", None) != "claude2185-lessons-v1"):
            raise ValueError("Claude lesson execution requires its separately admitted reader client")
        workflow_wrapper = None
        claude_lesson_wrapper = None
        configured_wrapper = getattr(self, "agent_wrapper", None)
        if getattr(configured_wrapper, "workflow_id", None) is not None:
            if configured_wrapper.workflow_id == "codex-medium-multirepo-sequence-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id == "claude-medium-multirepo-sequence-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id == "claude-low-sequence-review-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id == "codex-low-implement-review-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_low_review_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id == "claude-low-implement-review-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_claude_review_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id == "codex-lessons-public-challenges-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_lessons_challenge_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id == "codex-public-checker-challenges-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_challenge_workflow import require_workflow_execution
            elif configured_wrapper.workflow_id in ("codex-test-first-observed-v1", "codex-test-first-oracle-observed-v1", "codex-test-first-oracle-review-observed-v1"):
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_test_first_workflow import require_workflow_execution
            else:
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_review_workflow import require_workflow_execution
            frozen_agent = next(a for a in self.runtime.agents if a.coding_agent_id == self.plan.agent_id)
            require_workflow_execution(configured_wrapper, task=task, plan=self.plan, runtime_profile=self.profile,
                agent_runtime=self.agent_runtime, frozen_image=frozen_agent.image,
                native_client_id=getattr(self, "native_client_id", None), source=source, memory=memory,
                memory_text=memory_text, success_capture=success_capture, allow_source_memory=allow_source_memory,
                delivery=delivery, diagnostic_idle_seconds=self.diagnostic_idle_seconds,
                public_solver_hint=getattr(self, "public_solver_hint", None), goal_control=getattr(self, "goal_control", None))
            workflow_wrapper = configured_wrapper
        if (getattr(self, "native_client_id", None) == "codex01591-low-none-v1"
                and getattr(workflow_wrapper, "workflow_id", None) != "codex-low-implement-review-v1"):
            raise ValueError("LOW native client execution requires its finite two-role workflow")
        if getattr(self,"native_client_id",None)=="codex01591-medium-sequence-v1" and getattr(workflow_wrapper,"workflow_id",None)!="codex-medium-multirepo-sequence-v1":
            raise ValueError("newMEDsequence nativeclient requires its exact workflow")
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import (
            context01441_profile, require_context01441_runtime, require_context01441_execution,
        )
        if context01441_profile(getattr(self, "profile", None)):
            require_context01441_runtime(self.profile, self.agent_runtime, plan=self.plan,
                success_capture=success_capture, diagnostic_idle_seconds=getattr(self, "diagnostic_idle_seconds", 120),
                native_client_id=getattr(self, "native_client_id", None))
            require_context01441_execution(self.profile, task=task, source=source, memory=memory,
                memory_text=memory_text, success_capture=success_capture, allow_source_memory=allow_source_memory,
                delivery=delivery, native_client_id=getattr(self, "native_client_id", None),
                agent_wrapper=getattr(self, "agent_wrapper", None), public_solver_hint=getattr(self, "public_solver_hint", None))
        if getattr(self, "native_client_id", None) is not None and workflow_wrapper is None:
            # New workflow admission is independently typed and task-agnostic;
            # the historical native-client path retains its original task gate.
            if self.native_client_id == "claude2185-lessons-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import (
                    require_runtime, require_execution,
                )
                require_runtime(self.profile, self.agent_runtime, plan=self.plan,
                    client_id=self.native_client_id, success_capture=success_capture,
                    diagnostic_idle_seconds=self.diagnostic_idle_seconds,
                    capture_format=capture_format)
                require_execution(task, plan=self.plan, runtime_profile=self.profile,
                    agent_runtime=self.agent_runtime, client_id=self.native_client_id,
                    source=source, memory=memory, memory_text=memory_text,
                    success_capture=success_capture, allow_source_memory=allow_source_memory,
                    delivery=delivery, agent_wrapper=configured_wrapper,
                    diagnostic_idle_seconds=self.diagnostic_idle_seconds,
                    public_solver_hint=getattr(self, "public_solver_hint", None),
                    goal_control=getattr(self, "goal_control", None), capture_format=capture_format)
                claude_lesson_wrapper = configured_wrapper
            elif self.native_client_id == "codex01591-memory-v2":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_memory import require_memory_client_execution
                require_memory_client_execution(task, source=source, memory=memory, memory_text=memory_text,
                    success_capture=success_capture, allow_source_memory=allow_source_memory, delivery=delivery,
                    capture_format=capture_format,
                    **({"capture_strategy": capture_strategy} if capture_strategy is not None else {}))
            else:
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import require_none_client_execution
                require_none_client_execution(task, source=source, memory=memory, memory_text=memory_text,
                    success_capture=success_capture, allow_source_memory=allow_source_memory, delivery=delivery)
            if getattr(self, "public_solver_hint", None) is not None:
                raise ValueError("native client binding must preserve the original solver prompt")
        policy_wrapper = None
        clean_none_rendering = False
        configured_wrapper = getattr(self, "agent_wrapper", None)
        if getattr(configured_wrapper, "agent_policy_id", None) is not None:
            from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import require_agent_policy_execution
            require_agent_policy_execution(configured_wrapper, task=task, source=source,
                memory=memory, memory_text=memory_text, success_capture=success_capture,
                allow_source_memory=allow_source_memory, delivery=delivery,
                native_client_id=getattr(self, "native_client_id", None), plan=self.plan,
                diagnostic_idle_seconds=self.diagnostic_idle_seconds, runtime_profile=self.profile)
            policy_wrapper = configured_wrapper
            if configured_wrapper.none_prompt_rendering is not None:
                from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import require_none_rendering_runtime
                frozen_agent = next(a for a in self.runtime.agents if a.coding_agent_id == self.plan.agent_id)
                rendering_client = ({} if getattr(self, "native_client_id", None) is None
                    else {"native_client_id": self.native_client_id})
                require_none_rendering_runtime(configured_wrapper, image=self.agent_runtime.image,
                    frozen_image=frozen_agent.image, public_solver_hint=getattr(self, "public_solver_hint", None),
                    **rendering_client)
                clean_none_rendering = True
        work_root.parent.mkdir(parents=True, exist_ok=True)
        telemetry: dict = {"phases": [], "events": [], "source": source,
                           "success_capture": success_capture,
                           "cleanup_proven": False, "memory_applied": "unobserved",
                           "exposure_status": "not_assigned" if memory is None else "unknown",
                           "attempts": []}
        if capture_format != "original-card-v1":
            telemetry["capture_format"] = capture_format
        if strategy_descriptor is not None:
            telemetry["capture_strategy"] = strategy_descriptor
        if getattr(self, "native_client_binding", None) is not None:
            telemetry["native_client"] = dict(self.native_client_binding)
        if policy_wrapper is not None:
            telemetry["agent_policy"] = policy_wrapper.metadata()
        if claude_lesson_wrapper is not None:
            telemetry["claude_lesson_input"] = claude_lesson_wrapper.metadata()
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        factory = position = None
        stop_lifecycle = None
        outcome = ProbeExecution("infrastructure_failed", failure_reason="setup_failed")
        phase = "setup"
        callbacks = []
        agent_wrapper = getattr(self, "agent_wrapper", None)
        goal = getattr(self, "goal_control", None)
        if goal is not None:
            goal.start(secret_filter)

        def event(stage: str, **facts):
            row = {"stage": stage, "run_id": run_id, **facts}
            if work_root.is_dir():
                _write_json(work_root / "telemetry.json", telemetry)
            print(json.dumps(row, sort_keys=True), flush=True)

        def phase_result(stage, result, elapsed):
            if claude_lesson_wrapper is not None:
                telemetry["claude_lesson_input"] = claude_lesson_wrapper.metadata()
            if workflow_wrapper is not None:
                telemetry["agent_workflow"] = workflow_wrapper.metadata()
            if policy_wrapper is not None:
                # Read the trusted-host receipt, including worker-produced facts;
                # configured identity alone is never application evidence.
                telemetry["agent_policy"] = policy_wrapper.metadata()
            row = {"stage": stage, "result": type(result).__name__, "elapsed_seconds": elapsed}
            if stage == "capture":
                operation_stop = _safe_capture_operation_stop(result)
                if operation_stop is not None:
                    row["operation_stop"] = operation_stop
            if workflow_wrapper is not None and stage == "diagnostic":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_review_workflow import workflow_phase_projection
                if workflow_wrapper.workflow_id == "codex-medium-multirepo-sequence-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "claude-medium-multirepo-sequence-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "claude-low-sequence-review-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "codex-low-implement-review-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_low_review_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "claude-low-implement-review-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_review_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "codex-lessons-public-challenges-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_lessons_challenge_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "codex-public-checker-challenges-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_challenge_workflow import workflow_phase_projection
                elif workflow_wrapper.workflow_id == "codex-test-first-oracle-review-observed-v1":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_review_workflow import workflow_phase_projection_three as workflow_phase_projection
                row["workflow_shared_phase"] = workflow_phase_projection(
                    getattr(position, "_last_phase_evidence", None), attempt_id=request.attempt_id,
                    outer_session_id=telemetry.get("session_id"), position_session_id=getattr(position, "session_id", None),
                    coding_task_id=task.coding_task_id)
            if stage == "diagnostic" and type(result) is DiagnosticExecutionFailed:
                row["failure_observation"] = _safe_diagnostic_failure_observation(
                    position, operation, result, run_id=run_id, coding_task_id=task.coding_task_id,
                    session_id=telemetry.get("session_id"), attempt_id=request.attempt_id,
                    task_position=request.task_position)
            if type(result) in (DiagnosticStopped, DiagnosticStopBlocked):
                row["stop_evidence"] = asdict(result.stop_evidence)
                row["stop_lifecycle"] = asdict(result.lifecycle)
            if stage == "diagnostic":
                activity_summary = _safe_diagnostic_activity_summary(result)
                if activity_summary is not None:
                    row["activity_summary"] = activity_summary
            if getattr(self.profile, "profile_contract_id", None) == "pandas-offline-minimum-v1" and position is not None:
                from agent_memory_lab.experiment_orchestrator.pandas_probe_network import observe_network_policy
                row["network_policy"] = observe_network_policy(position)
            if stage in ("diagnostic", "capture"):
                # Only a completed candidate replaces the position's diagnostic
                # seal. A failed later attempt may leave the earlier seal here;
                # its counters cannot describe the current attempt.
                row["gateway_runtime"] = (
                    _observed_stopped_gateway_runtime(position, operation,
                        run_id=run_id, coding_task_id=task.coding_task_id,
                        session_id=telemetry.get("session_id"), attempt_id=request.attempt_id,
                        task_position=request.task_position,
                        **({"include_sequence_terminal": True} if getattr(workflow_wrapper, "workflow_id", None) in (
                            "claude-medium-multirepo-sequence-v1", "codex-medium-multirepo-sequence-v1") else {}))
                    if stage == "diagnostic" and type(result) is not CandidateCompleted
                    else _observed_gateway_runtime(position)
                )
            if stage == "capture" and (strategy_descriptor is not None
                    or getattr(workflow_wrapper, "workflow_id", None) in (
                        "claude-low-sequence-review-v1", "claude-medium-multirepo-sequence-v1", "codex-medium-multirepo-sequence-v1")):
                row["capture_prompt_sha256"] = hashlib.sha256(capture_request.input_text.encode()).hexdigest()
                if strategy_descriptor is not None:
                    row.update(capture_strategy_id=capture_strategy,
                        capture_strategy_sha256=strategy_descriptor["sha256"])
                if type(result) is LearningOperationCompleted and type(result.value) is LearningCaptureEvidence:
                    fields = ("capture_id", "task_position", "source_attempt_id", "source_feedback_id",
                        "agent_session_id", "read_only_workspace_lease_id",
                        "read_only_workspace_enforcement_evidence_id", "read_only_workspace_lease_activated_before_agent",
                        "candidate_write_capability_absent_throughout", "candidate_write_attempt_count",
                        "read_only_workspace_lease_closed", "candidate_tree_before_sha256", "candidate_tree_after_sha256",
                        "absolute_timeout_seconds", "grant_revoked", "process_reaped", "streams_drained")
                    row["capture_evidence"] = {name: getattr(result.value, name) for name in fields}
                    row["capture_evidence"]["reasoning_effort"] = result.value.reasoning_effort.value
            if stage=="capture" and getattr(workflow_wrapper,"workflow_id",None)=="codex-medium-multirepo-sequence-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_workflow import capture_phase_projection,capture_operation_timing
                row["capture_operation_timing"]=capture_operation_timing(result)
                observed=telemetry.get("agent_workflow",{}).get("observed_receipt",{})
                expected=observed.get("stages",[{},{}])[1].get("native_process",{}).get("codex_medium_sequence_native",{}).get("native_thread_sha256")
                row["codex_medium_sequence_capture_phase"]=capture_phase_projection(getattr(position,"_last_phase_evidence",None),attempt_id=capture_request.capture_id,outer_session_id=telemetry.get("session_id"),position_session_id=getattr(position,"session_id",None),coding_task_id=task.coding_task_id,expected_review_thread_sha256=expected,operation_result=result)
            telemetry["phases"].append(row)
            if goal is not None and stage != "close":
                row["goal_budget"] = goal.observe(position, required=False)
                telemetry["goal"] = goal.metadata()
            event(stage, result=type(result).__name__, elapsed_seconds=round(elapsed, 3))

        try:
            if agent_wrapper is not None:
                if getattr(agent_wrapper, "source_only", False) and not source:
                    raise ValueError("source-only agent wrapper cannot observe a target")
                bind = getattr(agent_wrapper, "bind_secret_filter", None)
                if callable(bind):
                    # Bind the same mutable registry used by credential
                    # materialization, before any source tool can be observed.
                    bind(secret_filter)
            if type(memory) is FrozenPandasSelection and memory_text != memory.body:
                raise ValueError("Pandas exposure differs from the frozen R0 selection")
            if delivery is not None and callable(getattr(delivery, "bind_secret_filter", None)):
                delivery.bind_secret_filter(secret_filter.reject_bytes)
            scenario = getattr(self, "scenario_loader", load_probe_task)(getattr(self, "scenario_store", SCENARIO_STORE_PATH)
                                       / task.scenario_id, task.coding_task_id)
            catalog = getattr(self, "catalog_builder", project_probe_catalog)(
                self.spec.evaluator.catalog, task.scenario_id, scenario)
            from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import require_context01441_provenance
            require_context01441_provenance(self.profile, scenario, catalog)
            profile = self.profile if delivery is None else delivery.build_profile(self.profile)
            policy_options = ({"evaluation_cap_seconds": self.evaluation_cap_seconds}
                              if hasattr(self, "evaluation_cap_seconds") else {})
            policies, learning = probe_policies(
                self.plan, source=source,
                diagnostic_idle_seconds=getattr(self, "diagnostic_idle_seconds", 120),
                required_invocation_count=scenario.learning_evaluation_invocation_plan_for_task(1).required_invocation_count,
                **policy_options,
            )
            mechanism = MemoryProbeCaptureMechanism() if source and success_capture else NoneMemoryMechanism()
            run_plan = build_probe_run_plan(run_id, scenario, self.plan.agent_id,
                                           mechanism.mechanism_id, catalog, policies)
            telemetry["provenance"] = {
                "scenario_id": scenario.scenario_id,
                "coding_task_id": task.coding_task_id,
                "source_revision": scenario.source_revision,
                "scenario_content_sha256": run_plan.scenario_content_sha256,
                "agent_image": self.agent_runtime.image.image_content_id,
                "catalog_sha256": catalog.content_sha256,
                "requested_model_id": self.profile.model_runtime.requested_model_id,
                "resolved_model_id": self.profile.model_runtime.resolved_model_id,
                "source_or_reader_effort": learning.learning_policy.diagnostic.effort.value,
                "writer_effort": learning.learning_policy.capture.effort.value,
                "evaluation_semantic_commitment": asdict(
                    run_plan.positions[0].evaluation_semantic_commitment
                ),
            }
            local_spec = replace(self.spec, evaluator=ExecutionEvaluatorCatalogBinding(
                catalog=catalog, evaluator=self.spec.evaluator.evaluator))
            environment_runtime = ProductionDockerExecutionEnvironmentRuntime(local_spec)
            environment = environment_runtime.create_learning(LearningRunEnvironmentRequest(
                run_id=run_id, coding_agent_id=self.plan.agent_id, scenario=scenario,
                agent_image=self.agent_runtime.image, evaluator_catalog=catalog,
                learning_gateway_profiles=build_learning_gateway_phase_profiles(profile),
                register_secret_values=secret_filter.register_secret_values,
                register_owned_secret_values=secret_filter.register_owned_secret_values,
                secret_registry=secret_filter.credential_secret_registry_capability(),
                register_environment_cleanup=callbacks.append,
            ))
            native_scope = getattr(self, "new_five_native_build_scope", None)
            if native_scope is not None:
                from agent_memory_lab.execution.new_five_native_build import NewFiveNativeBuildScope
                if type(native_scope) is not NewFiveNativeBuildScope:
                    raise ValueError("exact new-five native build scope required")
                native_scope.require_projected_repository(scenario, task.coding_task_id)
                if native_scope.scenario_id != task.scenario_id:
                    raise ValueError("native build task/revision differs from its pinned environment")
                telemetry["new_five_native_build_scope"] = environment.configure_new_five_native_build(native_scope)
            artifact_scope = getattr(self, "matplotlib_diagnostic_artifact_scope", None)
            if artifact_scope is not None:
                from agent_memory_lab.execution.new_five_matplotlib_artifacts import MatplotlibDiagnosticArtifactScope
                if type(artifact_scope) is not MatplotlibDiagnosticArtifactScope or artifact_scope.scenario_id != task.scenario_id:
                    raise ValueError("exact prospective Matplotlib diagnostic artifact scope required")
                artifact_scope.require_projected_repository(scenario, task.coding_task_id)
                telemetry["matplotlib_diagnostic_artifact_scope"] = environment.configure_matplotlib_diagnostic_artifacts(artifact_scope)
            cache_scope = getattr(self, "pytest_cache_execution_scope", None)
            if cache_scope is not None:
                from agent_memory_lab.execution.new_five_pytest_cache import NewFivePytestCacheScope
                if type(cache_scope) is not NewFivePytestCacheScope or cache_scope.scenario_id != task.scenario_id:
                    raise ValueError("exact pinned new-Pytest cache scope required")
                cache_scope.require_scenario(scenario)
                cache_scope.require_task(task.coding_task_id)
                telemetry["pytest_cache_execution_scope"] = environment.configure_pytest_cache_execution(cache_scope)
            agent = self.agent_runtime
            if agent_wrapper is not None and workflow_wrapper is None:
                agent = replace(agent, agent=agent_wrapper(agent.agent))
            if workflow_wrapper is None and task.scenario_id == "featurebench-pandas-large-3":
                agent = replace(agent, agent=_PromptAgent(agent.agent,
                    "Work in the actual current repository root /workspace; the upstream text's /testbed "
                    "means this same candidate checkout. The offline solver image already supplies Python 3.11 "
                    "and the pinned native Pandas modules. Candidate Python source takes precedence. "
                    "Use python -m pytest for available public tests. Internet access is disabled: "
                    "do not fetch upstream source, install packages, browse, or search the web. "
                    "Inspect and implement the current repository using local tools."))
            public_solver_hint = getattr(self, "public_solver_hint", None)
            if workflow_wrapper is not None:
                if workflow_wrapper.workflow_id in (
                        "codex-public-checker-challenges-v1", "codex-lessons-public-challenges-v1",
                        "claude-low-implement-review-v1", "codex-low-implement-review-v1",
                        "claude-low-sequence-review-v1", "claude-medium-multirepo-sequence-v1", "codex-medium-multirepo-sequence-v1"):
                    agent = replace(agent, agent=workflow_wrapper.build(agent.agent, lambda role_agent: role_agent))
                else:
                    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_review_workflow import GUIDANCE
                    agent = replace(agent, agent=workflow_wrapper.build(agent.agent,
                        lambda role_agent: _PromptAgent(_PromptAgent(role_agent, GUIDANCE), "")))
            elif claude_lesson_wrapper is not None:
                # The admitted paired wrapper constructs the complete fixed
                # base and optional lesson once, before the native CLI starts.
                pass
            elif public_solver_hint is not None:
                if type(public_solver_hint) is not str or not public_solver_hint.strip():
                    raise ValueError("public solver environment hint must be nonempty text")
                agent = replace(agent, agent=_PromptAgent(agent.agent, public_solver_hint))
            elif (task.scenario_id.startswith("swe-context-")
                    and self.agent_runtime.image.image_content_id
                    != self.runtime.agents[[a.coding_agent_id for a in self.runtime.agents]
                                           .index(self.plan.agent_id)].image.image_content_id):
                guidance = ("The diagnostic solver image provides Python 3.9 with public test dependencies. "
                    + ("For Django visible tests use PYTHONPATH=. python3.9 tests/runtests.py "
                       "expressions --settings=test_sqlite --parallel=1. "
                       if task.scenario_id.startswith("swe-context-django-") else
                       "For this historical repository, use python3.9 -m pytest for visible tests. ") +
                    "Do not change production code to work around the default Python 3.11 interpreter.")
                agent = replace(agent, agent=(policy_wrapper.render_none_agent(agent.agent, guidance)
                    if clean_none_rendering else _PromptAgent(agent.agent, guidance)))
            if delivery is not None:
                # Identical public operation instructions in every timing arm;
                # the memory itself remains exclusively in the delivery channel.
                if (not clean_none_rendering and workflow_wrapper is None
                        and claude_lesson_wrapper is None):
                    agent = replace(agent, agent=_PromptAgent(agent.agent, delivery.prompt_suffix))
            if memory is not None:
                if (source and not allow_source_memory) or not memory_text:
                    raise ValueError("only targets may receive a nonempty frozen memory")
                if delivery is None:
                    agent = replace(agent, agent=_PromptAgent(agent.agent, memory_text))
                telemetry["events"].append(_probe_memory_event(memory, task_id=task.coding_task_id,
                    event_type="memory_selected", stage=(delivery.event_stage if delivery is not None
                                                          else "task_start")))
            if goal is not None:
                if success_capture or ((not source or memory is not None) and not getattr(goal, "memory_probe", False)):
                    raise ValueError("goal calibration requires a source without memory or inline capture")
                agent = replace(agent, agent=goal.wrap_agent(agent.agent))
            public_link_scope = getattr(self, "public_repository_link_scope", None)
            if public_link_scope is not None:
                from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
                if type(public_link_scope) is not NewFivePublicLinkScope:
                    raise ValueError("exact pinned public repository link scope required")
                public_link_scope.require_scenario(scenario)
                telemetry["public_repository_link_scope"] = public_link_scope.metadata()
            factory = ProductionLearningPositionSourceFactory(
                run_plan=run_plan, scenario=scenario, agent_runtime=agent,
                memory_mechanism=mechanism, execution_environment=environment,
                evaluator_catalog=catalog, work_root=work_root, policies=policies,
                learning_policies=learning, pause_signal=threading.Event(), probe_mode=True,
                **({"probe_codex_cli_version": "0.159.1"}
                   if getattr(self, "native_client_id", None) in ("codex01591-memory-v2","codex01591-medium-sequence-v1") else {}),
                **({"public_repository_link_scope": public_link_scope} if public_link_scope is not None else {}),
            )
            (work_root / "probe-binding.json").write_text(json.dumps({
                "run": learning_run_plan_payload(run_plan),
                "agent_image": agent.image.image_content_id,
                "catalog_sha256": catalog.content_sha256,
                "requested_effort": learning.learning_policy.diagnostic.effort.value,
                "writer_effort": learning.learning_policy.capture.effort.value,
            }, indent=2) + "\n")
            event("opening", task=task.coding_task_id, source=source)
            position = factory.open_position(LearningPositionOpenRequest(
                run_id, scenario.scenario_id, self.plan.agent_id, run_plan.variant_id,
                mechanism.mechanism_id, task.coding_task_id, 1, (), None,
            ))
            telemetry["session_id"] = position.session_id
            if getattr(workflow_wrapper, "workflow_id", None) in ("codex-test-first-observed-v1", "codex-test-first-oracle-observed-v1", "codex-test-first-oracle-review-observed-v1", "codex-public-checker-challenges-v1", "codex-lessons-public-challenges-v1"):
                from agent_memory_lab.execution.test_first_host_witness import test_first_host_witness_spec
                workflow_wrapper.bind_host_witness(position.create_test_first_host_witness(test_first_host_witness_spec()))
            supervisor = LearningOperationSupervisor()
            control = policies.phase_deadline_policy.agent_phase_close_timeout_seconds / 4
            feedback = None
            for number in range(1, learning.learning_policy.max_diagnostic_attempts_per_coding_task + 1):
                phase = "diagnostic"
                phase_budget = learning.learning_policy.diagnostic.absolute_timeout_seconds
                if goal is not None:
                    phase_budget = goal.begin_turn(number, position, phase_budget)
                    if phase_budget is None:
                        outcome = goal.budget_outcome(outcome)
                        break
                request = LearningDiagnosticAttemptRequest(f"{run_id}-attempt-{number}", 1,
                    number, feedback, learning.learning_policy.diagnostic)
                operation = position.start_diagnostic_operation(request)
                start = time.monotonic()
                result = LearningDiagnosticSupervisor().supervise(
                    ProductionLearningDiagnosticHandleAdapter(operation),
                    absolute_timeout_seconds=phase_budget,
                    no_progress_timeout_seconds=min(request.phase_policy.no_progress_timeout_seconds,
                                                    phase_budget - 1),
                    control_operation_timeout_seconds=control,
                    stop_lifecycle_evidence_id=f"{request.attempt_id}-stop")
                if type(result) is not CandidateCompleted:
                    # Preserve the supervisor's stop proof even when a delivery
                    # error takes precedence over ordinary diagnostic failure.
                    stop_lifecycle = getattr(result, "lifecycle", None)
                    telemetry["diagnostic_failure_type"] = type(getattr(operation, "error", None)).__name__
                phase_result(phase, result, time.monotonic() - start)
                if (workflow_wrapper is not None and type(result) is CandidateCompleted
                        and telemetry["phases"][-1].get("workflow_shared_phase", {}).get("status") != "observed"):
                    outcome = ProbeExecution("infrastructure_failed", failure_reason="workflow_shared_phase_unproven")
                    break
                if delivery is not None:
                    telemetry["delivery"] = delivery.observe(position)
                    if claude_lesson_wrapper is not None:
                        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import ClaudeLessonDelivery
                        if (type(delivery) is not ClaudeLessonDelivery
                                or not delivery.validate_observation(telemetry["delivery"])):
                            outcome = ProbeExecution("infrastructure_failed", failure_reason="memory_delivery_invalid")
                            break
                    # Forwarding can precede a later failed model/tool phase.
                    # Retain exposure independently of candidate completion.
                    if memory is not None and not telemetry.get("exposed"):
                        if telemetry["delivery"].get("exposed") is True:
                            telemetry["exposed"] = True
                            telemetry["exposure_status"] = "confirmed"
                            telemetry["events"].append(_probe_memory_event(memory, task_id=task.coding_task_id,
                                event_type="memory_exposed", stage=delivery.event_stage))
                        elif (hasattr(delivery, "spec")
                              and telemetry["delivery"].get("status") == "not_triggered"):
                            telemetry["exposure_status"] = "not_triggered"
                    if (claude_lesson_wrapper is None and hasattr(delivery, "spec")
                            and telemetry["delivery"].get("status")
                            not in ("not_assigned", "not_triggered", "forwarded")):
                        outcome = ProbeExecution("infrastructure_failed", failure_reason="memory_delivery_invalid")
                        break
                if type(result) is not CandidateCompleted:
                    outcome = ProbeExecution("timeout" if type(result) is DiagnosticStopped
                                             else "infrastructure_failed", failure_reason="diagnostic_failed")
                    if goal is not None:
                        outcome = goal.diagnostic_stopped(outcome)
                    break
                candidate = result.candidate
                if task.scenario_id == "memory-probe-synthetic-v2":
                    from agent_memory_lab.experiment_orchestrator.memory_probe_synthetic import (
                        validate_public_check_integrity,
                    )
                    telemetry["public_check_integrity"] = {
                        "task_entry": validate_public_check_integrity(scenario, position._snapshot_root / "task-entry"),
                        "candidate": validate_public_check_integrity(
                            scenario, position._candidate_snapshots[candidate.candidate_evidence_id]),
                        "scope": "Entry/final snapshot hashes only; not proof against temporary edits or forged output.",
                    }
                attempt_evidence = {
                    "attempt_id": candidate.attempt_id,
                    "agent_session_id": candidate.agent_session_id,
                    "candidate_snapshot_sha256": candidate.evaluator_snapshot_tree_sha256,
                    "delta_base_tree_sha256": candidate.delta_base_tree_sha256,
                    "requested_effort": candidate.reasoning_effort.value,
                    "evaluation_semantic_commitment": asdict(candidate.semantic_commitment),
                }
                telemetry["attempts"].append(attempt_evidence)
                if (memory is not None and not telemetry.get("exposed")
                        and (delivery is None or telemetry["delivery"].get("exposed") is True)):
                    telemetry["exposed"] = True
                    telemetry["exposure_status"] = "confirmed"
                    telemetry["events"].append(_probe_memory_event(memory, task_id=task.coding_task_id,
                        event_type="memory_exposed", stage=(delivery.event_stage if delivery is not None
                                                             else "task_start")))
                phase = "evaluation"
                evaluation = goal.cached_evaluation(candidate) if goal is not None else None
                attempt_evidence["evaluation_reused"] = evaluation is not None
                if evaluation is None:
                    evaluation_budget = policies.phase_deadline_policy.evaluation_phase_timeout_seconds
                    if goal is not None:
                        evaluation_budget = goal.evaluation_timeout(evaluation_budget)
                        if evaluation_budget is None:
                            outcome = goal.budget_outcome(outcome)
                            break
                    start = time.monotonic()
                    result = supervisor.supervise(position.start_evaluation_operation(candidate),
                        phase=LearningOperationPhase.EVALUATION,
                        absolute_timeout_seconds=evaluation_budget,
                        control_operation_timeout_seconds=control,
                        stop_lifecycle_evidence_id=f"{request.attempt_id}-evaluation-stop")
                    phase_result(phase, result, time.monotonic() - start)
                    if type(result) is not LearningOperationCompleted:
                        outcome = ProbeExecution(
                            "timeout" if type(result) is LearningOperationStopped
                            else "infrastructure_failed", failure_reason="evaluation_failed")
                        break
                    evaluation = result.value
                    if goal is not None:
                        goal.remember_evaluation(candidate, evaluation)
                else:
                    event("evaluation_reused", from_evaluation=evaluation.evaluation_id,
                          candidate_sha256=candidate.evaluator_snapshot_tree_sha256)
                attempt_evidence.update({
                    "evaluation_id": evaluation.evaluation_id,
                    "evaluated_snapshot_sha256": evaluation.evaluator_snapshot_tree_sha256,
                    "target_passed": evaluation.target_passed,
                    "regression_passed": evaluation.regression_passed,
                    "infrastructure_failure": evaluation.infrastructure_failure,
                })
                from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import evaluation_scalar_diagnostics_payload
                scalar_diagnostics = evaluation_scalar_diagnostics_payload(evaluation)
                if scalar_diagnostics is not None:
                    attempt_evidence["evaluation_scalar_diagnostics"] = scalar_diagnostics
                event("evaluation_verdict", target_pass=evaluation.target_passed,
                      regression_pass=evaluation.regression_passed,
                      infrastructure_failure=evaluation.infrastructure_failure)
                if evaluation.infrastructure_failure:
                    outcome = ProbeExecution("infrastructure_failed", failure_reason="evaluator_infrastructure_failed")
                    break
                outcome = ProbeExecution("completed", evaluation.target_passed, evaluation.regression_passed)
                if goal is not None:
                    goal.evaluated(number, outcome, attempt_evidence)
                    if goal.resource_failure:
                        goal.stop_reason = goal.resource_stop_reason
                        outcome = ProbeExecution("infrastructure_failed", failure_reason=goal.stop_reason)
                        break
                if evaluation.passed:
                    if source and success_capture:
                        phase = "capture"
                        capture_id = f"{run_id}-capture"
                        source_outcome = "first_try_success" if number == 1 else "success_after_failure"
                        capture_prompt = (build_transferable_capture_prompt
                            if capture_format == "transferable-lesson-v2"
                            else build_success_capture_prompt)
                        if capture_strategy is not None:
                            from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import capture_prompt_builder
                            capture_prompt = capture_prompt_builder(capture_strategy)
                        capture_request = ProbeSuccessCaptureRequest(
                            capture_id, evaluation, learning.learning_policy.capture,
                            LearningCaptureReadOnlyWorkspaceLease(
                                LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
                                f"capture-read-only-lease:{capture_id}",
                                f"capture-read-only-enforcement:{capture_id}", capture_id, 1,
                                position.session_id, candidate.evaluator_snapshot_tree_sha256, True, True),
                            capture_prompt(output_path=str(CAPTURE_WORKSPACE_PATH),
                                           source_outcome=source_outcome))
                        start = time.monotonic()
                        result = supervisor.supervise(position.start_capture_operation(capture_request),
                            phase=LearningOperationPhase.CAPTURE,
                            absolute_timeout_seconds=learning.learning_policy.capture.absolute_timeout_seconds,
                            control_operation_timeout_seconds=control,
                            stop_lifecycle_evidence_id=f"{capture_id}-stop")
                        phase_result(phase, result, time.monotonic() - start)
                        if type(result) is not LearningOperationCompleted:
                            outcome = ProbeExecution(
                                "timeout" if type(result) is LearningOperationStopped
                                else "infrastructure_failed", failure_reason="capture_failed")
                            break
                        phase = "capture_validation"
                        telemetry["capture_candidate_unchanged"] = (
                            result.value.candidate_tree_before_sha256
                            == result.value.candidate_tree_after_sha256
                            == candidate.evaluator_snapshot_tree_sha256)
                        if not telemetry["capture_candidate_unchanged"]:
                            raise ValueError("success capture must preserve the evaluated candidate")
                        capture_reader = (read_transferable_capture
                            if capture_format == "transferable-lesson-v2"
                            else read_success_capture)
                        card = capture_reader(factory.probe_memory_scope_root(CAPTURE_MEMORY_SCOPE_ID),
                            str(CAPTURE_RELATIVE_PATH), memory_id=f"{run_id}-memory",
                            source_task_id=task.coding_task_id, source_revision=scenario.source_revision,
                            source_target_passed=True, source_regression_passed=True, source_outcome=source_outcome)
                        secret_filter.reject_bytes(json.dumps(card.to_dict(), ensure_ascii=False).encode())
                        if capture_format == "transferable-lesson-v2":
                            telemetry["capture_card"] = {
                                "schema": card.to_dict()["schema"],
                                "memory_id": card.memory_id,
                                "content_sha256": card.content_sha256,
                                "source_task_id": card.source_task_id,
                                "source_revision": card.source_revision,
                            }
                        outcome = replace(outcome, card=card)
                    break
                feedback = LearningPublishedFeedback(f"{request.attempt_id}-feedback",
                    evaluation.feedback_payload, evaluation.feedback_projection_timing)
        except Exception as exc:
            telemetry["exception_type"] = type(exc).__name__
            telemetry["exception_frames"] = _safe_exception_frames(exc)
            position_open_failure = _safe_position_open_failure(exc)
            telemetry.update(position_open_failure)
            outcome = ProbeExecution("infrastructure_failed", failure_reason=f"{phase}_failed")
            event("failed", phase=phase, exception_type=type(exc).__name__,
                  exception_frames=telemetry["exception_frames"], **position_open_failure)
        finally:
            if position is not None:
                try:
                    start = time.monotonic()
                    closed = LearningOperationSupervisor().supervise(
                        position.start_close_operation(stop_lifecycle),
                        phase=LearningOperationPhase.SESSION_CLOSE, absolute_timeout_seconds=120,
                        control_operation_timeout_seconds=7.5,
                        stop_lifecycle_evidence_id=f"{run_id}-close-stop")
                    phase_result("close", closed, time.monotonic() - start)
                    if type(closed) is LearningOperationCompleted:
                        proof = closed.value
                        telemetry["cleanup_proven"] = all(getattr(proof, name) for name in (
                            "agent_write_grant_revoked", "agent_process_stopped", "agent_process_reaped",
                            "agent_streams_drained", "finalization_completed", "memory_cleanup_completed",
                            "environment_closed", "credential_state_destroyed", "isolation_proven"))
                except Exception as exc:
                    telemetry["close_exception_type"] = type(exc).__name__
                    telemetry["close_exception_frames"] = _safe_exception_frames(exc)
                if not telemetry["cleanup_proven"]:
                    outcome = ProbeExecution("infrastructure_failed", failure_reason="cleanup_unproven")
                if artifact_scope is not None:
                    telemetry["matplotlib_diagnostic_artifact_observations"] = [dict(row) for row in
                        position._task_environment._matplotlib_diagnostic_artifact_observations]
            # Run-scoped emergency cleanup uses only registered runtime callbacks;
            # a failed cleanup never upgrades the evidence to a successful cell.
            if not telemetry["cleanup_proven"]:
                try:
                    emergency = execute_environment_cleanup_commands(
                        tuple(callbacks), resolved_timeout_seconds=30,
                    )
                    telemetry["emergency_cleanup_continuation_safe"] = emergency.continuation_safe
                    telemetry["emergency_cleanup_failed"] = not emergency.continuation_safe
                except Exception as exc:
                    telemetry["emergency_cleanup_failed"] = True
                    telemetry["emergency_cleanup_exception_frames"] = _safe_exception_frames(exc)
        # Setup can fail before the factory creates its workspace. Preserve the
        # same bounded diagnostics for those failures instead of losing them.
        work_root.mkdir(parents=True, exist_ok=True)
        if goal is not None:
            telemetry["goal"] = goal.finish(outcome)
        if policy_wrapper is not None:
            telemetry["agent_policy"] = policy_wrapper.metadata()
        if claude_lesson_wrapper is not None:
            telemetry["claude_lesson_input"] = claude_lesson_wrapper.metadata()
        if workflow_wrapper is not None:
            telemetry["agent_workflow"] = workflow_wrapper.metadata()
        _write_json(work_root / "telemetry.json", telemetry)
        return replace(outcome, exposed=bool(telemetry.get("exposed")), diagnostics=telemetry)
