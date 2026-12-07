from __future__ import annotations

import signal
import time
from collections.abc import Callable
from queue import Empty, Queue
from threading import Event, Thread

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    CandidateCompleted,
    DiagnosticActivityKind,
    DiagnosticActivityObservation,
    DiagnosticActivitySource,
    DiagnosticAgentCloseFailureCategory,
    DiagnosticAgentCloseFailureObservation,
    DiagnosticAgentCloseOperation,
    DiagnosticControlCompletion,
    DiagnosticControlStep,
    DiagnosticControlStepEvidence,
    DiagnosticControlStepStatus,
    DiagnosticEventSink,
    DiagnosticExecutionFailed,
    DiagnosticStopBlocked,
    DiagnosticStopLifecycleEvidence,
    DiagnosticStopped,
    LearningDiagnosticSupervisor,
    validate_diagnostic_activity_trace,
)
from agent_memory_lab.model_gateway import AgentPhaseCloseFailureReason
from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseStopReason,
    TrustedProgressEvent,
    TrustedProgressKind,
)


class ManualClock:
    def __init__(self, initial: float = 0.0) -> None:
        self.value = initial

    def __call__(self) -> float:
        return self.value


class ScriptedControlClock(ManualClock):
    """Use exact reads once the event waiter advances into lifecycle close."""

    def __init__(self, control_reads: tuple[float, ...]) -> None:
        super().__init__()
        self.control_reads = list(control_reads)

    def __call__(self) -> float:
        if self.value >= 600.0 and self.control_reads:
            return self.control_reads.pop(0)
        return self.value


class ScheduledEventWaiter:
    """Advance a fake clock to scheduled producer actions or the requested timeout."""

    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock
        self.actions: list[tuple[float, Callable[[], None]]] = []

    def at(self, observed_monotonic: float, action: Callable[[], None]) -> None:
        self.actions.append((observed_monotonic, action))
        self.actions.sort(key=lambda item: item[0])

    def wait(self, events: Queue[object], timeout_seconds: float) -> object | None:
        try:
            return events.get_nowait()
        except Empty:
            pass
        deadline = self.clock.value + timeout_seconds
        while self.actions and self.actions[0][0] <= deadline:
            observed, action = self.actions.pop(0)
            self.clock.value = observed
            action()
            try:
                return events.get_nowait()
            except Empty:
                continue
        self.clock.value = deadline
        return None


class FakeControlOperation:
    def __init__(
        self,
        step: DiagnosticControlStep,
        *,
        mode: str = "complete",
    ) -> None:
        self.step = step
        self.mode = mode

    def wait(self, timeout_seconds: float) -> DiagnosticControlCompletion | None:
        assert timeout_seconds > 0
        if self.mode == "raise":
            raise RuntimeError("private control failure")
        if self.mode == "unproven":
            return None
        if self.mode == "hang":
            Event().wait()
            raise AssertionError("unreachable")
        if self.mode == "wrong_step":
            wrong_step = (
                DiagnosticControlStep.REVOKE
                if self.step is not DiagnosticControlStep.REVOKE
                else DiagnosticControlStep.DRAIN
            )
            return DiagnosticControlCompletion(wrong_step)
        return DiagnosticControlCompletion(self.step)


class FakeDiagnosticHandle:
    def __init__(
        self,
        *,
        operation_modes: dict[DiagnosticControlStep, str] | None = None,
        run_never_returning_sync_agent: bool = False,
    ) -> None:
        self.operation_modes = operation_modes or {}
        self.calls: list[DiagnosticControlStep] = []
        self.events: DiagnosticEventSink[str] | None = None
        self.agent_entered = Event()
        self.agent_stopped = Event()
        self._run_never_returning_sync_agent = run_never_returning_sync_agent

    def start_async(self, events: DiagnosticEventSink[str]) -> None:
        self.events = events
        if self._run_never_returning_sync_agent:
            Thread(target=self._sync_agent_call, daemon=True).start()

    def _sync_agent_call(self) -> None:
        self.agent_entered.set()
        self.agent_stopped.wait()

    def _begin(self, step: DiagnosticControlStep) -> FakeControlOperation:
        self.calls.append(step)
        if step is DiagnosticControlStep.STOP:
            self.agent_stopped.set()
        return FakeControlOperation(step, mode=self.operation_modes.get(step, "complete"))

    def begin_revoke(self) -> FakeControlOperation:
        return self._begin(DiagnosticControlStep.REVOKE)

    def begin_stop(self) -> FakeControlOperation:
        return self._begin(DiagnosticControlStep.STOP)

    def begin_reap(self) -> FakeControlOperation:
        return self._begin(DiagnosticControlStep.REAP)

    def begin_drain(self) -> FakeControlOperation:
        return self._begin(DiagnosticControlStep.DRAIN)


