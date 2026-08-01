"""Cancellable supervision for one learning diagnostic Agent phase.

The Agent handle starts work asynchronously and publishes only harness-owned
events.  This module owns both diagnostic deadlines and the stop lifecycle, so
a synchronous provider call that never returns cannot hold the scheduler
hostage.  Candidate payloads stay opaque to avoid coupling this execution seam
to the experiment evidence model.
"""

from __future__ import annotations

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
from agent_memory_lab.models.memory import validate_stable_identifier

CandidateT = TypeVar("CandidateT")
LEARNING_DIAGNOSTIC_CLOCK_DOMAIN_ID = "learning-diagnostic-supervisor-monotonic"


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
                raise ValueError(
                    "completed control step must precede the aggregate close deadline"
                )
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

    def __post_init__(self) -> None:
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        started = _require_finite("started_monotonic", self.started_monotonic)
        completed = _require_finite("completed_monotonic", self.completed_monotonic)
        absolute = _require_finite(
            "absolute_deadline_monotonic", self.absolute_deadline_monotonic
        )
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


@dataclass(frozen=True)
class DiagnosticStopped:
    """The deadline fired and the Agent was fully revoked, stopped, and drained."""

    stop_evidence: AgentPhaseStopEvidence
    lifecycle: DiagnosticStopLifecycleEvidence

    def __post_init__(self) -> None:
        if type(self.stop_evidence) is not AgentPhaseStopEvidence:
            raise ValueError("stop_evidence must be exact AgentPhaseStopEvidence")
        if type(self.lifecycle) is not DiagnosticStopLifecycleEvidence:
            raise ValueError("lifecycle must be exact DiagnosticStopLifecycleEvidence")
        if not self.lifecycle.completed:
            raise ValueError("DiagnosticStopped requires a completed stop lifecycle")


@dataclass(frozen=True)
class DiagnosticStopBlocked:
    """A deadline fired, but at least one cleanup operation is unproven."""

    stop_evidence: AgentPhaseStopEvidence
    lifecycle: DiagnosticStopLifecycleEvidence

    def __post_init__(self) -> None:
        if type(self.stop_evidence) is not AgentPhaseStopEvidence:
            raise ValueError("stop_evidence must be exact AgentPhaseStopEvidence")
        if type(self.lifecycle) is not DiagnosticStopLifecycleEvidence:
            raise ValueError("lifecycle must be exact DiagnosticStopLifecycleEvidence")
        if self.lifecycle.completed:
            raise ValueError("DiagnosticStopBlocked requires an unproven lifecycle step")


DiagnosticSupervisionResult: TypeAlias = (
    CandidateCompleted[CandidateT] | DiagnosticStopped | DiagnosticStopBlocked
)


@dataclass(frozen=True)
class _CandidateEvent(Generic[CandidateT]):
    candidate: CandidateT
    observed_monotonic: float


@dataclass(frozen=True)
class _ProgressEvent:
    event: TrustedProgressEvent


_SupervisorEvent: TypeAlias = _CandidateEvent[object] | _ProgressEvent


