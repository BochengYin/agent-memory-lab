from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
import threading
import time

import pytest

from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
)

from agent_memory_lab.interfaces.execution_environment import (
    AgentPhasePauseRequested,
    ExecutionEnvironmentError,
)

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
    DiagnosticCandidateEvidenceFailure,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticControlCompletion,
    DiagnosticControlStep,
    DiagnosticExecutionFailureKind,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationControlCompletion,
    LearningOperationControlStep,
    LearningOperationPhase,
    LearningOperationStopBlocked,
    LearningOperationStopLifecycleEvidence,
    LearningOperationStopped,
)
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningCaptureOperation,
    LEARNING_EVALUATOR_OPERATION_ADAPTER_ID,
    LEARNING_EVALUATOR_OPERATION_ADAPTER_SHA256,
    ProductionLearningDiagnosticHandleAdapter,
    DockerLearningDiagnosticOperation,
    ProductionLearningEvaluatorAdapter,
    ProductionLearningPositionSessionAdapter,
    ProductionLearningPositionSessionFactory,
    ProductionLearningSessionCloseOperation,
    SupervisedLearningOperationBlocked,
    SupervisedLearningOperationStopped,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningPositionOpenFailed,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentPhaseUsageEvidence,
    AttemptGrantState,
)
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningCaptureWorkspaceLeaseEvidence,
)
from agent_memory_lab.models.learning_execution import LearningPartialReason
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseClockEvidence,
    AgentPhaseCloseFailureReason,
    AgentPhaseClosePartialEvidence,
    CloseStreamDrainEvidence,
    GatewayCancellationEvidence,
    GatewayAttemptBinding,
    GatewayQuiescenceObservation,
    GatewayRevocationStartedEvidence,
    ProcessQuiescenceObservation,
)
from agent_memory_lab.models.run_records import (
    AgentPhaseCloseFailureKind,
    AgentPhaseClosePartialRecord,
)


class ImmediateControl:
    def __init__(self, step) -> None:
        self.step = step

    def wait(self, timeout_seconds: float):
        assert timeout_seconds > 0
        if type(self.step) is LearningOperationControlStep:
            return LearningOperationControlCompletion(self.step)
        return DiagnosticControlCompletion(self.step)


def test_learning_evaluator_operation_adapter_binds_django_projection_semantics() -> None:
    assert LEARNING_EVALUATOR_OPERATION_ADAPTER_ID == (
        "learning-evaluator-operation-adapter-v3"
    )
    assert LEARNING_EVALUATOR_OPERATION_ADAPTER_SHA256 == (
        "fe95fe0e09a25faf5b6ee49cd9decf5543680c437db3f2c613b3857dc6c5510c"
    )


@dataclass
class ImmediateOperation:
    value: object

    def start_async(self, events) -> None:
        events.completed(self.value)

    def begin_cancel(self):
        return ImmediateControl(LearningOperationControlStep.CANCEL)

    def begin_stop(self):
        return ImmediateControl(LearningOperationControlStep.STOP)

    def begin_reap(self):
        return ImmediateControl(LearningOperationControlStep.REAP)

    def begin_drain(self):
        return ImmediateControl(LearningOperationControlStep.DRAIN)


class ImmediateDiagnosticOperation:
    def __init__(self, value: object) -> None:
        self.value = value

    def start_async(self, events) -> None:
        events.candidate_completed(self.value)

    def begin_cancel(self):
        return ImmediateControl(LearningOperationControlStep.CANCEL)

    def begin_stop(self):
        return ImmediateControl(LearningOperationControlStep.STOP)

    def begin_reap(self):
        return ImmediateControl(LearningOperationControlStep.REAP)

    def begin_drain(self):
        return ImmediateControl(LearningOperationControlStep.DRAIN)


class CompletingSupervisor:
    def __init__(self) -> None:
        self.calls = []

    def supervise(self, operation, **arguments):
        self.calls.append(arguments)
        values = []

        class Sink:
            def completed(self, value):
                values.append(value)

        operation.start_async(Sink())
        from agent_memory_lab.execution.learning_operation_supervisor import (
            LearningOperationCompleted,
        )

        return LearningOperationCompleted(
            phase=arguments["phase"],
            value=values[0],
            clock_domain_id="adapter-test-clock",
            started_monotonic=1.0,
            completed_monotonic=2.0,
            deadline_monotonic=3.0,
        )


