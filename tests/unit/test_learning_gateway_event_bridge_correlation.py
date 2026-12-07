"""Real lease/phase-bridge/supervisor chains with synthetic gateway events only."""
from pathlib import Path
from queue import Queue
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind, DiagnosticEventSink,
)
from agent_memory_lab.execution.learning_operation_supervisor import LearningOperationEventSink
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningCaptureOperation, DockerLearningDiagnosticOperation, _LearningPhaseEventBridge,
)
from agent_memory_lab.implementations.execution import production_docker
from agent_memory_lab.model_gateway.runtime import GatewayProgressEvent, GatewayProgressKind
from agent_memory_lab.models.execution import AgentPhaseExitReason
from agent_memory_lab.models.learning_runtime import LearningWorkPhase


@pytest.fixture(autouse=True)
def synthetic_only(monkeypatch):
    import os
    import socket
    import subprocess
    import sys
    def forbidden(*_args, **_kwargs):
        pytest.fail("synthetic bridge test attempted an external actor")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    scenarios = Path(__file__).resolve().parents[2] / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
    active, denied = [True], []
    def scope_guard(event, args):
        if (active[0] and event in ("open", "os.listdir", "os.scandir") and args and
                isinstance(args[0], (str, bytes, Path)) and
                Path(os.fsdecode(args[0])).resolve().is_relative_to(scenarios)):
            denied.append(event)
            raise AssertionError("synthetic bridge test attempted real scenario I/O")
    sys.addaudithook(scope_guard)
    try:
        yield
    finally:
        active[0] = False
        assert denied == []


def sink_and_queue(kind):
    queue = Queue()
    constructor = DiagnosticEventSink if kind == "diagnostic" else LearningOperationEventSink
    return constructor(events=queue, monotonic_clock=lambda: 1., started_monotonic=0.), queue


def lease_for(sink):
    events = (GatewayProgressEvent(1, 17, GatewayProgressKind.MODEL_REQUEST_ADMITTED),
              GatewayProgressEvent(2, 17, GatewayProgressKind.MODEL_RESPONSE_COMPLETED))
    class Gateway:
        def observe_attempt_progress(self, **kwargs):
            assert kwargs["after_sequence_number"] == 0
            return SimpleNamespace(events=events, latest_sequence_number=2)
    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._gateway_runtime = Gateway()
    lease._activation = SimpleNamespace(grant=SimpleNamespace(grant_id="synthetic-grant"))
    lease._diagnostic_event_sink = sink
    lease._progress_cursor = 0
    lease._gateway_activity_lock = Lock()
    lease._model_request_admitted_count = 0
    return lease


@pytest.mark.parametrize("kind", ["diagnostic", "capture"])
def test_actual_production_lease_phase_bridge_and_real_sink_preserve_ordinal(kind):
    sink, queue = sink_and_queue(kind)
    bridge = _LearningPhaseEventBridge(sink)
    lease = lease_for(bridge)
    assert lease._observe_gateway_progress_once() is True
    events = [queue.get_nowait(), queue.get_nowait()]
    assert [e.observation.gateway_request_sequence_number for e in events] == [17, 17]
    assert [e.observation.source_sequence_number for e in events] == [1, 2]
    assert [e.observation.sequence_number for e in events] == [1, 2]
    assert events[0].trusted_progress is None
    assert events[1].trusted_progress.sequence_number == 1
    assert lease._progress_cursor == 2 and lease._model_request_admitted_count == 1
    assert queue.empty()


@pytest.mark.parametrize("kind", ["diagnostic", "capture"])
def test_real_operation_binds_actual_bridge_and_retains_completion(kind):
    from tests.unit.test_learning_production_adapters import (
        FakeTaskEnvironment, _agent_phase_evidence, _external_request,
    )
    sink, queue = sink_and_queue(kind)
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    phase = LearningWorkPhase.DIAGNOSTIC if kind == "diagnostic" else LearningWorkPhase.CAPTURE
    request = _external_request(Event(), phase=phase)
    def run(_lease):
        actual = environment.last_agent_phase_request
        bridge = actual.diagnostic_event_sink if kind == "diagnostic" else actual.activity_event_sink
        assert type(bridge) is _LearningPhaseEventBridge
        assert lease_for(bridge)._observe_gateway_progress_once() is True
        return "synthetic-result"
    operation = (DockerLearningDiagnosticOperation(task_environment=environment,
        phase_request=request, run_candidate=run) if kind == "diagnostic" else
        DockerLearningCaptureOperation(task_environment=environment,
            phase_request=request, run_capture=run))
    operation.start_async(sink)
    assert operation._done.wait(1)
    assert operation.error is None
    received = [queue.get_nowait(), queue.get_nowait(), queue.get_nowait()]
    assert [e.observation.gateway_request_sequence_number for e in received[:2]] == [17, 17]
    result = received[-1]
    assert getattr(result, "candidate", getattr(result, "value", None)) == "synthetic-result"
    assert queue.empty()


@pytest.mark.parametrize("kind", ["diagnostic", "capture"])
@pytest.mark.parametrize("ordinal", [0, -1, True, 1.5, "1"])
def test_bad_ordinal_rejected_before_real_sink_queue_or_progress_changes(kind, ordinal):
    sink, queue = sink_and_queue(kind)
    bridge = _LearningPhaseEventBridge(sink)
    with pytest.raises(ValueError):
        bridge.observe_activity(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
            source_sequence_number=1, gateway_request_sequence_number=ordinal)
    assert queue.empty()
    assert bridge.observe_activity(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
        source_sequence_number=1, gateway_request_sequence_number=17)
    event = queue.get_nowait()
    assert event.observation.sequence_number == event.trusted_progress.sequence_number == 1
    assert event.observation.gateway_request_sequence_number == 17


@pytest.mark.parametrize("kind", ["diagnostic", "capture"])
def test_nongateway_source_cannot_claim_ordinal_and_legacy_null_stays_valid(kind):
    sink, queue = sink_and_queue(kind)
    bridge = _LearningPhaseEventBridge(sink)
    with pytest.raises(ValueError):
        bridge.observe_activity(DiagnosticActivityKind.AGENT_PROCESS_STARTED,
            source_sequence_number=1, gateway_request_sequence_number=17)
    assert queue.empty()
    assert bridge.observe_activity(DiagnosticActivityKind.AGENT_PROCESS_STARTED, source_sequence_number=1)
    event = queue.get_nowait()
    assert event.observation.gateway_request_sequence_number is None
    assert event.trusted_progress is None


def test_bridge_omits_nullable_new_kw_for_unchanged_legacy_receiver():
    seen = []
    class Legacy:
        def observe_activity(self, kind, *, source_sequence_number):
            seen.append((kind, source_sequence_number))
            return True
    bridge = _LearningPhaseEventBridge(Legacy())
    assert bridge.observe_activity(DiagnosticActivityKind.AGENT_PROCESS_STARTED, source_sequence_number=1)
    assert bridge.observe_activity(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
        source_sequence_number=2, gateway_request_sequence_number=None)
    assert seen == [(DiagnosticActivityKind.AGENT_PROCESS_STARTED, 1),
                    (DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED, 2)]


def test_operation_sink_preserves_null_and_rejects_invalid_ordinal_directly():
    sink, queue = sink_and_queue("capture")
    with pytest.raises(ValueError):
        sink.observe_activity(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
            source_sequence_number=1, gateway_request_sequence_number=True)
    assert queue.empty()
    assert sink.observe_activity(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED, source_sequence_number=1)
    event = queue.get_nowait()
    assert event.observation.gateway_request_sequence_number is None
    assert event.trusted_progress.sequence_number == 1