def supervisor_for(
    clock: ManualClock,
    waiter: ScheduledEventWaiter,
) -> LearningDiagnosticSupervisor:
    return LearningDiagnosticSupervisor(monotonic_clock=clock, event_waiter=waiter)


def supervise(
    handle: FakeDiagnosticHandle,
    clock: ManualClock,
    waiter: ScheduledEventWaiter,
    *,
    control_timeout: float = 0.1,
    activity_observer=None,
    control_observer=None,
    checkpoint_interval=None,
):
    return supervisor_for(clock, waiter).supervise(
        handle,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
        control_operation_timeout_seconds=control_timeout,
        stop_lifecycle_evidence_id="diagnostic-stop-lifecycle:test-attempt",
        activity_observer=activity_observer,
        control_observer=control_observer,
        supervision_checkpoint_interval_seconds=checkpoint_interval,
    )


def test_candidate_completed_replays_trusted_progress_chain() -> None:
    duplicate_sequence = (
        TrustedProgressEvent(
            1,
            100.0,
            TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
        ),
        TrustedProgressEvent(
            1,
            200.0,
            TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED,
        ),
    )

    with pytest.raises(
        ValueError,
        match="trusted progress sequence must be consecutive",
    ):
        CandidateCompleted(
            candidate="candidate",
            clock_domain_id="test-monotonic",
            started_monotonic=0.0,
            completed_monotonic=300.0,
            absolute_deadline_monotonic=1200.0,
            inactivity_deadline_monotonic=800.0,
            trusted_progress_events=duplicate_sequence,
        )


def test_activity_trace_rejects_mismatched_trusted_progress_kind() -> None:
    observations = (
        DiagnosticActivityObservation(
            sequence_number=1,
            source_sequence_number=1,
            observed_monotonic=100.0,
            source=DiagnosticActivitySource.MODEL_GATEWAY,
            kind=DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
            trusted_progress_sequence_number=1,
        ),
    )
    trusted = (
        TrustedProgressEvent(
            sequence_number=1,
            observed_monotonic=100.0,
            kind=TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED,
        ),
    )

    with pytest.raises(ValueError, match="activity observations do not match"):
        validate_diagnostic_activity_trace(
            observations,
            started_monotonic=0.0,
            ended_monotonic=200.0,
            trusted_progress_events=trusted,
        )


def test_never_returning_synchronous_agent_is_stopped_at_no_progress_deadline() -> None:
    clock = ManualClock(100.0)
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle(run_never_returning_sync_agent=True)

    observed_control = []
    result = supervise(
        handle,
        clock,
        waiter,
        control_observer=observed_control.append,
    )

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 700.0
    assert handle.agent_entered.wait(0.1)
    assert handle.agent_stopped.is_set()
    assert handle.calls == list(DiagnosticControlStep)
    assert observed_control == list(result.lifecycle.steps)


def test_unproven_revoke_retains_allowlisted_agent_close_failure() -> None:
    clock = ManualClock(100.0)
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle(
        operation_modes={DiagnosticControlStep.REVOKE: "unproven"},
    )
    failure = DiagnosticAgentCloseFailureObservation(
        category=DiagnosticAgentCloseFailureCategory.OPERATION_FAILED,
        failed_operation=DiagnosticAgentCloseOperation.USAGE_SEALED,
        failure_reason=AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT,
        completed_operation_count=6,
    )
    original_begin_revoke = handle.begin_revoke

    def begin_revoke():
        operation = original_begin_revoke()
        operation.agent_close_failure = failure
        return operation

    handle.begin_revoke = begin_revoke  # type: ignore[method-assign]

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopBlocked
    assert result.lifecycle.steps[0].agent_close_failure == failure
    assert all(
        step.agent_close_failure is None
        for step in result.lifecycle.steps[1:]
    )