class FixedResultSupervisor:
    def __init__(self, result) -> None:
        self.result = result

    def supervise(self, operation, **arguments):
        del operation, arguments
        return self.result


class RawSession:
    session_id = "session-1"
    provider_session_generation = 1

    def start_diagnostic_operation(self, request):
        return ImmediateDiagnosticOperation(("candidate", request))

    def start_capture_operation(self, request):
        return ImmediateOperation(("capture", request))

    def start_close_operation(self, diagnostic_stop_lifecycle=None):
        return ImmediateOperation(("close", diagnostic_stop_lifecycle))


class RawFactory:
    def open_position(self, request):
        self.request = request
        return RawSession()


class InvalidHandoffSession(RawSession):
    session_id = ""

    def __init__(self, *, close_safe: bool = True) -> None:
        self.close_safe = close_safe
        self.close_starts = 0

    def start_close_operation(self, diagnostic_stop_lifecycle=None):
        del diagnostic_stop_lifecycle
        self.close_starts += 1
        if not self.close_safe:
            raise RuntimeError("private close detail")

        class CloseEvidence:
            remaining_close_safe = True

        return ImmediateOperation(CloseEvidence())


class InvalidHandoffFactory:
    def __init__(self, source: InvalidHandoffSession) -> None:
        self.source = source

    def open_position(self, request):
        del request
        return self.source


@dataclass(frozen=True)
class Candidate:
    attempt_id: str


@dataclass(frozen=True)
class CaptureRequest:
    capture_id: str


def _agent_phase_evidence(exit_reason: AgentPhaseExitReason) -> AgentPhaseEvidence:
    return AgentPhaseEvidence(
        attempt_id="attempt-1",
        grant_id="attempt-1:grant",
        evidence_segment_id="attempt-1:evidence",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=exit_reason,
        resolved_agent_phase_timeout_seconds=10,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=1.0,
        agent_deadline_monotonic=11.0,
        agent_ended_monotonic=2.0,
        close_started_monotonic=2.0,
        close_deadline_monotonic=4.0,
        close_ended_monotonic=3.0,
        model_usage=AgentPhaseUsageEvidence(),
    )


def _agent_phase_close_partial_record() -> AgentPhaseClosePartialRecord:
    binding = GatewayAttemptBinding(
        coding_task_id="task-1",
        gateway_identity_id="gateway-1",
        attempt_id="attempt-1",
        grant_id="attempt-1:grant",
    )
    return AgentPhaseClosePartialRecord(
        task_position=1,
        policy_resolution_id="policy-1",
        failure_kind=AgentPhaseCloseFailureKind.OPERATION_FAILED,
        partial_evidence=AgentPhaseClosePartialEvidence(
            agent_phase=AgentPhaseClockEvidence(
                binding=binding,
                resolved_timeout_seconds=10,
                started_monotonic=1.0,
                deadline_monotonic=11.0,
                ended_monotonic=2.0,
                deadline_reached=False,
            ),
            resolved_close_timeout_seconds=2,
            close_started_monotonic=2.0,
            close_deadline_monotonic=4.0,
            close_ended_monotonic=3.0,
            grant_state=AttemptGrantState.REVOKING,
            operations=(),
            failed_operation="grant_revoke_started",
        ),
    )