class DiagnosticEventSink(Generic[CandidateT]):
    """Thread-safe, timestamping ingress exposed to the asynchronous handle.

    There is intentionally no stdout, log-volume, text, or heartbeat method.
    Such signals cannot enter the trusted liveness queue and therefore cannot
    extend the inactivity deadline.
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

    def candidate_completed(self, candidate: CandidateT) -> bool:
        """Queue an opaque candidate; final acceptance belongs to the supervisor."""

        with self._lock:
            if self._closed:
                return False
            observed = self._observe_clock()
            self._events.put(_CandidateEvent(candidate, observed))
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

    def start_async(self, events: DiagnosticEventSink[CandidateT]) -> None: ...

    def begin_revoke(self) -> DiagnosticControlOperation: ...

    def begin_stop(self) -> DiagnosticControlOperation: ...

    def begin_reap(self) -> DiagnosticControlOperation: ...

    def begin_drain(self) -> DiagnosticControlOperation: ...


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
    ) -> _SupervisorEvent | None: ...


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
    ) -> DiagnosticSupervisionResult[CandidateT]:
        """Run until an admissible candidate or a fully attempted stop lifecycle."""

        control_timeout = _require_positive_seconds(
            "control_operation_timeout_seconds", control_operation_timeout_seconds
        )
        validate_stable_identifier(
            "stop_lifecycle_evidence_id",
            stop_lifecycle_evidence_id,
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

        while True:
            observed_now = _require_finite("now_monotonic", self._clock())
            stop = liveness.stop_evidence(now_monotonic=observed_now)
            if stop is not None:
                raced = self._resolve_deadline_race(
                    queue,
                    sink=sink,
                    liveness=liveness,
                    accepted_progress=accepted_progress,
                    started_monotonic=started,
                )
                if type(raced) is CandidateCompleted:
                    return raced
                if raced is None:
                    continue
                return self._stop(
                    handle,
                    sink=sink,
                    stop_evidence=raced,
                    control_operation_timeout_seconds=control_timeout,
                    stop_lifecycle_evidence_id=stop_lifecycle_evidence_id,
                )
            next_deadline = min(
                liveness.absolute_deadline_monotonic,
                liveness.inactivity_deadline_monotonic,
            )
            event = self._event_waiter.wait(queue, next_deadline - observed_now)
            if event is None:
                continue
            event_time = (
                event.event.observed_monotonic
                if type(event) is _ProgressEvent
                else event.observed_monotonic
            )
            stop = liveness.stop_evidence(now_monotonic=event_time)
            if stop is not None:
                return self._stop(
                    handle,
                    sink=sink,
                    stop_evidence=stop,
                    control_operation_timeout_seconds=control_timeout,
                    stop_lifecycle_evidence_id=stop_lifecycle_evidence_id,
                )
            if type(event) is _ProgressEvent:
                liveness.observe(event.event)
                accepted_progress.append(event.event)
                continue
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
            )

    def _resolve_deadline_race(
        self,
        events: Queue[_SupervisorEvent],
        *,
        sink: DiagnosticEventSink[CandidateT],
        liveness: AgentPhaseLivenessController,
        accepted_progress: list[TrustedProgressEvent],
        started_monotonic: float,
    ) -> CandidateCompleted[CandidateT] | AgentPhaseStopEvidence | None:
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
        control_operation_timeout_seconds: float,
        stop_lifecycle_evidence_id: str,
    ) -> DiagnosticStopped | DiagnosticStopBlocked:
        sink.close()
        observed_close_start = _require_finite(
            "aggregate close started_monotonic",
            self._clock(),
        )
        close_clock_rolled_back = (
            observed_close_start < stop_evidence.stopped_monotonic
        )
        aggregate_close_start = max(
            observed_close_start,
            stop_evidence.stopped_monotonic,
        )
        aggregate_close_deadline = (
            aggregate_close_start + (4 * control_operation_timeout_seconds)
        )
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
                    step_evidence[-1].ended_monotonic
                    if step_evidence
                    else aggregate_close_start
                ),
                aggregate_deadline_monotonic=aggregate_close_deadline,
                aggregate_clock_unproven=(
                    close_clock_rolled_back and not step_evidence
                ),
            )
            step_evidence.append(evidence)
        lifecycle = DiagnosticStopLifecycleEvidence(
            tuple(step_evidence),
            stop_lifecycle_evidence_id,
            aggregate_started_monotonic=aggregate_close_start,
            aggregate_deadline_monotonic=aggregate_close_deadline,
        )
        if lifecycle.completed:
            return DiagnosticStopped(stop_evidence=stop_evidence, lifecycle=lifecycle)
        return DiagnosticStopBlocked(stop_evidence=stop_evidence, lifecycle=lifecycle)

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
        started = (
            observed_start
            if prior_end is None
            else max(observed_start, prior_end)
        )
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

        def invoke_and_wait() -> None:
            try:
                operation = start_operation()
                outcome.append(operation.wait(bounded_wait_seconds))
            except BaseException:
                outcome.append(_ControlOperationFailed())
            finally:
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
            started >= aggregate_deadline_monotonic
            or observed_end >= aggregate_deadline_monotonic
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
        elif (
            type(outcome[0]) is not DiagnosticControlCompletion
            or outcome[0].step is not step
        ):
            status = DiagnosticControlStepStatus.COMPLETION_UNPROVEN
        else:
            status = DiagnosticControlStepStatus.COMPLETED
        return DiagnosticControlStepEvidence(
            step=step,
            status=status,
            started_monotonic=started,
            deadline_monotonic=deadline,
            ended_monotonic=ended,
        )


@dataclass(frozen=True)
class _ControlOperationFailed:
    pass
