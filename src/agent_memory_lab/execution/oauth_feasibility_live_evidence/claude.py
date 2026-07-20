"""Typed secret-free evidence contract for the Claude OAuth live gate."""

from __future__ import annotations

import math
from dataclasses import dataclass, fields
from enum import Enum
from typing import NoReturn
from uuid import UUID

CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS = 7_200
CLAUDE_CLOSE_OPERATIONS = (
    "grant_revoke_started",
    "agent_processes_stopped",
    "inflight_streams_cancelled",
    "streams_drained",
    "quiescence_observed",
    "evidence_sealed",
    "grant_revoked",
)
_ATTEMPT_IDS = ("attempt-1", "attempt-2")
_CAPTURE_PHASES = ("baseline", "expired", "refreshed")
_REQUIRED_CREDENTIAL_STATE_FIELDS = (
    "access_present",
    "refresh_present",
    "expiry_present",
    "scopes_present",
)


class ClaudeProvider(str, Enum):
    CLAUDE_CODE = "claude_code"


class ClaudeOAuthRefreshEvidenceRejectionKind(str, Enum):
    """Closed, secret-free reasons final Claude evidence was rejected."""

    EVIDENCE_TYPE_INVALID = "evidence_type_invalid"
    PROVIDER_INVALID = "provider_invalid"
    CREDENTIAL_STORE_INITIALIZATION_UNPROVEN = "credential_store_initialization_unproven"
    CREDENTIAL_CAPTURE_PHASES_INCOMPLETE = "credential_capture_phases_incomplete"
    SUBSCRIPTION_LOGIN_INCOMPLETE = "subscription_login_incomplete"
    INITIAL_CREDENTIAL_STATE_INCOMPLETE = "initial_credential_state_incomplete"
    ATTEMPT_COLLECTION_INCOMPLETE = "attempt_collection_incomplete"
    PROVIDER_SESSION_CONTINUITY_INCOMPLETE = "provider_session_continuity_incomplete"
    CLOCK_OR_CLOSE_COLLECTION_INCOMPLETE = "clock_or_close_collection_incomplete"
    INDEPENDENT_CLOCKS_UNPROVEN = "independent_clocks_unproven"
    CREDENTIAL_REFRESH_INVALID = "credential_refresh_invalid"
    CREDENTIAL_CHANGED_BY_FORCED_EXPIRY_FALSE = "credential_changed_by_forced_expiry_false"
    CREDENTIAL_CHANGED_BY_PROVIDER_REFRESH_FALSE = "credential_changed_by_provider_refresh_false"
    CREDENTIAL_CONFINEMENT_INVALID = "credential_confinement_invalid"
    NONCREDENTIAL_WRITABLE_ROOTS_UNCHANGED_DURING_FORCED_EXPIRY_FALSE = (
        "noncredential_writable_roots_unchanged_during_forced_expiry_false"
    )
    AGENT_ROOTFS_READ_ONLY_FALSE = "agent_rootfs_read_only_false"
    DECLARED_WRITABLE_TMPFS_TOPOLOGY_EXACT_FALSE = "declared_writable_tmpfs_topology_exact_false"
    HOST_MOUNTS_ABSENT_FALSE = "host_mounts_absent_false"
    NONCREDENTIAL_WRITABLE_ROOTS_SCAN_COMPLETED_FALSE = (
        "noncredential_writable_roots_scan_completed_false"
    )
    NONCREDENTIAL_WRITABLE_ROOTS_KNOWN_SECRET_EXPOSURE_DETECTED_TRUE = (
        "noncredential_writable_roots_known_secret_exposure_detected_true"
    )
    REFRESHED_ACCESS_ROTATED_FALSE = "refreshed_access_rotated_false"
    REFRESHED_EXPIRY_ROTATED_FALSE = "refreshed_expiry_rotated_false"
    REFRESH_TOKEN_ROTATION_OBSERVATION_INVALID = "refresh_token_rotation_observation_invalid"
    PROVIDER_ROUTES_INVALID = "provider_routes_invalid"
    SUBSCRIPTION_LOGIN_ROUTE_UNOBSERVED = "subscription_login_route_unobserved"
    MODEL_ROUTES_FOR_ATTEMPTS_INCOMPLETE = "model_routes_for_attempts_incomplete"
    OAUTH_REFRESH_ROUTE_UNOBSERVED = "oauth_refresh_route_unobserved"
    DIRECT_MODEL_ROUTE_NOT_DENIED = "direct_model_route_not_denied"
    DIRECT_OAUTH_ROUTE_NOT_DENIED = "direct_oauth_route_not_denied"
    GENERAL_NETWORK_NOT_DENIED = "general_network_not_denied"
    OUTPUT_INSPECTION_INCOMPLETE = "output_inspection_incomplete"
    CLEANUP_INCOMPLETE = "cleanup_incomplete"
    ENVIRONMENT_CLOSE_INCOMPLETE = "environment_close_incomplete"