def _agent_phase_usage_seal_partial_record() -> AgentPhaseClosePartialRecord:
    binding = GatewayAttemptBinding(
        coding_task_id="task-1",
        gateway_identity_id="gateway-1",
        attempt_id="attempt-1",
        grant_id="attempt-1:grant",
    )
    return AgentPhaseClosePartialRecord(
        task_position=1,
        policy_resolution_id="policy-1",
        failure_kind=AgentPhaseCloseFailureKind.OPERATION_FAILED,
        partial_evidence=AgentPhaseClosePartialEvidence(
            agent_phase=AgentPhaseClockEvidence(
                binding=binding,
                resolved_timeout_seconds=10,
                started_monotonic=1.0,
                deadline_monotonic=11.0,
                ended_monotonic=2.0,
                deadline_reached=False,
            ),
            resolved_close_timeout_seconds=2,
            close_started_monotonic=2.0,
            close_deadline_monotonic=4.0,
            close_ended_monotonic=3.0,
            grant_state=AttemptGrantState.REVOKING,
            operations=(
                "grant_revoke_started",
                "agent_processes_stopped",
                "inflight_requests_cancelled",
                "streams_drained",
                "quiescence_observed",
                "before_usage_seal_completed",
            ),
            failed_operation="usage_sealed",
            failure_reason=AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT,
            gateway_revocation_started=GatewayRevocationStartedEvidence(
                binding=binding,
                model_grant_state=AttemptGrantState.REVOKING,
                oauth_grant_state=AttemptGrantState.REVOKING,
                model_new_requests_rejected=True,
                oauth_new_requests_rejected=True,
                surfaces_transitioned_atomically=True,
                model_active_request_count_at_revoke=0,
                oauth_active_request_count_at_revoke=0,
                model_cancellation_initiated_request_count=0,
                oauth_cancellation_initiated_request_count=0,
            ),
            stopped_process_count=1,
            gateway_cancellation=GatewayCancellationEvidence(
                binding=binding,
                model_cancelled_inflight_request_count=0,
                oauth_cancelled_inflight_request_count=0,
                bulk_cancellation_complete=True,
            ),
            stream_drain=CloseStreamDrainEvidence(
                binding=binding,
                agent_process_streams_drained=True,
                model_gateway_streams_drained=True,
                oauth_gateway_streams_drained=True,
            ),
            process_quiescence=ProcessQuiescenceObservation(
                binding=binding,
                active_process_count=0,
            ),
            gateway_quiescence=GatewayQuiescenceObservation(
                binding=binding,
                model_active_request_count=0,
                oauth_active_request_count=0,
            ),
        ),
    )


class Lease:
    def __init__(self, evidence: AgentPhaseEvidence) -> None:
        self.evidence = evidence


class FakeTaskEnvironment:
    def __init__(self, evidence: AgentPhaseEvidence) -> None:
        self.lease = Lease(evidence)
        self.last_agent_phase_request = None
        self.last_learning_capture_workspace_evidence = LearningCaptureWorkspaceLeaseEvidence(
            policy_id="candidate-read-only-workspace-lease-v1",
            diagnostic_container_paused=True,
            candidate_bind_read_only=True,
            home_state_shared_tmpfs=True,
            credential_state_shared_tmpfs=True,
            memory_bindings_preserved=True,
            gateway_network_preserved=True,
            capture_container_removed=True,
            capture_container_id_sha256="1" * 64,
            home_state_volume_name_sha256="2" * 64,
            credential_state_volume_name_sha256="3" * 64,
        )

    @contextmanager
    def agent_phase(self, request):
        self.last_agent_phase_request = request
        yield self.lease


def _external_request(
    signal: threading.Event,
    *,
    phase: LearningWorkPhase = LearningWorkPhase.DIAGNOSTIC,
) -> ExternallySupervisedOpenAgentPhaseRequest:
    return ExternallySupervisedOpenAgentPhaseRequest(
        attempt_id="attempt-1",
        attempt_policy=AttemptPolicy(1, 10),
        phase_deadline_policy=PhaseDeadlinePolicy(2, 2, 2, 4, 2, 2, 2, 2),
        learning_phase=phase,
        pause_signal=signal,
    )


