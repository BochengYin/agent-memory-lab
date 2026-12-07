from __future__ import annotations

import signal
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event

from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationCompleted,
    LearningOperationControlCompletion,
    LearningOperationControlStep,
    LearningOperationControlStepStatus,
    LearningOperationPhase,
    LearningOperationFailed,
    LearningOperationStopBlocked,
    LearningOperationStopped,
    LearningOperationSupervisor,
)
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
)


class FakeClock:
    def __init__(self, *values: float) -> None:
        self._values = iter(values)

    def __call__(self) -> float:
        return next(self._values)


@dataclass
class ImmediateOperation:
    result: object

    def start_async(self, events) -> None:
        events.completed(self.result)

    def begin_cancel(self):
        raise AssertionError("completed operations must not be cancelled")

    def begin_stop(self):
        raise AssertionError("completed operations must not be stopped")

    def begin_reap(self):
        raise AssertionError("completed operations must not be reaped")

    def begin_drain(self):
        raise AssertionError("completed operations must not be drained")


@dataclass
class ImmediateFailure:
    def start_async(self, events) -> None:
        events.failed()

    def begin_cancel(self):
        raise AssertionError("a completed failure must not be cancelled")

    def begin_stop(self):
        raise AssertionError("a completed failure must not be stopped")

    def begin_reap(self):
        raise AssertionError("a completed failure must not be reaped")

    def begin_drain(self):
        raise AssertionError("a completed failure must not be drained")


@dataclass
class ActivityThenCompletion:
    result: object

    def start_async(self, events) -> None:
        events.observe_activity(
            DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
            source_sequence_number=1,
        )
        events.completed(self.result)

    def begin_cancel(self):
        raise AssertionError("completed operations must not be cancelled")

    def begin_stop(self):
        raise AssertionError("completed operations must not be stopped")

    def begin_reap(self):
        raise AssertionError("completed operations must not be reaped")

    def begin_drain(self):
        raise AssertionError("completed operations must not be drained")


class CompletionOperation:
    def __init__(
        self,
        step: LearningOperationControlStep,
        completion: LearningOperationControlCompletion | None,
    ) -> None:
        self._step = step
        self._completion = completion

    def wait(self, timeout_seconds: float):
        assert timeout_seconds == 1.0
        return self._completion


class NeverCompletes:
    def __init__(self, completion_for: Callable[[LearningOperationControlStep], object]) -> None:
        self.steps: list[LearningOperationControlStep] = []
        self._completion_for = completion_for

    def start_async(self, events) -> None:
        del events

    def _begin(self, step: LearningOperationControlStep):
        self.steps.append(step)
        return CompletionOperation(step, self._completion_for(step))

    def begin_cancel(self):
        return self._begin(LearningOperationControlStep.CANCEL)

    def begin_stop(self):
        return self._begin(LearningOperationControlStep.STOP)

    def begin_reap(self):
        return self._begin(LearningOperationControlStep.REAP)

    def begin_drain(self):
        return self._begin(LearningOperationControlStep.DRAIN)


class TimeoutWaiter:
    def wait(self, events, timeout_seconds: float):
        del events
        assert timeout_seconds == 10.0
        return None


class MutableClock:
    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class AdvancingWaiter:
    def __init__(self, clock: MutableClock) -> None:
        self.clock = clock

    def wait(self, events, timeout_seconds: float):
        del events
        self.clock.value += timeout_seconds
        return None


def test_supervisor_accepts_completion_strictly_before_deadline() -> None:
    result = LearningOperationSupervisor(
        monotonic_clock=FakeClock(1.0, 2.0),
    ).supervise(
        ImmediateOperation({"safe": "result"}),
        phase=LearningOperationPhase.EVALUATION,
        absolute_timeout_seconds=10,
        control_operation_timeout_seconds=1.0,
        stop_lifecycle_evidence_id="evaluation-stop:run-1",
    )

    assert type(result) is LearningOperationCompleted
    assert result.value == {"safe": "result"}
    assert result.started_monotonic == 1.0
    assert result.completed_monotonic == 2.0
    assert result.deadline_monotonic == 11.0


def test_supervisor_reports_payload_free_operation_failure_before_deadline() -> None:
    result = LearningOperationSupervisor(
        monotonic_clock=FakeClock(1.0, 2.0),
    ).supervise(
        ImmediateFailure(),
        phase=LearningOperationPhase.EVALUATION,
        absolute_timeout_seconds=10,
        control_operation_timeout_seconds=1.0,
        stop_lifecycle_evidence_id="evaluation-stop:run-1",
    )

    assert type(result) is LearningOperationFailed
    assert result.phase is LearningOperationPhase.EVALUATION
    assert result.started_monotonic == 1.0
    assert result.failed_monotonic == 2.0
    assert result.deadline_monotonic == 11.0


