"""Exercise the real operation/diagnostic boundary without Docker or a provider."""

from __future__ import annotations

from queue import Empty
from threading import Event
import time

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticControlStep,
    DiagnosticControlStepStatus,
    DiagnosticStopBlocked,
    DiagnosticStopped,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_liveness import AgentPhaseStopReason
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningDiagnosticOperation,
    ProductionLearningDiagnosticHandleAdapter,
)
from agent_memory_lab.interfaces.execution_environment import AgentPhasePauseRequested
from agent_memory_lab.models.execution import AgentPhaseExitReason
from tests.unit.test_learning_production_adapters import (
    FakeTaskEnvironment,
    _agent_phase_evidence,
    _external_request,
)


class DeadlineClock:
    def __init__(self, entered: Event):
        self.now = 0.0
        self.entered = entered

    def __call__(self):
        return self.now

    def wait(self, events, timeout_seconds):
        assert self.entered.wait(1), "local candidate worker did not start"
        try:
            return events.get_nowait()
        except Empty:
            self.now += timeout_seconds
            return None


def paused_operation():
    external_pause = Event()
    entered = Event()
    sealed = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
    environment = FakeTaskEnvironment(sealed)

    def candidate(_lease):
        entered.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if environment.last_agent_phase_request.pause_signal.is_set():
                raise AgentPhasePauseRequested(evidence=sealed)
            external_pause.wait(0.001)
        raise AssertionError("supervisor never requested operation-local stop")

    operation = DockerLearningDiagnosticOperation(
        task_environment=environment,
        phase_request=_external_request(external_pause),
        run_candidate=candidate,
    )
    return operation, DeadlineClock(entered), external_pause


def supervise(handle, clock, *, absolute=300, no_progress=300):
    return LearningDiagnosticSupervisor(
        monotonic_clock=clock, event_waiter=clock,
    ).supervise(
        handle,
        absolute_timeout_seconds=absolute,
        no_progress_timeout_seconds=no_progress,
        control_operation_timeout_seconds=0.25,
        stop_lifecycle_evidence_id="probe-boundary-stop",
    )


def test_raw_production_operation_reproduces_deadline_attribute_error():
    operation, clock, external_pause = paused_operation()
    try:
        with pytest.raises(AttributeError, match="begin_revoke"):
            supervise(operation, clock)
        assert clock.now == 300
        # The attribute lookup failed before the first stop operation could run.
        assert not operation._operation_pause_signal.is_set()
        assert not operation._done.is_set()
    finally:
        # The reproducer itself must not leave its local worker alive.
        assert ProductionLearningDiagnosticHandleAdapter(operation).begin_revoke().wait(1)
    assert operation._done.is_set()
    assert not external_pause.is_set()


@pytest.mark.parametrize(
    ("no_progress", "reason"),
    [(300, AgentPhaseStopReason.ABSOLUTE_TIMEOUT),
     (150, AgentPhaseStopReason.NO_PROGRESS_TIMEOUT)],
)
def test_production_adapter_seals_all_four_timeout_control_steps(no_progress, reason):
    operation, clock, external_pause = paused_operation()
    result = supervise(ProductionLearningDiagnosticHandleAdapter(operation), clock,
                       no_progress=no_progress)
    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is reason
    assert result.stop_evidence.stopped_monotonic == no_progress
    assert tuple(step.step for step in result.lifecycle.steps) == tuple(DiagnosticControlStep)
    assert all(step.status is DiagnosticControlStepStatus.COMPLETED
               for step in result.lifecycle.steps)
    assert result.lifecycle.completed
    assert operation._done.is_set()
    assert not external_pause.is_set()


def test_method_alias_without_completion_adapter_cannot_prove_cleanup():
    operation, clock, external_pause = paused_operation()
    operation.begin_revoke = operation.begin_cancel
    result = supervise(operation, clock)
    assert type(result) is DiagnosticStopBlocked
    assert all(step.status is DiagnosticControlStepStatus.COMPLETION_UNPROVEN
               for step in result.lifecycle.steps)
    assert operation._done.is_set()
    assert not external_pause.is_set()