def test_adapters_complete_evaluation_capture_close_and_diagnostic_mapping() -> None:
    supervisor = CompletingSupervisor()
    evaluator = ProductionLearningEvaluatorAdapter(
        start_evaluation_operation=lambda candidate: ImmediateOperation(("evaluation", candidate)),
        operation_supervisor=supervisor,
        absolute_timeout_seconds=20,
        control_operation_timeout_seconds=2.0,
    )
    factory = ProductionLearningPositionSessionFactory(
        source_factory=RawFactory(),
        operation_supervisor=supervisor,
        capture_timeout_seconds=9,
        close_timeout_seconds=12,
        control_operation_timeout_seconds=2.0,
    )

    session = factory.open_position("open-request")
    candidate = Candidate("attempt-1")
    capture_request = CaptureRequest("capture-1")
    assert evaluator.evaluate(candidate) == ("evaluation", candidate)
    assert session.run_learning_capture(capture_request) == (
        "capture",
        capture_request,
    )
    assert session.close() == ("close", None)

    diagnostic = session.start_diagnostic_attempt("diagnostic-request")
    assert type(diagnostic) is ProductionLearningDiagnosticHandleAdapter
    observed = []

    class Sink:
        def candidate_completed(self, value):
            observed.append(value)

        def candidate_failed(self, failure_kind=None):
            raise AssertionError("successful diagnostic cannot fail")

    diagnostic.start_async(Sink())
    assert observed == [("candidate", "diagnostic-request")]
    assert diagnostic.begin_revoke().wait(1).step is DiagnosticControlStep.REVOKE
    assert tuple(call["phase"] for call in supervisor.calls) == (
        LearningOperationPhase.EVALUATION,
        LearningOperationPhase.CAPTURE,
        LearningOperationPhase.SESSION_CLOSE,
    )


def test_session_factory_closes_source_when_adapter_handoff_validation_fails() -> None:
    source = InvalidHandoffSession()
    factory = ProductionLearningPositionSessionFactory(
        source_factory=InvalidHandoffFactory(source),
        operation_supervisor=CompletingSupervisor(),
        capture_timeout_seconds=9,
        close_timeout_seconds=12,
        control_operation_timeout_seconds=2.0,
    )

    with pytest.raises(LearningPositionOpenFailed) as raised:
        factory.open_position("open-request")

    assert raised.value.failure_code is LearningPartialReason.POSITION_ADAPTER_HANDOFF_FAILED
    assert source.close_starts == 1


def test_session_factory_projects_unproven_handoff_cleanup_without_payload() -> None:
    source = InvalidHandoffSession(close_safe=False)
    factory = ProductionLearningPositionSessionFactory(
        source_factory=InvalidHandoffFactory(source),
        operation_supervisor=CompletingSupervisor(),
        capture_timeout_seconds=9,
        close_timeout_seconds=12,
        control_operation_timeout_seconds=2.0,
    )

    with pytest.raises(LearningPositionOpenFailed) as raised:
        factory.open_position("open-request")

    assert raised.value.failure_code is LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN
    assert source.close_starts == 1
    assert "private close detail" not in str(raised.value)


def test_docker_diagnostic_operation_publishes_only_after_phase_close() -> None:
    signal = threading.Event()
    operation = DockerLearningDiagnosticOperation(
        task_environment=FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL)),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: "draft",
        finish_candidate=lambda draft, evidence: (
            draft,
            evidence.grant_state.value,
        ),
    )
    observed = []

    class Sink:
        def candidate_completed(self, value):
            observed.append(value)

        def candidate_failed(self, failure_kind=None):
            raise AssertionError("successful diagnostic cannot fail")

    operation.start_async(Sink())
    assert operation._done.wait(1)
    assert observed == [("draft", "revoked")]
    assert operation.error is None


def test_docker_diagnostic_operation_preserves_candidate_sealing_substage() -> None:
    signal = threading.Event()

    def fail_snapshot(_draft, _evidence):
        raise DiagnosticCandidateEvidenceFailure(
            DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
            candidate_snapshot_failure_reason=(
                DiagnosticCandidateSnapshotFailureReason.FILESYSTEM_OPERATION_FAILED
            ),
        )

    operation = DockerLearningDiagnosticOperation(
        task_environment=FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL)),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: "draft",
        finish_candidate=fail_snapshot,
    )
    failures = []

    class Sink:
        def candidate_completed(self, value):
            raise AssertionError(f"failed diagnostic completed: {value!r}")

        def candidate_failed(
            self,
            failure_kind=None,
            *,
            candidate_snapshot_failure_reason=None,
        ):
            failures.append((failure_kind, candidate_snapshot_failure_reason))

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert failures == [
        (
            DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
            DiagnosticCandidateSnapshotFailureReason.FILESYSTEM_OPERATION_FAILED,
        )
    ]