def test_payload_free_candidate_failure_is_returned_without_waiting_for_deadline() -> None:
    clock = ManualClock(100.0)
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        101.0,
        lambda: handle.events.candidate_failed(),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert result == DiagnosticExecutionFailed(
        clock_domain_id="learning-diagnostic-supervisor-monotonic",
        started_monotonic=100.0,
        failed_monotonic=101.0,
        absolute_deadline_monotonic=1300.0,
        inactivity_deadline_monotonic=700.0,
    )
    assert handle.calls == []


def test_continuous_trusted_progress_cannot_extend_absolute_deadline() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        500.0,
        lambda: handle.events.trusted_progress(  # type: ignore[union-attr]
            TrustedProgressKind.MODEL_RESPONSE_COMPLETED
        ),
    )
    waiter.at(
        1099.0,
        lambda: handle.events.trusted_progress(  # type: ignore[union-attr]
            TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED
        ),
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.ABSOLUTE_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 1200.0
    assert result.stop_evidence.last_trusted_progress_sequence_number == 2
    assert result.stop_evidence.last_trusted_progress_monotonic == 1099.0


def test_stdout_and_heartbeats_have_no_api_and_do_not_reset_inactivity() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    untrusted_activity: list[str] = []
    for observed in (100.0, 200.0, 300.0, 400.0, 500.0):
        waiter.at(observed, lambda: untrusted_activity.append("stdout-or-heartbeat"))

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 600.0
    assert len(untrusted_activity) == 5
    assert handle.events is not None
    assert not hasattr(handle.events, "stdout")
    assert not hasattr(handle.events, "heartbeat")


def test_allowlisted_activity_is_retained_but_does_not_reset_inactivity() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    for sequence, observed in enumerate((100.0, 200.0, 300.0, 400.0, 500.0), 1):
        waiter.at(
            observed,
            lambda sequence=sequence: handle.events.observe_activity(  # type: ignore[union-attr]
                DiagnosticActivityKind.AGENT_PROCESS_OUTPUT_OBSERVED,
                source_sequence_number=sequence,
            ),
        )

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 600.0
    assert tuple(item.sequence_number for item in result.activity_observations) == (
        1,
        2,
        3,
        4,
        5,
    )
    assert all(
        item.trusted_progress_sequence_number is None
        for item in result.activity_observations
    )


def test_supervisor_checkpoint_proves_trace_liveness_without_resetting_inactivity() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    observed_activity = []

    result = supervise(
        handle,
        clock,
        waiter,
        checkpoint_interval=60.0,
        activity_observer=observed_activity.append,
    )

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 600.0
    assert [item.observed_monotonic for item in observed_activity] == [
        60.0,
        120.0,
        180.0,
        240.0,
        300.0,
        360.0,
        420.0,
        480.0,
        540.0,
    ]
    assert all(
        item.source is DiagnosticActivitySource.SUPERVISOR
        and item.kind is DiagnosticActivityKind.SUPERVISOR_CHECKPOINT
        and item.trusted_progress_sequence_number is None
        for item in observed_activity
    )
    assert result.activity_observations == tuple(observed_activity)


def test_noncompletion_session_envelope_activity_never_resets_inactivity() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    kinds = (
        DiagnosticActivityKind.AGENT_SESSION_INITIALIZED,
        DiagnosticActivityKind.AGENT_SESSION_REASONING_ACTIVITY_OBSERVED,
        DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_STARTED,
        DiagnosticActivityKind.AGENT_SESSION_TURN_COMPLETED,
    )
    for sequence, (observed, kind) in enumerate(
        zip((100.0, 250.0, 400.0, 550.0), kinds, strict=True),
        1,
    ):
        waiter.at(
            observed,
            lambda sequence=sequence, kind=kind: handle.events.observe_activity(  # type: ignore[union-attr]
                kind,
                source_sequence_number=sequence,
            ),
        )

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 600.0
    assert tuple(item.source for item in result.activity_observations) == (
        DiagnosticActivitySource.AGENT_SESSION,
    ) * 4
    assert all(
        item.trusted_progress_sequence_number is None
        for item in result.activity_observations
    )


@pytest.mark.parametrize(
    "kind",
    (
        DiagnosticActivityKind.AGENT_SESSION_TOOL_RESULT_OBSERVED,
        DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_COMPLETED,
    ),
)
def test_frozen_cli_tool_completion_extends_deadline_and_links_trace(kind) -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        550.0,
        lambda: handle.events.observe_activity(  # type: ignore[union-attr]
            kind,
            source_sequence_number=1,
        ),
    )
    waiter.at(
        700.0,
        lambda: handle.events.candidate_completed("after-tool-completion"),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is CandidateCompleted
    assert result.inactivity_deadline_monotonic == 1150.0
    assert len(result.trusted_progress_events) == 1
    assert (
        result.trusted_progress_events[0].kind
        is TrustedProgressKind.AGENT_SESSION_TOOL_COMPLETED
    )
    assert result.activity_observations[0].trusted_progress_sequence_number == 1


def test_model_completion_activity_extends_deadline_and_links_trace() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        500.0,
        lambda: handle.events.observe_activity(  # type: ignore[union-attr]
            DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
            source_sequence_number=1,
        ),
    )
    waiter.at(
        700.0,
        lambda: handle.events.candidate_completed("after-progress"),  # type: ignore[union-attr]
    )

    observed_activity = []
    result = supervise(
        handle,
        clock,
        waiter,
        activity_observer=observed_activity.append,
    )

    assert type(result) is CandidateCompleted
    assert result.inactivity_deadline_monotonic == 1100.0
    assert len(result.trusted_progress_events) == 1
    assert result.trusted_progress_events[0].kind is TrustedProgressKind.MODEL_RESPONSE_COMPLETED
    assert len(result.activity_observations) == 1
    assert result.activity_observations[0].trusted_progress_sequence_number == 1
    assert observed_activity == list(result.activity_observations)