_CLAUDE_EVIDENCE_REJECTION_MESSAGES = {
    ClaudeOAuthRefreshEvidenceRejectionKind.EVIDENCE_TYPE_INVALID: (
        "evidence must be ClaudeOAuthRefreshEvidence"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_INVALID: (
        "provider evidence is not Claude Code"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_STORE_INITIALIZATION_UNPROVEN: (  # noqa: E501
        "credential store initialization is unproven"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CAPTURE_PHASES_INCOMPLETE: (  # noqa: E501
        "credential capture phases are incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.SUBSCRIPTION_LOGIN_INCOMPLETE: (
        "subscription login evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.INITIAL_CREDENTIAL_STATE_INCOMPLETE: (  # noqa: E501
        "initial credential evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.ATTEMPT_COLLECTION_INCOMPLETE: (
        "attempt evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_SESSION_CONTINUITY_INCOMPLETE: (  # noqa: E501
        "provider session continuity evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CLOCK_OR_CLOSE_COLLECTION_INCOMPLETE: (  # noqa: E501
        "deadline or close evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.INDEPENDENT_CLOCKS_UNPROVEN: (
        "independent Agent and close clocks are unproven"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_REFRESH_INVALID: (
        "forced expiry or provider refresh evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CHANGED_BY_FORCED_EXPIRY_FALSE: (  # noqa: E501
        "forced expiry or provider refresh evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CHANGED_BY_PROVIDER_REFRESH_FALSE: (  # noqa: E501
        "forced expiry or provider refresh evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CONFINEMENT_INVALID: (
        "credential confinement evidence is invalid"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_UNCHANGED_DURING_FORCED_EXPIRY_FALSE: (  # noqa: E501
        "noncredential writable roots changed during forced expiry"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.AGENT_ROOTFS_READ_ONLY_FALSE: (
        "Agent root filesystem is not read-only"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.DECLARED_WRITABLE_TMPFS_TOPOLOGY_EXACT_FALSE: (  # noqa: E501
        "declared writable tmpfs topology is not exact"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.HOST_MOUNTS_ABSENT_FALSE: ("host mounts are present"),
    ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_SCAN_COMPLETED_FALSE: (  # noqa: E501
        "noncredential writable roots scan is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_KNOWN_SECRET_EXPOSURE_DETECTED_TRUE: (  # noqa: E501
        "known secret exposure was detected in noncredential writable roots"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.REFRESHED_ACCESS_ROTATED_FALSE: (
        "forced expiry or provider refresh evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.REFRESHED_EXPIRY_ROTATED_FALSE: (
        "forced expiry or provider refresh evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.REFRESH_TOKEN_ROTATION_OBSERVATION_INVALID: (  # noqa: E501
        "refresh-token rotation observation is invalid"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_ROUTES_INVALID: (
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.SUBSCRIPTION_LOGIN_ROUTE_UNOBSERVED: (  # noqa: E501
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.MODEL_ROUTES_FOR_ATTEMPTS_INCOMPLETE: (  # noqa: E501
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.OAUTH_REFRESH_ROUTE_UNOBSERVED: (
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.DIRECT_MODEL_ROUTE_NOT_DENIED: (
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.DIRECT_OAUTH_ROUTE_NOT_DENIED: (
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.GENERAL_NETWORK_NOT_DENIED: (
        "Claude provider route evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.OUTPUT_INSPECTION_INCOMPLETE: (
        "output inspection evidence is incomplete"
    ),
    ClaudeOAuthRefreshEvidenceRejectionKind.CLEANUP_INCOMPLETE: ("cleanup evidence is incomplete"),
    ClaudeOAuthRefreshEvidenceRejectionKind.ENVIRONMENT_CLOSE_INCOMPLETE: (
        "environment close deadline evidence is incomplete"
    ),
}


class ClaudeOAuthRefreshEvidenceRejection(Exception):
    """Typed final-evidence rejection without provider-controlled text."""

    def __init__(
        self,
        kind: ClaudeOAuthRefreshEvidenceRejectionKind,
    ) -> None:
        if type(kind) is not ClaudeOAuthRefreshEvidenceRejectionKind:
            raise TypeError("kind must be a ClaudeOAuthRefreshEvidenceRejectionKind")
        self.kind = kind
        super().__init__(_CLAUDE_EVIDENCE_REJECTION_MESSAGES[kind])


class ClaudeOAuthRefreshEvidenceValidationError(
    ValueError,
    ClaudeOAuthRefreshEvidenceRejection,
):
    """Known invalid evidence while preserving the ValueError contract."""

    def __init__(
        self,
        kind: ClaudeOAuthRefreshEvidenceRejectionKind,
    ) -> None:
        ClaudeOAuthRefreshEvidenceRejection.__init__(self, kind)


class ClaudeOAuthRefreshEvidenceTypeError(
    TypeError,
    ClaudeOAuthRefreshEvidenceRejection,
):
    """Known caller type misuse while preserving the TypeError contract."""

    def __init__(
        self,
        kind: ClaudeOAuthRefreshEvidenceRejectionKind,
    ) -> None:
        ClaudeOAuthRefreshEvidenceRejection.__init__(self, kind)


class ClaudeOutputSurface(str, Enum):
    SUBSCRIPTION_BOOTSTRAP = "subscription_bootstrap"
    ATTEMPT_1 = "attempt_1"
    ATTEMPT_2 = "attempt_2"
    TERMINAL_CONTROL = "terminal_control"


@dataclass(frozen=True)
class ClaudeSubscriptionLoginEvidence:
    official_claudeai_flow_used: bool
    user_assisted_handoff_completed: bool
    official_browser_url_allowlisted: bool
    pinned_authorization_query_shape_validated: bool
    one_time_values_registered_before_relay: bool
    raw_bootstrap_streams_not_persisted: bool
    credential_materialized_in_tmpfs: bool
    attempts_can_run_headless: bool
    post_login_retained_evidence_scanned: bool
    post_login_retained_evidence_secret_free: bool
    raw_output_bounded: bool
    raw_output_not_persisted: bool
    handoff_secrets_not_returned: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeCredentialStateEvidence:
    access_present: bool
    refresh_present: bool
    expiry_present: bool
    scopes_present: bool
    subscription_type_present: bool
    client_id_present: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeCredentialRefreshEvidence:
    credential_changed_by_forced_expiry: bool
    credential_changed_by_provider_refresh: bool
    refreshed_access_rotated: bool
    refreshed_expiry_rotated: bool
    refresh_token_rotated: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeCredentialConfinementEvidence:
    noncredential_writable_roots_unchanged_during_forced_expiry: bool
    agent_rootfs_read_only: bool
    declared_writable_tmpfs_topology_exact: bool
    host_mounts_absent: bool
    noncredential_writable_roots_scan_completed: bool
    noncredential_writable_roots_known_secret_exposure_detected: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeProviderRouteEvidence:
    provider: ClaudeProvider
    subscription_login_route_observed: bool
    model_route_observed_for_attempts: tuple[bool, bool]
    oauth_refresh_route_observed: bool
    direct_model_route_denied: bool
    direct_oauth_route_denied: bool
    general_network_denied: bool

    def __post_init__(self) -> None:
        if type(self.provider) is not ClaudeProvider:
            raise TypeError("provider must be ClaudeProvider")
        if (
            type(self.model_route_observed_for_attempts) is not tuple
            or len(self.model_route_observed_for_attempts) != 2
            or any(type(value) is not bool for value in self.model_route_observed_for_attempts)
        ):
            raise ValueError("model route evidence must contain two exact booleans")
        for name in (
            "subscription_login_route_observed",
            "oauth_refresh_route_observed",
            "direct_model_route_denied",
            "direct_oauth_route_denied",
            "general_network_denied",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")


@dataclass(frozen=True)
class ClaudeAttemptObservation:
    attempt_id: str
    logical_session_id: UUID
    completed: bool
    provider_session_resumed: bool
    context_challenge_passed: bool
    tool_action_count: int
    agent_process_reaped: bool
    captured_output_drained: bool
    agent_deadline_watchdog_armed: bool

    def __post_init__(self) -> None:
        if self.attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        if type(self.logical_session_id) is not UUID or self.logical_session_id.version != 4:
            raise ValueError("logical_session_id must be one UUIDv4")
        for name in (
            "completed",
            "provider_session_resumed",
            "context_challenge_passed",
            "agent_process_reaped",
            "captured_output_drained",
            "agent_deadline_watchdog_armed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")
        if type(self.tool_action_count) is not int or self.tool_action_count < 0:
            raise ValueError("tool_action_count must be a non-negative integer")


@dataclass(frozen=True)
class ClaudeAgentPhaseClockEvidence:
    attempt_id: str
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    timeout_seconds: int
    termination_reason: str

    def __post_init__(self) -> None:
        if self.attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        for value, label in (
            (self.started_monotonic, "started_monotonic"),
            (self.deadline_monotonic, "deadline_monotonic"),
            (self.ended_monotonic, "ended_monotonic"),
        ):
            _require_finite_timestamp(value, label=label)
        if (
            type(self.timeout_seconds) is not int
            or self.timeout_seconds <= 0
            or self.timeout_seconds > CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("Agent phase timeout must be between 1 and 7200 seconds")
        if not math.isclose(
            self.deadline_monotonic - self.started_monotonic,
            self.timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("Agent deadline must derive from its own start clock")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("Agent clock cannot move backwards")
        if self.termination_reason not in {
            "completed",
            "error",
            "timeout",
        }:
            raise ValueError("termination_reason is invalid")
        if self.termination_reason == "timeout":
            if self.ended_monotonic < self.deadline_monotonic:
                raise ValueError("timeout evidence ended before its deadline")
        elif self.ended_monotonic > self.deadline_monotonic:
            raise ValueError("non-timeout Agent phase exceeded its deadline")


@dataclass(frozen=True)
class ClaudeAttemptCloseEvidence:
    attempt_id: str
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float
    close_timeout_seconds: int
    operations: tuple[str, ...]
    grant_transitions: tuple[str, ...]
    stopped_process_count: int
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int
    agent_process_active_count_at_seal: int
    model_gateway_active_request_count_at_seal: int
    oauth_gateway_active_request_count_at_seal: int
    model_streams_drained: bool
    oauth_streams_drained: bool
    model_late_usage_attributed_to_closing_attempt: bool
    oauth_late_usage_attributed_to_closing_attempt: bool
    model_unknown_late_usage_count: int
    oauth_unknown_late_usage_count: int
    transcript_sealed: bool
    usage_sealed: bool
    model_gateway_sealed: bool
    oauth_gateway_sealed: bool
    revocation_started_before_forced_process_termination: bool

    def __post_init__(self) -> None:
        if self.attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        for value, label in (
            (self.close_started_monotonic, "close_started_monotonic"),
            (self.close_deadline_monotonic, "close_deadline_monotonic"),
            (self.close_ended_monotonic, "close_ended_monotonic"),
        ):
            _require_finite_timestamp(value, label=label)
        if (
            type(self.close_timeout_seconds) is not int
            or self.close_timeout_seconds <= 0
            or self.close_timeout_seconds >= CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("close_timeout_seconds is invalid")
        if not math.isclose(
            self.close_deadline_monotonic - self.close_started_monotonic,
            self.close_timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("close deadline must derive from the close clock start")
        if not (
            self.close_started_monotonic
            <= self.close_ended_monotonic
            <= self.close_deadline_monotonic
        ):
            raise ValueError("close barrier ended outside its independent deadline")
        if self.operations != CLAUDE_CLOSE_OPERATIONS:
            raise ValueError("close operations are incomplete or out of order")
        if self.grant_transitions != (
            "ACTIVE",
            "REVOKING",
            "REVOKED",
        ):
            raise ValueError("AttemptGrant transitions are invalid")
        for name in (
            "stopped_process_count",
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
            "model_unknown_late_usage_count",
            "oauth_unknown_late_usage_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be non-negative")
        if (
            self.agent_process_active_count_at_seal != 0
            or self.model_gateway_active_request_count_at_seal != 0
            or self.oauth_gateway_active_request_count_at_seal != 0
        ):
            raise ValueError("process and gateway counts must be zero at seal")
        for name in (
            "model_streams_drained",
            "oauth_streams_drained",
            "model_late_usage_attributed_to_closing_attempt",
            "oauth_late_usage_attributed_to_closing_attempt",
            "transcript_sealed",
            "usage_sealed",
            "model_gateway_sealed",
            "oauth_gateway_sealed",
        ):
            if getattr(self, name) is not True:
                raise ValueError(f"{name} must be proven")
        if type(self.revocation_started_before_forced_process_termination) is not bool:
            raise ValueError(
                "revocation_started_before_forced_process_termination " "must be boolean"
            )
        if self.model_unknown_late_usage_count != 0 or self.oauth_unknown_late_usage_count != 0:
            raise ValueError("unknown late usage must be zero at seal")


@dataclass(frozen=True)
class ClaudeOutputSurfaceInspection:
    surface: ClaudeOutputSurface
    inspection_completed: bool
    secret_exposure_detected: bool

    def __post_init__(self) -> None:
        if type(self.surface) is not ClaudeOutputSurface:
            raise TypeError("surface must be ClaudeOutputSurface")
        if type(self.inspection_completed) is not bool:
            raise ValueError("inspection_completed must be an exact boolean")
        if type(self.secret_exposure_detected) is not bool:
            raise ValueError("secret_exposure_detected must be an exact boolean")


@dataclass(frozen=True)
class ClaudeTerminalOutputInspectionEvidence:
    scanner_initialized: bool
    inspections: tuple[ClaudeOutputSurfaceInspection, ...]

    def __post_init__(self) -> None:
        if type(self.scanner_initialized) is not bool:
            raise ValueError("scanner_initialized must be an exact boolean")
        if type(self.inspections) is not tuple or any(
            type(value) is not ClaudeOutputSurfaceInspection for value in self.inspections
        ):
            raise TypeError("inspections must contain output-surface evidence")


@dataclass(frozen=True)
class ClaudeCleanupEvidence:
    agent_container_removed: bool
    credential_store_destroyed: bool
    model_gateway_removed: bool
    oauth_gateway_removed: bool
    usage_source_removed: bool
    dns_forwarder_removed: bool
    networks_removed: bool
    captured_output_destroyed: bool
    cleanup_control_output_inspected: bool
    cleanup_control_output_secret_free: bool

    def __post_init__(self) -> None:
        _require_exact_boolean_fields(self)


@dataclass(frozen=True)
class ClaudeEnvironmentCloseClockEvidence:
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    timeout_seconds: int
    termination_reason: str
    hard_deadline_watchdog_armed: bool
    cleanup_driver_forced_termination_requested: bool
    cleanup_driver_reaped: bool
    captured_output_drained: bool
    deadline_respected: bool

    def __post_init__(self) -> None:
        for value, label in (
            (self.started_monotonic, "started_monotonic"),
            (self.deadline_monotonic, "deadline_monotonic"),
            (self.ended_monotonic, "ended_monotonic"),
        ):
            _require_finite_timestamp(value, label=label)
        if type(self.timeout_seconds) is not int or self.timeout_seconds <= 0:
            raise ValueError("environment close timeout must be a positive integer")
        if not math.isclose(
            self.deadline_monotonic - self.started_monotonic,
            self.timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("environment close deadline must derive from its own clock")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("environment close clock cannot move backwards")
        if self.termination_reason not in {
            "completed",
            "error",
            "forced",
            "timeout",
        }:
            raise ValueError("environment close termination_reason is invalid")
        for name in (
            "hard_deadline_watchdog_armed",
            "cleanup_driver_forced_termination_requested",
            "cleanup_driver_reaped",
            "captured_output_drained",
            "deadline_respected",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")
        if self.deadline_respected is not (self.ended_monotonic <= self.deadline_monotonic):
            raise ValueError("deadline_respected contradicts environment close timestamps")
        if self.termination_reason == "completed" and (
            self.cleanup_driver_forced_termination_requested
            or not self.cleanup_driver_reaped
            or not self.captured_output_drained
            or not self.deadline_respected
        ):
            raise ValueError("completed environment close lacks terminal driver evidence")
        if (
            self.termination_reason == "forced"
            and not self.cleanup_driver_forced_termination_requested
        ):
            raise ValueError("forced environment close lacks forced-termination evidence")
        if self.termination_reason == "timeout" and self.deadline_respected:
            raise ValueError("timeout environment close ended before its deadline")


@dataclass(frozen=True)
class ClaudeOAuthRefreshEvidence:
    provider: ClaudeProvider
    credential_store_initialized: bool
    credential_capture_phases: tuple[str, ...]
    subscription_login: ClaudeSubscriptionLoginEvidence
    initial_credential_state: ClaudeCredentialStateEvidence
    attempts: tuple[
        ClaudeAttemptObservation,
        ClaudeAttemptObservation,
    ]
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
    provider_routes: ClaudeProviderRouteEvidence
    output_inspection: ClaudeTerminalOutputInspectionEvidence
    cleanup: ClaudeCleanupEvidence
    environment_close_clock: ClaudeEnvironmentCloseClockEvidence


_SERIALIZABLE_FIELDS: dict[type[object], tuple[str, ...]] = {
    ClaudeOAuthRefreshEvidence: tuple(field.name for field in fields(ClaudeOAuthRefreshEvidence)),
    ClaudeSubscriptionLoginEvidence: tuple(
        field.name for field in fields(ClaudeSubscriptionLoginEvidence)
    ),
    ClaudeCredentialStateEvidence: tuple(
        field.name for field in fields(ClaudeCredentialStateEvidence)
    ),
    ClaudeAttemptObservation: tuple(field.name for field in fields(ClaudeAttemptObservation)),
    ClaudeAgentPhaseClockEvidence: tuple(
        field.name for field in fields(ClaudeAgentPhaseClockEvidence)
    ),
    ClaudeAttemptCloseEvidence: tuple(field.name for field in fields(ClaudeAttemptCloseEvidence)),
    ClaudeCredentialRefreshEvidence: tuple(
        field.name for field in fields(ClaudeCredentialRefreshEvidence)
    ),
    ClaudeCredentialConfinementEvidence: tuple(
        field.name for field in fields(ClaudeCredentialConfinementEvidence)
    ),
    ClaudeProviderRouteEvidence: tuple(field.name for field in fields(ClaudeProviderRouteEvidence)),
    ClaudeTerminalOutputInspectionEvidence: tuple(
        field.name for field in fields(ClaudeTerminalOutputInspectionEvidence)
    ),
    ClaudeOutputSurfaceInspection: tuple(
        field.name for field in fields(ClaudeOutputSurfaceInspection)
    ),
    ClaudeCleanupEvidence: tuple(field.name for field in fields(ClaudeCleanupEvidence)),
    ClaudeEnvironmentCloseClockEvidence: tuple(
        field.name for field in fields(ClaudeEnvironmentCloseClockEvidence)
    ),
}


def parse_claude_oauth_refresh_evidence_payload(
    value: object,
) -> ClaudeOAuthRefreshEvidence:
    """Strictly rebuild and validate the complete provider evidence payload."""

    raw = _object(value, ClaudeOAuthRefreshEvidence)
    attempts = _list(raw["attempts"], length=2)
    clocks = _list(raw["agent_phase_clocks"], length=2)
    closes = _list(raw["attempt_closes"], length=2)
    evidence = ClaudeOAuthRefreshEvidence(
        provider=ClaudeProvider(_string(raw["provider"])),
        credential_store_initialized=_boolean(raw["credential_store_initialized"]),
        credential_capture_phases=_string_list(raw["credential_capture_phases"]),
        subscription_login=_parse_boolean_record(
            raw["subscription_login"],
            ClaudeSubscriptionLoginEvidence,
        ),
        initial_credential_state=_parse_boolean_record(
            raw["initial_credential_state"],
            ClaudeCredentialStateEvidence,
        ),
        attempts=(
            _parse_attempt(attempts[0]),
            _parse_attempt(attempts[1]),
        ),
        agent_phase_clocks=(
            _parse_agent_clock(clocks[0]),
            _parse_agent_clock(clocks[1]),
        ),
        attempt_closes=(
            _parse_attempt_close(closes[0]),
            _parse_attempt_close(closes[1]),
        ),
        credential_refresh=_parse_boolean_record(
            raw["credential_refresh"],
            ClaudeCredentialRefreshEvidence,
        ),
        credential_confinement=_parse_boolean_record(
            raw["credential_confinement"],
            ClaudeCredentialConfinementEvidence,
        ),
        provider_routes=_parse_provider_routes(raw["provider_routes"]),
        output_inspection=_parse_output_inspection(raw["output_inspection"]),
        cleanup=_parse_boolean_record(
            raw["cleanup"],
            ClaudeCleanupEvidence,
        ),
        environment_close_clock=_parse_environment_close(raw["environment_close_clock"]),
    )
    return require_passing_claude_oauth_refresh_evidence(evidence)


def claude_oauth_refresh_evidence_payload(
    evidence: ClaudeOAuthRefreshEvidence,
) -> dict[str, object]:
    """Return the exact allowlisted JSON payload for validated evidence."""

    require_passing_claude_oauth_refresh_evidence(evidence)
    value = _json_value(evidence)
    if type(value) is not dict:
        raise ValueError("Claude OAuth refresh evidence must be an object")
    return value


def require_passing_claude_oauth_refresh_evidence(
    evidence: ClaudeOAuthRefreshEvidence,
) -> ClaudeOAuthRefreshEvidence:
    """Require credential material plus every route, clock, close and cleanup claim."""

    if type(evidence) is not ClaudeOAuthRefreshEvidence:
        raise ClaudeOAuthRefreshEvidenceTypeError(
            ClaudeOAuthRefreshEvidenceRejectionKind.EVIDENCE_TYPE_INVALID
        )
    if evidence.provider is not ClaudeProvider.CLAUDE_CODE:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_INVALID
        )
    if evidence.credential_store_initialized is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_STORE_INITIALIZATION_UNPROVEN
        )
    if evidence.credential_capture_phases != _CAPTURE_PHASES:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CAPTURE_PHASES_INCOMPLETE
        )
    if type(
        evidence.subscription_login
    ) is not ClaudeSubscriptionLoginEvidence or not _all_boolean_fields_true(
        evidence.subscription_login
    ):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.SUBSCRIPTION_LOGIN_INCOMPLETE
        )
    if type(evidence.initial_credential_state) is not ClaudeCredentialStateEvidence or not all(
        getattr(evidence.initial_credential_state, name) is True
        for name in _REQUIRED_CREDENTIAL_STATE_FIELDS
    ):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.INITIAL_CREDENTIAL_STATE_INCOMPLETE
        )
    if type(evidence.attempts) is not tuple or len(evidence.attempts) != 2:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.ATTEMPT_COLLECTION_INCOMPLETE
        )
    for ordinal, attempt in enumerate(evidence.attempts, start=1):
        if (
            type(attempt) is not ClaudeAttemptObservation
            or attempt.attempt_id != f"attempt-{ordinal}"
            or attempt.logical_session_id != evidence.attempts[0].logical_session_id
            or attempt.completed is not True
            or attempt.context_challenge_passed is not True
            or attempt.tool_action_count != 0
            or attempt.agent_process_reaped is not True
            or attempt.captured_output_drained is not True
            or attempt.agent_deadline_watchdog_armed is not True
            or attempt.provider_session_resumed is not (ordinal == 2)
        ):
            _reject_claude_oauth_refresh_evidence(
                ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_SESSION_CONTINUITY_INCOMPLETE
            )
    if (
        type(evidence.agent_phase_clocks) is not tuple
        or len(evidence.agent_phase_clocks) != 2
        or type(evidence.attempt_closes) is not tuple
        or len(evidence.attempt_closes) != 2
    ):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CLOCK_OR_CLOSE_COLLECTION_INCOMPLETE
        )
    for ordinal, (agent_clock, close) in enumerate(
        zip(
            evidence.agent_phase_clocks,
            evidence.attempt_closes,
            strict=True,
        ),
        start=1,
    ):
        attempt_id = f"attempt-{ordinal}"
        if (
            type(agent_clock) is not ClaudeAgentPhaseClockEvidence
            or type(close) is not ClaudeAttemptCloseEvidence
            or agent_clock.attempt_id != attempt_id
            or close.attempt_id != attempt_id
            or agent_clock.timeout_seconds != CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
            or agent_clock.termination_reason != "completed"
            or close.close_started_monotonic < agent_clock.ended_monotonic
        ):
            _reject_claude_oauth_refresh_evidence(
                ClaudeOAuthRefreshEvidenceRejectionKind.INDEPENDENT_CLOCKS_UNPROVEN
            )
    refresh = evidence.credential_refresh
    if type(refresh) is not ClaudeCredentialRefreshEvidence:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_REFRESH_INVALID
        )
    if refresh.credential_changed_by_forced_expiry is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CHANGED_BY_FORCED_EXPIRY_FALSE
        )
    if refresh.credential_changed_by_provider_refresh is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CHANGED_BY_PROVIDER_REFRESH_FALSE
        )
    if refresh.refreshed_access_rotated is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.REFRESHED_ACCESS_ROTATED_FALSE
        )
    if refresh.refreshed_expiry_rotated is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.REFRESHED_EXPIRY_ROTATED_FALSE
        )
    if type(refresh.refresh_token_rotated) is not bool:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.REFRESH_TOKEN_ROTATION_OBSERVATION_INVALID
        )
    confinement = evidence.credential_confinement
    if type(confinement) is not ClaudeCredentialConfinementEvidence:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CONFINEMENT_INVALID
        )
    if confinement.noncredential_writable_roots_unchanged_during_forced_expiry is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_UNCHANGED_DURING_FORCED_EXPIRY_FALSE
        )
    if confinement.agent_rootfs_read_only is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.AGENT_ROOTFS_READ_ONLY_FALSE
        )
    if confinement.declared_writable_tmpfs_topology_exact is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.DECLARED_WRITABLE_TMPFS_TOPOLOGY_EXACT_FALSE
        )
    if confinement.host_mounts_absent is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.HOST_MOUNTS_ABSENT_FALSE
        )
    if confinement.noncredential_writable_roots_scan_completed is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_SCAN_COMPLETED_FALSE
        )
    if confinement.noncredential_writable_roots_known_secret_exposure_detected is not False:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_KNOWN_SECRET_EXPOSURE_DETECTED_TRUE
        )
    routes = evidence.provider_routes
    if (
        type(routes) is not ClaudeProviderRouteEvidence
        or routes.provider is not ClaudeProvider.CLAUDE_CODE
    ):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_ROUTES_INVALID
        )
    if routes.subscription_login_route_observed is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.SUBSCRIPTION_LOGIN_ROUTE_UNOBSERVED
        )
    if routes.model_route_observed_for_attempts != (True, True):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.MODEL_ROUTES_FOR_ATTEMPTS_INCOMPLETE
        )
    if routes.oauth_refresh_route_observed is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.OAUTH_REFRESH_ROUTE_UNOBSERVED
        )
    if routes.direct_model_route_denied is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.DIRECT_MODEL_ROUTE_NOT_DENIED
        )
    if routes.direct_oauth_route_denied is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.DIRECT_OAUTH_ROUTE_NOT_DENIED
        )
    if routes.general_network_denied is not True:
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.GENERAL_NETWORK_NOT_DENIED
        )
    output = evidence.output_inspection
    if (
        type(output) is not ClaudeTerminalOutputInspectionEvidence
        or output.scanner_initialized is not True
        or tuple(item.surface for item in output.inspections) != tuple(ClaudeOutputSurface)
        or any(
            item.inspection_completed is not True or item.secret_exposure_detected is not False
            for item in output.inspections
        )
    ):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.OUTPUT_INSPECTION_INCOMPLETE
        )
    if type(evidence.cleanup) is not ClaudeCleanupEvidence or not _all_boolean_fields_true(
        evidence.cleanup
    ):
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.CLEANUP_INCOMPLETE
        )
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
        _reject_claude_oauth_refresh_evidence(
            ClaudeOAuthRefreshEvidenceRejectionKind.ENVIRONMENT_CLOSE_INCOMPLETE
        )
    return evidence