def test_docker_diagnostic_operation_binds_supervisor_sink_to_phase_request() -> None:
    signal = threading.Event()
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    operation = DockerLearningDiagnosticOperation(
        task_environment=environment,
        phase_request=_external_request(signal),
        run_candidate=lambda lease: (
            environment.last_agent_phase_request.diagnostic_event_sink.observe_activity(
                DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
                source_sequence_number=1,
            ),
            "draft",
        )[-1],
    )
    observed_activity = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed_activity.append((kind, source_sequence_number))

        def candidate_completed(self, value):
            assert value == "draft"

        def candidate_failed(self, failure_kind=None):
            raise AssertionError("successful diagnostic cannot fail")

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert observed_activity == [(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED, 1)]
    assert environment.last_agent_phase_request.diagnostic_event_sink is not None


def test_docker_capture_operation_binds_payload_free_activity_sink() -> None:
    signal = threading.Event()
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    request = _external_request(signal, phase=LearningWorkPhase.CAPTURE)
    observed_activity = []
    completed = []
    failed = []
    operation = DockerLearningCaptureOperation(
        task_environment=environment,
        phase_request=request,
        run_capture=lambda lease: (
            environment.last_agent_phase_request.activity_event_sink.observe_activity(
                DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
                source_sequence_number=1,
            ),
            "capture-result",
        )[-1],
    )

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed_activity.append((kind, source_sequence_number))

        def completed(self, value):
            completed.append(value)

        def failed(self):
            failed.append(True)

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert failed == []
    assert completed == ["capture-result"]
    assert observed_activity == [(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED, 1)]
    assert environment.last_agent_phase_request.activity_event_sink is not None


def test_docker_diagnostic_operation_maps_sealed_pause_to_all_controls() -> None:
    signal = threading.Event()
    paused = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    environment = FakeTaskEnvironment(paused)

    def wait_for_cancel(lease):
        del lease
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            request = environment.last_agent_phase_request
            if request is not None and request.pause_signal.is_set():
                break
            time.sleep(0.001)
        else:
            raise AssertionError("operation-local diagnostic stop was not observed")
        raise AgentPhasePauseRequested(evidence=paused)

    operation = DockerLearningDiagnosticOperation(
        task_environment=environment,
        phase_request=_external_request(signal),
        run_candidate=wait_for_cancel,
    )

    class Sink:
        def candidate_completed(self, value):
            raise AssertionError(value)

        def candidate_failed(self, failure_kind=None):
            pass

    operation.start_async(Sink())
    controls = (
        operation.begin_cancel(),
        operation.begin_stop(),
        operation.begin_reap(),
        operation.begin_drain(),
    )

    assert tuple(control.wait(1).step for control in controls) == tuple(
        LearningOperationControlStep
    )
    assert signal.is_set() is False
    assert operation.phase_evidence is paused


def test_docker_diagnostic_operation_still_observes_dispatcher_pause() -> None:
    signal = threading.Event()
    signal.set()
    observed = []
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))

    def observe_dispatcher_pause(lease):
        del lease
        request = environment.last_agent_phase_request
        assert request is not None
        observed.append(request.pause_signal.is_set())

    operation = DockerLearningDiagnosticOperation(
        task_environment=environment,
        phase_request=_external_request(signal),
        run_candidate=observe_dispatcher_pause,
    )

    class Sink:
        def candidate_completed(self, value):
            pass

        def candidate_failed(self, failure_kind=None):
            raise AssertionError("dispatcher pause observation must not fail")

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert observed == [True]
    assert signal.is_set() is True


def test_docker_diagnostic_operation_publishes_payload_free_failure() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    operation = DockerLearningDiagnosticOperation(
        task_environment=FakeTaskEnvironment(evidence),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: (_ for _ in ()).throw(RuntimeError("private provider failure")),
    )
    failed = threading.Event()

    class Sink:
        def candidate_completed(self, value):
            raise AssertionError(value)

        def candidate_failed(self, failure_kind=None):
            failed.set()

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert failed.is_set()
    assert type(operation.error) is RuntimeError
    assert operation.phase_evidence is evidence