def test_harness_owned_agent_process_completion_extends_candidate_seal_window() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        599.0,
        lambda: handle.events.observe_activity(  # type: ignore[union-attr]
            DiagnosticActivityKind.AGENT_PROCESS_COMPLETED,
            source_sequence_number=1,
        ),
    )
    waiter.at(
        700.0,
        lambda: handle.events.candidate_completed("sealed-after-process-exit"),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is CandidateCompleted
    assert result.candidate == "sealed-after-process-exit"
    assert result.inactivity_deadline_monotonic == 1199.0
    assert len(result.trusted_progress_events) == 1
    assert (
        result.trusted_progress_events[0].kind
        is TrustedProgressKind.AGENT_PROCESS_COMPLETED
    )
    assert result.activity_observations[0].trusted_progress_sequence_number == 1


def test_agent_process_completion_never_extends_absolute_deadline() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    for sequence_number, observed in enumerate((500.0, 1000.0), start=1):
        waiter.at(
            observed,
            lambda sequence_number=sequence_number: handle.events.observe_activity(  # type: ignore[union-attr]
                DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
                source_sequence_number=sequence_number,
            ),
        )
    waiter.at(
        1199.0,
        lambda: handle.events.observe_activity(  # type: ignore[union-attr]
            DiagnosticActivityKind.AGENT_PROCESS_COMPLETED,
            source_sequence_number=1,
        ),
    )
    waiter.at(
        1200.001,
        lambda: handle.events.candidate_completed("too-late"),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.ABSOLUTE_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 1200.0
    assert result.stop_evidence.inactivity_deadline_monotonic == 1799.0


def test_candidate_completed_strictly_before_deadline_wins_without_stopping() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        599.999,
        lambda: handle.events.candidate_completed("sealed-candidate"),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is CandidateCompleted
    assert result.candidate == "sealed-candidate"
    assert result.completed_monotonic == 599.999
    assert result.clock_domain_id == "learning-diagnostic-supervisor-monotonic"
    assert handle.calls == []


def test_queued_pre_deadline_completion_wins_even_when_supervisor_resumes_at_deadline() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)

    class CompletionRaceHandle(FakeDiagnosticHandle):
        def start_async(self, events: DiagnosticEventSink[str]) -> None:
            self.events = events
            clock.value = 599.999
            assert events.candidate_completed("race-winner")
            clock.value = 600.0

    handle = CompletionRaceHandle()

    result = supervise(handle, clock, waiter)

    assert type(result) is CandidateCompleted
    assert result.candidate == "race-winner"
    assert result.completed_monotonic == 599.999
    assert handle.calls == []


def test_queued_trusted_progress_is_admitted_before_old_inactivity_deadline() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)

    class ProgressRaceHandle(FakeDiagnosticHandle):
        def start_async(self, events: DiagnosticEventSink[str]) -> None:
            self.events = events
            clock.value = 500.0
            assert events.trusted_progress(TrustedProgressKind.MODEL_RESPONSE_COMPLETED)
            clock.value = 600.0

    handle = ProgressRaceHandle()
    waiter.at(
        700.0,
        lambda: handle.events.candidate_completed("after-progress"),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is CandidateCompleted
    assert result.candidate == "after-progress"
    assert result.inactivity_deadline_monotonic == 1100.0
    assert len(result.trusted_progress_events) == 1


@pytest.mark.parametrize("completed_at", [600.0, 600.001])
def test_candidate_at_or_after_deadline_loses_and_is_not_accepted(
    completed_at: float,
) -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    waiter.at(
        completed_at,
        lambda: handle.events.candidate_completed("late-candidate"),  # type: ignore[union-attr]
    )

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopped
    assert result.stop_evidence.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert result.stop_evidence.stopped_monotonic == 600.0
    assert handle.events is not None
    clock.value = max(clock.value, completed_at)
    assert handle.events.candidate_completed("later-still") is False
    assert handle.calls.count(DiagnosticControlStep.STOP) == 1


@pytest.mark.parametrize(
    ("failed_step", "mode", "expected_status"),
    [
        (
            DiagnosticControlStep.STOP,
            "raise",
            DiagnosticControlStepStatus.OPERATION_FAILED,
        ),
        (
            DiagnosticControlStep.REAP,
            "unproven",
            DiagnosticControlStepStatus.COMPLETION_UNPROVEN,
        ),
        (
            DiagnosticControlStep.DRAIN,
            "wrong_step",
            DiagnosticControlStepStatus.COMPLETION_UNPROVEN,
        ),
    ],
)
def test_stop_reap_or_drain_failure_is_typed_and_all_steps_are_attempted_once(
    failed_step: DiagnosticControlStep,
    mode: str,
    expected_status: DiagnosticControlStepStatus,
) -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle(operation_modes={failed_step: mode})

    result = supervise(handle, clock, waiter)

    assert type(result) is DiagnosticStopBlocked
    evidence = next(item for item in result.lifecycle.steps if item.step is failed_step)
    assert evidence.status is expected_status
    assert handle.calls == list(DiagnosticControlStep)
    assert handle.calls.count(DiagnosticControlStep.STOP) == 1


def test_hung_stop_wait_is_bounded_and_stop_is_started_exactly_once() -> None:
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle(
        operation_modes={DiagnosticControlStep.STOP: "hang"}
    )
    wall_started = time.monotonic()

    result = supervise(handle, clock, waiter, control_timeout=0.01)

    assert time.monotonic() - wall_started < 0.5
    assert type(result) is DiagnosticStopBlocked
    stop = next(
        item for item in result.lifecycle.steps if item.step is DiagnosticControlStep.STOP
    )
    assert stop.status is DiagnosticControlStepStatus.DEADLINE_EXCEEDED
    assert handle.calls == list(DiagnosticControlStep)
    assert handle.calls.count(DiagnosticControlStep.STOP) == 1


def test_hung_control_worker_blocks_the_process_host_deadline_signal() -> None:
    observed_masks: list[set[signal.Signals]] = []
    wait_started = Event()
    release_wait = Event()
    wait_finished = Event()

    class SignalObservingControl(FakeControlOperation):
        def wait(self, timeout_seconds: float) -> DiagnosticControlCompletion | None:
            assert timeout_seconds > 0
            observed_masks.append(signal.pthread_sigmask(signal.SIG_BLOCK, set()))
            wait_started.set()
            release_wait.wait()
            wait_finished.set()
            return DiagnosticControlCompletion(self.step)

    class SignalObservingHandle(FakeDiagnosticHandle):
        def begin_stop(self) -> SignalObservingControl:
            self.calls.append(DiagnosticControlStep.STOP)
            self.agent_stopped.set()
            return SignalObservingControl(DiagnosticControlStep.STOP)

    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = SignalObservingHandle()

    result = supervise(handle, clock, waiter, control_timeout=0.01)

    assert wait_started.is_set()
    assert type(result) is DiagnosticStopBlocked
    assert observed_masks == [{signal.SIGALRM}]
    release_wait.set()
    assert wait_finished.wait(0.1)


def test_control_start_clock_rollback_is_typed_unproven_and_cleanup_continues() -> None:
    clock = ScriptedControlClock(
        (
            600.0,  # deadline observation
            600.0,  # deadline arbitration
            600.0,  # aggregate close anchor
            600.0,  # revoke start
            601.0,  # revoke end
            600.0,  # stop start rolls back behind revoke end
            600.0,  # stop end
            602.0,  # reap start
            602.0,  # reap end
            603.0,  # drain start
            603.0,  # drain end
        )
    )
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()

    result = supervise(handle, clock, waiter, control_timeout=10.0)

    assert type(result) is DiagnosticStopBlocked
    stop = next(
        item for item in result.lifecycle.steps if item.step is DiagnosticControlStep.STOP
    )
    assert stop.status is DiagnosticControlStepStatus.COMPLETION_UNPROVEN
    assert handle.calls == list(DiagnosticControlStep)
    assert clock.control_reads == []


def test_control_end_clock_rollback_is_typed_unproven_and_cleanup_continues() -> None:
    clock = ScriptedControlClock(
        (
            600.0,  # deadline observation
            600.0,  # deadline arbitration
            600.0,  # aggregate close anchor
            600.0,  # revoke start
            599.0,  # revoke end rolls back behind its start
            601.0,  # stop start
            601.0,  # stop end
            602.0,  # reap start
            602.0,  # reap end
            603.0,  # drain start
            603.0,  # drain end
        )
    )
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()

    result = supervise(handle, clock, waiter, control_timeout=10.0)

    assert type(result) is DiagnosticStopBlocked
    revoke = result.lifecycle.steps[0]
    assert revoke.step is DiagnosticControlStep.REVOKE
    assert revoke.status is DiagnosticControlStepStatus.COMPLETION_UNPROVEN
    assert handle.calls == list(DiagnosticControlStep)
    assert clock.control_reads == []


def test_aggregate_anchor_clock_rollback_is_typed_and_cleanup_continues() -> None:
    clock = ScriptedControlClock(
        (
            600.0,  # deadline observation
            600.0,  # deadline arbitration
            599.0,  # aggregate close anchor rolls back behind diagnostic stop
            599.0,  # revoke start remains behind the clamped aggregate start
            599.0,  # revoke end
            601.0,  # stop start
            601.0,  # stop end
            602.0,  # reap start
            602.0,  # reap end
            603.0,  # drain start
            603.0,  # drain end
        )
    )
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()

    result = supervise(handle, clock, waiter, control_timeout=10.0)

    assert type(result) is DiagnosticStopBlocked
    assert result.lifecycle.aggregate_started_monotonic == 600.0
    revoke = result.lifecycle.steps[0]
    assert revoke.step is DiagnosticControlStep.REVOKE
    assert revoke.started_monotonic == 600.0
    assert revoke.status is DiagnosticControlStepStatus.COMPLETION_UNPROVEN
    assert handle.calls == list(DiagnosticControlStep)
    assert clock.control_reads == []


def test_aggregate_close_deadline_blocks_fast_steps_with_excess_total_span() -> None:
    clock = ScriptedControlClock(
        (
            600.0,  # diagnostic deadline observation
            600.0,  # diagnostic deadline arbitration
            600.0,  # aggregate close anchor
            622.5,  # revoke start
            645.0,  # revoke end
            667.5,  # stop start
            690.0,  # stop end
            712.5,  # reap start
            735.0,  # reap end: aggregate 720 deadline crossed
            757.5,  # drain start
            780.0,  # drain end
        )
    )
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()

    result = supervise(handle, clock, waiter, control_timeout=30.0)

    assert type(result) is DiagnosticStopBlocked
    assert handle.calls == list(DiagnosticControlStep)
    assert all(
        step.ended_monotonic - step.started_monotonic < 30.0
        for step in result.lifecycle.steps
    )
    assert (
        result.lifecycle.steps[-1].ended_monotonic
        - result.lifecycle.steps[0].started_monotonic
        > 120.0
    )
    assert any(
        step.status is DiagnosticControlStepStatus.COMPLETION_UNPROVEN
        for step in result.lifecycle.steps
    )
    assert clock.control_reads == []


@pytest.mark.parametrize(
    "status",
    [
        DiagnosticControlStepStatus.COMPLETED,
        DiagnosticControlStepStatus.OPERATION_FAILED,
        DiagnosticControlStepStatus.COMPLETION_UNPROVEN,
    ],
)
def test_non_deadline_control_status_must_end_strictly_before_deadline(
    status: DiagnosticControlStepStatus,
) -> None:
    with pytest.raises(ValueError, match="strictly before"):
        DiagnosticControlStepEvidence(
            step=DiagnosticControlStep.REVOKE,
            status=status,
            started_monotonic=10.0,
            deadline_monotonic=11.0,
            ended_monotonic=11.0,
        )


def test_deadline_exceeded_control_status_must_reach_its_deadline() -> None:
    with pytest.raises(ValueError, match="reach its deadline"):
        DiagnosticControlStepEvidence(
            step=DiagnosticControlStep.STOP,
            status=DiagnosticControlStepStatus.DEADLINE_EXCEEDED,
            started_monotonic=10.0,
            deadline_monotonic=11.0,
            ended_monotonic=10.999,
        )


def test_stop_lifecycle_rejects_overlapping_control_intervals() -> None:
    steps = tuple(
        DiagnosticControlStepEvidence(
            step=step,
            status=DiagnosticControlStepStatus.COMPLETED,
            started_monotonic=started,
            deadline_monotonic=started + 10.0,
            ended_monotonic=ended,
        )
        for step, started, ended in (
            (DiagnosticControlStep.REVOKE, 10.0, 11.0),
            (DiagnosticControlStep.STOP, 10.5, 12.0),
            (DiagnosticControlStep.REAP, 12.0, 13.0),
            (DiagnosticControlStep.DRAIN, 13.0, 14.0),
        )
    )

    with pytest.raises(ValueError, match="must not overlap"):
        DiagnosticStopLifecycleEvidence(
            steps,
            "diagnostic-stop-lifecycle:invalid-time",
            aggregate_started_monotonic=10.0,
            aggregate_deadline_monotonic=50.0,
        )


def test_stop_lifecycle_accepts_adjacent_ordered_control_intervals() -> None:
    steps = tuple(
        DiagnosticControlStepEvidence(
            step=step,
            status=DiagnosticControlStepStatus.COMPLETED,
            started_monotonic=started,
            deadline_monotonic=started + 10.0,
            ended_monotonic=ended,
        )
        for step, started, ended in (
            (DiagnosticControlStep.REVOKE, 10.0, 11.0),
            (DiagnosticControlStep.STOP, 11.0, 12.0),
            (DiagnosticControlStep.REAP, 12.0, 13.0),
            (DiagnosticControlStep.DRAIN, 13.0, 14.0),
        )
    )

    lifecycle = DiagnosticStopLifecycleEvidence(
        steps,
        "diagnostic-stop-lifecycle:overlap",
        aggregate_started_monotonic=10.0,
        aggregate_deadline_monotonic=50.0,
    )

    assert lifecycle.completed is True


def test_stop_lifecycle_rejects_completed_steps_outside_aggregate_budget() -> None:
    steps = tuple(
        DiagnosticControlStepEvidence(
            step=step,
            status=DiagnosticControlStepStatus.COMPLETED,
            started_monotonic=started,
            deadline_monotonic=started + 30.0,
            ended_monotonic=started + 1.0,
        )
        for step, started in zip(
            DiagnosticControlStep,
            (600.0, 650.0, 700.0, 750.0),
        )
    )

    with pytest.raises(ValueError, match="aggregate close deadline"):
        DiagnosticStopLifecycleEvidence(
            steps,
            "diagnostic-stop-lifecycle:aggregate-overrun",
            aggregate_started_monotonic=600.0,
            aggregate_deadline_monotonic=720.0,
        )
