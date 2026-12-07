"""Production boundary adapters for cancellable learning operations.

The adapters deliberately retain only typed results and lifecycle evidence.
Candidate trees, evaluator payloads, provider output, and credentials remain in
the operation implementations behind this boundary.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Generic, Protocol, TypeVar

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
    DiagnosticActivityObservation,
    DiagnosticActivitySource,
    DiagnosticAgentCloseFailureCategory,
    DiagnosticAgentCloseFailureObservation,
    DiagnosticAgentCloseOperation,
    DiagnosticCandidateEvidenceFailure,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticControlCompletion,
    DiagnosticControlStep,
    DiagnosticEventSink,
    DiagnosticExecutionFailureKind,
    LearningDiagnosticHandle,
    activity_source_for_kind,
)
from agent_memory_lab.models.evaluation import candidate_surface_diagnostic_projection
from agent_memory_lab.execution.learning_operation_supervisor import (
    LEARNING_CAPTURE_SUPERVISION_CHECKPOINT_INTERVAL_SECONDS,
    LearningCancellableOperation,
    LearningOperationCompleted,
    LearningOperationControl,
    LearningOperationControlCompletion,
    LearningOperationControlStep,
    LearningOperationEventSink,
    LearningOperationFailed,
    LearningOperationPhase,
    LearningOperationStopBlocked,
    LearningOperationStopped,
    LearningOperationSupervisor,
    SupervisedLearningOperationBlocked,
    SupervisedLearningOperationFailed,
    SupervisedLearningOperationStopped,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningPositionOpenFailed,
)
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
    CodingAgentError,
)
from agent_memory_lab.interfaces.execution_environment import AgentPhasePauseRequested
from agent_memory_lab.models.evaluation import EvaluationPhaseRequest
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AttemptGrantState,
)
from agent_memory_lab.models.experiment_execution import PauseSignal, pause_is_requested
from agent_memory_lab.models.learning_execution import LearningPartialReason
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningCaptureWorkspaceLeaseEvidence,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.lifecycle_execution import EvaluationPhaseExecution
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.run_records import AgentPhaseClosePartialRecord

ResultT = TypeVar("ResultT")
CandidateT = TypeVar("CandidateT")


def _profile_sha256(adapter_id: str, operation_phase: str) -> str:
    encoded = json.dumps(
        {
            "adapter_id": adapter_id,
            "control_order": [item.value for item in LearningOperationControlStep],
            "operation_phase": operation_phase,
            "payload_retention": "typed-result-and-lifecycle-only",
            "schema_version": "agent-memory-lab.learning-production-adapter/v1",
        },
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_ID = "learning-diagnostic-handle-adapter-v26"
LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_SHA256 = _profile_sha256(
    LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_ID,
    "diagnostic",
)
LEARNING_EVALUATOR_OPERATION_ADAPTER_ID = "learning-evaluator-operation-adapter-v3"
LEARNING_EVALUATOR_OPERATION_ADAPTER_SHA256 = hashlib.sha256(
    json.dumps(
        {
            "adapter_id": LEARNING_EVALUATOR_OPERATION_ADAPTER_ID,
            "control_profile_sha256": _profile_sha256(
                LEARNING_EVALUATOR_OPERATION_ADAPTER_ID,
                LearningOperationPhase.EVALUATION.value,
            ),
            "django_result_projection": {
                "addressable_labels": "isolated-ordinal-segments",
                "missing_or_duplicate_segment": "error",
                "unaddressable_selectors": "exact-full-run-result-key",
                "zero_parsed_tests_with_zero_exit": "fail-closed",
            },
            "private_evaluator_detail_retained": False,
            "schema_version": "agent-memory-lab.learning-evaluator-operation/v1",
        },
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
).hexdigest()
LEARNING_CAPTURE_OPERATION_ADAPTER_ID = "learning-capture-operation-adapter-v9"
LEARNING_CAPTURE_OPERATION_ADAPTER_SHA256 = _profile_sha256(
    LEARNING_CAPTURE_OPERATION_ADAPTER_ID,
    LearningOperationPhase.CAPTURE.value,
)
LEARNING_CAPTURE_WORKSPACE_ADAPTER_ID = "learning-capture-shared-tmpfs-readonly-container-v1"
LEARNING_CAPTURE_WORKSPACE_ADAPTER_SHA256 = hashlib.sha256(
    json.dumps(
        {
            "adapter_id": LEARNING_CAPTURE_WORKSPACE_ADAPTER_ID,
            "candidate_mounts": {
                "diagnostic": "read-write",
                "capture": "read-only",
            },
            "capture_container_removed_before_session_close": True,
            "diagnostic_container_paused_during_capture": True,
            "frozen_agent_image_reused": True,
            "gateway_network_shared_serially": True,
            "memory_bindings_preserved": True,
            "schema_version": "agent-memory-lab.learning-capture-workspace/v1",
            "session_state": {
                "credential_store": "shared-local-driver-tmpfs",
                "home": "shared-local-driver-tmpfs",
                "removed_at_session_close": True,
            },
        },
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
).hexdigest()
LEARNING_SESSION_CLOSE_ADAPTER_ID = "learning-session-close-adapter-v4"
LEARNING_SESSION_CLOSE_ADAPTER_SHA256 = _profile_sha256(
    LEARNING_SESSION_CLOSE_ADAPTER_ID,
    LearningOperationPhase.SESSION_CLOSE.value,
)


def _require_positive_seconds(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{name} must be positive")
    return float(value)


def _require_supervisor(value: object) -> object:
    if not callable(getattr(value, "supervise", None)):
        raise ValueError("operation_supervisor must expose supervise()")
    return value


def _completed_value(
    result: object,
    *,
    phase: LearningOperationPhase,
) -> object:
    if type(result) is LearningOperationCompleted:
        if result.phase is not phase:
            raise RuntimeError("learning operation supervision phase drifted")
        return result.value
    if type(result) is LearningOperationStopped:
        raise SupervisedLearningOperationStopped(
            phase=phase,
            lifecycle=result.lifecycle,
            message=f"{phase.value} operation stopped at its deadline",
            clock_domain_id=result.clock_domain_id,
            started_monotonic=result.started_monotonic,
            terminal_monotonic=result.stopped_monotonic,
            deadline_monotonic=result.deadline_monotonic,
            trusted_progress_events=result.trusted_progress_events,
            activity_observations=result.activity_observations,
        )
    if type(result) is LearningOperationStopBlocked:
        raise SupervisedLearningOperationBlocked(
            phase=phase,
            lifecycle=result.lifecycle,
            message=f"{phase.value} operation cleanup could not be proven",
            clock_domain_id=result.clock_domain_id,
            started_monotonic=result.started_monotonic,
            terminal_monotonic=result.stopped_monotonic,
            deadline_monotonic=result.deadline_monotonic,
            trusted_progress_events=result.trusted_progress_events,
            activity_observations=result.activity_observations,
        )
    if type(result) is LearningOperationFailed:
        raise SupervisedLearningOperationFailed(
            phase=phase,
            lifecycle=None,
            message=f"{phase.value} operation failed",
            clock_domain_id=result.clock_domain_id,
            started_monotonic=result.started_monotonic,
            terminal_monotonic=result.failed_monotonic,
            deadline_monotonic=result.deadline_monotonic,
            trusted_progress_events=result.trusted_progress_events,
            activity_observations=result.activity_observations,
        )
    raise RuntimeError("learning operation supervisor returned an unknown result")


class _LearningDiagnosticOperation(Protocol[CandidateT]):
    def start_async(self, events: DiagnosticEventSink[CandidateT]) -> None:
        ...

    def begin_cancel(self) -> LearningOperationControl:
        ...

    def begin_stop(self) -> LearningOperationControl:
        ...

    def begin_reap(self) -> LearningOperationControl:
        ...

    def begin_drain(self) -> LearningOperationControl:
        ...


class _OperationPauseSignal:
    """Combine an external dispatcher pause with one operation-local stop."""

    def __init__(self, external_pause_signal: PauseSignal) -> None:
        self._external_pause_signal = external_pause_signal
        self._operation_stop = threading.Event()

    def set(self) -> None:
        self._operation_stop.set()

    def is_set(self) -> bool:
        external_pause_requested = pause_is_requested(self._external_pause_signal)
        return self._operation_stop.is_set() or external_pause_requested


class _DiagnosticControlAdapter:
    def __init__(
        self,
        source: LearningOperationControl,
        *,
        source_step: LearningOperationControlStep,
        diagnostic_step: DiagnosticControlStep,
    ) -> None:
        self._source = source
        self._source_step = source_step
        self._diagnostic_step = diagnostic_step

    def wait(self, timeout_seconds: float) -> DiagnosticControlCompletion | None:
        completion = self._source.wait(timeout_seconds)
        if (
            type(completion) is not LearningOperationControlCompletion
            or completion.step is not self._source_step
        ):
            return None
        return DiagnosticControlCompletion(self._diagnostic_step)

    @property
    def agent_close_failure(
        self,
    ) -> DiagnosticAgentCloseFailureObservation | None:
        value = getattr(self._source, "agent_close_failure", None)
        return value if type(value) is DiagnosticAgentCloseFailureObservation else None


class ProductionLearningDiagnosticHandleAdapter(
    Generic[CandidateT],
    LearningDiagnosticHandle[CandidateT],
):
    def __init__(self, source: _LearningDiagnosticOperation[CandidateT]) -> None:
        for method in (
            "start_async",
            "begin_cancel",
            "begin_stop",
            "begin_reap",
            "begin_drain",
        ):
            if not callable(getattr(source, method, None)):
                raise ValueError(f"diagnostic operation must expose {method}()")
        self._source = source

    def start_async(self, events: DiagnosticEventSink[CandidateT]) -> None:
        self._source.start_async(events)

    def _control(
        self,
        *,
        source_step: LearningOperationControlStep,
        diagnostic_step: DiagnosticControlStep,
        start: Callable[[], LearningOperationControl],
    ) -> _DiagnosticControlAdapter:
        return _DiagnosticControlAdapter(
            start(),
            source_step=source_step,
            diagnostic_step=diagnostic_step,
        )

    def begin_revoke(self) -> _DiagnosticControlAdapter:
        return self._control(
            source_step=LearningOperationControlStep.CANCEL,
            diagnostic_step=DiagnosticControlStep.REVOKE,
            start=self._source.begin_cancel,
        )

    def begin_stop(self) -> _DiagnosticControlAdapter:
        return self._control(
            source_step=LearningOperationControlStep.STOP,
            diagnostic_step=DiagnosticControlStep.STOP,
            start=self._source.begin_stop,
        )

    def begin_reap(self) -> _DiagnosticControlAdapter:
        return self._control(
            source_step=LearningOperationControlStep.REAP,
            diagnostic_step=DiagnosticControlStep.REAP,
            start=self._source.begin_reap,
        )

    def begin_drain(self) -> _DiagnosticControlAdapter:
        return self._control(
            source_step=LearningOperationControlStep.DRAIN,
            diagnostic_step=DiagnosticControlStep.DRAIN,
            start=self._source.begin_drain,
        )


class _SealedAgentPhaseControl:
    def __init__(
        self,
        operation: DockerLearningDiagnosticOperation,
        step: LearningOperationControlStep,
    ) -> None:
        self._operation = operation
        self._step = step

    def wait(self, timeout_seconds: float) -> LearningOperationControlCompletion | None:
        timeout = _require_positive_seconds("timeout_seconds", timeout_seconds)
        if not self._operation._done.wait(timeout):
            return None
        evidence = self._operation.phase_evidence
        if evidence is not None:
            if self._step is LearningOperationControlStep.CANCEL:
                proven = evidence.grant_state is AttemptGrantState.REVOKED
            elif self._step in (
                LearningOperationControlStep.STOP,
                LearningOperationControlStep.REAP,
            ):
                proven = (
                    evidence.environment_quiescent and evidence.active_request_count_at_seal == 0
                )
            else:
                proven = evidence.streams_drained
        else:
            record = self._operation.agent_phase_close_partial_record
            if type(record) is not AgentPhaseClosePartialRecord:
                return None
            partial = record.partial_evidence
            if self._step is LearningOperationControlStep.CANCEL:
                # A safe-prefix record deliberately retains REVOKING.  It proves
                # admission closed at the gateway, but cannot claim the terminal
                # grant-revoked control step.
                proven = False
            elif self._step is LearningOperationControlStep.STOP:
                proven = "agent_processes_stopped" in partial.operations
            elif self._step is LearningOperationControlStep.REAP:
                proven = (
                    "quiescence_observed" in partial.operations
                    and partial.process_quiescence is not None
                    and partial.process_quiescence.active_process_count == 0
                    and partial.gateway_quiescence is not None
                    and partial.gateway_quiescence.total_active_request_count == 0
                )
            else:
                proven = (
                    "streams_drained" in partial.operations
                    and partial.stream_drain is not None
                    and partial.stream_drain.all_streams_drained
                )
        if not proven:
            return None
        return LearningOperationControlCompletion(self._step)

    @property
    def agent_close_failure(
        self,
    ) -> DiagnosticAgentCloseFailureObservation | None:
        record = self._operation.agent_phase_close_partial_record
        if type(record) is not AgentPhaseClosePartialRecord:
            return None
        partial = record.partial_evidence
        try:
            return DiagnosticAgentCloseFailureObservation(
                category=DiagnosticAgentCloseFailureCategory(record.failure_kind.value),
                failed_operation=DiagnosticAgentCloseOperation(partial.failed_operation),
                failure_reason=partial.failure_reason,
                completed_operation_count=len(partial.operations),
            )
        except (TypeError, ValueError):
            return None


class _LearningPhaseEventBridge:
    """Expose only the payload-free activity method inside one Agent phase."""

    def __init__(self, events: object) -> None:
        self._events = events

    def observe_activity(
        self,
        kind: object,
        *,
        source_sequence_number: int,
        gateway_request_sequence_number: int | None = None,
    ) -> bool:
        observe = getattr(self._events, "observe_activity", None)
        if not callable(observe):
            return False
        if gateway_request_sequence_number is not None:
            if (type(kind) is not DiagnosticActivityKind
                or activity_source_for_kind(kind) is not DiagnosticActivitySource.MODEL_GATEWAY
                or type(gateway_request_sequence_number) is not int
                or gateway_request_sequence_number <= 0):
                raise ValueError("gateway request sequence requires a model-gateway positive int")
            return bool(
                observe(
                    kind,
                    source_sequence_number=source_sequence_number,
                    gateway_request_sequence_number=gateway_request_sequence_number,
                )
            )
        return bool(
            observe(
                kind,
                source_sequence_number=source_sequence_number,
            )
        )


def _sealed_agent_phase_evidence(lease: object | None) -> AgentPhaseEvidence | None:
    """Recover already-sealed close evidence without replacing the active error."""

    if lease is None:
        return None
    try:
        evidence = lease.evidence
    except BaseException:
        return None
    return evidence if type(evidence) is AgentPhaseEvidence else None


def _agent_phase_close_partial_record(
    error: BaseException,
) -> AgentPhaseClosePartialRecord | None:
    """Recover only the typed safe-prefix record from a direct or pause close error."""

    source: object = error
    if isinstance(error, AgentPhasePauseRequested) and error.close_error is not None:
        source = error.close_error
    record = getattr(source, "agent_phase_close_partial_record", None)
    return record if type(record) is AgentPhaseClosePartialRecord else None


def _agent_adapter_failure_activity(
    error: CodingAgentError,
) -> DiagnosticActivityKind:
    """Project an Agent adapter exception to a closed payload-free category."""

    if isinstance(error, AgentSessionContinuityError):
        return DiagnosticActivityKind.AGENT_ADAPTER_SESSION_CONTINUITY_FAILED
    if isinstance(error, AgentOutputParserError):
        fallback = DiagnosticActivityKind.AGENT_ADAPTER_OUTPUT_PARSE_FAILED
    elif isinstance(error, AgentTransportError):
        fallback = DiagnosticActivityKind.AGENT_ADAPTER_TRANSPORT_FAILED
    else:
        return DiagnosticActivityKind.AGENT_ADAPTER_OTHER_FAILED
    safe_reason = getattr(error, "safe_reason_code", None)
    by_reason = {
        "event_schema_invalid": DiagnosticActivityKind.AGENT_ADAPTER_EVENT_SCHEMA_INVALID,
        "session_identity_invalid": (DiagnosticActivityKind.AGENT_ADAPTER_SESSION_IDENTITY_INVALID),
        "tool_action_schema_invalid": (
            DiagnosticActivityKind.AGENT_ADAPTER_TOOL_ACTION_SCHEMA_INVALID
        ),
        "result_cardinality_invalid": (
            DiagnosticActivityKind.AGENT_ADAPTER_RESULT_CARDINALITY_INVALID
        ),
        "result_status_invalid": (DiagnosticActivityKind.AGENT_ADAPTER_RESULT_STATUS_INVALID),
        "model_turn_count_invalid": (DiagnosticActivityKind.AGENT_ADAPTER_MODEL_TURN_COUNT_INVALID),
    }
    if safe_reason is not None:
        return by_reason[safe_reason]
    return fallback


def _publish_agent_adapter_failure_activity(
    events: object,
    error: CodingAgentError,
) -> None:
    observe = getattr(events, "observe_activity", None)
    if callable(observe):
        observe(
            _agent_adapter_failure_activity(error),
            source_sequence_number=1,
        )


class DockerLearningDiagnosticOperation(Generic[CandidateT]):
    """Run one externally supervised Docker Agent phase on a worker thread."""

    def __init__(
        self,
        *,
        task_environment: object,
        phase_request: ExternallySupervisedOpenAgentPhaseRequest,
        run_candidate: Callable[[object], CandidateT],
        finish_candidate: Callable[[CandidateT, AgentPhaseEvidence], CandidateT] | None = None,
    ) -> None:
        if not callable(getattr(task_environment, "agent_phase", None)):
            raise ValueError("task_environment must expose agent_phase()")
        if type(phase_request) is not ExternallySupervisedOpenAgentPhaseRequest:
            raise ValueError("phase_request must be externally supervised")
        if not callable(run_candidate):
            raise ValueError("run_candidate must be callable")
        if finish_candidate is not None and not callable(finish_candidate):
            raise ValueError("finish_candidate must be callable or None")
        self._environment = task_environment
        self._operation_pause_signal = _OperationPauseSignal(phase_request.pause_signal)
        self._request = replace(
            phase_request,
            pause_signal=self._operation_pause_signal,
        )
        self._run_candidate = run_candidate
        self._finish_candidate = finish_candidate
        self._started = False
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._phase_evidence: AgentPhaseEvidence | None = None
        self._agent_phase_close_partial_record: AgentPhaseClosePartialRecord | None = None
        self._error: BaseException | None = None
        self._failure_observation_stage: str | None = None

    @property
    def phase_evidence(self) -> AgentPhaseEvidence | None:
        return self._phase_evidence

    @property
    def error(self) -> BaseException | None:
        return self._error

    @property
    def agent_phase_close_partial_record(self) -> AgentPhaseClosePartialRecord | None:
        return self._agent_phase_close_partial_record

    @property
    def failure_observation_stage(self) -> str | None:
        """Observed callback boundary only; not failure ownership or cleanup evidence."""
        return self._failure_observation_stage

    def start_async(self, events: DiagnosticEventSink[CandidateT]) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("diagnostic operation cannot start twice")
            self._started = True

        def run() -> None:
            stage = DiagnosticExecutionFailureKind.INFRASTRUCTURE
            observation_stage = "phase_open"
            try:
                lease = None
                request = replace(
                    self._request,
                    diagnostic_event_sink=_LearningPhaseEventBridge(events),
                )
                with self._environment.agent_phase(request) as lease:
                    stage = DiagnosticExecutionFailureKind.AGENT_EXECUTION
                    observation_stage = "agent_callback"
                    candidate = self._run_candidate(lease)
                    observation_stage = "phase_close"
                observation_stage = "phase_evidence"
                evidence = lease.evidence
                if type(evidence) is not AgentPhaseEvidence:
                    raise RuntimeError("Agent phase returned untyped close evidence")
                self._phase_evidence = evidence
                if self._finish_candidate is not None:
                    stage = DiagnosticExecutionFailureKind.CANDIDATE_EVIDENCE
                    observation_stage = "candidate_evidence"
                    candidate = self._finish_candidate(candidate, evidence)
                observation_stage = "completion_publish"
                events.candidate_completed(candidate)
            except AgentPhasePauseRequested as error:
                self._failure_observation_stage = observation_stage
                self._phase_evidence = error.evidence
                self._agent_phase_close_partial_record = _agent_phase_close_partial_record(error)
                self._error = error
                events.candidate_failed(DiagnosticExecutionFailureKind.AGENT_EXECUTION)
            except BaseException as error:
                self._failure_observation_stage = observation_stage
                self._phase_evidence = _sealed_agent_phase_evidence(lease)
                self._agent_phase_close_partial_record = _agent_phase_close_partial_record(error)
                self._error = error
                if isinstance(error, CodingAgentError):
                    _publish_agent_adapter_failure_activity(events, error)
                failure_kind = (
                    DiagnosticExecutionFailureKind.AGENT_EXECUTION
                    if isinstance(error, CodingAgentError)
                    else error.failure_kind
                    if isinstance(error, DiagnosticCandidateEvidenceFailure)
                    else stage
                )
                snapshot_reason = (
                    error.candidate_snapshot_failure_reason
                    if isinstance(error, DiagnosticCandidateEvidenceFailure)
                    else None
                )
                if snapshot_reason is None:
                    events.candidate_failed(failure_kind)
                else:
                    details = {}
                    if (type(error) is DiagnosticCandidateEvidenceFailure
                            and failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
                            and snapshot_reason is DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED):
                        diagnostic = getattr(error, "candidate_surface_diagnostic", None)
                        if candidate_surface_diagnostic_projection(diagnostic) is not None:
                            details["candidate_surface_diagnostic"] = diagnostic
                    events.candidate_failed(
                        failure_kind,
                        candidate_snapshot_failure_reason=snapshot_reason,
                        **details,
                    )
            finally:
                self._done.set()

        threading.Thread(
            target=run,
            name="learning-diagnostic-agent-phase",
            daemon=True,
        ).start()

    def _begin(self, step: LearningOperationControlStep) -> _SealedAgentPhaseControl:
        self._operation_pause_signal.set()
        return _SealedAgentPhaseControl(self, step)

    def begin_cancel(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.CANCEL)

    def begin_stop(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.STOP)

    def begin_reap(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.REAP)

    def begin_drain(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.DRAIN)


class DockerLearningCaptureOperation(Generic[ResultT]):
    """Run capture in an externally supervised read-only Docker Agent phase."""

    def __init__(
        self,
        *,
        task_environment: object,
        phase_request: ExternallySupervisedOpenAgentPhaseRequest,
        run_capture: Callable[[object], ResultT],
        finish_capture: Callable[[ResultT, AgentPhaseEvidence], ResultT] | None = None,
    ) -> None:
        if not callable(getattr(task_environment, "agent_phase", None)):
            raise ValueError("task_environment must expose agent_phase()")
        if type(phase_request) is not ExternallySupervisedOpenAgentPhaseRequest:
            raise ValueError("phase_request must be externally supervised")
        if phase_request.learning_phase is not LearningWorkPhase.CAPTURE:
            raise ValueError("capture operation requires the capture learning phase")
        if not callable(run_capture):
            raise ValueError("run_capture must be callable")
        if finish_capture is not None and not callable(finish_capture):
            raise ValueError("finish_capture must be callable or None")
        self._environment = task_environment
        self._operation_pause_signal = _OperationPauseSignal(phase_request.pause_signal)
        self._request = replace(
            phase_request,
            pause_signal=self._operation_pause_signal,
        )
        self._run_capture = run_capture
        self._finish_capture = finish_capture
        self._started = False
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._phase_evidence: AgentPhaseEvidence | None = None
        self._workspace_evidence: LearningCaptureWorkspaceLeaseEvidence | None = None
        self._agent_phase_close_partial_record: AgentPhaseClosePartialRecord | None = None
        self._error: BaseException | None = None

    @property
    def phase_evidence(self) -> AgentPhaseEvidence | None:
        return self._phase_evidence

    @property
    def workspace_evidence(self) -> LearningCaptureWorkspaceLeaseEvidence | None:
        return self._workspace_evidence

    @property
    def agent_phase_close_partial_record(self) -> AgentPhaseClosePartialRecord | None:
        return self._agent_phase_close_partial_record

    @property
    def error(self) -> BaseException | None:
        return self._error

    @property
    def stop_requested(self) -> bool:
        """Expose only the operation-local/external stop bit, never payload state."""

        return self._operation_pause_signal.is_set()

    def start_async(self, events: LearningOperationEventSink[ResultT]) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("capture operation cannot start twice")
            self._started = True

        def run() -> None:
            try:
                lease = None
                request = replace(
                    self._request,
                    activity_event_sink=_LearningPhaseEventBridge(events),
                )
                with self._environment.agent_phase(request) as lease:
                    result = self._run_capture(lease)
                evidence = lease.evidence
                if type(evidence) is not AgentPhaseEvidence:
                    raise RuntimeError("capture phase returned untyped close evidence")
                self._phase_evidence = evidence
                workspace_evidence = getattr(
                    self._environment,
                    "last_learning_capture_workspace_evidence",
                    None,
                )
                if type(workspace_evidence) is not LearningCaptureWorkspaceLeaseEvidence:
                    raise RuntimeError(
                        "capture phase returned no typed workspace-isolation evidence"
                    )
                self._workspace_evidence = workspace_evidence
                if self._finish_capture is not None:
                    result = self._finish_capture(result, evidence)
                events.completed(result)
            except AgentPhasePauseRequested as error:
                self._phase_evidence = error.evidence
                self._agent_phase_close_partial_record = _agent_phase_close_partial_record(error)
                self._error = error
                workspace_evidence = getattr(
                    self._environment,
                    "last_learning_capture_workspace_evidence",
                    None,
                )
                if type(workspace_evidence) is LearningCaptureWorkspaceLeaseEvidence:
                    self._workspace_evidence = workspace_evidence
                events.failed()
            except BaseException as error:
                self._phase_evidence = _sealed_agent_phase_evidence(lease)
                self._agent_phase_close_partial_record = _agent_phase_close_partial_record(error)
                self._error = error
                workspace_evidence = getattr(
                    self._environment,
                    "last_learning_capture_workspace_evidence",
                    None,
                )
                if type(workspace_evidence) is LearningCaptureWorkspaceLeaseEvidence:
                    self._workspace_evidence = workspace_evidence
                events.failed()
            finally:
                self._done.set()

        threading.Thread(
            target=run,
            name="learning-capture-agent-phase",
            daemon=True,
        ).start()

    def _begin(self, step: LearningOperationControlStep) -> _SealedAgentPhaseControl:
        self._operation_pause_signal.set()
        return _SealedAgentPhaseControl(self, step)  # type: ignore[arg-type]

    def begin_cancel(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.CANCEL)

    def begin_stop(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.STOP)

    def begin_reap(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.REAP)

    def begin_drain(self) -> _SealedAgentPhaseControl:
        return self._begin(LearningOperationControlStep.DRAIN)


class _SessionCloseControl:
    def __init__(
        self,
        operation: ProductionLearningSessionCloseOperation,
        step: LearningOperationControlStep,
    ) -> None:
        self._operation = operation
        self._step = step

    def wait(self, timeout_seconds: float) -> LearningOperationControlCompletion | None:
        timeout = _require_positive_seconds("timeout_seconds", timeout_seconds)
        deadline = time.monotonic() + timeout
        try:
            if self._step is LearningOperationControlStep.CANCEL:
                proven = self._operation._cancel_session()
            elif self._step is LearningOperationControlStep.STOP:
                proven = self._operation._stop_session(timeout)
            else:
                proven = self._operation._done.wait(timeout)
                if self._step is LearningOperationControlStep.DRAIN:
                    proven = proven and self._operation._session_quiescent()
        except BaseException:
            return None
        if not proven or time.monotonic() >= deadline:
            return None
        return LearningOperationControlCompletion(self._step)


class ProductionLearningSessionCloseOperation(Generic[ResultT]):
    """Run a whole-session close with independently proven lifecycle controls."""

    def __init__(
        self,
        *,
        close_session: Callable[[], ResultT],
        cancel_session: Callable[[], bool],
        stop_session: Callable[[float], bool],
        session_quiescent: Callable[[], bool],
    ) -> None:
        for name, callback in (
            ("close_session", close_session),
            ("cancel_session", cancel_session),
            ("stop_session", stop_session),
            ("session_quiescent", session_quiescent),
        ):
            if not callable(callback):
                raise ValueError(f"{name} must be callable")
        self._close_session = close_session
        self._cancel_session = cancel_session
        self._stop_session = stop_session
        self._session_quiescent = session_quiescent
        self._started = False
        self._lock = threading.Lock()
        self._done = threading.Event()

    def start_async(self, events: LearningOperationEventSink[ResultT]) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("session close operation cannot start twice")
            self._started = True

        def run() -> None:
            try:
                result = self._close_session()
                events.completed(result)
            except BaseException:
                events.failed()
            finally:
                self._done.set()

        threading.Thread(
            target=run,
            name="learning-session-close",
            daemon=True,
        ).start()

    def _begin(self, step: LearningOperationControlStep) -> _SessionCloseControl:
        return _SessionCloseControl(self, step)

    def begin_cancel(self) -> _SessionCloseControl:
        return self._begin(LearningOperationControlStep.CANCEL)

    def begin_stop(self) -> _SessionCloseControl:
        return self._begin(LearningOperationControlStep.STOP)

    def begin_reap(self) -> _SessionCloseControl:
        return self._begin(LearningOperationControlStep.REAP)

    def begin_drain(self) -> _SessionCloseControl:
        return self._begin(LearningOperationControlStep.DRAIN)


class _DockerLearningEvaluationControl:
    def __init__(
        self,
        operation: DockerLearningEvaluationOperation,
        step: LearningOperationControlStep,
    ) -> None:
        self._operation = operation
        self._step = step

    def wait(self, timeout_seconds: float) -> LearningOperationControlCompletion | None:
        timeout = _require_positive_seconds("timeout_seconds", timeout_seconds)
        deadline = time.monotonic() + timeout
        if self._step is LearningOperationControlStep.CANCEL:
            if not self._operation._request.cancellation_signal.is_set():
                return None
            return LearningOperationControlCompletion(self._step)

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if self._step is LearningOperationControlStep.STOP:
                try:
                    stopped = self._operation._environment.stop_learning_evaluation_containers(
                        min(remaining, 0.1)
                    )
                except BaseException:
                    return None
                if not stopped:
                    continue
            if not self._operation._done.wait(min(remaining, 0.01)):
                continue
            if not self._operation._environment.learning_evaluation_quiescent:
                continue
            return LearningOperationControlCompletion(self._step)


class DockerLearningEvaluationOperation(Generic[ResultT]):
    """Run one Docker evaluation behind cancel/stop/reap/drain supervision."""

    def __init__(
        self,
        *,
        execution_environment: object,
        request: EvaluationPhaseRequest,
        finish_evaluation: (Callable[[EvaluationPhaseExecution], ResultT] | None) = None,
    ) -> None:
        for member in (
            "run_evaluation_phase",
            "stop_learning_evaluation_containers",
        ):
            if not callable(getattr(execution_environment, member, None)):
                raise ValueError(f"execution_environment must expose {member}()")
        if not hasattr(execution_environment, "learning_evaluation_quiescent"):
            raise ValueError("execution_environment must expose learning_evaluation_quiescent")
        if type(request) is not EvaluationPhaseRequest:
            raise ValueError("request must be an EvaluationPhaseRequest")
        if request.cancellation_signal is None:
            raise ValueError("learning evaluation requires a cancellation_signal")
        if finish_evaluation is not None and not callable(finish_evaluation):
            raise ValueError("finish_evaluation must be callable or None")
        self._environment = execution_environment
        self._request = request
        self._finish_evaluation = finish_evaluation
        self._started = False
        self._lock = threading.Lock()
        self._done = threading.Event()

    def start_async(
        self,
        events: LearningOperationEventSink[ResultT],
    ) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("evaluation operation cannot start twice")
            self._started = True

        def run() -> None:
            try:
                result = self._environment.run_evaluation_phase(self._request)
                if type(result) is not EvaluationPhaseExecution:
                    raise RuntimeError("evaluation phase returned an untyped execution")
                completed = (
                    result if self._finish_evaluation is None else self._finish_evaluation(result)
                )
                events.completed(completed)  # type: ignore[arg-type]
            except BaseException:
                # The operation boundary deliberately retains neither evaluator
                # payloads nor traceback frames after completion.
                events.failed()
            finally:
                self._done.set()

        threading.Thread(
            target=run,
            name="learning-evaluation-phase",
            daemon=True,
        ).start()

    def _begin(
        self,
        step: LearningOperationControlStep,
    ) -> _DockerLearningEvaluationControl:
        if step is LearningOperationControlStep.CANCEL:
            self._request.cancellation_signal.set()
        return _DockerLearningEvaluationControl(self, step)

    def begin_cancel(self) -> _DockerLearningEvaluationControl:
        return self._begin(LearningOperationControlStep.CANCEL)

    def begin_stop(self) -> _DockerLearningEvaluationControl:
        return self._begin(LearningOperationControlStep.STOP)

    def begin_reap(self) -> _DockerLearningEvaluationControl:
        return self._begin(LearningOperationControlStep.REAP)

    def begin_drain(self) -> _DockerLearningEvaluationControl:
        return self._begin(LearningOperationControlStep.DRAIN)


class ProductionLearningEvaluatorAdapter(Generic[CandidateT, ResultT]):
    def __init__(
        self,
        *,
        start_evaluation_operation: Callable[[CandidateT], LearningCancellableOperation[ResultT]],
        operation_supervisor: LearningOperationSupervisor,
        absolute_timeout_seconds: int,
        control_operation_timeout_seconds: float,
    ) -> None:
        if not callable(start_evaluation_operation):
            raise ValueError("start_evaluation_operation must be callable")
        self._start = start_evaluation_operation
        self._supervisor = _require_supervisor(operation_supervisor)
        self._absolute_timeout = int(
            _require_positive_seconds(
                "absolute_timeout_seconds",
                absolute_timeout_seconds,
            )
        )
        self._control_timeout = _require_positive_seconds(
            "control_operation_timeout_seconds",
            control_operation_timeout_seconds,
        )

    def evaluate(self, candidate: CandidateT) -> ResultT:
        attempt_id = getattr(candidate, "attempt_id", None)
        validate_stable_identifier("candidate attempt_id", attempt_id)
        result = self._supervisor.supervise(
            self._start(candidate),
            phase=LearningOperationPhase.EVALUATION,
            absolute_timeout_seconds=self._absolute_timeout,
            control_operation_timeout_seconds=self._control_timeout,
            stop_lifecycle_evidence_id=f"evaluation-stop-lifecycle:{attempt_id}",
        )
        return _completed_value(  # type: ignore[return-value]
            result,
            phase=LearningOperationPhase.EVALUATION,
        )


class _CancellablePositionSession(Protocol):
    session_id: str
    provider_session_generation: int

    def start_diagnostic_operation(self, request: object) -> object:
        ...

    def start_capture_operation(self, request: object) -> object:
        ...

    def start_close_operation(self, diagnostic_stop_lifecycle: object | None = None) -> object:
        ...


class ProductionLearningPositionSessionAdapter:
    def __init__(
        self,
        *,
        source: _CancellablePositionSession,
        operation_supervisor: LearningOperationSupervisor,
        capture_timeout_seconds: int,
        close_timeout_seconds: int,
        control_operation_timeout_seconds: float,
        capture_activity_observer: Callable[[DiagnosticActivityObservation], None] | None = None,
    ) -> None:
        validate_stable_identifier("session_id", source.session_id)
        if (
            type(source.provider_session_generation) is not int
            or source.provider_session_generation <= 0
        ):
            raise ValueError("provider_session_generation must be a positive int")
        for method in (
            "start_diagnostic_operation",
            "start_capture_operation",
            "start_close_operation",
        ):
            if not callable(getattr(source, method, None)):
                raise ValueError(f"position source must expose {method}()")
        self._source = source
        self._supervisor = _require_supervisor(operation_supervisor)
        self._capture_timeout = int(
            _require_positive_seconds("capture_timeout_seconds", capture_timeout_seconds)
        )
        self._close_timeout = int(
            _require_positive_seconds("close_timeout_seconds", close_timeout_seconds)
        )
        self._control_timeout = _require_positive_seconds(
            "control_operation_timeout_seconds",
            control_operation_timeout_seconds,
        )
        if capture_activity_observer is not None and not callable(capture_activity_observer):
            raise ValueError("capture_activity_observer must be callable or None")
        self._capture_activity_observer = capture_activity_observer

    @property
    def session_id(self) -> str:
        return self._source.session_id

    @property
    def provider_session_generation(self) -> int:
        return self._source.provider_session_generation

    def start_diagnostic_attempt(self, request: object):
        return ProductionLearningDiagnosticHandleAdapter(
            self._source.start_diagnostic_operation(request)
        )

    def run_learning_capture(self, request: object):
        capture_id = getattr(request, "capture_id", None)
        validate_stable_identifier("capture_id", capture_id)
        result = self._supervisor.supervise(
            self._source.start_capture_operation(request),
            phase=LearningOperationPhase.CAPTURE,
            absolute_timeout_seconds=self._capture_timeout,
            control_operation_timeout_seconds=self._control_timeout,
            stop_lifecycle_evidence_id=f"capture-stop-lifecycle:{capture_id}",
            activity_observer=self._capture_activity_observer,
            supervision_checkpoint_interval_seconds=(
                LEARNING_CAPTURE_SUPERVISION_CHECKPOINT_INTERVAL_SECONDS
            ),
        )
        return _completed_value(result, phase=LearningOperationPhase.CAPTURE)

    def close(self, diagnostic_stop_lifecycle: object | None = None):
        result = self._supervisor.supervise(
            self._source.start_close_operation(diagnostic_stop_lifecycle),
            phase=LearningOperationPhase.SESSION_CLOSE,
            absolute_timeout_seconds=self._close_timeout,
            control_operation_timeout_seconds=self._control_timeout,
            stop_lifecycle_evidence_id=(f"session-close-stop-lifecycle:{self.session_id}"),
        )
        return _completed_value(result, phase=LearningOperationPhase.SESSION_CLOSE)


class ProductionLearningPositionSessionFactory:
    def __init__(
        self,
        *,
        source_factory: object,
        operation_supervisor: LearningOperationSupervisor,
        capture_timeout_seconds: int,
        close_timeout_seconds: int,
        control_operation_timeout_seconds: float,
        capture_activity_observer: Callable[[int, DiagnosticActivityObservation], None]
        | None = None,
    ) -> None:
        if not callable(getattr(source_factory, "open_position", None)):
            raise ValueError("source_factory must expose open_position()")
        self._source_factory = source_factory
        self._supervisor = _require_supervisor(operation_supervisor)
        self._capture_timeout = capture_timeout_seconds
        self._close_timeout = close_timeout_seconds
        self._control_timeout = control_operation_timeout_seconds
        if capture_activity_observer is not None and not callable(capture_activity_observer):
            raise ValueError("capture_activity_observer must be callable or None")
        self._capture_activity_observer = capture_activity_observer

    def open_position(self, request: object) -> ProductionLearningPositionSessionAdapter:
        source = self._source_factory.open_position(request)
        try:
            task_position = getattr(request, "task_position", None)
            observer = (
                None
                if self._capture_activity_observer is None
                else lambda observation: self._capture_activity_observer(
                    task_position,
                    observation,
                )
            )
            return ProductionLearningPositionSessionAdapter(
                source=source,
                operation_supervisor=self._supervisor,  # type: ignore[arg-type]
                capture_timeout_seconds=self._capture_timeout,
                close_timeout_seconds=self._close_timeout,
                control_operation_timeout_seconds=self._control_timeout,
                capture_activity_observer=observer,
            )
        except (AttributeError, RuntimeError, TypeError, ValueError):
            failure_code = LearningPartialReason.POSITION_ADAPTER_HANDOFF_FAILED
            try:
                result = self._supervisor.supervise(  # type: ignore[attr-defined]
                    source.start_close_operation(),
                    phase=LearningOperationPhase.SESSION_CLOSE,
                    absolute_timeout_seconds=self._close_timeout,
                    control_operation_timeout_seconds=self._control_timeout,
                    stop_lifecycle_evidence_id=("session-close-stop-lifecycle:adapter-handoff"),
                )
                close_evidence = _completed_value(
                    result,
                    phase=LearningOperationPhase.SESSION_CLOSE,
                )
                if getattr(close_evidence, "remaining_close_safe", None) is not True:
                    raise RuntimeError("adapter handoff cleanup is unproven")
            except (AttributeError, RuntimeError, TypeError, ValueError):
                failure_code = LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN
            raise LearningPositionOpenFailed(failure_code) from None
