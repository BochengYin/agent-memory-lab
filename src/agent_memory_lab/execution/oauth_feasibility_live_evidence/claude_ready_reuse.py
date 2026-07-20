"""Typed, secret-free Claude evidence for pre-enrolled project OAuth reuse."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import NoReturn
from uuid import UUID

from agent_memory_lab.authentication import AgentProvider

from .claude import (
    CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS,
    ClaudeAgentPhaseClockEvidence,
    ClaudeAttemptCloseEvidence,
    ClaudeAttemptObservation,
    ClaudeCleanupEvidence,
    ClaudeCredentialConfinementEvidence,
    ClaudeCredentialRefreshEvidence,
    ClaudeCredentialStateEvidence,
    ClaudeEnvironmentCloseClockEvidence,
    ClaudeOutputSurface,
    ClaudeOutputSurfaceInspection,
    ClaudeProvider,
    ClaudeTerminalOutputInspectionEvidence,
)
from .project_source import (
    ProjectOAuthLifecycleEvidence,
    parse_project_oauth_lifecycle_evidence,
    project_oauth_lifecycle_evidence_payload,
)

CLAUDE_READY_REUSE_CODING_TASK_ID = "oauth-claude-code-refresh-feasibility"
CLAUDE_READY_REUSE_GATEWAY_IDENTITY_ID = "oauth-claude-code-refresh-gateway"
CLAUDE_READY_REUSE_ATTEMPT_IDS = (
    "oauth-claude-code-refresh-attempt-1",
    "oauth-claude-code-refresh-attempt-2",
)
_PROCESS_ATTEMPT_IDS = ("attempt-1", "attempt-2")
_CAPTURE_PHASES = ("baseline", "expired", "refreshed")
_OUTPUT_SURFACES = (
    ClaudeOutputSurface.ATTEMPT_1,
    ClaudeOutputSurface.ATTEMPT_2,
    ClaudeOutputSurface.TERMINAL_CONTROL,
)


@dataclass(frozen=True)
class ClaudeProductionToolIsolationEvidence:
    """Secret-free proof that the Agent sees only the public mediated tool."""

    raw_tool_mask_mount_exact: bool
    agent_identity_exact: bool
    raw_tool_root_mount_present: bool
    raw_tool_root_owned_by_root: bool
    raw_tool_root_mode_0700: bool
    raw_tool_root_list_denied: bool
    raw_tool_read_denied: bool
    public_client_executable: bool
    mediator_socket_absent: bool
    public_client_denied_without_mediator: bool

    def __post_init__(self) -> None:
        for field in fields(self):
            if type(getattr(self, field.name)) is not bool:
                raise ValueError(f"{field.name} must be an exact boolean")

    @property
    def all_proven(self) -> bool:
        return all(getattr(self, field.name) is True for field in fields(self))


@dataclass(frozen=True)
class ClaudeReadyReuseProviderRouteEvidence:
    """Only routes exercised after READY reuse; no login route is claimed."""

    provider: ClaudeProvider
    model_route_observed_for_attempts: tuple[bool, bool]
    oauth_refresh_route_observed: bool
    direct_model_route_denied: bool
    direct_oauth_route_denied: bool
    general_network_denied: bool

    def __post_init__(self) -> None:
        if (
            self.provider is not ClaudeProvider.CLAUDE_CODE
            or self.model_route_observed_for_attempts != (True, True)
            or self.oauth_refresh_route_observed is not True
            or self.direct_model_route_denied is not True
            or self.direct_oauth_route_denied is not True
            or self.general_network_denied is not True
        ):
            raise ValueError("Claude READY reuse route evidence is incomplete")


@dataclass(frozen=True)
class ClaudeReadyReuseEvidence:
    """Current Claude v5 evidence produced without login or OAuth UI."""

    provider: ClaudeProvider
    project_oauth_lifecycle: ProjectOAuthLifecycleEvidence
    production_tool_isolation: ClaudeProductionToolIsolationEvidence
    credential_store_initialized: bool
    credential_capture_phases: tuple[str, ...]
    initial_credential_state: ClaudeCredentialStateEvidence
    attempts: tuple[ClaudeAttemptObservation, ClaudeAttemptObservation]
    agent_phase_clocks: tuple[
        ClaudeAgentPhaseClockEvidence,
        ClaudeAgentPhaseClockEvidence,
    ]
    attempt_closes: tuple[
        ClaudeAttemptCloseEvidence,
        ClaudeAttemptCloseEvidence,
    ]
    credential_refresh: ClaudeCredentialRefreshEvidence
    credential_confinement: ClaudeCredentialConfinementEvidence
    provider_routes: ClaudeReadyReuseProviderRouteEvidence
    output_inspection: ClaudeTerminalOutputInspectionEvidence
    cleanup: ClaudeCleanupEvidence
    environment_close_clock: ClaudeEnvironmentCloseClockEvidence

    def __post_init__(self) -> None:
        require_passing_claude_ready_reuse_evidence(self)


def require_passing_claude_ready_reuse_evidence(
    evidence: ClaudeReadyReuseEvidence,
) -> ClaudeReadyReuseEvidence:
    """Validate the complete READY-only refresh, close and cleanup contract."""

    try:
        if type(evidence) is not ClaudeReadyReuseEvidence:
            raise ValueError
        if (
            evidence.provider is not ClaudeProvider.CLAUDE_CODE
            or type(evidence.project_oauth_lifecycle) is not ProjectOAuthLifecycleEvidence
            or evidence.project_oauth_lifecycle.provider is not AgentProvider.CLAUDE_CODE
            or type(evidence.production_tool_isolation) is not ClaudeProductionToolIsolationEvidence
            or not evidence.production_tool_isolation.all_proven
            or evidence.project_oauth_lifecycle.coding_task_id != CLAUDE_READY_REUSE_CODING_TASK_ID
            or evidence.project_oauth_lifecycle.gateway_identity_id
            != CLAUDE_READY_REUSE_GATEWAY_IDENTITY_ID
            or tuple(
                item.attempt_id for item in evidence.project_oauth_lifecycle.attempt_writebacks
            )
            != CLAUDE_READY_REUSE_ATTEMPT_IDS
            or evidence.credential_store_initialized is not True
            or evidence.credential_capture_phases != _CAPTURE_PHASES
            or not _required_credential_state_present(evidence.initial_credential_state)
        ):
            raise ValueError
        if (
            type(evidence.attempts) is not tuple
            or len(evidence.attempts) != 2
            or type(evidence.agent_phase_clocks) is not tuple
            or len(evidence.agent_phase_clocks) != 2
            or type(evidence.attempt_closes) is not tuple
            or len(evidence.attempt_closes) != 2
        ):
            raise ValueError
        first_session = evidence.attempts[0].logical_session_id
        for index, (attempt, clock, close) in enumerate(
            zip(
                evidence.attempts,
                evidence.agent_phase_clocks,
                evidence.attempt_closes,
                strict=True,
            )
        ):
            process_attempt_id = _PROCESS_ATTEMPT_IDS[index]
            if (
                type(attempt) is not ClaudeAttemptObservation
                or type(clock) is not ClaudeAgentPhaseClockEvidence
                or type(close) is not ClaudeAttemptCloseEvidence
                or attempt.attempt_id != process_attempt_id
                or clock.attempt_id != process_attempt_id
                or close.attempt_id != process_attempt_id
                or attempt.logical_session_id != first_session
                or attempt.completed is not True
                or attempt.provider_session_resumed is not (index == 1)
                or attempt.context_challenge_passed is not True
                or attempt.tool_action_count != 0
                or attempt.agent_process_reaped is not True
                or attempt.captured_output_drained is not True
                or attempt.agent_deadline_watchdog_armed is not True
                or clock.timeout_seconds != CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
                or clock.termination_reason != "completed"
                or close.close_started_monotonic < clock.ended_monotonic
            ):
                raise ValueError
        refresh = evidence.credential_refresh
        if (
            type(refresh) is not ClaudeCredentialRefreshEvidence
            or refresh.credential_changed_by_forced_expiry is not True
            or refresh.credential_changed_by_provider_refresh is not True
            or refresh.refreshed_access_rotated is not True
            or refresh.refreshed_expiry_rotated is not True
            or type(refresh.refresh_token_rotated) is not bool
        ):
            raise ValueError
        confinement = evidence.credential_confinement
        if (
            type(confinement) is not ClaudeCredentialConfinementEvidence
            or confinement.noncredential_writable_roots_unchanged_during_forced_expiry is not True
            or confinement.agent_rootfs_read_only is not True
            or confinement.declared_writable_tmpfs_topology_exact is not True
            or confinement.host_mounts_absent is not True
            or confinement.noncredential_writable_roots_scan_completed is not True
            or confinement.noncredential_writable_roots_known_secret_exposure_detected is not False
            or type(evidence.provider_routes) is not ClaudeReadyReuseProviderRouteEvidence
        ):
            raise ValueError
        output = evidence.output_inspection
        if (
            type(output) is not ClaudeTerminalOutputInspectionEvidence
            or output.scanner_initialized is not True
            or tuple(item.surface for item in output.inspections) != _OUTPUT_SURFACES
            or any(
                item.inspection_completed is not True or item.secret_exposure_detected is not False
                for item in output.inspections
            )
            or type(evidence.cleanup) is not ClaudeCleanupEvidence
            or not _all_boolean_fields_true(evidence.cleanup)
        ):
            raise ValueError
        close = evidence.environment_close_clock
        if (
            type(close) is not ClaudeEnvironmentCloseClockEvidence
            or close.termination_reason != "completed"
            or close.hard_deadline_watchdog_armed is not True
            or close.cleanup_driver_forced_termination_requested is not False
            or close.cleanup_driver_reaped is not True
            or close.captured_output_drained is not True
            or close.deadline_respected is not True
        ):
            raise ValueError
        return evidence
    except (AttributeError, IndexError, TypeError, ValueError):
        _reject()


def claude_ready_reuse_evidence_payload(
    evidence: ClaudeReadyReuseEvidence,
) -> dict[str, object]:
    """Return one exact JSON-compatible v5 evidence preimage."""

    require_passing_claude_ready_reuse_evidence(evidence)
    return {
        "provider": evidence.provider.value,
        "project_oauth_lifecycle": project_oauth_lifecycle_evidence_payload(
            evidence.project_oauth_lifecycle
        ),
        "production_tool_isolation": asdict(evidence.production_tool_isolation),
        "credential_store_initialized": evidence.credential_store_initialized,
        "credential_capture_phases": list(evidence.credential_capture_phases),
        "initial_credential_state": asdict(evidence.initial_credential_state),
        "attempts": [_record_payload(item) for item in evidence.attempts],
        "agent_phase_clocks": [_record_payload(item) for item in evidence.agent_phase_clocks],
        "attempt_closes": [_record_payload(item) for item in evidence.attempt_closes],
        "credential_refresh": asdict(evidence.credential_refresh),
        "credential_confinement": asdict(evidence.credential_confinement),
        "provider_routes": _record_payload(evidence.provider_routes),
        "output_inspection": {
            "scanner_initialized": evidence.output_inspection.scanner_initialized,
            "inspections": [
                _record_payload(item) for item in evidence.output_inspection.inspections
            ],
        },
        "cleanup": asdict(evidence.cleanup),
        "environment_close_clock": _record_payload(evidence.environment_close_clock),
    }


def parse_claude_ready_reuse_evidence_payload(
    value: object,
) -> ClaudeReadyReuseEvidence:
    """Strictly rebuild the current Claude v5 evidence payload."""

    try:
        raw = _exact_object(
            value,
            {field.name for field in fields(ClaudeReadyReuseEvidence)},
        )
        attempts = _exact_list(raw["attempts"], 2)
        clocks = _exact_list(raw["agent_phase_clocks"], 2)
        closes = _exact_list(raw["attempt_closes"], 2)
        lifecycle = parse_project_oauth_lifecycle_evidence(raw["project_oauth_lifecycle"])
        evidence = ClaudeReadyReuseEvidence(
            provider=ClaudeProvider(_string(raw["provider"])),
            project_oauth_lifecycle=lifecycle,
            production_tool_isolation=_boolean_record(
                raw["production_tool_isolation"],
                ClaudeProductionToolIsolationEvidence,
            ),
            credential_store_initialized=_boolean(raw["credential_store_initialized"]),
            credential_capture_phases=tuple(
                _string(item)
                for item in _exact_list(
                    raw["credential_capture_phases"],
                    3,
                )
            ),
            initial_credential_state=_boolean_record(
                raw["initial_credential_state"],
                ClaudeCredentialStateEvidence,
            ),
            attempts=(
                _parse_attempt(attempts[0]),
                _parse_attempt(attempts[1]),
            ),
            agent_phase_clocks=(
                _parse_clock(clocks[0]),
                _parse_clock(clocks[1]),
            ),
            attempt_closes=(
                _parse_attempt_close(closes[0]),
                _parse_attempt_close(closes[1]),
            ),
            credential_refresh=_boolean_record(
                raw["credential_refresh"],
                ClaudeCredentialRefreshEvidence,
            ),
            credential_confinement=_boolean_record(
                raw["credential_confinement"],
                ClaudeCredentialConfinementEvidence,
            ),
            provider_routes=_parse_routes(raw["provider_routes"]),
            output_inspection=_parse_output(raw["output_inspection"]),
            cleanup=_boolean_record(raw["cleanup"], ClaudeCleanupEvidence),
            environment_close_clock=_parse_environment_close(raw["environment_close_clock"]),
        )
        return require_passing_claude_ready_reuse_evidence(evidence)
    except (
        AttributeError,
        KeyError,
        OverflowError,
        TypeError,
        ValueError,
    ):
        _reject()


def _parse_attempt(value: object) -> ClaudeAttemptObservation:
    raw = _exact_object(value, {field.name for field in fields(ClaudeAttemptObservation)})
    return ClaudeAttemptObservation(
        attempt_id=_string(raw["attempt_id"]),
        logical_session_id=UUID(_string(raw["logical_session_id"])),
        completed=_boolean(raw["completed"]),
        provider_session_resumed=_boolean(raw["provider_session_resumed"]),
        context_challenge_passed=_boolean(raw["context_challenge_passed"]),
        tool_action_count=_integer(raw["tool_action_count"]),
        agent_process_reaped=_boolean(raw["agent_process_reaped"]),
        captured_output_drained=_boolean(raw["captured_output_drained"]),
        agent_deadline_watchdog_armed=_boolean(raw["agent_deadline_watchdog_armed"]),
    )


def _parse_clock(value: object) -> ClaudeAgentPhaseClockEvidence:
    raw = _exact_object(value, {field.name for field in fields(ClaudeAgentPhaseClockEvidence)})
    return ClaudeAgentPhaseClockEvidence(
        attempt_id=_string(raw["attempt_id"]),
        started_monotonic=_number(raw["started_monotonic"]),
        deadline_monotonic=_number(raw["deadline_monotonic"]),
        ended_monotonic=_number(raw["ended_monotonic"]),
        timeout_seconds=_integer(raw["timeout_seconds"]),
        termination_reason=_string(raw["termination_reason"]),
    )


def _parse_attempt_close(value: object) -> ClaudeAttemptCloseEvidence:
    raw = _exact_object(value, {field.name for field in fields(ClaudeAttemptCloseEvidence)})
    return ClaudeAttemptCloseEvidence(
        attempt_id=_string(raw["attempt_id"]),
        close_started_monotonic=_number(raw["close_started_monotonic"]),
        close_deadline_monotonic=_number(raw["close_deadline_monotonic"]),
        close_ended_monotonic=_number(raw["close_ended_monotonic"]),
        close_timeout_seconds=_integer(raw["close_timeout_seconds"]),
        operations=tuple(_string(item) for item in _list(raw["operations"])),
        grant_transitions=tuple(_string(item) for item in _list(raw["grant_transitions"])),
        stopped_process_count=_integer(raw["stopped_process_count"]),
        model_cancelled_inflight_request_count=_integer(
            raw["model_cancelled_inflight_request_count"]
        ),
        oauth_cancelled_inflight_request_count=_integer(
            raw["oauth_cancelled_inflight_request_count"]
        ),
        agent_process_active_count_at_seal=_integer(raw["agent_process_active_count_at_seal"]),
        model_gateway_active_request_count_at_seal=_integer(
            raw["model_gateway_active_request_count_at_seal"]
        ),
        oauth_gateway_active_request_count_at_seal=_integer(
            raw["oauth_gateway_active_request_count_at_seal"]
        ),
        model_streams_drained=_boolean(raw["model_streams_drained"]),
        oauth_streams_drained=_boolean(raw["oauth_streams_drained"]),
        model_late_usage_attributed_to_closing_attempt=_boolean(
            raw["model_late_usage_attributed_to_closing_attempt"]
        ),
        oauth_late_usage_attributed_to_closing_attempt=_boolean(
            raw["oauth_late_usage_attributed_to_closing_attempt"]
        ),
        model_unknown_late_usage_count=_integer(raw["model_unknown_late_usage_count"]),
        oauth_unknown_late_usage_count=_integer(raw["oauth_unknown_late_usage_count"]),
        transcript_sealed=_boolean(raw["transcript_sealed"]),
        usage_sealed=_boolean(raw["usage_sealed"]),
        model_gateway_sealed=_boolean(raw["model_gateway_sealed"]),
        oauth_gateway_sealed=_boolean(raw["oauth_gateway_sealed"]),
        revocation_started_before_forced_process_termination=_boolean(
            raw["revocation_started_before_forced_process_termination"]
        ),
    )


def _parse_routes(value: object) -> ClaudeReadyReuseProviderRouteEvidence:
    raw = _exact_object(
        value,
        {field.name for field in fields(ClaudeReadyReuseProviderRouteEvidence)},
    )
    attempts = _exact_list(raw["model_route_observed_for_attempts"], 2)
    return ClaudeReadyReuseProviderRouteEvidence(
        provider=ClaudeProvider(_string(raw["provider"])),
        model_route_observed_for_attempts=(
            _boolean(attempts[0]),
            _boolean(attempts[1]),
        ),
        oauth_refresh_route_observed=_boolean(raw["oauth_refresh_route_observed"]),
        direct_model_route_denied=_boolean(raw["direct_model_route_denied"]),
        direct_oauth_route_denied=_boolean(raw["direct_oauth_route_denied"]),
        general_network_denied=_boolean(raw["general_network_denied"]),
    )


def _parse_output(value: object) -> ClaudeTerminalOutputInspectionEvidence:
    raw = _exact_object(value, {"scanner_initialized", "inspections"})
    inspections = _exact_list(raw["inspections"], 3)
    parsed: list[ClaudeOutputSurfaceInspection] = []
    for item in inspections:
        fields_by_name = _exact_object(
            item,
            {field.name for field in fields(ClaudeOutputSurfaceInspection)},
        )
        parsed.append(
            ClaudeOutputSurfaceInspection(
                surface=ClaudeOutputSurface(_string(fields_by_name["surface"])),
                inspection_completed=_boolean(fields_by_name["inspection_completed"]),
                secret_exposure_detected=_boolean(fields_by_name["secret_exposure_detected"]),
            )
        )
    return ClaudeTerminalOutputInspectionEvidence(
        scanner_initialized=_boolean(raw["scanner_initialized"]),
        inspections=tuple(parsed),
    )


def _parse_environment_close(
    value: object,
) -> ClaudeEnvironmentCloseClockEvidence:
    raw = _exact_object(
        value,
        {field.name for field in fields(ClaudeEnvironmentCloseClockEvidence)},
    )
    return ClaudeEnvironmentCloseClockEvidence(
        started_monotonic=_number(raw["started_monotonic"]),
        deadline_monotonic=_number(raw["deadline_monotonic"]),
        ended_monotonic=_number(raw["ended_monotonic"]),
        timeout_seconds=_integer(raw["timeout_seconds"]),
        termination_reason=_string(raw["termination_reason"]),
        hard_deadline_watchdog_armed=_boolean(raw["hard_deadline_watchdog_armed"]),
        cleanup_driver_forced_termination_requested=_boolean(
            raw["cleanup_driver_forced_termination_requested"]
        ),
        cleanup_driver_reaped=_boolean(raw["cleanup_driver_reaped"]),
        captured_output_drained=_boolean(raw["captured_output_drained"]),
        deadline_respected=_boolean(raw["deadline_respected"]),
    )


def _boolean_record(value: object, record_type):
    raw = _exact_object(value, {field.name for field in fields(record_type)})
    return record_type(**{name: _boolean(item) for name, item in raw.items()})


def _record_payload(value: object) -> dict[str, object]:
    return {field.name: _json_value(getattr(value, field.name)) for field in fields(type(value))}


def _json_value(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (ClaudeProvider, ClaudeOutputSurface)):
        return value.value
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if type(value) in {str, int, float, bool} or value is None:
        return value
    raise TypeError("Claude READY reuse evidence contains a non-JSON value")


def _required_credential_state_present(value: object) -> bool:
    return (
        type(value) is ClaudeCredentialStateEvidence
        and value.access_present is True
        and value.refresh_present is True
        and value.expiry_present is True
        and value.scopes_present is True
    )


def _all_boolean_fields_true(value: object) -> bool:
    return all(getattr(value, field.name) is True for field in fields(value))


def _exact_object(value: object, expected: set[str]) -> dict[str, object]:
    if type(value) is not dict or set(value) != expected:
        raise ValueError
    return value


def _exact_list(value: object, length: int) -> list[object]:
    if type(value) is not list or len(value) != length:
        raise ValueError
    return value


def _list(value: object) -> list[object]:
    if type(value) is not list:
        raise ValueError
    return value


def _string(value: object) -> str:
    if type(value) is not str:
        raise ValueError
    return value


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError
    return value


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError
    return value


def _number(value: object) -> float:
    if type(value) not in {int, float}:
        raise ValueError
    return float(value)


def _reject() -> NoReturn:
    raise ValueError("Claude READY reuse evidence is invalid")