@pytest.mark.parametrize(
    ("error_type", "expected_activity"),
    (
        (AgentTransportError, "agent_adapter_transport_failed"),
        (AgentSessionContinuityError, "agent_adapter_session_continuity_failed"),
        (AgentOutputParserError, "agent_adapter_output_parse_failed"),
    ),
)
def test_docker_diagnostic_operation_publishes_typed_agent_failure_activity(
    error_type,
    expected_activity: str,
) -> None:
    signal = threading.Event()
    canary = "PRIVATE_AGENT_FAILURE_DETAIL_MUST_NOT_CROSS"
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    operation = DockerLearningDiagnosticOperation(
        task_environment=FakeTaskEnvironment(evidence),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: (_ for _ in ()).throw(error_type(canary)),
    )
    observed_activity = []
    failures = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed_activity.append((kind.value, source_sequence_number))
            return True

        def candidate_completed(self, value):
            raise AssertionError(value)

        def candidate_failed(self, failure_kind=None):
            failures.append(failure_kind)

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert observed_activity == [(expected_activity, 1)]
    assert failures
    assert canary not in repr(observed_activity)


def test_docker_diagnostic_operation_projects_terminal_result_rejection_reason() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    error = AgentTransportError(
        "safe transport failure",
        safe_reason_code="result_status_invalid",
    )
    operation = DockerLearningDiagnosticOperation(
        task_environment=FakeTaskEnvironment(evidence),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: (_ for _ in ()).throw(error),
    )
    observed_activity = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed_activity.append((kind.value, source_sequence_number))
            return True

        def candidate_completed(self, value):
            raise AssertionError(value)

        def candidate_failed(self, failure_kind=None):
            pass

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert observed_activity == [("agent_adapter_result_status_invalid", 1)]


def test_docker_diagnostic_operation_projects_codex_tool_schema_rejection() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    error = AgentOutputParserError(
        "safe parser failure",
        safe_reason_code="tool_action_schema_invalid",
    )
    operation = DockerLearningDiagnosticOperation(
        task_environment=FakeTaskEnvironment(evidence),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: (_ for _ in ()).throw(error),
    )
    observed_activity = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed_activity.append((kind.value, source_sequence_number))
            return True

        def candidate_completed(self, value):
            raise AssertionError(value)

        def candidate_failed(self, failure_kind=None):
            pass

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert observed_activity == [("agent_adapter_tool_action_schema_invalid", 1)]


def test_docker_diagnostic_operation_retains_typed_agent_close_partial() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    partial_record = _agent_phase_close_partial_record()

    class CloseFailingTaskEnvironment:
        @contextmanager
        def agent_phase(self, request):
            del request
            yield Lease(evidence)
            raise ExecutionEnvironmentError(
                "private close detail",
                agent_phase_close_partial_record=partial_record,
            )

    operation = DockerLearningDiagnosticOperation(
        task_environment=CloseFailingTaskEnvironment(),
        phase_request=_external_request(signal),
        run_candidate=lambda lease: "draft",
    )
    failed = threading.Event()

    class Sink:
        def candidate_completed(self, value):
            raise AssertionError(value)

        def candidate_failed(self, failure_kind=None):
            failed.set()

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert failed.is_set()
    assert operation.phase_evidence is evidence
    assert operation.agent_phase_close_partial_record is partial_record


def test_docker_capture_operation_retains_sealed_evidence_after_body_failure() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    environment = FakeTaskEnvironment(evidence)
    operation = DockerLearningCaptureOperation(
        task_environment=environment,
        phase_request=_external_request(signal, phase=LearningWorkPhase.CAPTURE),
        run_capture=lambda lease: (_ for _ in ()).throw(RuntimeError("private capture failure")),
    )
    failed = threading.Event()

    class Sink:
        def completed(self, value):
            raise AssertionError(value)

        def failed(self):
            failed.set()

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert failed.is_set()
    assert operation.phase_evidence is evidence
    assert operation.workspace_evidence is environment.last_learning_capture_workspace_evidence