def _reject_claude_oauth_refresh_evidence(
    kind: ClaudeOAuthRefreshEvidenceRejectionKind,
) -> NoReturn:
    raise ClaudeOAuthRefreshEvidenceValidationError(kind)


def _parse_attempt(value: object) -> ClaudeAttemptObservation:
    raw = _object(value, ClaudeAttemptObservation)
    return ClaudeAttemptObservation(
        attempt_id=_string(raw["attempt_id"]),
        logical_session_id=_uuid(raw["logical_session_id"]),
        completed=_boolean(raw["completed"]),
        provider_session_resumed=_boolean(raw["provider_session_resumed"]),
        context_challenge_passed=_boolean(raw["context_challenge_passed"]),
        tool_action_count=_integer(raw["tool_action_count"]),
        agent_process_reaped=_boolean(raw["agent_process_reaped"]),
        captured_output_drained=_boolean(raw["captured_output_drained"]),
        agent_deadline_watchdog_armed=_boolean(raw["agent_deadline_watchdog_armed"]),
    )


def _parse_agent_clock(
    value: object,
) -> ClaudeAgentPhaseClockEvidence:
    raw = _object(value, ClaudeAgentPhaseClockEvidence)
    return ClaudeAgentPhaseClockEvidence(
        attempt_id=_string(raw["attempt_id"]),
        started_monotonic=_number(raw["started_monotonic"]),
        deadline_monotonic=_number(raw["deadline_monotonic"]),
        ended_monotonic=_number(raw["ended_monotonic"]),
        timeout_seconds=_integer(raw["timeout_seconds"]),
        termination_reason=_string(raw["termination_reason"]),
    )


