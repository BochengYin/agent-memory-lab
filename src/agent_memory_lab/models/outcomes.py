"""Raw/effective outcomes, dispositions, aborts, incidents, and reducers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TypeAlias


class MechanismFailurePhase(str, Enum):
    SETUP = "setup"
    RUNTIME = "runtime"
    FINALIZATION = "finalization"
    CLEANUP = "cleanup"


class IncidentActor(str, Enum):
    CANDIDATE = "candidate"
    MECHANISM = "mechanism"
    INFRASTRUCTURE = "infrastructure"
    BENCHMARK = "benchmark"
    EXPERIMENT = "experiment"
    UNKNOWN = "unknown"


ProtocolActor = IncidentActor


class IncidentKind(str, Enum):
    PROTOCOL = "protocol"
    INFRASTRUCTURE = "infrastructure"
    BENCHMARK = "benchmark"
    CONTAMINATION = "contamination"


class BenchmarkRunDisposition(str, Enum):
    SCORED = "Scored"
    INFRASTRUCTURE_INVALID = "InfrastructureInvalid"
    BENCHMARK_INVALID = "BenchmarkInvalid"
    EXPERIMENT_CONTAMINATED = "ExperimentContaminated"


class RunPhase(str, Enum):
    PRE_RUN = "pre_run"
    WORKSPACE_PREPARE = "workspace_prepare"
    PRE_SETUP_EVALUATION = "pre_setup_evaluation"
    MEMORY_SETUP = "memory_setup"
    TASK_ENTRY_EVALUATION = "task_entry_evaluation"
    AGENT = "agent"
    EVALUATION = "evaluation"
    FINALIZATION = "finalization"
    MEMORY_CLEANUP = "memory_cleanup"
    ENVIRONMENT_CLOSE = "environment_close"


class RunPartialState(str, Enum):
    NOT_STARTED = "not_started"
    WORKSPACE_PREPARED = "workspace_prepared"
    POSITION_REACHED = "position_reached"
    SETUP_PARTIAL = "setup_partial"
    AGENT_PARTIAL = "agent_partial"
    FINALIZATION_PARTIAL = "finalization_partial"


@dataclass(frozen=True)
class Completed:
    pass


@dataclass(frozen=True)
class Exhausted:
    max_attempts: int

    def __post_init__(self) -> None:
        _positive_position("max_attempts", self.max_attempts)


@dataclass(frozen=True)
class MechanismFailed:
    phase: MechanismFailurePhase

    def __post_init__(self) -> None:
        if type(self.phase) is not MechanismFailurePhase:
            raise TypeError("phase must be a MechanismFailurePhase")


@dataclass(frozen=True)
class ProtocolFailed:
    actor: ProtocolActor
    reason: str

    def __post_init__(self) -> None:
        if type(self.actor) is not IncidentActor or self.actor not in {
            ProtocolActor.CANDIDATE,
            ProtocolActor.MECHANISM,
            ProtocolActor.UNKNOWN,
        }:
            raise ValueError("ProtocolFailed actor must be candidate, mechanism, or unknown")
        if type(self.reason) is not str or not self.reason:
            raise ValueError("ProtocolFailed reason must be a non-empty string")


@dataclass(frozen=True)
class NotReached:
    pass


CodingTaskOutcome: TypeAlias = Completed | Exhausted | MechanismFailed | ProtocolFailed | NotReached
EffectiveCodingTaskOutcome: TypeAlias = CodingTaskOutcome
TerminalCodingTaskFailure: TypeAlias = Exhausted | MechanismFailed | ProtocolFailed

_CODING_TASK_OUTCOME_TYPES = (Completed, Exhausted, MechanismFailed, ProtocolFailed, NotReached)
_TERMINAL_CODING_TASK_FAILURE_TYPES = (Exhausted, MechanismFailed, ProtocolFailed)


@dataclass(frozen=True)
class TerminalCodingTaskFailureEvent:
    event_id: str
    sequence_number: int
    failure: TerminalCodingTaskFailure

    def __post_init__(self) -> None:
        _require_nonempty_string("event_id", self.event_id)
        _positive_position("sequence_number", self.sequence_number)
        if type(self.failure) not in _TERMINAL_CODING_TASK_FAILURE_TYPES:
            raise TypeError("terminal failure events cannot contain ordinary Attempt failures")


@dataclass(frozen=True)
class TerminalOutcomeReduction:
    outcome: CodingTaskOutcome
    primary_failure_event_id: str | None
    first_green_attempt: int | None


@dataclass(frozen=True)
class CodingTaskResult:
    task_position: int
    first_green_attempt: int | None
    outcome: CodingTaskOutcome
    primary_failure_event_id: str | None = None

    def __post_init__(self) -> None:
        _positive_position("task_position", self.task_position)
        if self.first_green_attempt is not None:
            _positive_position("first_green_attempt", self.first_green_attempt)
        if type(self.outcome) not in _CODING_TASK_OUTCOME_TYPES:
            raise TypeError("outcome must be a canonical CodingTaskOutcome")
        if self.primary_failure_event_id is not None:
            _require_nonempty_string("primary_failure_event_id", self.primary_failure_event_id)
        if type(self.outcome) is Completed and self.first_green_attempt is None:
            raise ValueError("Completed requires first_green_attempt")
        if type(self.outcome) is NotReached and self.first_green_attempt is not None:
            raise ValueError("NotReached cannot have first_green_attempt")
        if type(self.outcome) in _TERMINAL_CODING_TASK_FAILURE_TYPES:
            if self.primary_failure_event_id is None:
                raise ValueError("terminal failure outcome requires primary_failure_event_id")
        elif self.primary_failure_event_id is not None:
            raise ValueError("Completed and NotReached cannot have primary_failure_event_id")


@dataclass(frozen=True)
class EffectiveCodingTaskResult:
    task_position: int
    first_green_attempt: int | None
    outcome: EffectiveCodingTaskOutcome

    def __post_init__(self) -> None:
        _positive_position("task_position", self.task_position)
        if self.first_green_attempt is not None:
            _positive_position("first_green_attempt", self.first_green_attempt)
        if type(self.outcome) not in _CODING_TASK_OUTCOME_TYPES:
            raise TypeError("outcome must be a canonical EffectiveCodingTaskOutcome")
        if type(self.outcome) is NotReached and self.first_green_attempt is not None:
            raise ValueError("effective NotReached cannot have first_green_attempt")


@dataclass(frozen=True)
class RunAbort:
    phase: RunPhase
    target_task_position: int | None
    reached_task_position: int | None
    partial_state: RunPartialState
    evidence_integrity: bool

    def __post_init__(self) -> None:
        if type(self.phase) is not RunPhase:
            raise ValueError("phase must be a RunPhase")
        if type(self.partial_state) is not RunPartialState:
            raise ValueError("partial_state must be a RunPartialState")
        if type(self.evidence_integrity) is not bool:
            raise ValueError("evidence_integrity must be a bool")
        for name, position in (
            ("target_task_position", self.target_task_position),
            ("reached_task_position", self.reached_task_position),
        ):
            if position is not None:
                _positive_position(name, position)
        if self.reached_task_position is not None and (
            self.target_task_position != self.reached_task_position
        ):
            raise ValueError("a reached abort must target the reached task position")


@dataclass(frozen=True)
class BenchmarkRunIncident:
    incident_id: str
    kind: IncidentKind
    reason: str
    actor: IncidentActor
    earliest_affected_task_position: int | None
    evidence_integrity: bool

    def __post_init__(self) -> None:
        for name in ("incident_id", "reason"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.kind) is not IncidentKind:
            raise ValueError("kind must be an IncidentKind")
        if type(self.actor) is not IncidentActor:
            raise ValueError("actor must be an IncidentActor")
        if type(self.evidence_integrity) is not bool:
            raise ValueError("evidence_integrity must be a bool")
        if self.earliest_affected_task_position is not None:
            _positive_position(
                "earliest_affected_task_position", self.earliest_affected_task_position
            )


@dataclass(frozen=True)
class CompletedBenchmarkRun:
    pass


@dataclass(frozen=True)
class FailedAt:
    task_position: int
    outcome: CodingTaskOutcome

    def __post_init__(self) -> None:
        _positive_position("task_position", self.task_position)
        if type(self.outcome) not in _TERMINAL_CODING_TASK_FAILURE_TYPES:
            raise ValueError("FailedAt requires a canonical terminal failure outcome")


@dataclass(frozen=True)
class FailedBetweenPositions:
    after_task_position: int
    before_task_position: int
    incident_id: str

    def __post_init__(self) -> None:
        _positive_position("after_task_position", self.after_task_position)
        _positive_position("before_task_position", self.before_task_position)
        if self.before_task_position != self.after_task_position + 1:
            raise ValueError("FailedBetweenPositions positions must be adjacent")
        _require_nonempty_string("incident_id", self.incident_id)


BenchmarkRunOutcome: TypeAlias = CompletedBenchmarkRun | FailedAt | FailedBetweenPositions


@dataclass(frozen=True)
class EffectiveCompletedBenchmarkRun:
    pass


@dataclass(frozen=True)
class EffectiveFailedAt:
    task_position: int
    outcome: EffectiveCodingTaskOutcome

    def __post_init__(self) -> None:
        _positive_position("task_position", self.task_position)
        if type(self.outcome) not in _TERMINAL_CODING_TASK_FAILURE_TYPES:
            raise ValueError("EffectiveFailedAt requires a canonical terminal failure outcome")


EffectiveBenchmarkRunOutcome: TypeAlias = EffectiveCompletedBenchmarkRun | EffectiveFailedAt


def reduce_terminal_coding_task_outcome(
    events: tuple[TerminalCodingTaskFailureEvent, ...],
    *,
    first_green_attempt: int | None,
) -> TerminalOutcomeReduction:
    if first_green_attempt is not None:
        _positive_position("first_green_attempt", first_green_attempt)
    if not events:
        if first_green_attempt is None:
            raise ValueError(
                "a terminal CodingTask requires a failure event or first_green_attempt"
            )
        return TerminalOutcomeReduction(Completed(), None, first_green_attempt)

    precedence = {ProtocolFailed: 3, MechanismFailed: 2, Exhausted: 1}
    primary = min(
        events,
        key=lambda event: (-precedence[type(event.failure)], event.sequence_number),
    )
    return TerminalOutcomeReduction(
        outcome=primary.failure,
        primary_failure_event_id=primary.event_id,
        first_green_attempt=first_green_attempt,
    )


def derive_effective_coding_task_results(
    raw_results: tuple[CodingTaskResult, ...],
    *,
    earliest_affected_task_position: int,
    actor: ProtocolActor,
    reason: str,
) -> tuple[EffectiveCodingTaskResult, ...]:
    _positive_position("earliest_affected_task_position", earliest_affected_task_position)
    positions = tuple(result.task_position for result in raw_results)
    if positions != tuple(range(1, len(raw_results) + 1)):
        raise ValueError("raw CodingTask results must be consecutive and position-ordered")
    if earliest_affected_task_position not in positions:
        raise ValueError("earliest affected task position must exist in raw results")
    effective = []
    for raw in raw_results:
        if raw.task_position < earliest_affected_task_position:
            effective.append(
                EffectiveCodingTaskResult(raw.task_position, raw.first_green_attempt, raw.outcome)
            )
        elif raw.task_position == earliest_affected_task_position:
            effective.append(
                EffectiveCodingTaskResult(
                    raw.task_position,
                    raw.first_green_attempt,
                    ProtocolFailed(actor, reason),
                )
            )
        else:
            effective.append(EffectiveCodingTaskResult(raw.task_position, None, NotReached()))
    return tuple(effective)


def derive_effective_benchmark_run_outcome(
    raw_outcome: BenchmarkRunOutcome,
    incidents: dict[str, BenchmarkRunIncident],
) -> EffectiveBenchmarkRunOutcome:
    if isinstance(raw_outcome, CompletedBenchmarkRun):
        return EffectiveCompletedBenchmarkRun()
    if isinstance(raw_outcome, FailedAt):
        return EffectiveFailedAt(raw_outcome.task_position, raw_outcome.outcome)
    incident = incidents.get(raw_outcome.incident_id)
    if incident is None:
        raise ValueError(f"missing incident: {raw_outcome.incident_id}")
    if incident.kind is not IncidentKind.PROTOCOL:
        raise ValueError("FailedBetweenPositions must reference a protocol incident")
    if incident.earliest_affected_task_position is None:
        raise ValueError("boundary protocol incident must identify earliest affected position")
    return EffectiveFailedAt(
        task_position=incident.earliest_affected_task_position,
        outcome=ProtocolFailed(incident.actor, incident.reason),
    )


def _positive_position(name: str, value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _require_nonempty_string(name: str, value: str) -> None:
    if type(value) is not str or not value:
        raise ValueError(f"{name} must be a non-empty string")