def test_docker_capture_operation_retains_typed_agent_close_partial() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    partial_record = _agent_phase_close_partial_record()
    close_error = ExecutionEnvironmentError(
        "private close detail",
        agent_phase_close_partial_record=partial_record,
    )

    class CloseFailingTaskEnvironment:
        @contextmanager
        def agent_phase(self, request):
            del request
            yield Lease(evidence)
            raise AgentPhasePauseRequested(
                evidence=None,
                close_error=close_error,
            )

    operation = DockerLearningCaptureOperation(
        task_environment=CloseFailingTaskEnvironment(),
        phase_request=_external_request(signal, phase=LearningWorkPhase.CAPTURE),
        run_capture=lambda lease: "capture-draft",
    )
    failed = threading.Event()

    class Sink:
        def completed(self, value):
            raise AssertionError(value)

        def failed(self):
            failed.set()

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert failed.is_set()
    assert operation.phase_evidence is None
    assert operation.agent_phase_close_partial_record is partial_record
    assert isinstance(operation.error, AgentPhasePauseRequested)
    assert operation.error.close_error is close_error


def test_partial_usage_seal_close_projects_only_proven_control_steps() -> None:
    signal = threading.Event()
    partial_record = _agent_phase_usage_seal_partial_record()
    close_error = ExecutionEnvironmentError(
        "private close detail",
        agent_phase_close_partial_record=partial_record,
    )

    class CloseFailingTaskEnvironment:
        @contextmanager
        def agent_phase(self, request):
            del request
            yield Lease(_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION))
            raise AgentPhasePauseRequested(evidence=None, close_error=close_error)

    operation = DockerLearningCaptureOperation(
        task_environment=CloseFailingTaskEnvironment(),
        phase_request=_external_request(signal, phase=LearningWorkPhase.CAPTURE),
        run_capture=lambda lease: "capture-draft",
    )

    class Sink:
        def completed(self, value):
            raise AssertionError(value)

        def failed(self):
            pass

    operation.start_async(Sink())
    assert operation._done.wait(1)

    cancel = operation.begin_cancel()
    assert cancel.wait(0.1) is None
    assert cancel.agent_close_failure.category.value == "operation_failed"
    assert cancel.agent_close_failure.failed_operation.value == "usage_sealed"
    assert (
        cancel.agent_close_failure.failure_reason
        is AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT
    )
    assert cancel.agent_close_failure.completed_operation_count == 6
    assert operation.begin_stop().wait(0.1) == LearningOperationControlCompletion(
        LearningOperationControlStep.STOP
    )
    assert operation.begin_reap().wait(0.1) == LearningOperationControlCompletion(
        LearningOperationControlStep.REAP
    )
    assert operation.begin_drain().wait(0.1) == LearningOperationControlCompletion(
        LearningOperationControlStep.DRAIN
    )


def test_docker_capture_operation_publishes_only_after_read_only_phase_close() -> None:
    signal = threading.Event()
    evidence = _agent_phase_evidence(AgentPhaseExitReason.NORMAL)
    operation = DockerLearningCaptureOperation(
        task_environment=FakeTaskEnvironment(evidence),
        phase_request=_external_request(signal, phase=LearningWorkPhase.CAPTURE),
        run_capture=lambda lease: "capture-draft",
        finish_capture=lambda draft, sealed: (
            draft,
            sealed.streams_drained,
        ),
    )
    observed = []

    class Sink:
        def completed(self, value):
            observed.append(value)

    operation.start_async(Sink())

    assert operation._done.wait(1)
    assert observed == [("capture-draft", True)]
    assert operation.phase_evidence is evidence
    assert operation.workspace_evidence is not None
    assert operation.workspace_evidence.candidate_bind_read_only is True


