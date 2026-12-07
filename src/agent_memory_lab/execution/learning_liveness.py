"""Trusted control-plane liveness for learning diagnostic Agent phases."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isfinite

from agent_memory_lab.models.learning_validation import require_positive_integer


def _require_finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


class TrustedProgressKind(str, Enum):
    """Events emitted by harness-owned control planes, never candidate streams."""

    MODEL_RESPONSE_COMPLETED = "model_response_completed"
    AUTHORITATIVE_TOOL_ACTION_COMPLETED = "authoritative_tool_action_completed"
    AGENT_SESSION_TOOL_COMPLETED = "agent_session_tool_completed"
    AGENT_PROCESS_COMPLETED = "agent_process_completed"


class AgentPhaseStopReason(str, Enum):
    ABSOLUTE_TIMEOUT = "absolute_timeout"
    NO_PROGRESS_TIMEOUT = "no_progress_timeout"


@dataclass(frozen=True)
class TrustedProgressEvent:
    sequence_number: int
    observed_monotonic: float
    kind: TrustedProgressKind

    def __post_init__(self) -> None:
        require_positive_integer("sequence_number", self.sequence_number)
        _require_finite("observed_monotonic", self.observed_monotonic)
        if type(self.kind) is not TrustedProgressKind:
            raise ValueError("kind must be a TrustedProgressKind")


@dataclass(frozen=True)
class AgentPhaseStopEvidence:
    reason: AgentPhaseStopReason
    started_monotonic: float
    stopped_monotonic: float
    absolute_timeout_seconds: int
    no_progress_timeout_seconds: int
    absolute_deadline_monotonic: float
    inactivity_deadline_monotonic: float
    last_trusted_progress_sequence_number: int | None
    last_trusted_progress_monotonic: float
    last_trusted_progress_kind: TrustedProgressKind | None

    def __post_init__(self) -> None:
        if type(self.reason) is not AgentPhaseStopReason:
            raise ValueError("reason must be an AgentPhaseStopReason")
        for name in (
            "started_monotonic",
            "stopped_monotonic",
            "absolute_deadline_monotonic",
            "inactivity_deadline_monotonic",
            "last_trusted_progress_monotonic",
        ):
            _require_finite(name, getattr(self, name))
        require_positive_integer(
            "absolute_timeout_seconds",
            self.absolute_timeout_seconds,
        )
        require_positive_integer(
            "no_progress_timeout_seconds",
            self.no_progress_timeout_seconds,
        )
        if self.no_progress_timeout_seconds > self.absolute_timeout_seconds:
            raise ValueError("no-progress timeout cannot exceed absolute timeout")
        if self.stopped_monotonic < self.started_monotonic:
            raise ValueError("stop cannot precede phase start")
        if self.absolute_deadline_monotonic != (
            self.started_monotonic + self.absolute_timeout_seconds
        ):
            raise ValueError("absolute deadline drifted from the phase policy")
        if self.inactivity_deadline_monotonic != (
            self.last_trusted_progress_monotonic
            + self.no_progress_timeout_seconds
        ):
            raise ValueError("inactivity deadline drifted from trusted progress")
        if not (
            self.started_monotonic
            <= self.last_trusted_progress_monotonic
            <= self.stopped_monotonic
        ):
            raise ValueError("trusted progress must fall within the stopped phase")
        absolute_reached = self.stopped_monotonic >= self.absolute_deadline_monotonic
        inactivity_reached = (
            self.stopped_monotonic >= self.inactivity_deadline_monotonic
        )
        if not (absolute_reached or inactivity_reached):
            raise ValueError("stop evidence precedes both diagnostic deadlines")
        expected_reason = (
            AgentPhaseStopReason.ABSOLUTE_TIMEOUT
            if absolute_reached
            and self.absolute_deadline_monotonic
            <= self.inactivity_deadline_monotonic
            else AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
        )
        if self.reason is not expected_reason:
            raise ValueError("stop reason drifted from the earliest reached deadline")
        if self.last_trusted_progress_sequence_number is None:
            if self.last_trusted_progress_kind is not None:
                raise ValueError("missing progress sequence cannot name a progress kind")
            if self.last_trusted_progress_monotonic != self.started_monotonic:
                raise ValueError("missing progress sequence cannot advance liveness")
        else:
            require_positive_integer(
                "last_trusted_progress_sequence_number",
                self.last_trusted_progress_sequence_number,
            )
            if type(self.last_trusted_progress_kind) is not TrustedProgressKind:
                raise ValueError("observed progress requires a TrustedProgressKind")


def validate_trusted_progress_completion(
    events: tuple[TrustedProgressEvent, ...],
    *,
    started_monotonic: float,
    completed_monotonic: float,
    absolute_deadline_monotonic: float,
    no_progress_timeout_seconds: float,
    expected_inactivity_deadline_monotonic: float | None = None,
) -> float:
    """Replay the exact progress chain that made a candidate admissible."""

    started = _require_finite("started_monotonic", started_monotonic)
    completed = _require_finite("completed_monotonic", completed_monotonic)
    absolute_deadline = _require_finite(
        "absolute_deadline_monotonic",
        absolute_deadline_monotonic,
    )
    no_progress_timeout = _require_finite(
        "no_progress_timeout_seconds",
        no_progress_timeout_seconds,
    )
    if no_progress_timeout <= 0:
        raise ValueError("no-progress timeout must be positive")
    if absolute_deadline <= started:
        raise ValueError("absolute deadline must follow candidate start")
    if completed < started:
        raise ValueError("candidate completion cannot precede candidate start")
    if type(events) is not tuple or any(
        type(event) is not TrustedProgressEvent for event in events
    ):
        raise ValueError("trusted progress must contain exact TrustedProgressEvent values")

    last_progress = started
    inactivity_deadline = started + no_progress_timeout
    for expected_sequence, event in enumerate(events, start=1):
        event.__post_init__()
        if event.sequence_number != expected_sequence:
            raise ValueError("trusted progress sequence must be consecutive")
        observed = event.observed_monotonic
        if observed < last_progress:
            raise ValueError("trusted progress monotonic time moved backwards")
        if observed > completed:
            raise ValueError("trusted progress cannot follow candidate completion")
        if observed >= absolute_deadline:
            raise ValueError("trusted progress arrived at or after the absolute deadline")
        if observed >= inactivity_deadline:
            raise ValueError(
                "trusted progress arrived at or after the inactivity deadline"
            )
        last_progress = observed
        inactivity_deadline = observed + no_progress_timeout

    if completed >= min(absolute_deadline, inactivity_deadline):
        raise ValueError("candidate completion must precede both diagnostic deadlines")
    if expected_inactivity_deadline_monotonic is not None:
        expected_inactivity_deadline = _require_finite(
            "expected_inactivity_deadline_monotonic",
            expected_inactivity_deadline_monotonic,
        )
        if inactivity_deadline != expected_inactivity_deadline:
            raise ValueError("candidate inactivity deadline drifted from trusted progress")
    return inactivity_deadline


class AgentPhaseLivenessController:
    """Reset inactivity only from strictly sequenced harness-owned events."""

    def __init__(
        self,
        *,
        started_monotonic: float,
        absolute_timeout_seconds: int,
        no_progress_timeout_seconds: int,
    ) -> None:
        self._started = _require_finite("started_monotonic", started_monotonic)
        self._absolute_timeout = require_positive_integer(
            "absolute_timeout_seconds",
            absolute_timeout_seconds,
        )
        self._no_progress_timeout = require_positive_integer(
            "no_progress_timeout_seconds",
            no_progress_timeout_seconds,
        )
        if self._no_progress_timeout > self._absolute_timeout:
            raise ValueError("no-progress timeout cannot exceed absolute timeout")
        self._last_sequence: int | None = None
        self._last_progress = self._started
        self._last_kind: TrustedProgressKind | None = None

    @property
    def absolute_deadline_monotonic(self) -> float:
        return self._started + self._absolute_timeout

    @property
    def inactivity_deadline_monotonic(self) -> float:
        return self._last_progress + self._no_progress_timeout

    def observe(self, event: TrustedProgressEvent) -> None:
        if type(event) is not TrustedProgressEvent:
            raise ValueError("progress must be exact TrustedProgressEvent")
        expected_sequence = 1 if self._last_sequence is None else self._last_sequence + 1
        if event.sequence_number != expected_sequence:
            raise ValueError("trusted progress sequence is not consecutive")
        if event.observed_monotonic < self._last_progress:
            raise ValueError("trusted progress monotonic time moved backwards")
        if event.observed_monotonic >= self.absolute_deadline_monotonic:
            raise ValueError("trusted progress arrived after the absolute deadline")
        if event.observed_monotonic >= self.inactivity_deadline_monotonic:
            raise ValueError("trusted progress arrived after the inactivity deadline")
        self._last_sequence = event.sequence_number
        self._last_progress = event.observed_monotonic
        self._last_kind = event.kind

    def stop_evidence(self, *, now_monotonic: float) -> AgentPhaseStopEvidence | None:
        now = _require_finite("now_monotonic", now_monotonic)
        if now < self._started:
            raise ValueError("liveness observation cannot precede phase start")
        if now < self._last_progress:
            raise ValueError("liveness observation cannot precede last trusted progress")
        absolute_reached = now >= self.absolute_deadline_monotonic
        inactivity_reached = now >= self.inactivity_deadline_monotonic
        if not (absolute_reached or inactivity_reached):
            return None
        reason = (
            AgentPhaseStopReason.ABSOLUTE_TIMEOUT
            if absolute_reached
            and self.absolute_deadline_monotonic <= self.inactivity_deadline_monotonic
            else AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
        )
        return AgentPhaseStopEvidence(
            reason=reason,
            started_monotonic=self._started,
            stopped_monotonic=now,
            absolute_timeout_seconds=self._absolute_timeout,
            no_progress_timeout_seconds=self._no_progress_timeout,
            absolute_deadline_monotonic=self.absolute_deadline_monotonic,
            inactivity_deadline_monotonic=self.inactivity_deadline_monotonic,
            last_trusted_progress_sequence_number=self._last_sequence,
            last_trusted_progress_monotonic=self._last_progress,
            last_trusted_progress_kind=self._last_kind,
        )
