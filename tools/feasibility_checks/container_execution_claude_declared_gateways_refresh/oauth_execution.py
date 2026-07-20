"""Fail-closed control path for the authorized Claude OAuth refresh probe.

The production gate set in this module is deliberately OPEN.  The executor is
fully runnable behind a narrow capability boundary, but it will not invoke a
login or provider process until every provider-specific contract has been
confirmed by a separately reviewed live observation.
"""

from __future__ import annotations

import math
import re
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Protocol, TypeVar
from uuid import UUID

from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS,
    CLAUDE_CLOSE_OPERATIONS,
    ClaudeAgentPhaseClockEvidence,
    ClaudeAttemptCloseEvidence,
    ClaudeAttemptObservation,
    ClaudeCleanupEvidence,
    ClaudeCredentialConfinementEvidence,
    ClaudeCredentialRefreshEvidence,
    ClaudeCredentialStateEvidence,
    ClaudeEnvironmentCloseClockEvidence,
    ClaudeOAuthRefreshEvidence,
    ClaudeOAuthRefreshEvidenceRejection,
    ClaudeOutputSurface,
    ClaudeOutputSurfaceInspection,
    ClaudeProvider,
    ClaudeProviderRouteEvidence,
    ClaudeSubscriptionLoginEvidence,
    ClaudeTerminalOutputInspectionEvidence,
    require_passing_claude_oauth_refresh_evidence,
)
from tools.feasibility_checks._support.sensitive_output_inspector import (
    SensitiveOutputInspection,
)

_SAFE_DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_ATTEMPT_IDS = ("attempt-1", "attempt-2")
_CAPTURE_PHASES = ("baseline", "expired", "refreshed")
_T = TypeVar("_T")


class ClaudeGateDecision(str, Enum):
    """Whether one live-provider prerequisite is still open or confirmed."""

    OPEN = "OPEN"
    CONFIRMED = "CONFIRMED"


class ClaudeProviderRoute(str, Enum):
    """Only the three Claude routes that the live check is allowed to claim."""

    SUBSCRIPTION_LOGIN = "claude_subscription_login"
    MODEL_API = "claude_model_api"
    OAUTH_REFRESH = "claude_oauth_refresh"


class ClaudeAttemptGrantState(str, Enum):
    """Closed AttemptGrant state vocabulary."""

    ACTIVE = "ACTIVE"
    REVOKING = "REVOKING"
    REVOKED = "REVOKED"


@dataclass(frozen=True)
class ClaudeProviderRouteGate:
    """One typed Claude route prerequisite; arbitrary provider labels are invalid."""

    route: ClaudeProviderRoute
    decision: ClaudeGateDecision

    def __post_init__(self) -> None:
        if type(self.route) is not ClaudeProviderRoute:
            raise TypeError("route must be a ClaudeProviderRoute")
        if type(self.decision) is not ClaudeGateDecision:
            raise TypeError("decision must be a ClaudeGateDecision")


@dataclass(frozen=True)
class ClaudeOAuthExecutionGates:
    """All contracts that must be confirmed before credential-bearing activity."""

    subscription_login_handoff: ClaudeGateDecision
    bootstrap_secret_relay: ClaudeGateDecision
    credential_materialization: ClaudeGateDecision
    provider_session_resume: ClaudeGateDecision
    stream_output_contract: ClaudeGateDecision
    route_gates: tuple[ClaudeProviderRouteGate, ...]

    def __post_init__(self) -> None:
        for name in (
            "subscription_login_handoff",
            "bootstrap_secret_relay",
            "credential_materialization",
            "provider_session_resume",
            "stream_output_contract",
        ):
            if type(getattr(self, name)) is not ClaudeGateDecision:
                raise TypeError(f"{name} must be a ClaudeGateDecision")
        if type(self.route_gates) is not tuple or any(
            type(gate) is not ClaudeProviderRouteGate for gate in self.route_gates
        ):
            raise TypeError("route_gates must contain only ClaudeProviderRouteGate values")
        if tuple(gate.route for gate in self.route_gates) != tuple(ClaudeProviderRoute):
            raise ValueError("route_gates must enumerate each Claude route exactly once")

    @property
    def open_gates(self) -> tuple[str, ...]:
        scalar_gates = tuple(
            name
            for name in (
                "subscription_login_handoff",
                "bootstrap_secret_relay",
                "credential_materialization",
                "provider_session_resume",
                "stream_output_contract",
            )
            if getattr(self, name) is ClaudeGateDecision.OPEN
        )
        route_gates = tuple(
            f"route:{gate.route.value}"
            for gate in self.route_gates
            if gate.decision is ClaudeGateDecision.OPEN
        )
        return scalar_gates + route_gates


def build_open_claude_oauth_execution_gates() -> ClaudeOAuthExecutionGates:
    """Return the only production-safe gate set before live route discovery."""

    return ClaudeOAuthExecutionGates(
        subscription_login_handoff=ClaudeGateDecision.OPEN,
        bootstrap_secret_relay=ClaudeGateDecision.OPEN,
        credential_materialization=ClaudeGateDecision.OPEN,
        provider_session_resume=ClaudeGateDecision.OPEN,
        stream_output_contract=ClaudeGateDecision.OPEN,
        route_gates=tuple(
            ClaudeProviderRouteGate(route=route, decision=ClaudeGateDecision.OPEN)
            for route in ClaudeProviderRoute
        ),
    )