def test_supervisor_retains_and_publishes_payload_free_activity() -> None:
    published = []
    result = LearningOperationSupervisor(
        monotonic_clock=FakeClock(1.0, 2.0, 3.0),
    ).supervise(
        ActivityThenCompletion("capture-result"),
        phase=LearningOperationPhase.CAPTURE,
        absolute_timeout_seconds=10,
        control_operation_timeout_seconds=1.0,
        stop_lifecycle_evidence_id="capture-stop:run-1",
        activity_observer=published.append,
    )

    assert type(result) is LearningOperationCompleted
    assert len(result.activity_observations) == 1
    assert tuple(published) == result.activity_observations
    assert len(result.trusted_progress_events) == 1
    assert (
        result.activity_observations[0].trusted_progress_sequence_number
        == result.trusted_progress_events[0].sequence_number
    )


def test_supervisor_publishes_untrusted_checkpoints_before_capture_deadline() -> None:
    clock = MutableClock(0.0)
    published = []
    operation = NeverCompletes(
        lambda step: LearningOperationControlCompletion(step),
    )

    result = LearningOperationSupervisor(
        monotonic_clock=clock,
        event_waiter=AdvancingWaiter(clock),
    ).supervise(
        operation,
        phase=LearningOperationPhase.CAPTURE,
        absolute_timeout_seconds=90,
        control_operation_timeout_seconds=1.0,
        stop_lifecycle_evidence_id="capture-stop:run-1",
        activity_observer=published.append,
        supervision_checkpoint_interval_seconds=30.0,
    )

    assert type(result) is LearningOperationStopped
    assert [item.kind for item in published] == [
        DiagnosticActivityKind.SUPERVISOR_CHECKPOINT,
        DiagnosticActivityKind.SUPERVISOR_CHECKPOINT,
    ]
    assert result.trusted_progress_events == ()
    assert tuple(published) == result.activity_observations


def test_supervisor_attempts_all_four_controls_after_deadline() -> None:
    operation = NeverCompletes(
        lambda step: LearningOperationControlCompletion(step),
    )
    result = LearningOperationSupervisor(
        monotonic_clock=FakeClock(
            1.0,
            11.0,
            11.0,
            11.5,
            11.5,
            12.0,
            12.0,
            12.5,
            12.5,
            13.0,
        ),
        event_waiter=TimeoutWaiter(),
    ).supervise(
        operation,
        phase=LearningOperationPhase.CAPTURE,
        absolute_timeout_seconds=10,
        control_operation_timeout_seconds=1.0,
        stop_lifecycle_evidence_id="capture-stop:run-1",
    )

    assert type(result) is LearningOperationStopped
    assert operation.steps == list(LearningOperationControlStep)
    assert result.lifecycle.completed is True
    assert tuple(item.status for item in result.lifecycle.steps) == (
        LearningOperationControlStepStatus.COMPLETED,
    ) * 4


def test_supervisor_fails_closed_when_one_control_completion_is_unproven() -> None:
    operation = NeverCompletes(
        lambda step: (
            None
            if step is LearningOperationControlStep.STOP
            else LearningOperationControlCompletion(step)
        ),
    )
    result = LearningOperationSupervisor(
        monotonic_clock=FakeClock(
            1.0,
            11.0,
            11.0,
            11.5,
            11.5,
            12.0,
            12.0,
            12.5,
            12.5,
            13.0,
        ),
        event_waiter=TimeoutWaiter(),
    ).supervise(
        operation,
        phase=LearningOperationPhase.SESSION_CLOSE,
        absolute_timeout_seconds=10,
        control_operation_timeout_seconds=1.0,
        stop_lifecycle_evidence_id="session-close-stop:run-1",
    )

    assert type(result) is LearningOperationStopBlocked
    assert operation.steps == list(LearningOperationControlStep)
    assert result.lifecycle.completed is False
    assert result.lifecycle.steps[1].status is (
        LearningOperationControlStepStatus.COMPLETION_UNPROVEN
    )


def test_hung_control_worker_blocks_the_process_host_deadline_signal() -> None:
    observed_masks: list[set[signal.Signals]] = []
    wait_started = Event()
    release_wait = Event()
    wait_finished = Event()

    class SignalObservingControl(CompletionOperation):
        def wait(self, timeout_seconds: float):
            assert timeout_seconds == 0.01
            observed_masks.append(signal.pthread_sigmask(signal.SIG_BLOCK, set()))
            wait_started.set()
            release_wait.wait()
            wait_finished.set()
            return LearningOperationControlCompletion(self._step)

    class SignalObservingOperation(NeverCompletes):
        def begin_stop(self):
            self.steps.append(LearningOperationControlStep.STOP)
            return SignalObservingControl(
                LearningOperationControlStep.STOP,
                None,
            )

    operation = SignalObservingOperation(
        lambda step: LearningOperationControlCompletion(step),
    )
    result = LearningOperationSupervisor(
        monotonic_clock=FakeClock(
            1.0,
            11.0,
            11.0,
            11.001,
            11.001,
            11.002,
            11.002,
            11.003,
            11.003,
            11.004,
        ),
        event_waiter=TimeoutWaiter(),
    ).supervise(
        operation,
        phase=LearningOperationPhase.SESSION_CLOSE,
        absolute_timeout_seconds=10,
        control_operation_timeout_seconds=0.01,
        stop_lifecycle_evidence_id="session-close-stop:signal-mask",
    )

    assert wait_started.is_set()
    assert type(result) is LearningOperationStopBlocked
    assert observed_masks == [{signal.SIGALRM}]
    release_wait.set()
    assert wait_finished.wait(0.1)
