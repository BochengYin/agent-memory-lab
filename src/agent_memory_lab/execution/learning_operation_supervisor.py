"""Cancellable supervision for non-diagnostic learning phases.

Evaluation, capture, and whole-session close must not be invoked through a
synchronous call at the production boundary.  This module owns their absolute
deadline race and a fixed cancel/stop/reap/drain lifecycle.  Operation results
remain opaque so provider and private evaluator payloads do not enter control
evidence.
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

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
    DiagnosticActivityObservation,
    DiagnosticActivitySource,
    activity_source_for_kind,
    trusted_progress_kind_for_activity,
    validate_diagnostic_activity_trace,
)
from agent_memory_lab.execution.learning_liveness import TrustedProgressEvent
from agent_memory_lab.models.memory import validate_stable_identifier

ResultT = TypeVar("ResultT")
LEARNING_OPERATION_CLOCK_DOMAIN_ID = "learning-operation-supervisor-monotonic"
LEARNING_CAPTURE_SUPERVISION_CHECKPOINT_INTERVAL_SECONDS = 30.0


def _finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _positive(name: str, value: object) -> float:
    result = _finite(name, value)
    if result <= 0:
        raise ValueError(f"{name} must be positive")
    return result


class LearningOperationPhase(str, Enum):
    EVALUATION = "evaluation"
    CAPTURE = "capture"
    SESSION_CLOSE = "session_close"


class LearningOperationControlStep(str, Enum):
    CANCEL = "cancel"
    STOP = "stop"
    REAP = "reap"
    DRAIN = "drain"


class LearningOperationControlStepStatus(str, Enum):
    COMPLETED = "completed"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    OPERATION_FAILED = "operation_failed"
    COMPLETION_UNPROVEN = "completion_unproven"


@dataclass(frozen=True)
class LearningOperationControlCompletion:
    step: LearningOperationControlStep

    def __post_init__(self) -> None:
        if type(self.step) is not LearningOperationControlStep:
            raise ValueError("step must be a LearningOperationControlStep")


class LearningOperationControl(Protocol):
    def wait(
        self,
        timeout_seconds: float,
    ) -> LearningOperationControlCompletion | None: ...


@dataclass(frozen=True)
class LearningOperationControlStepEvidence:
    step: LearningOperationControlStep
    status: LearningOperationControlStepStatus
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float

    def __post_init__(self) -> None:
        if type(self.step) is not LearningOperationControlStep:
            raise ValueError("step must be a LearningOperationControlStep")
        if type(self.status) is not LearningOperationControlStepStatus:
            raise ValueError("status must be a LearningOperationControlStepStatus")
        started = _finite("started_monotonic", self.started_monotonic)
        deadline = _finite("deadline_monotonic", self.deadline_monotonic)
        ended = _finite("ended_monotonic", self.ended_monotonic)
        if deadline <= started or ended < started:
            raise ValueError("operation control interval is invalid")
        if self.status is LearningOperationControlStepStatus.DEADLINE_EXCEEDED:
            if ended < deadline:
                raise ValueError("deadline evidence must reach its deadline")
        elif ended >= deadline:
            raise ValueError("non-deadline evidence must end before its deadline")


@dataclass(frozen=True)
class LearningOperationStopLifecycleEvidence:
    evidence_id: str
    phase: LearningOperationPhase
    steps: tuple[LearningOperationControlStepEvidence, ...]
    aggregate_started_monotonic: float
    aggregate_deadline_monotonic: float

    def __post_init__(self) -> None:
        validate_stable_identifier("evidence_id", self.evidence_id)
        if type(self.phase) is not LearningOperationPhase:
            raise ValueError("phase must be a LearningOperationPhase")
        if type(self.steps) is not tuple or any(
            type(item) is not LearningOperationControlStepEvidence
            for item in self.steps
        ):
            raise ValueError("steps must contain control-step evidence")
        if tuple(item.step for item in self.steps) != tuple(LearningOperationControlStep):
            raise ValueError("control steps must be cancel, stop, reap, then drain")
        started = _finite(
            "aggregate_started_monotonic",
            self.aggregate_started_monotonic,
        )
        deadline = _finite(
            "aggregate_deadline_monotonic",
            self.aggregate_deadline_monotonic,
        )
        if deadline <= started:
            raise ValueError("aggregate stop deadline must follow its start")
        aggregate_budget = deadline - started
        previous_end: float | None = None
        for item in self.steps:
            if not isclose(
                (item.deadline_monotonic - item.started_monotonic)
                * len(self.steps),
                aggregate_budget,
                rel_tol=0.0,
                abs_tol=1e-9,
            ):
                raise ValueError("each control step must receive one quarter of the budget")
            if previous_end is not None and item.started_monotonic < previous_end:
                raise ValueError("control intervals cannot overlap")
            previous_end = item.ended_monotonic

    @property
    def completed(self) -> bool:
        return all(
            item.status is LearningOperationControlStepStatus.COMPLETED
            for item in self.steps
        )


@dataclass(frozen=True)
class LearningOperationCompleted(Generic[ResultT]):
    phase: LearningOperationPhase
    value: ResultT
    clock_domain_id: str
    started_monotonic: float
    completed_monotonic: float
    deadline_monotonic: float
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        if type(self.phase) is not LearningOperationPhase:
            raise ValueError("phase must be a LearningOperationPhase")
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _finite("started_monotonic", self.started_monotonic)
        completed = _finite("completed_monotonic", self.completed_monotonic)
        deadline = _finite("deadline_monotonic", self.deadline_monotonic)
        if not started <= completed < deadline:
            raise ValueError("operation completion must be strictly before its deadline")
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=started,
            ended_monotonic=completed,
            trusted_progress_events=self.trusted_progress_events,
        )


@dataclass(frozen=True)
class LearningOperationFailed:
    """A payload-free operation failure observed before the phase deadline."""

    phase: LearningOperationPhase
    clock_domain_id: str
    started_monotonic: float
    failed_monotonic: float
    deadline_monotonic: float
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        if type(self.phase) is not LearningOperationPhase:
            raise ValueError("phase must be a LearningOperationPhase")
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _finite("started_monotonic", self.started_monotonic)
        failed = _finite("failed_monotonic", self.failed_monotonic)
        deadline = _finite("deadline_monotonic", self.deadline_monotonic)
        if not started <= failed < deadline:
            raise ValueError("operation failure must be strictly before its deadline")
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=started,
            ended_monotonic=failed,
            trusted_progress_events=self.trusted_progress_events,
        )


@dataclass(frozen=True)
class LearningOperationStopped:
    phase: LearningOperationPhase
    clock_domain_id: str
    started_monotonic: float
    stopped_monotonic: float
    deadline_monotonic: float
    lifecycle: LearningOperationStopLifecycleEvidence
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        if type(self.phase) is not LearningOperationPhase:
            raise ValueError("phase must be a LearningOperationPhase")
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _finite("started_monotonic", self.started_monotonic)
        stopped = _finite("stopped_monotonic", self.stopped_monotonic)
        deadline = _finite("deadline_monotonic", self.deadline_monotonic)
        if not started < deadline <= stopped:
            raise ValueError("stopped operation must reach its absolute deadline")
        if type(self.lifecycle) is not LearningOperationStopLifecycleEvidence:
            raise ValueError("lifecycle must be stop lifecycle evidence")
        if self.lifecycle.phase is not self.phase or not self.lifecycle.completed:
            raise ValueError("stopped operation requires its completed lifecycle")
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=started,
            ended_monotonic=stopped,
            trusted_progress_events=self.trusted_progress_events,
        )


@dataclass(frozen=True)
class LearningOperationStopBlocked:
    phase: LearningOperationPhase
    clock_domain_id: str
    started_monotonic: float
    stopped_monotonic: float
    deadline_monotonic: float
    lifecycle: LearningOperationStopLifecycleEvidence
    trusted_progress_events: tuple[TrustedProgressEvent, ...] = ()
    activity_observations: tuple[DiagnosticActivityObservation, ...] = ()

    def __post_init__(self) -> None:
        if type(self.phase) is not LearningOperationPhase:
            raise ValueError("phase must be a LearningOperationPhase")
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _finite("started_monotonic", self.started_monotonic)
        stopped = _finite("stopped_monotonic", self.stopped_monotonic)
        deadline = _finite("deadline_monotonic", self.deadline_monotonic)
        if not started < deadline <= stopped:
            raise ValueError("blocked operation must reach its absolute deadline")
        if type(self.lifecycle) is not LearningOperationStopLifecycleEvidence:
            raise ValueError("lifecycle must be stop lifecycle evidence")
        if self.lifecycle.phase is not self.phase or self.lifecycle.completed:
            raise ValueError("blocked operation requires an unproven lifecycle")
        validate_diagnostic_activity_trace(
            self.activity_observations,
            started_monotonic=started,
            ended_monotonic=stopped,
            trusted_progress_events=self.trusted_progress_events,
        )


LearningOperationSupervisionResult: TypeAlias = (
    LearningOperationCompleted[ResultT]
    | LearningOperationFailed
    | LearningOperationStopped
    | LearningOperationStopBlocked
)


class SupervisedLearningOperationError(RuntimeError):
    """Payload-free typed failure raised after operation supervision."""

    def __init__(
        self,
        *,
        phase: LearningOperationPhase,
        lifecycle: LearningOperationStopLifecycleEvidence | None,
        message: str,
        clock_domain_id: str | None = None,
        started_monotonic: float | None = None,
        terminal_monotonic: float | None = None,
        deadline_monotonic: float | None = None,
        trusted_progress_events: tuple[TrustedProgressEvent, ...] = (),
        activity_observations: tuple[DiagnosticActivityObservation, ...] = (),
    ) -> None:
        self.phase = phase
        self.lifecycle = lifecycle
        self.clock_domain_id = clock_domain_id
        self.started_monotonic = started_monotonic
        self.terminal_monotonic = terminal_monotonic
        self.deadline_monotonic = deadline_monotonic
        self.trusted_progress_events = trusted_progress_events
        self.activity_observations = activity_observations
        super().__init__(message)


class SupervisedLearningOperationStopped(SupervisedLearningOperationError):
    pass


class SupervisedLearningOperationBlocked(SupervisedLearningOperationError):
    pass


class SupervisedLearningOperationFailed(SupervisedLearningOperationError):
    """The operation ended unsuccessfully without retaining its private exception."""


@dataclass(frozen=True)
class _CompletedEvent(Generic[ResultT]):
    value: ResultT
    observed_monotonic: float


@dataclass(frozen=True)
class _FailedEvent:
    observed_monotonic: float


@dataclass(frozen=True)
class _ActivityEvent:
    observation: DiagnosticActivityObservation
    trusted_progress: TrustedProgressEvent | None


_LearningOperationEvent: TypeAlias = (
    _CompletedEvent[object] | _FailedEvent | _ActivityEvent
)


class LearningOperationEventSink(Generic[ResultT]):
    def __init__(
        self,
        *,
        events: Queue[_LearningOperationEvent],
        monotonic_clock: Callable[[], float],
        started_monotonic: float,
    ) -> None:
        self._events = events
        self._clock = monotonic_clock
        self._started = started_monotonic
        self._last_observed = started_monotonic
        self._closed = False
        self._lock = Lock()
        self._next_progress_sequence = 1
        self._next_activity_sequence = 1
        self._last_source_sequence: dict[DiagnosticActivitySource, int] = {}

    def observe_activity(
        self,
        kind: DiagnosticActivityKind,
        *,
        source_sequence_number: int,
        gateway_request_sequence_number: int | None = None,
    ) -> bool:
        """Publish one allowlisted payload-free Agent activity observation."""

        if type(kind) is not DiagnosticActivityKind:
            raise ValueError("kind must be a DiagnosticActivityKind")
        if type(source_sequence_number) is not int or source_sequence_number <= 0:
            raise ValueError("source_sequence_number must be a positive int")
        source = activity_source_for_kind(kind)
        if gateway_request_sequence_number is not None and (
            source is not DiagnosticActivitySource.MODEL_GATEWAY
            or type(gateway_request_sequence_number) is not int
            or gateway_request_sequence_number <= 0
        ):
            raise ValueError("gateway request sequence requires a model-gateway positive int")
        with self._lock:
            if self._closed:
                return False
            prior = self._last_source_sequence.get(source, 0)
            if source_sequence_number <= prior:
                raise ValueError("activity source sequence must strictly increase")
            observed = self._observe_clock("activity")
            progress_kind = trusted_progress_kind_for_activity(kind)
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

    def completed(self, value: ResultT) -> bool:
        with self._lock:
            if self._closed:
                return False
            observed = self._observe_clock("completion")
            self._events.put(_CompletedEvent(value, observed))
            return True

    def failed(self) -> bool:
        """Publish failure without retaining an exception, traceback, or payload."""

        with self._lock:
            if self._closed:
                return False
            observed = self._observe_clock("failure")
            self._events.put(_FailedEvent(observed))
            return True

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _observe_clock(self, label: str) -> float:
        observed = _finite(f"{label} observed_monotonic", self._clock())
        if observed < self._started or observed < self._last_observed:
            raise ValueError("operation event clock moved backwards")
        self._last_observed = observed
        return observed


class LearningCancellableOperation(Protocol[ResultT]):
    """An asynchronous operation with independently waitable cleanup controls."""

    def start_async(self, events: LearningOperationEventSink[ResultT]) -> None: ...

    def begin_cancel(self) -> LearningOperationControl: ...

    def begin_stop(self) -> LearningOperationControl: ...

    def begin_reap(self) -> LearningOperationControl: ...

    def begin_drain(self) -> LearningOperationControl: ...


class _QueueWaiter:
    def wait(
        self,
        events: Queue[_LearningOperationEvent],
        timeout_seconds: float,
    ) -> _LearningOperationEvent | None:
        try:
            return events.get(timeout=timeout_seconds)
        except Empty:
            return None


class LearningOperationEventWaiter(Protocol):
    def wait(self, events: Queue, timeout_seconds: float) -> object | None: ...


@dataclass(frozen=True)
class _ControlFailed:
    pass


class LearningOperationSupervisor:
    """Own one non-diagnostic phase deadline and its fail-closed stop lifecycle."""

    def __init__(
        self,
        *,
        monotonic_clock: Callable[[], float] = time.monotonic,
        event_waiter: LearningOperationEventWaiter | None = None,
        clock_domain_id: str = LEARNING_OPERATION_CLOCK_DOMAIN_ID,
    ) -> None:
        if not callable(monotonic_clock):
            raise ValueError("monotonic_clock must be callable")
        validate_stable_identifier("clock_domain_id", clock_domain_id)
        self._clock = monotonic_clock
        self._event_waiter = event_waiter or _QueueWaiter()
        self._clock_domain_id = clock_domain_id

    def supervise(
        self,
        operation: LearningCancellableOperation[ResultT],
        *,
        phase: LearningOperationPhase,
        absolute_timeout_seconds: int,
        control_operation_timeout_seconds: float,
        stop_lifecycle_evidence_id: str,
        activity_observer: Callable[[DiagnosticActivityObservation], None]
        | None = None,
        supervision_checkpoint_interval_seconds: float | None = None,
    ) -> LearningOperationSupervisionResult[ResultT]:
        if type(phase) is not LearningOperationPhase:
            raise ValueError("phase must be a LearningOperationPhase")
        absolute_timeout = _positive(
            "absolute_timeout_seconds",
            absolute_timeout_seconds,
        )
        control_timeout = _positive(
            "control_operation_timeout_seconds",
            control_operation_timeout_seconds,
        )
        validate_stable_identifier(
            "stop_lifecycle_evidence_id",
            stop_lifecycle_evidence_id,
        )
        if activity_observer is not None and not callable(activity_observer):
            raise ValueError("activity_observer must be callable or None")
        if supervision_checkpoint_interval_seconds is not None:
            checkpoint_interval = _positive(
                "supervision_checkpoint_interval_seconds",
                supervision_checkpoint_interval_seconds,
            )
        else:
            checkpoint_interval = None
        started = _finite("started_monotonic", self._clock())
        deadline = started + absolute_timeout
        next_checkpoint = (
            None if checkpoint_interval is None else started + checkpoint_interval
        )
        checkpoint_sequence = 0
        events: Queue[_LearningOperationEvent] = Queue()
        sink = LearningOperationEventSink(
            events=events,
            monotonic_clock=self._clock,
            started_monotonic=started,
        )
        accepted_activity: list[DiagnosticActivityObservation] = []
        accepted_progress: list[TrustedProgressEvent] = []

        def accept_activity(event: _ActivityEvent) -> bool:
            observation = event.observation
            if observation.observed_monotonic >= deadline:
                return False
            accepted_activity.append(observation)
            if event.trusted_progress is not None:
                accepted_progress.append(event.trusted_progress)
            if activity_observer is not None:
                activity_observer(observation)
            return True

        operation.start_async(sink)
        while True:
            try:
                queued = events.get_nowait()
            except Empty:
                queued = None
            if queued is not None:
                if type(queued) is _ActivityEvent:
                    if accept_activity(queued):
                        continue
                    return self._stop(
                        operation,
                        sink=sink,
                        phase=phase,
                        started_monotonic=started,
                        stopped_monotonic=queued.observation.observed_monotonic,
                        deadline_monotonic=deadline,
                        control_timeout_seconds=control_timeout,
                        evidence_id=stop_lifecycle_evidence_id,
                        trusted_progress_events=tuple(accepted_progress),
                        activity_observations=tuple(accepted_activity),
                    )
                if queued.observed_monotonic < deadline:
                    sink.close()
                    if type(queued) is _FailedEvent:
                        return LearningOperationFailed(
                            phase=phase,
                            clock_domain_id=self._clock_domain_id,
                            started_monotonic=started,
                            failed_monotonic=queued.observed_monotonic,
                            deadline_monotonic=deadline,
                            trusted_progress_events=tuple(accepted_progress),
                            activity_observations=tuple(accepted_activity),
                        )
                    return LearningOperationCompleted(
                        phase=phase,
                        value=queued.value,
                        clock_domain_id=self._clock_domain_id,
                        started_monotonic=started,
                        completed_monotonic=queued.observed_monotonic,
                        deadline_monotonic=deadline,
                        trusted_progress_events=tuple(accepted_progress),
                        activity_observations=tuple(accepted_activity),
                    )
                return self._stop(
                    operation,
                    sink=sink,
                    phase=phase,
                    started_monotonic=started,
                    stopped_monotonic=queued.observed_monotonic,
                    deadline_monotonic=deadline,
                    control_timeout_seconds=control_timeout,
                    evidence_id=stop_lifecycle_evidence_id,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                )
            observed = _finite("operation now_monotonic", self._clock())
            if observed >= deadline:
                return self._stop(
                    operation,
                    sink=sink,
                    phase=phase,
                    started_monotonic=started,
                    stopped_monotonic=observed,
                    deadline_monotonic=deadline,
                    control_timeout_seconds=control_timeout,
                    evidence_id=stop_lifecycle_evidence_id,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                )
            if next_checkpoint is not None and observed >= next_checkpoint:
                checkpoint_sequence += 1
                sink.observe_activity(
                    DiagnosticActivityKind.SUPERVISOR_CHECKPOINT,
                    source_sequence_number=checkpoint_sequence,
                )
                next_checkpoint += checkpoint_interval  # type: ignore[operator]
                continue
            wait_deadline = (
                deadline
                if next_checkpoint is None
                else min(deadline, next_checkpoint)
            )
            event = self._event_waiter.wait(events, wait_deadline - observed)
            if event is not None:
                if type(event) is _ActivityEvent:
                    if accept_activity(event):
                        continue
                    return self._stop(
                        operation,
                        sink=sink,
                        phase=phase,
                        started_monotonic=started,
                        stopped_monotonic=event.observation.observed_monotonic,
                        deadline_monotonic=deadline,
                        control_timeout_seconds=control_timeout,
                        evidence_id=stop_lifecycle_evidence_id,
                        trusted_progress_events=tuple(accepted_progress),
                        activity_observations=tuple(accepted_activity),
                    )
                if type(event) not in (_CompletedEvent, _FailedEvent):
                    raise RuntimeError("operation queue contained an unknown event")
                if event.observed_monotonic < deadline:
                    sink.close()
                    if type(event) is _FailedEvent:
                        return LearningOperationFailed(
                            phase=phase,
                            clock_domain_id=self._clock_domain_id,
                            started_monotonic=started,
                            failed_monotonic=event.observed_monotonic,
                            deadline_monotonic=deadline,
                            trusted_progress_events=tuple(accepted_progress),
                            activity_observations=tuple(accepted_activity),
                        )
                    return LearningOperationCompleted(
                        phase=phase,
                        value=event.value,
                        clock_domain_id=self._clock_domain_id,
                        started_monotonic=started,
                        completed_monotonic=event.observed_monotonic,
                        deadline_monotonic=deadline,
                        trusted_progress_events=tuple(accepted_progress),
                        activity_observations=tuple(accepted_activity),
                    )
                return self._stop(
                    operation,
                    sink=sink,
                    phase=phase,
                    started_monotonic=started,
                    stopped_monotonic=event.observed_monotonic,
                    deadline_monotonic=deadline,
                    control_timeout_seconds=control_timeout,
                    evidence_id=stop_lifecycle_evidence_id,
                    trusted_progress_events=tuple(accepted_progress),
                    activity_observations=tuple(accepted_activity),
                )

    def _stop(
        self,
        operation: LearningCancellableOperation[ResultT],
        *,
        sink: LearningOperationEventSink[ResultT],
        phase: LearningOperationPhase,
        started_monotonic: float,
        stopped_monotonic: float,
        deadline_monotonic: float,
        control_timeout_seconds: float,
        evidence_id: str,
        trusted_progress_events: tuple[TrustedProgressEvent, ...],
        activity_observations: tuple[DiagnosticActivityObservation, ...],
    ) -> LearningOperationStopped | LearningOperationStopBlocked:
        sink.close()
        aggregate_start = stopped_monotonic
        aggregate_deadline = aggregate_start + (
            len(LearningOperationControlStep) * control_timeout_seconds
        )
        starters = (
            (LearningOperationControlStep.CANCEL, operation.begin_cancel),
            (LearningOperationControlStep.STOP, operation.begin_stop),
            (LearningOperationControlStep.REAP, operation.begin_reap),
            (LearningOperationControlStep.DRAIN, operation.begin_drain),
        )
        evidence: list[LearningOperationControlStepEvidence] = []
        for step, starter in starters:
            evidence.append(
                self._run_control(
                    step,
                    starter,
                    timeout_seconds=control_timeout_seconds,
                    not_before=(
                        aggregate_start
                        if not evidence
                        else evidence[-1].ended_monotonic
                    ),
                )
            )
        lifecycle = LearningOperationStopLifecycleEvidence(
            evidence_id=evidence_id,
            phase=phase,
            steps=tuple(evidence),
            aggregate_started_monotonic=aggregate_start,
            aggregate_deadline_monotonic=aggregate_deadline,
        )
        result_type = (
            LearningOperationStopped
            if lifecycle.completed
            else LearningOperationStopBlocked
        )
        return result_type(
            phase=phase,
            clock_domain_id=self._clock_domain_id,
            started_monotonic=started_monotonic,
            stopped_monotonic=stopped_monotonic,
            deadline_monotonic=deadline_monotonic,
            lifecycle=lifecycle,
            trusted_progress_events=trusted_progress_events,
            activity_observations=activity_observations,
        )

    def _run_control(
        self,
        step: LearningOperationControlStep,
        starter: Callable[[], LearningOperationControl],
        *,
        timeout_seconds: float,
        not_before: float,
    ) -> LearningOperationControlStepEvidence:
        observed_start = _finite("control started_monotonic", self._clock())
        started = max(observed_start, not_before)
        deadline = started + timeout_seconds
        finished = Event()
        outcome: list[object] = []

        def invoke() -> None:
            previous_signal_mask: set[signal.Signals] | None = None
            try:
                previous_signal_mask = signal.pthread_sigmask(
                    signal.SIG_BLOCK,
                    {signal.SIGALRM},
                )
                outcome.append(starter().wait(timeout_seconds))
            except BaseException:
                outcome.clear()
                outcome.append(_ControlFailed())
            finally:
                if previous_signal_mask is not None:
                    try:
                        signal.pthread_sigmask(
                            signal.SIG_SETMASK,
                            previous_signal_mask,
                        )
                    except BaseException:
                        outcome.clear()
                        outcome.append(_ControlFailed())
                finished.set()

        Thread(
            target=invoke,
            name=f"learning-{step.value}-control",
            daemon=True,
        ).start()
        completed = finished.wait(timeout_seconds)
        ended = max(started, _finite("control ended_monotonic", self._clock()))
        if not completed or ended >= deadline:
            status = LearningOperationControlStepStatus.DEADLINE_EXCEEDED
            ended = max(ended, deadline)
        elif len(outcome) != 1 or type(outcome[0]) is _ControlFailed:
            status = LearningOperationControlStepStatus.OPERATION_FAILED
        elif (
            type(outcome[0]) is not LearningOperationControlCompletion
            or outcome[0].step is not step
        ):
            status = LearningOperationControlStepStatus.COMPLETION_UNPROVEN
        else:
            status = LearningOperationControlStepStatus.COMPLETED
        return LearningOperationControlStepEvidence(
            step=step,
            status=status,
            started_monotonic=started,
            deadline_monotonic=deadline,
            ended_monotonic=ended,
        )