def test_docker_capture_operation_stop_is_local_to_capture() -> None:
    signal = threading.Event()
    paused = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    environment = FakeTaskEnvironment(paused)

    def wait_for_cancel(lease):
        del lease
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            request = environment.last_agent_phase_request
            if request is not None and request.pause_signal.is_set():
                break
            time.sleep(0.001)
        else:
            raise AssertionError("operation-local capture stop was not observed")
        raise AgentPhasePauseRequested(evidence=paused)

    operation = DockerLearningCaptureOperation(
        task_environment=environment,
        phase_request=_external_request(signal, phase=LearningWorkPhase.CAPTURE),
        run_capture=wait_for_cancel,
    )

    class Sink:
        def completed(self, value):
            raise AssertionError(value)

        def failed(self):
            pass

    operation.start_async(Sink())
    controls = (
        operation.begin_cancel(),
        operation.begin_stop(),
        operation.begin_reap(),
        operation.begin_drain(),
    )

    assert tuple(control.wait(1).step for control in controls) == tuple(
        LearningOperationControlStep
    )
    assert signal.is_set() is False
    assert operation.phase_evidence is paused


def test_docker_capture_operation_exposes_only_its_payload_free_stop_state() -> None:
    signal = threading.Event()
    operation = DockerLearningCaptureOperation(
        task_environment=FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL)),
        phase_request=_external_request(signal, phase=LearningWorkPhase.CAPTURE),
        run_capture=lambda lease: "unused",
    )

    assert operation.stop_requested is False
    operation.begin_cancel()
    assert operation.stop_requested is True
    assert signal.is_set() is False


def test_session_close_operation_cancels_stops_reaps_and_drains() -> None:
    close_started = threading.Event()
    cancel_requested = threading.Event()
    stop_requested = threading.Event()
    session_quiescent = threading.Event()

    def close_session():
        close_started.set()
        assert stop_requested.wait(1)
        session_quiescent.set()
        return "sealed-close-evidence"

    operation = ProductionLearningSessionCloseOperation(
        close_session=close_session,
        cancel_session=lambda: (cancel_requested.set() or True),
        stop_session=lambda timeout: (stop_requested.set() or timeout > 0),
        session_quiescent=session_quiescent.is_set,
    )
    observed = []

    class Sink:
        def completed(self, value):
            observed.append(value)

    operation.start_async(Sink())
    assert close_started.wait(1)
    controls = (
        operation.begin_cancel(),
        operation.begin_stop(),
        operation.begin_reap(),
        operation.begin_drain(),
    )

    assert tuple(control.wait(1).step for control in controls) == tuple(
        LearningOperationControlStep
    )
    assert cancel_requested.is_set()
    assert session_quiescent.is_set()
    assert observed == ["sealed-close-evidence"]


@pytest.mark.parametrize(
    "result_type,error_type",
    (
        (LearningOperationStopped, SupervisedLearningOperationStopped),
        (LearningOperationStopBlocked, SupervisedLearningOperationBlocked),
    ),
)
def test_adapters_surface_typed_payload_free_stop_failures(result_type, error_type) -> None:
    lifecycle = LearningOperationStopLifecycleEvidence.__new__(
        LearningOperationStopLifecycleEvidence
    )
    result = result_type.__new__(result_type)
    object.__setattr__(result, "phase", LearningOperationPhase.EVALUATION)
    object.__setattr__(result, "clock_domain_id", "adapter-test-clock")
    object.__setattr__(result, "started_monotonic", 1.0)
    object.__setattr__(result, "stopped_monotonic", 2.0)
    object.__setattr__(result, "deadline_monotonic", 2.0)
    object.__setattr__(result, "lifecycle", lifecycle)
    object.__setattr__(result, "trusted_progress_events", ())
    object.__setattr__(result, "activity_observations", ())
    adapter = ProductionLearningEvaluatorAdapter(
        start_evaluation_operation=lambda candidate: ImmediateOperation(candidate),
        operation_supervisor=FixedResultSupervisor(result),
        absolute_timeout_seconds=20,
        control_operation_timeout_seconds=2.0,
    )
    candidate = Candidate("attempt-1")

    with pytest.raises(error_type) as raised:
        adapter.evaluate(candidate)

    assert raised.value.phase is LearningOperationPhase.EVALUATION
    assert "attempt-1" not in str(raised.value)