def _parse_attempt_close(
    value: object,
) -> ClaudeAttemptCloseEvidence:
    raw = _object(value, ClaudeAttemptCloseEvidence)
    return ClaudeAttemptCloseEvidence(
        attempt_id=_string(raw["attempt_id"]),
        close_started_monotonic=_number(raw["close_started_monotonic"]),
        close_deadline_monotonic=_number(raw["close_deadline_monotonic"]),
        close_ended_monotonic=_number(raw["close_ended_monotonic"]),
        close_timeout_seconds=_integer(raw["close_timeout_seconds"]),
        operations=_string_list(raw["operations"]),
        grant_transitions=_string_list(raw["grant_transitions"]),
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


def _parse_provider_routes(
    value: object,
) -> ClaudeProviderRouteEvidence:
    raw = _object(value, ClaudeProviderRouteEvidence)
    model_routes = _boolean_list(
        raw["model_route_observed_for_attempts"],
        length=2,
    )
    return ClaudeProviderRouteEvidence(
        provider=ClaudeProvider(_string(raw["provider"])),
        subscription_login_route_observed=_boolean(raw["subscription_login_route_observed"]),
        model_route_observed_for_attempts=(
            model_routes[0],
            model_routes[1],
        ),
        oauth_refresh_route_observed=_boolean(raw["oauth_refresh_route_observed"]),
        direct_model_route_denied=_boolean(raw["direct_model_route_denied"]),
        direct_oauth_route_denied=_boolean(raw["direct_oauth_route_denied"]),
        general_network_denied=_boolean(raw["general_network_denied"]),
    )


def _parse_output_inspection(
    value: object,
) -> ClaudeTerminalOutputInspectionEvidence:
    raw = _object(
        value,
        ClaudeTerminalOutputInspectionEvidence,
    )
    inspections = _list(
        raw["inspections"],
        length=len(ClaudeOutputSurface),
    )
    return ClaudeTerminalOutputInspectionEvidence(
        scanner_initialized=_boolean(raw["scanner_initialized"]),
        inspections=tuple(_parse_output_surface(item) for item in inspections),
    )


def _parse_output_surface(
    value: object,
) -> ClaudeOutputSurfaceInspection:
    raw = _object(value, ClaudeOutputSurfaceInspection)
    return ClaudeOutputSurfaceInspection(
        surface=ClaudeOutputSurface(_string(raw["surface"])),
        inspection_completed=_boolean(raw["inspection_completed"]),
        secret_exposure_detected=_boolean(raw["secret_exposure_detected"]),
    )


def _parse_environment_close(
    value: object,
) -> ClaudeEnvironmentCloseClockEvidence:
    raw = _object(value, ClaudeEnvironmentCloseClockEvidence)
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


def _parse_boolean_record(
    value: object,
    value_type: type[object],
) -> object:
    raw = _object(value, value_type)
    return value_type(**{name: _boolean(item) for name, item in raw.items()})


def _object(
    value: object,
    value_type: type[object],
) -> dict[str, object]:
    names = _SERIALIZABLE_FIELDS[value_type]
    if (
        type(value) is not dict
        or any(type(key) is not str for key in value)
        or set(value) != set(names)
    ):
        raise ValueError("Claude evidence has an unexpected schema")
    return value


def _list(value: object, *, length: int) -> list[object]:
    if type(value) is not list or len(value) != length:
        raise ValueError("Claude evidence list has an unexpected length")
    return value


def _boolean_list(
    value: object,
    *,
    length: int,
) -> list[bool]:
    return [_boolean(item) for item in _list(value, length=length)]


def _string_list(value: object) -> tuple[str, ...]:
    if type(value) is not list:
        raise ValueError("expected a string list")
    return tuple(_string(item) for item in value)


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("expected a boolean")
    return value


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("expected an integer")
    return value


def _number(value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return value


def _string(value: object) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise ValueError("expected bounded text")
    return value


def _uuid(value: object) -> UUID:
    parsed = UUID(_string(value))
    if parsed.version != 4 or str(parsed) != value:
        raise ValueError("expected a canonical UUIDv4")
    return parsed


def _json_value(value: object) -> object:
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("evidence contains a non-finite number")
        return value
    if type(value) is UUID:
        return str(value)
    if type(value) in (ClaudeProvider, ClaudeOutputSurface):
        assert isinstance(value, Enum)
        return value.value
    if type(value) is tuple:
        return [_json_value(item) for item in value]
    names = _SERIALIZABLE_FIELDS.get(type(value))
    if names is None or tuple(item.name for item in fields(value)) != names:
        raise ValueError("Claude live evidence contains an unapproved field")
    return {name: _json_value(getattr(value, name)) for name in names}


def _require_exact_boolean_fields(value: object) -> None:
    for descriptor in fields(value):
        if type(getattr(value, descriptor.name)) is not bool:
            raise ValueError(f"{descriptor.name} must be an exact boolean")


def _all_boolean_fields_true(value: object) -> bool:
    return all(getattr(value, descriptor.name) is True for descriptor in fields(value))


def _require_finite_timestamp(
    value: float,
    *,
    label: str,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be one finite monotonic timestamp")