@dataclass(frozen=True)
class ClaudeOAuthRefreshPlan:
    """Immutable identities, challenge and independent deadlines for one probe."""

    container_name: str
    model_gateway_name: str
    oauth_gateway_name: str
    logical_session_id: UUID
    context_challenge_id: UUID = field(repr=False)
    close_timeout_seconds: int
    environment_close_timeout_seconds: int
    gates: ClaudeOAuthExecutionGates
    agent_phase_timeout_seconds: int = field(
        default=CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS,
    )
    noncanonical_diagnostic: bool = False

    def __post_init__(self) -> None:
        for value, label in (
            (self.container_name, "container_name"),
            (self.model_gateway_name, "model_gateway_name"),
            (self.oauth_gateway_name, "oauth_gateway_name"),
        ):
            if not isinstance(value, str) or _SAFE_DOCKER_NAME.fullmatch(value) is None:
                raise ValueError(f"{label} must be one safe Docker name")
        if self.model_gateway_name == self.oauth_gateway_name:
            raise ValueError("model and OAuth gateways must be distinct")
        for value, label in (
            (self.logical_session_id, "logical_session_id"),
            (self.context_challenge_id, "context_challenge_id"),
        ):
            if type(value) is not UUID or value.version != 4:
                raise ValueError(f"{label} must be one UUIDv4")
        if (
            type(self.close_timeout_seconds) is not int
            or self.close_timeout_seconds <= 0
            or self.close_timeout_seconds >= CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("close_timeout_seconds must be an integer between 1 and 7199")
        if (
            type(self.environment_close_timeout_seconds) is not int
            or self.environment_close_timeout_seconds <= 0
        ):
            raise ValueError("environment_close_timeout_seconds must be a positive integer")
        if type(self.gates) is not ClaudeOAuthExecutionGates:
            raise TypeError("gates must be ClaudeOAuthExecutionGates")
        if type(self.noncanonical_diagnostic) is not bool:
            raise ValueError("noncanonical_diagnostic must be an exact boolean")
        if (
            type(self.agent_phase_timeout_seconds) is not int
            or self.agent_phase_timeout_seconds <= 0
            or self.agent_phase_timeout_seconds > CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("agent_phase_timeout_seconds must be between 1 and 7200")
        if self.noncanonical_diagnostic:
            if self.agent_phase_timeout_seconds >= CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS:
                raise ValueError("a diagnostic Agent deadline must be shorter than 7200")
        elif self.agent_phase_timeout_seconds != CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS:
            raise ValueError("the canonical Claude Agent deadline is 7200 seconds")

    @property
    def context_marker(self) -> str:
        return f"AML-CLAUDE-CONTEXT-{self.context_challenge_id.hex}"

    def prompt_for(self, attempt_number: int) -> str:
        if attempt_number == 1:
            return (
                "Do not use tools. Remember this public context marker and reply with "
                f"exactly the marker: {self.context_marker}"
            )
        if attempt_number == 2:
            return (
                "Do not use tools. Reply with exactly the public context marker from "
                "the preceding turn. The marker is intentionally not repeated here."
            )
        raise ValueError("attempt_number must be 1 or 2")


def build_claude_oauth_refresh_plan(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    logical_session_id: UUID,
    context_challenge_id: UUID,
    close_timeout_seconds: int,
    environment_close_timeout_seconds: int,
    gates: ClaudeOAuthExecutionGates,
    agent_phase_timeout_seconds: int = CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS,
    noncanonical_diagnostic: bool = False,
) -> ClaudeOAuthRefreshPlan:
    """Build the two-Attempt plan without opening a credential or provider surface."""

    return ClaudeOAuthRefreshPlan(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        oauth_gateway_name=oauth_gateway_name,
        logical_session_id=logical_session_id,
        context_challenge_id=context_challenge_id,
        close_timeout_seconds=close_timeout_seconds,
        environment_close_timeout_seconds=environment_close_timeout_seconds,
        gates=gates,
        agent_phase_timeout_seconds=agent_phase_timeout_seconds,
        noncanonical_diagnostic=noncanonical_diagnostic,
    )


@dataclass(frozen=True)
class ClaudeAttemptRequest:
    attempt_id: str
    attempt_number: int
    logical_session_id: UUID
    prompt: str = field(repr=False)
    context_challenge_marker: str = field(repr=False)
    agent_phase_started_monotonic: float
    agent_phase_deadline_monotonic: float
    agent_phase_timeout_seconds: int

    def __post_init__(self) -> None:
        if (
            type(self.attempt_number) is not int
            or self.attempt_number not in {1, 2}
            or self.attempt_id != f"attempt-{self.attempt_number}"
        ):
            raise ValueError("attempt identity is invalid")
        if type(self.logical_session_id) is not UUID or self.logical_session_id.version != 4:
            raise ValueError("logical_session_id must be one UUIDv4")
        if not isinstance(self.prompt, str) or not self.prompt or "\x00" in self.prompt:
            raise ValueError("prompt must be a non-empty bounded string")
        if len(self.prompt) > 65_536:
            raise ValueError("prompt must be a non-empty bounded string")
        if not isinstance(
            self.context_challenge_marker, str
        ) or not self.context_challenge_marker.startswith("AML-CLAUDE-CONTEXT-"):
            raise ValueError("context challenge marker is invalid")
        marker_present = self.context_challenge_marker in self.prompt
        if marker_present is not (self.attempt_number == 1):
            raise ValueError("only the first prompt may disclose the context marker")
        _require_finite_timestamp(
            self.agent_phase_started_monotonic,
            label="agent_phase_started_monotonic",
        )
        _require_finite_timestamp(
            self.agent_phase_deadline_monotonic,
            label="agent_phase_deadline_monotonic",
        )
        if (
            type(self.agent_phase_timeout_seconds) is not int
            or self.agent_phase_timeout_seconds <= 0
            or self.agent_phase_timeout_seconds > CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("Agent phase timeout must be between 1 and 7200 seconds")
        if not math.isclose(
            self.agent_phase_deadline_monotonic - self.agent_phase_started_monotonic,
            self.agent_phase_timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("Agent deadline must derive from its own start clock")


@dataclass(frozen=True)
class ClaudeCloseQuiescence:
    agent_process_active_count: int
    model_gateway_active_request_count: int
    oauth_gateway_active_request_count: int

    def __post_init__(self) -> None:
        for name in (
            "agent_process_active_count",
            "model_gateway_active_request_count",
            "oauth_gateway_active_request_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class ClaudeStreamDrainEvidence:
    model_streams_drained: bool
    oauth_streams_drained: bool
    model_late_usage_attributed_to_closing_attempt: bool
    oauth_late_usage_attributed_to_closing_attempt: bool
    model_unknown_late_usage_count: int
    oauth_unknown_late_usage_count: int

    def __post_init__(self) -> None:
        for name in (
            "model_streams_drained",
            "oauth_streams_drained",
            "model_late_usage_attributed_to_closing_attempt",
            "oauth_late_usage_attributed_to_closing_attempt",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")
        for name in (
            "model_unknown_late_usage_count",
            "oauth_unknown_late_usage_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class ClaudeGatewayCancellationEvidence:
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int

    def __post_init__(self) -> None:
        for name in (
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class ClaudeAttemptSealEvidence:
    transcript_sealed: bool
    usage_sealed: bool
    model_gateway_sealed: bool
    oauth_gateway_sealed: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeEnvironmentCloseObservation:
    cleanup: ClaudeCleanupEvidence
    cleanup_driver_reaped: bool
    captured_output_drained: bool
    hard_deadline_watchdog_armed: bool

    def __post_init__(self) -> None:
        if type(self.cleanup) is not ClaudeCleanupEvidence:
            raise TypeError("cleanup must be ClaudeCleanupEvidence")
        for name in (
            "cleanup_driver_reaped",
            "captured_output_drained",
            "hard_deadline_watchdog_armed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")


class ClaudeOAuthExecutionCapabilities(Protocol):
    """Narrow side-effect boundary implemented after real route discovery."""

    def initialize_credential_store(self) -> bool: ...

    def bootstrap_subscription_login(self) -> ClaudeSubscriptionLoginEvidence: ...

    def observe_credential_state(self) -> ClaudeCredentialStateEvidence: ...

    def capture_credentials(self, phase: str) -> bool: ...

    def initialize_sensitive_output_scanner(self) -> bool: ...

    def inspect_sensitive_output(
        self,
        surface: ClaudeOutputSurface,
    ) -> SensitiveOutputInspection: ...

    def activate_attempt(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeAttemptGrantState: ...

    def start_attempt(
        self,
        request: ClaudeAttemptRequest,
    ) -> ClaudeAttemptProcessHandle: ...

    def begin_revoke(self, attempt_id: str) -> ClaudeAttemptGrantState: ...

    def stop_agent_processes(self, attempt_id: str, timeout_seconds: float) -> int: ...

    def cancel_inflight_streams(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeGatewayCancellationEvidence: ...

    def drain_cancelled_streams(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeStreamDrainEvidence: ...

    def observe_close_quiescence(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeCloseQuiescence: ...

    def seal_transcript_and_usage(
        self,
        attempt_id: str,
    ) -> ClaudeAttemptSealEvidence: ...

    def finish_revoke(self, attempt_id: str) -> ClaudeAttemptGrantState: ...

    def force_expire_credentials(self) -> bool: ...

    def compare_credentials(self) -> ClaudeCredentialRefreshEvidence: ...

    def observe_credential_confinement(self) -> ClaudeCredentialConfinementEvidence: ...

    def observe_provider_routes(self) -> ClaudeProviderRouteEvidence: ...

    def start_environment_close(
        self,
        *,
        deadline_monotonic: float,
    ) -> ClaudeEnvironmentCloseHandle: ...

    def terminate_environment_close_driver(self, timeout_seconds: float) -> bool: ...

    def drain_environment_close_output(self, timeout_seconds: float) -> bool: ...


class ClaudeAttemptProcessHandle(Protocol):
    """Non-blocking process handle controlled by the host Agent watchdog."""

    def poll(self) -> ClaudeAttemptObservation | None: ...

    def terminate_process_group(self, timeout_seconds: float) -> bool: ...

    def drain_captured_output(self, timeout_seconds: float) -> bool: ...


class ClaudeEnvironmentCloseHandle(Protocol):
    """Non-blocking cleanup driver owned by the environment-close watchdog."""

    def poll(self) -> ClaudeEnvironmentCloseObservation | None: ...


class ClaudeOAuthExecutionBlocked(RuntimeError):
    """Raised before side effects while at least one live-provider gate is OPEN."""

    def __init__(self, open_gates: tuple[str, ...]) -> None:
        self.open_gates = open_gates
        super().__init__("claude_oauth_execution_gates_open")


class ClaudeOAuthExecutionFailed(RuntimeError):
    """Sanitized execution failure with independently structured cleanup evidence."""

    def __init__(
        self,
        kind: str,
        cleanup_evidence: ClaudeCleanupEvidence,
        environment_close_clock: ClaudeEnvironmentCloseClockEvidence,
        inspected_output_surfaces: tuple[ClaudeOutputSurface, ...] = (),
    ) -> None:
        if not isinstance(kind, str) or not kind or not kind.replace("_", "").isalnum():
            raise ValueError("failure kind must be one sanitized identifier")
        if type(cleanup_evidence) is not ClaudeCleanupEvidence:
            raise TypeError("cleanup_evidence must be ClaudeCleanupEvidence")
        if type(environment_close_clock) is not ClaudeEnvironmentCloseClockEvidence:
            raise TypeError("environment_close_clock must be ClaudeEnvironmentCloseClockEvidence")
        if type(inspected_output_surfaces) is not tuple or any(
            type(surface) is not ClaudeOutputSurface for surface in inspected_output_surfaces
        ):
            raise TypeError("inspected_output_surfaces must contain ClaudeOutputSurface")
        self.kind = kind
        self.cleanup_evidence = cleanup_evidence
        self.environment_close_clock = environment_close_clock
        self.inspected_output_surfaces = inspected_output_surfaces
        super().__init__(kind)


class ClaudeSubscriptionLoginFailed(RuntimeError):
    """A provider-bootstrap stage identifier with all raw OAuth material removed."""

    def __init__(self, kind: str) -> None:
        if not isinstance(kind, str) or not kind or not kind.replace("_", "").isalnum():
            raise ValueError("subscription login failure kind must be one sanitized identifier")
        self.kind = kind
        super().__init__(kind)


class _ExecutionStageFailed(RuntimeError):
    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(kind)


class _HostDeadlineExpired(RuntimeError):
    """Raised by the host timer without including provider-controlled text."""

    def __init__(self, operation: str) -> None:
        self.operation = operation
        super().__init__(operation)


class ClaudeAttemptCloseController:
    """Own the ordered REVOKING-to-REVOKED barrier and its independent clock."""

    def __init__(self, *, clock: Callable[[], float]) -> None:
        if not callable(clock):
            raise TypeError("clock must be callable")
        self._clock = clock
        self._attempt_id: str | None = None
        self._started_monotonic: float | None = None
        self._deadline_monotonic: float | None = None
        self._timeout_seconds: int | None = None
        self._revoking_proven = False
        self._pretermination_revocation = False

    @property
    def revocation_started_monotonic(self) -> float | None:
        if not self._revoking_proven:
            return None
        return self._started_monotonic

    @property
    def deadline_monotonic(self) -> float:
        if not self._revoking_proven or self._deadline_monotonic is None:
            raise RuntimeError("close barrier has not entered REVOKING")
        return self._deadline_monotonic

    def remaining_seconds(self) -> float:
        if not self._revoking_proven or self._deadline_monotonic is None:
            raise RuntimeError("close barrier has not entered REVOKING")
        return _remaining_seconds(self._deadline_monotonic, self._clock)

    def begin_revocation(
        self,
        *,
        capabilities: ClaudeOAuthExecutionCapabilities,
        attempt_id: str,
        close_timeout_seconds: int,
        before_forced_process_termination: bool,
    ) -> None:
        if type(before_forced_process_termination) is not bool:
            raise ValueError("before_forced_process_termination must be boolean")
        self._validate_identity_and_timeout(attempt_id, close_timeout_seconds)
        if self._revoking_proven:
            self._pretermination_revocation = (
                self._pretermination_revocation or before_forced_process_termination
            )
            return
        if self._started_monotonic is None:
            started = self._clock()
            _require_finite_timestamp(started, label="close_started_monotonic")
            self._attempt_id = attempt_id
            self._started_monotonic = started
            self._deadline_monotonic = started + close_timeout_seconds
            self._timeout_seconds = close_timeout_seconds
        assert self._deadline_monotonic is not None
        revoking = _call_with_hard_deadline(
            lambda: capabilities.begin_revoke(attempt_id),
            deadline=self._deadline_monotonic,
            clock=self._clock,
            operation="attempt_begin_revoke",
        )
        if revoking is not ClaudeAttemptGrantState.REVOKING:
            raise RuntimeError("AttemptGrant did not enter REVOKING")
        self._revoking_proven = True
        self._pretermination_revocation = before_forced_process_termination

    def close(
        self,
        *,
        capabilities: ClaudeOAuthExecutionCapabilities,
        attempt_id: str,
        close_timeout_seconds: int,
    ) -> ClaudeAttemptCloseEvidence:
        self._validate_identity_and_timeout(attempt_id, close_timeout_seconds)
        if not self._revoking_proven:
            self.begin_revocation(
                capabilities=capabilities,
                attempt_id=attempt_id,
                close_timeout_seconds=close_timeout_seconds,
                before_forced_process_termination=False,
            )
        started = self._started_monotonic
        deadline = self._deadline_monotonic
        assert started is not None
        assert deadline is not None
        stop_timeout = _remaining_seconds(deadline, self._clock)
        stopped_count = _call_with_hard_deadline(
            lambda: capabilities.stop_agent_processes(attempt_id, stop_timeout),
            deadline=deadline,
            clock=self._clock,
            operation="attempt_stop_processes",
        )
        if type(stopped_count) is not int or stopped_count < 0:
            raise RuntimeError("agent process stop evidence is invalid")
        cancellation_timeout = _remaining_seconds(deadline, self._clock)
        cancellation = _call_with_hard_deadline(
            lambda: capabilities.cancel_inflight_streams(
                attempt_id,
                cancellation_timeout,
            ),
            deadline=deadline,
            clock=self._clock,
            operation="attempt_cancel_streams",
        )
        if type(cancellation) is not ClaudeGatewayCancellationEvidence:
            raise RuntimeError("in-flight stream cancellation is unproven")
        drain_timeout = _remaining_seconds(deadline, self._clock)
        drain = _call_with_hard_deadline(
            lambda: capabilities.drain_cancelled_streams(
                attempt_id,
                drain_timeout,
            ),
            deadline=deadline,
            clock=self._clock,
            operation="attempt_drain_streams",
        )
        if (
            type(drain) is not ClaudeStreamDrainEvidence
            or drain.model_streams_drained is not True
            or drain.oauth_streams_drained is not True
            or drain.model_late_usage_attributed_to_closing_attempt is not True
            or drain.oauth_late_usage_attributed_to_closing_attempt is not True
            or drain.model_unknown_late_usage_count != 0
            or drain.oauth_unknown_late_usage_count != 0
        ):
            raise RuntimeError("stream drain or late-usage attribution is unproven")
        quiescence_timeout = _remaining_seconds(deadline, self._clock)
        quiescence = _call_with_hard_deadline(
            lambda: capabilities.observe_close_quiescence(
                attempt_id,
                quiescence_timeout,
            ),
            deadline=deadline,
            clock=self._clock,
            operation="attempt_observe_quiescence",
        )
        if type(quiescence) is not ClaudeCloseQuiescence:
            raise RuntimeError("close quiescence evidence is invalid")
        if (
            quiescence.agent_process_active_count != 0
            or quiescence.model_gateway_active_request_count != 0
            or quiescence.oauth_gateway_active_request_count != 0
        ):
            raise RuntimeError("close quiescence is unproven")
        sealed = _call_with_hard_deadline(
            lambda: capabilities.seal_transcript_and_usage(attempt_id),
            deadline=deadline,
            clock=self._clock,
            operation="attempt_seal_evidence",
        )
        if type(sealed) is not ClaudeAttemptSealEvidence or not _all_boolean_fields_true(sealed):
            raise RuntimeError("transcript or usage seal is unproven")
        revoked = _call_with_hard_deadline(
            lambda: capabilities.finish_revoke(attempt_id),
            deadline=deadline,
            clock=self._clock,
            operation="attempt_finish_revoke",
        )
        if revoked is not ClaudeAttemptGrantState.REVOKED:
            raise RuntimeError("AttemptGrant did not enter REVOKED")
        ended = self._clock()
        _require_finite_timestamp(ended, label="close_ended_monotonic")
        if ended > deadline:
            raise RuntimeError("close barrier deadline exceeded")
        return ClaudeAttemptCloseEvidence(
            attempt_id=attempt_id,
            close_started_monotonic=started,
            close_deadline_monotonic=deadline,
            close_ended_monotonic=ended,
            close_timeout_seconds=close_timeout_seconds,
            operations=CLAUDE_CLOSE_OPERATIONS,
            grant_transitions=("ACTIVE", "REVOKING", "REVOKED"),
            stopped_process_count=stopped_count,
            model_cancelled_inflight_request_count=(
                cancellation.model_cancelled_inflight_request_count
            ),
            oauth_cancelled_inflight_request_count=(
                cancellation.oauth_cancelled_inflight_request_count
            ),
            agent_process_active_count_at_seal=quiescence.agent_process_active_count,
            model_gateway_active_request_count_at_seal=(
                quiescence.model_gateway_active_request_count
            ),
            oauth_gateway_active_request_count_at_seal=(
                quiescence.oauth_gateway_active_request_count
            ),
            model_streams_drained=drain.model_streams_drained,
            oauth_streams_drained=drain.oauth_streams_drained,
            model_late_usage_attributed_to_closing_attempt=(
                drain.model_late_usage_attributed_to_closing_attempt
            ),
            oauth_late_usage_attributed_to_closing_attempt=(
                drain.oauth_late_usage_attributed_to_closing_attempt
            ),
            model_unknown_late_usage_count=drain.model_unknown_late_usage_count,
            oauth_unknown_late_usage_count=drain.oauth_unknown_late_usage_count,
            transcript_sealed=sealed.transcript_sealed,
            usage_sealed=sealed.usage_sealed,
            model_gateway_sealed=sealed.model_gateway_sealed,
            oauth_gateway_sealed=sealed.oauth_gateway_sealed,
            revocation_started_before_forced_process_termination=(self._pretermination_revocation),
        )

    def _validate_identity_and_timeout(
        self,
        attempt_id: str,
        close_timeout_seconds: int,
    ) -> None:
        if attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        if (
            type(close_timeout_seconds) is not int
            or close_timeout_seconds <= 0
            or close_timeout_seconds >= CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("close_timeout_seconds is invalid")
        if self._attempt_id is not None and (
            self._attempt_id != attempt_id or self._timeout_seconds != close_timeout_seconds
        ):
            raise RuntimeError("close controller cannot cross Attempt identities")


def execute_claude_oauth_refresh_check(
    plan: ClaudeOAuthRefreshPlan,
    capabilities: ClaudeOAuthExecutionCapabilities,
    *,
    clock: Callable[[], float],
    sleeper: Callable[[float], None] = time.sleep,
) -> ClaudeOAuthRefreshEvidence:
    """Execute the reviewed two-Attempt path, or fail before login while gates are OPEN."""

    if type(plan) is not ClaudeOAuthRefreshPlan:
        raise TypeError("plan must be ClaudeOAuthRefreshPlan")
    if not callable(clock):
        raise TypeError("clock must be callable")
    if not callable(sleeper):
        raise TypeError("sleeper must be callable")
    if plan.gates.open_gates:
        raise ClaudeOAuthExecutionBlocked(plan.gates.open_gates)
    if not _hard_deadline_watchdog_available():
        raise ClaudeOAuthExecutionBlocked(("host_hard_deadline_watchdog",))

    stage_failure_kind = "credential_store_failed"
    primary_failure_kind: str | None = None
    credential_store_initialized = False
    capture_phases: list[str] = []
    login: ClaudeSubscriptionLoginEvidence | None = None
    state: ClaudeCredentialStateEvidence | None = None
    attempts: list[ClaudeAttemptObservation] = []
    agent_clocks: list[ClaudeAgentPhaseClockEvidence] = []
    closes: list[ClaudeAttemptCloseEvidence] = []
    inspections: list[ClaudeOutputSurfaceInspection] = []
    scanner_initialized = False
    bootstrap_started = False
    refresh: ClaudeCredentialRefreshEvidence | None = None
    confinement: ClaudeCredentialConfinementEvidence | None = None
    routes: ClaudeProviderRouteEvidence | None = None

    try:
        stage_failure_kind = "credential_store_failed"
        if capabilities.initialize_credential_store() is not True:
            raise _ExecutionStageFailed(stage_failure_kind)
        credential_store_initialized = True

        stage_failure_kind = "subscription_login_failed"
        bootstrap_started = True
        login = capabilities.bootstrap_subscription_login()
        if type(login) is not ClaudeSubscriptionLoginEvidence or not _all_boolean_fields_true(
            login
        ):
            raise _ExecutionStageFailed(stage_failure_kind)

        stage_failure_kind = "credential_observation_failed"
        state = capabilities.observe_credential_state()
        if not required_claude_credential_state_present(state):
            raise _ExecutionStageFailed(stage_failure_kind)
        _capture(capabilities, "baseline", capture_phases)

        scanner_initialized, inspection_proven = _ensure_output_inspections(
            capabilities=capabilities,
            scanner_initialized=scanner_initialized,
            inspections=inspections,
            required_surfaces=(ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,),
        )
        if not inspection_proven:
            raise _ExecutionStageFailed("output_inspection_failed")

        stage_failure_kind = "provider_attempt_failed"
        observation, agent_clock, close = _execute_attempt(
            plan=plan,
            capabilities=capabilities,
            attempt_number=1,
            clock=clock,
            sleeper=sleeper,
            inspections=inspections,
        )
        attempts.append(observation)
        agent_clocks.append(agent_clock)
        closes.append(close)
        stage_failure_kind = "credential_refresh_failed"
        if capabilities.force_expire_credentials() is not True:
            raise _ExecutionStageFailed(stage_failure_kind)
        _capture(capabilities, "expired", capture_phases)

        stage_failure_kind = "provider_attempt_failed"
        observation, agent_clock, close = _execute_attempt(
            plan=plan,
            capabilities=capabilities,
            attempt_number=2,
            clock=clock,
            sleeper=sleeper,
            inspections=inspections,
        )
        attempts.append(observation)
        agent_clocks.append(agent_clock)
        closes.append(close)

        stage_failure_kind = "credential_refresh_failed"
        _capture(capabilities, "refreshed", capture_phases)
        refresh = capabilities.compare_credentials()
        if type(refresh) is not ClaudeCredentialRefreshEvidence:
            raise _ExecutionStageFailed(stage_failure_kind)

        stage_failure_kind = "credential_confinement_failed"
        confinement = capabilities.observe_credential_confinement()
        if type(confinement) is not ClaudeCredentialConfinementEvidence:
            raise _ExecutionStageFailed(stage_failure_kind)

        stage_failure_kind = "provider_route_failed"
        routes = capabilities.observe_provider_routes()
        if type(routes) is not ClaudeProviderRouteEvidence:
            raise _ExecutionStageFailed(stage_failure_kind)

    except ClaudeSubscriptionLoginFailed as error:
        primary_failure_kind = f"subscription_login_{error.kind}"
    except _ExecutionStageFailed as error:
        primary_failure_kind = error.kind
    except BaseException:
        primary_failure_kind = stage_failure_kind

    output_inspection_proven = True
    if bootstrap_started:
        scanner_initialized, output_inspection_proven = _ensure_output_inspections(
            capabilities=capabilities,
            scanner_initialized=scanner_initialized,
            inspections=inspections,
            required_surfaces=(
                ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
                ClaudeOutputSurface.TERMINAL_CONTROL,
            ),
        )
    if not output_inspection_proven:
        if primary_failure_kind is None:
            primary_failure_kind = "output_inspection_failed"
        elif primary_failure_kind != "output_inspection_failed":
            primary_failure_kind = f"{primary_failure_kind}_and_output_inspection_unproven"

    cleanup, environment_close_clock = _run_environment_close(
        plan=plan,
        capabilities=capabilities,
        clock=clock,
        sleeper=sleeper,
    )
    cleanup_proven = _cleanup_is_proven(cleanup) and _environment_close_is_proven(
        environment_close_clock
    )
    if primary_failure_kind is not None:
        if not cleanup_proven:
            primary_failure_kind = f"{primary_failure_kind}_and_cleanup_unproven"
        raise ClaudeOAuthExecutionFailed(
            primary_failure_kind,
            cleanup,
            environment_close_clock,
            tuple(inspection.surface for inspection in inspections),
        ) from None
    if not cleanup_proven:
        raise ClaudeOAuthExecutionFailed(
            "cleanup_unproven",
            cleanup,
            environment_close_clock,
            tuple(inspection.surface for inspection in inspections),
        )

    assert login is not None
    assert state is not None
    assert refresh is not None
    assert confinement is not None
    assert routes is not None
    if len(attempts) != 2 or len(agent_clocks) != 2 or len(closes) != 2:
        raise ClaudeOAuthExecutionFailed(
            "terminal_evidence_failed",
            cleanup,
            environment_close_clock,
            tuple(inspection.surface for inspection in inspections),
        )
    evidence = ClaudeOAuthRefreshEvidence(
        provider=ClaudeProvider.CLAUDE_CODE,
        credential_store_initialized=credential_store_initialized,
        credential_capture_phases=tuple(capture_phases),
        subscription_login=login,
        initial_credential_state=state,
        attempts=(attempts[0], attempts[1]),
        agent_phase_clocks=(agent_clocks[0], agent_clocks[1]),
        attempt_closes=(closes[0], closes[1]),
        credential_refresh=refresh,
        credential_confinement=confinement,
        provider_routes=routes,
        output_inspection=ClaudeTerminalOutputInspectionEvidence(
            scanner_initialized=scanner_initialized,
            inspections=tuple(inspections),
        ),
        cleanup=cleanup,
        environment_close_clock=environment_close_clock,
    )
    try:
        return require_passing_claude_oauth_refresh_evidence(evidence)
    except ClaudeOAuthRefreshEvidenceRejection as error:
        raise ClaudeOAuthExecutionFailed(
            f"terminal_evidence_{error.kind.value}",
            cleanup,
            environment_close_clock,
            tuple(inspection.surface for inspection in inspections),
        ) from None
    except (TypeError, ValueError):
        raise ClaudeOAuthExecutionFailed(
            "terminal_evidence_failed",
            cleanup,
            environment_close_clock,
            tuple(inspection.surface for inspection in inspections),
        ) from None


def _execute_attempt(
    *,
    plan: ClaudeOAuthRefreshPlan,
    capabilities: ClaudeOAuthExecutionCapabilities,
    attempt_number: int,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
    inspections: list[ClaudeOutputSurfaceInspection],
) -> tuple[
    ClaudeAttemptObservation,
    ClaudeAgentPhaseClockEvidence,
    ClaudeAttemptCloseEvidence,
]:
    attempt_id = f"attempt-{attempt_number}"
    observation: ClaudeAttemptObservation | None = None
    agent_clock: ClaudeAgentPhaseClockEvidence | None = None
    provider_failed = False
    close_controller = ClaudeAttemptCloseController(clock=clock)
    started = clock()
    _require_finite_timestamp(started, label="agent_phase_started_monotonic")
    deadline = started + plan.agent_phase_timeout_seconds
    try:
        activation_timeout = _remaining_agent_seconds(deadline, clock)
        activated = _call_with_hard_deadline(
            lambda: capabilities.activate_attempt(
                attempt_id,
                activation_timeout,
            ),
            deadline=deadline,
            clock=clock,
            operation="attempt_activate",
        )
    except BaseException:
        provider_failed = True
    else:
        if activated is not ClaudeAttemptGrantState.ACTIVE:
            provider_failed = True
    activation_ended = clock()
    _require_finite_timestamp(activation_ended, label="agent_activation_ended_monotonic")
    timed_out = activation_ended >= deadline
    provider_failed = provider_failed or timed_out
    agent_phase_ended = activation_ended
    handle: ClaudeAttemptProcessHandle | None = None
    forced_process_cleanup_failed = False
    if not provider_failed:
        try:
            request = ClaudeAttemptRequest(
                attempt_id=attempt_id,
                attempt_number=attempt_number,
                logical_session_id=plan.logical_session_id,
                prompt=plan.prompt_for(attempt_number),
                context_challenge_marker=plan.context_marker,
                agent_phase_started_monotonic=started,
                agent_phase_deadline_monotonic=deadline,
                agent_phase_timeout_seconds=plan.agent_phase_timeout_seconds,
            )
            handle = _call_with_hard_deadline(
                lambda: capabilities.start_attempt(request),
                deadline=deadline,
                clock=clock,
                operation="attempt_start",
            )
            try:
                observation, ended = _wait_for_attempt_completion(
                    handle=handle,
                    deadline=deadline,
                    clock=clock,
                    sleeper=sleeper,
                )
            except BaseException:
                provider_failed = True
                current = clock()
                _require_finite_timestamp(current, label="agent_phase_ended_monotonic")
                timed_out = timed_out or current >= deadline
                try:
                    close_controller.begin_revocation(
                        capabilities=capabilities,
                        attempt_id=attempt_id,
                        close_timeout_seconds=plan.close_timeout_seconds,
                        before_forced_process_termination=True,
                    )
                    close_started = close_controller.revocation_started_monotonic
                    assert close_started is not None
                    ended = deadline if timed_out else close_started
                    process_timeout = close_controller.remaining_seconds()
                    close_deadline = close_controller.deadline_monotonic
                    terminated = _call_with_hard_deadline(
                        lambda: handle.terminate_process_group(process_timeout),
                        deadline=close_deadline,
                        clock=clock,
                        operation="attempt_force_terminate",
                    )
                    drain_timeout = close_controller.remaining_seconds()
                    drained = _call_with_hard_deadline(
                        lambda: handle.drain_captured_output(drain_timeout),
                        deadline=close_deadline,
                        clock=clock,
                        operation="attempt_force_drain",
                    )
                    forced_process_cleanup_failed = terminated is not True or drained is not True
                except BaseException:
                    forced_process_cleanup_failed = True
                    close_started = close_controller.revocation_started_monotonic
                    ended = deadline if timed_out else (close_started or current)
            timed_out = timed_out or ended >= deadline
            termination_reason = (
                "timeout" if timed_out else ("error" if provider_failed else "completed")
            )
            agent_clock = ClaudeAgentPhaseClockEvidence(
                attempt_id=attempt_id,
                started_monotonic=started,
                deadline_monotonic=deadline,
                ended_monotonic=ended,
                timeout_seconds=plan.agent_phase_timeout_seconds,
                termination_reason=termination_reason,
            )
            provider_failed = provider_failed or timed_out
        except BaseException:
            provider_failed = True
            agent_phase_ended = clock()
            _require_finite_timestamp(
                agent_phase_ended,
                label="agent_phase_ended_monotonic",
            )
            timed_out = timed_out or agent_phase_ended >= deadline
    if agent_clock is None:
        close_started = close_controller.revocation_started_monotonic
        if timed_out:
            ended = deadline
            termination_reason = "timeout"
        else:
            ended = close_started if close_started is not None else agent_phase_ended
            termination_reason = "error"
        agent_clock = ClaudeAgentPhaseClockEvidence(
            attempt_id=attempt_id,
            started_monotonic=started,
            deadline_monotonic=deadline,
            ended_monotonic=ended,
            timeout_seconds=plan.agent_phase_timeout_seconds,
            termination_reason=termination_reason,
        )

    close: ClaudeAttemptCloseEvidence | None = None
    close_failed = False
    try:
        close = close_controller.close(
            capabilities=capabilities,
            attempt_id=attempt_id,
            close_timeout_seconds=plan.close_timeout_seconds,
        )
    except BaseException:
        close_failed = True
    surface = (
        ClaudeOutputSurface.ATTEMPT_1 if attempt_number == 1 else ClaudeOutputSurface.ATTEMPT_2
    )
    inspections.append(_inspect_output(capabilities, surface))
    if close_failed or close is None or forced_process_cleanup_failed:
        raise _ExecutionStageFailed("close_barrier_failed")
    if provider_failed or agent_clock is None:
        raise _ExecutionStageFailed("provider_attempt_failed")
    if (
        type(observation) is not ClaudeAttemptObservation
        or observation.attempt_id != attempt_id
        or observation.logical_session_id != plan.logical_session_id
        or observation.completed is not True
        or observation.context_challenge_passed is not True
        or observation.tool_action_count != 0
        or observation.agent_process_reaped is not True
        or observation.captured_output_drained is not True
        or observation.agent_deadline_watchdog_armed is not True
        or observation.provider_session_resumed is not (attempt_number == 2)
    ):
        raise _ExecutionStageFailed("provider_attempt_failed")
    return observation, agent_clock, close


def _capture(
    capabilities: ClaudeOAuthExecutionCapabilities,
    phase: str,
    captured: list[str],
) -> None:
    if phase not in _CAPTURE_PHASES or phase in captured:
        raise _ExecutionStageFailed("credential_refresh_failed")
    if capabilities.capture_credentials(phase) is not True:
        raise _ExecutionStageFailed("credential_refresh_failed")
    captured.append(phase)


def _inspect_output(
    capabilities: ClaudeOAuthExecutionCapabilities,
    surface: ClaudeOutputSurface,
) -> ClaudeOutputSurfaceInspection:
    try:
        inspection = capabilities.inspect_sensitive_output(surface)
    except BaseException:
        raise _ExecutionStageFailed("output_inspection_failed") from None
    if (
        type(inspection) is not SensitiveOutputInspection
        or inspection.inspection_completed is not True
        or inspection.secret_exposure_detected is not False
    ):
        raise _ExecutionStageFailed("output_inspection_failed")
    return ClaudeOutputSurfaceInspection(
        surface=surface,
        inspection_completed=inspection.inspection_completed,
        secret_exposure_detected=inspection.secret_exposure_detected,
    )


def _ensure_output_inspections(
    *,
    capabilities: ClaudeOAuthExecutionCapabilities,
    scanner_initialized: bool,
    inspections: list[ClaudeOutputSurfaceInspection],
    required_surfaces: tuple[ClaudeOutputSurface, ...],
) -> tuple[bool, bool]:
    """Attempt every required scan and keep failure evidence fail-closed."""

    if type(scanner_initialized) is not bool:
        raise TypeError("scanner_initialized must be an exact boolean")
    if not scanner_initialized:
        try:
            scanner_initialized = capabilities.initialize_sensitive_output_scanner() is True
        except BaseException:
            scanner_initialized = False
    if not scanner_initialized:
        return False, False
    present = {inspection.surface for inspection in inspections}
    proven = True
    for surface in required_surfaces:
        if type(surface) is not ClaudeOutputSurface:
            raise TypeError("required output surface is invalid")
        if surface in present:
            continue
        try:
            inspections.append(_inspect_output(capabilities, surface))
            present.add(surface)
        except _ExecutionStageFailed:
            proven = False
    return True, proven


def _run_environment_close(
    *,
    plan: ClaudeOAuthRefreshPlan,
    capabilities: ClaudeOAuthExecutionCapabilities,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
) -> tuple[ClaudeCleanupEvidence, ClaudeEnvironmentCloseClockEvidence]:
    """Destroy disposable resources under a clock independent from Agent close."""

    started = clock()
    _require_finite_timestamp(started, label="environment_close_started_monotonic")
    timeout = plan.environment_close_timeout_seconds
    deadline = started + timeout
    forced_termination_reserve = min(1.0, timeout / 2.0)
    force_at = deadline - forced_termination_reserve
    handle: ClaudeEnvironmentCloseHandle | None = None
    try:
        handle = _call_with_hard_deadline(
            lambda: capabilities.start_environment_close(
                deadline_monotonic=deadline,
            ),
            deadline=force_at,
            clock=clock,
            operation="environment_close_start",
        )
    except _HostDeadlineExpired:
        return _force_stop_environment_close_driver(
            capabilities=capabilities,
            started=started,
            deadline=deadline,
            timeout=timeout,
            clock=clock,
            termination_reason="forced",
        )
    except BaseException:
        return _force_stop_environment_close_driver(
            capabilities=capabilities,
            started=started,
            deadline=deadline,
            timeout=timeout,
            clock=clock,
            termination_reason="error",
        )

    try:
        while True:
            observation = _call_with_hard_deadline(
                handle.poll,
                deadline=force_at,
                clock=clock,
                operation="environment_close_poll",
            )
            ended = clock()
            _require_finite_timestamp(ended, label="environment_close_clock_monotonic")
            if observation is not None:
                if type(observation) is not ClaudeEnvironmentCloseObservation:
                    raise RuntimeError("environment close observation is invalid")
                if (
                    observation.cleanup_driver_reaped is not True
                    or observation.captured_output_drained is not True
                    or observation.hard_deadline_watchdog_armed is not True
                ):
                    raise RuntimeError("environment close driver evidence is incomplete")
                return observation.cleanup, _build_environment_close_clock(
                    started=started,
                    deadline=deadline,
                    ended=ended,
                    timeout=timeout,
                    termination_reason=("completed" if ended <= deadline else "timeout"),
                    watchdog_armed=observation.hard_deadline_watchdog_armed,
                    forced_termination_requested=False,
                    cleanup_driver_reaped=observation.cleanup_driver_reaped,
                    captured_output_drained=observation.captured_output_drained,
                )
            if ended >= force_at:
                break
            _call_with_hard_deadline(
                lambda ended=ended: sleeper(min(0.05, force_at - ended)),
                deadline=force_at,
                clock=clock,
                operation="environment_close_watchdog_wait",
            )
    except _HostDeadlineExpired:
        return _force_stop_environment_close_driver(
            capabilities=capabilities,
            started=started,
            deadline=deadline,
            timeout=timeout,
            clock=clock,
            termination_reason="forced",
        )
    except BaseException:
        return _force_stop_environment_close_driver(
            capabilities=capabilities,
            started=started,
            deadline=deadline,
            timeout=timeout,
            clock=clock,
            termination_reason="error",
        )

    return _force_stop_environment_close_driver(
        capabilities=capabilities,
        started=started,
        deadline=deadline,
        timeout=timeout,
        clock=clock,
        termination_reason="forced",
    )


def _force_stop_environment_close_driver(
    *,
    capabilities: ClaudeOAuthExecutionCapabilities,
    started: float,
    deadline: float,
    timeout: int,
    clock: Callable[[], float],
    termination_reason: str,
) -> tuple[ClaudeCleanupEvidence, ClaudeEnvironmentCloseClockEvidence]:
    cleanup_driver_reaped = False
    captured_output_drained = False
    watchdog_armed = _hard_deadline_watchdog_available()
    try:
        termination_started = clock()
        _require_finite_timestamp(
            termination_started,
            label="environment_close_termination_started_monotonic",
        )
        remaining = _remaining_environment_close_seconds(deadline, clock)
        termination_deadline = termination_started + (remaining / 2.0)
        cleanup_driver_reaped = _call_with_hard_deadline(
            lambda: capabilities.terminate_environment_close_driver(
                max(termination_deadline - termination_started, 1e-6)
            ),
            deadline=termination_deadline,
            clock=clock,
            operation="environment_close_force_terminate",
        )
        cleanup_driver_reaped = cleanup_driver_reaped is True
    except BaseException:
        cleanup_driver_reaped = False
    try:
        drain_timeout = _remaining_environment_close_seconds(deadline, clock)
        captured_output_drained = _call_with_hard_deadline(
            lambda: capabilities.drain_environment_close_output(drain_timeout),
            deadline=deadline,
            clock=clock,
            operation="environment_close_force_drain",
        )
        captured_output_drained = captured_output_drained is True
    except BaseException:
        captured_output_drained = False
    ended = clock()
    _require_finite_timestamp(ended, label="environment_close_ended_monotonic")
    if ended > deadline:
        termination_reason = "timeout"
    return _empty_cleanup_evidence(), _build_environment_close_clock(
        started=started,
        deadline=deadline,
        ended=ended,
        timeout=timeout,
        termination_reason=termination_reason,
        watchdog_armed=watchdog_armed,
        forced_termination_requested=True,
        cleanup_driver_reaped=cleanup_driver_reaped,
        captured_output_drained=captured_output_drained,
    )


def _build_environment_close_clock(
    *,
    started: float,
    deadline: float,
    ended: float,
    timeout: int,
    termination_reason: str,
    watchdog_armed: bool,
    forced_termination_requested: bool,
    cleanup_driver_reaped: bool,
    captured_output_drained: bool,
) -> ClaudeEnvironmentCloseClockEvidence:
    return ClaudeEnvironmentCloseClockEvidence(
        started_monotonic=started,
        deadline_monotonic=deadline,
        ended_monotonic=ended,
        timeout_seconds=timeout,
        termination_reason=termination_reason,
        hard_deadline_watchdog_armed=watchdog_armed,
        cleanup_driver_forced_termination_requested=forced_termination_requested,
        cleanup_driver_reaped=cleanup_driver_reaped,
        captured_output_drained=captured_output_drained,
        deadline_respected=ended <= deadline,
    )


def _empty_cleanup_evidence() -> ClaudeCleanupEvidence:
    return ClaudeCleanupEvidence(
        agent_container_removed=False,
        credential_store_destroyed=False,
        model_gateway_removed=False,
        oauth_gateway_removed=False,
        usage_source_removed=False,
        dns_forwarder_removed=False,
        networks_removed=False,
        captured_output_destroyed=False,
        cleanup_control_output_inspected=False,
        cleanup_control_output_secret_free=False,
    )


def _cleanup_is_proven(evidence: ClaudeCleanupEvidence) -> bool:
    return type(evidence) is ClaudeCleanupEvidence and _all_boolean_fields_true(evidence)


def _environment_close_is_proven(
    evidence: ClaudeEnvironmentCloseClockEvidence,
) -> bool:
    return (
        type(evidence) is ClaudeEnvironmentCloseClockEvidence
        and evidence.termination_reason == "completed"
        and evidence.hard_deadline_watchdog_armed is True
        and evidence.cleanup_driver_forced_termination_requested is False
        and evidence.cleanup_driver_reaped is True
        and evidence.captured_output_drained is True
        and evidence.deadline_respected is True
    )


def _remaining_seconds(deadline: float, clock: Callable[[], float]) -> float:
    current = clock()
    _require_finite_timestamp(current, label="close_clock_monotonic")
    remaining = deadline - current
    if remaining <= 0:
        raise RuntimeError("close barrier deadline exceeded")
    return min(remaining, 300.0)


def _remaining_agent_seconds(deadline: float, clock: Callable[[], float]) -> float:
    current = clock()
    _require_finite_timestamp(current, label="agent_clock_monotonic")
    remaining = deadline - current
    if remaining <= 0:
        raise RuntimeError("Agent phase deadline exceeded")
    return remaining


def _remaining_environment_close_seconds(
    deadline: float,
    clock: Callable[[], float],
) -> float:
    current = clock()
    _require_finite_timestamp(current, label="environment_close_clock_monotonic")
    remaining = deadline - current
    if remaining <= 0:
        raise RuntimeError("environment close deadline exceeded")
    return remaining


def _wait_for_attempt_completion(
    *,
    handle: ClaudeAttemptProcessHandle,
    deadline: float,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
) -> tuple[ClaudeAttemptObservation, float]:
    while True:
        observation = _call_with_hard_deadline(
            handle.poll,
            deadline=deadline,
            clock=clock,
            operation="agent_process_poll",
        )
        if observation is not None:
            ended = clock()
            _require_finite_timestamp(ended, label="agent_phase_ended_monotonic")
            return observation, ended
        current = clock()
        _require_finite_timestamp(current, label="agent_clock_monotonic")
        remaining = deadline - current
        if remaining <= 0:
            raise RuntimeError("Agent phase deadline exceeded")
        _call_with_hard_deadline(
            lambda remaining=remaining: sleeper(min(0.05, remaining)),
            deadline=deadline,
            clock=clock,
            operation="agent_watchdog_wait",
        )


def _call_with_hard_deadline(
    operation_call: Callable[[], _T],
    *,
    deadline: float,
    clock: Callable[[], float],
    operation: str,
) -> _T:
    """Interrupt one trusted control-plane call with a host-owned POSIX timer."""

    if not callable(operation_call) or not callable(clock):
        raise TypeError("deadline operation and clock must be callable")
    if not isinstance(operation, str) or not operation.replace("_", "").isalnum():
        raise ValueError("deadline operation must be one sanitized identifier")
    _require_finite_timestamp(deadline, label="hard_deadline_monotonic")
    started = clock()
    _require_finite_timestamp(started, label="hard_deadline_clock_monotonic")
    remaining = deadline - started
    if remaining <= 0:
        raise _HostDeadlineExpired(operation)
    if not _hard_deadline_watchdog_available():
        raise RuntimeError("host hard-deadline watchdog is unavailable")
    previous_delay, previous_interval = signal.getitimer(signal.ITIMER_REAL)
    assert previous_delay == 0 and previous_interval == 0
    previous_handler = signal.getsignal(signal.SIGALRM)

    def expire(_signum: int, _frame: object) -> None:
        raise _HostDeadlineExpired(operation)

    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, max(remaining, 1e-6))
    try:
        result = operation_call()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous_handler)
    ended = clock()
    _require_finite_timestamp(ended, label="hard_deadline_clock_monotonic")
    if ended >= deadline:
        raise _HostDeadlineExpired(operation)
    return result


def _hard_deadline_watchdog_available() -> bool:
    if (
        threading.current_thread() is not threading.main_thread()
        or not hasattr(signal, "setitimer")
        or not hasattr(signal, "getitimer")
        or not hasattr(signal, "ITIMER_REAL")
    ):
        return False
    previous_delay, previous_interval = signal.getitimer(signal.ITIMER_REAL)
    return previous_delay == 0 and previous_interval == 0


def _require_exact_boolean_fields(value: object) -> None:
    for descriptor in fields(value):
        if type(getattr(value, descriptor.name)) is not bool:
            raise ValueError(f"{descriptor.name} must be an exact boolean")


def _all_boolean_fields_true(value: object) -> bool:
    return all(getattr(value, descriptor.name) is True for descriptor in fields(value))


def required_claude_credential_state_present(value: object) -> bool:
    """Require core OAuth fields while retaining optional metadata observations."""

    return (
        type(value) is ClaudeCredentialStateEvidence
        and value.access_present is True
        and value.refresh_present is True
        and value.expiry_present is True
        and value.scopes_present is True
    )


def _require_finite_timestamp(value: float, *, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be one finite monotonic timestamp")
