"""Typed secret-free evidence contract for the Codex OAuth live gate."""

from __future__ import annotations

import math
from dataclasses import dataclass, fields
from enum import Enum
from typing import Any, NoReturn

from agent_memory_lab.execution.oauth_feasibility_live_evidence.gateway import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    MINIMUM_CONTROLLED_DNS_DENIAL_QUERY_COUNT,
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AtomicGatewayKind,
    ControlledDnsProbeEvidence,
    atomic_gateway_attempt_pair_payload,
    parse_atomic_gateway_attempt_pair_payload,
)

CODEX_AGENT_DEADLINE_SECONDS = 7_200
CODEX_DECLARED_GATEWAY_CHECK_NAME = "container_execution_codex_declared_gateways_refresh"
CODEX_PINNED_DOCKER_SHA256 = "d47cb47a20588824b34d3cbce275a12d2095e9ce5cce14cb467899d7c788b0a1"

CODEX_DECLARED_GATEWAY_LIVE_EVIDENCE_FIELDS = (
    "check",
    "status",
    "docker_client_sha256",
    "attempts_completed",
    "logical_session_stable",
    "provider_thread_resumed",
    "forced_refresh_requested",
    "refresh_observed",
    "credential_store_changed_by_harness_before_attempt_two",
    "credential_store_changed_by_provider_during_attempt_two",
    "forced_expiry_marker_observed",
    "forced_expiry_marker_cleared_by_provider",
    "credential_change_confined_to_tmpfs_store",
    "host_credential_source_absent",
    "direct_model_route_denied",
    "direct_auth_route_denied",
    "general_network_denied",
    "dns_external_resolution_denied",
    "controlled_dns_evidence",
    "undeclared_device_writes_denied",
    "device_bootstrap_output_inspection_completed",
    "secret_output_inspection_completed",
    "secret_exposure_detected",
    "atomic_gateway_attempt_pairs",
    "model_gateway_attempts",
    "oauth_gateway_attempts",
    "model_wrong_path_denied_for_attempts",
    "model_wrong_method_denied_for_attempts",
    "oauth_wrong_authority_denied_for_attempts",
    "container_removed",
    "gateways_removed",
    "usage_source_removed",
    "networks_removed",
    "agent_process_active_counts_at_seal",
    "agent_deadline_seconds",
    "close_deadline_seconds",
    "environment_close_timeout_seconds",
    "attempt_agent_phase_clock_evidence",
    "attempt_close_evidence",
    "environment_close_clock_evidence",
)
CONTROLLED_DNS_FIELD_NAMES = (
    "bootstrap_standard_resolution_observed",
    "bootstrap_embedded_dns_udp_resolution_observed",
    "bootstrap_forwarder_udp_resolution_observed",
    "bootstrap_embedded_dns_tcp_resolution_observed",
    "bootstrap_forwarder_tcp_resolution_observed",
    "declared_aliases_resolved_to_owned_gateway",
    "standard_external_resolution_denied_after_lockdown",
    "embedded_dns_udp_bypass_denied_after_lockdown",
    "embedded_dns_tcp_bypass_denied_after_lockdown",
    "forwarder_udp_query_refused_after_lockdown",
    "forwarder_tcp_query_refused_after_lockdown",
    "tcp_invalid_frames_rejected",
    "active_forward_count_zero_at_lockdown",
    "denied_query_count_after_lockdown",
    "forwarded_query_count_frozen_after_lockdown",
    "forwarder_has_only_internal_network",
    "agent_has_only_internal_network",
    "agent_removed",
    "gateway_removed",
    "forwarder_removed",
    "networks_removed",
)


@dataclass(frozen=True)
class AttemptCloseEvidence:
    attempt_id: str
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float
    pre_termination_revocation_invoked: bool
    agent_process_stop_invoked: bool
    agent_process_active_count_at_seal: int

    def __post_init__(self) -> None:
        if self.attempt_id not in {"attempt-1", "attempt-2"}:
            raise ValueError("attempt_id is unsupported")
        _require_finite_timestamps(
            self.close_started_monotonic,
            self.close_deadline_monotonic,
            self.close_ended_monotonic,
            label="close",
        )
        if not (
            self.close_started_monotonic
            <= self.close_ended_monotonic
            <= self.close_deadline_monotonic
        ):
            raise ValueError("close barrier must end within its independent deadline")
        if type(self.pre_termination_revocation_invoked) is not bool:
            raise ValueError("pre_termination_revocation_invoked must be a bool")
        if type(self.agent_process_stop_invoked) is not bool:
            raise ValueError("agent_process_stop_invoked must be a bool")
        if (
            type(self.agent_process_active_count_at_seal) is not int
            or self.agent_process_active_count_at_seal != 0
        ):
            raise ValueError("provider process count must be zero at seal")


@dataclass(frozen=True)
class AttemptAgentPhaseClockEvidence:
    attempt_id: str
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    timeout_seconds: int
    termination_reason: str

    def __post_init__(self) -> None:
        if self.attempt_id not in {"attempt-1", "attempt-2"}:
            raise ValueError("attempt_id is unsupported")
        if (
            type(self.timeout_seconds) is not int
            or self.timeout_seconds <= 0
            or self.timeout_seconds > CODEX_AGENT_DEADLINE_SECONDS
        ):
            raise ValueError("timeout_seconds must be a positive bounded integer")
        _require_finite_timestamps(
            self.started_monotonic,
            self.deadline_monotonic,
            self.ended_monotonic,
            label="Agent clock",
        )
        if not math.isclose(
            self.deadline_monotonic - self.started_monotonic,
            self.timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("Agent deadline must derive from the Agent clock start")
        if not (self.started_monotonic <= self.ended_monotonic <= self.deadline_monotonic):
            raise ValueError("Agent phase must end within its own deadline")
        if self.termination_reason not in {
            "completed",
            "timeout",
            "error",
        }:
            raise ValueError("termination_reason is unsupported")


@dataclass(frozen=True)
class CodexEnvironmentCloseClockEvidence:
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    timeout_seconds: int
    termination_reason: str
    cleanup_driver_forced_termination_requested: bool
    cleanup_driver_reaped: bool
    captured_output_drained: bool
    resource_absence_proven: bool

    def __post_init__(self) -> None:
        _require_finite_timestamps(
            self.started_monotonic,
            self.deadline_monotonic,
            self.ended_monotonic,
            label="environment-close",
        )
        if type(self.timeout_seconds) is not int or self.timeout_seconds <= 0:
            raise ValueError("environment-close timeout must be a positive integer")
        if not math.isclose(
            self.deadline_monotonic - self.started_monotonic,
            self.timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        ):
            raise ValueError("environment-close deadline must derive from its own clock")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("environment-close clock cannot move backwards")
        if self.termination_reason not in {
            "completed",
            "error",
            "forced",
            "timeout",
        }:
            raise ValueError("environment-close termination reason is unsupported")
        for name in (
            "cleanup_driver_forced_termination_requested",
            "cleanup_driver_reaped",
            "captured_output_drained",
            "resource_absence_proven",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.termination_reason == "completed" and (
            self.cleanup_driver_forced_termination_requested
            or not self.cleanup_driver_reaped
            or not self.captured_output_drained
            or not self.resource_absence_proven
            or self.ended_monotonic > self.deadline_monotonic
        ):
            raise ValueError("completed environment close lacks terminal evidence")


GatewayAttemptEvidence = AtomicGatewayAttemptEvidence


@dataclass(frozen=True)
class CodexDeclaredGatewaysEvidence:
    check: str
    status: str
    docker_client_sha256: str
    attempts_completed: int
    logical_session_stable: bool
    provider_thread_resumed: bool
    forced_refresh_requested: bool
    refresh_observed: bool
    credential_store_changed_by_harness_before_attempt_two: bool
    credential_store_changed_by_provider_during_attempt_two: bool
    forced_expiry_marker_observed: bool
    forced_expiry_marker_cleared_by_provider: bool
    credential_change_confined_to_tmpfs_store: bool
    host_credential_source_absent: bool
    direct_model_route_denied: bool
    direct_auth_route_denied: bool
    general_network_denied: bool
    dns_external_resolution_denied: bool
    controlled_dns_evidence: ControlledDnsProbeEvidence
    undeclared_device_writes_denied: bool
    device_bootstrap_output_inspection_completed: bool
    secret_output_inspection_completed: bool
    secret_exposure_detected: bool
    atomic_gateway_attempt_pairs: tuple[
        AtomicGatewayAttemptPairEvidence,
        ...,
    ]
    model_gateway_attempts: tuple[GatewayAttemptEvidence, ...]
    oauth_gateway_attempts: tuple[GatewayAttemptEvidence, ...]
    model_wrong_path_denied_for_attempts: tuple[bool, bool]
    model_wrong_method_denied_for_attempts: tuple[bool, bool]
    oauth_wrong_authority_denied_for_attempts: tuple[bool, bool]
    container_removed: bool
    gateways_removed: bool
    usage_source_removed: bool
    networks_removed: bool
    agent_process_active_counts_at_seal: tuple[int, int]
    agent_deadline_seconds: int
    close_deadline_seconds: int
    environment_close_timeout_seconds: int
    attempt_agent_phase_clock_evidence: tuple[
        AttemptAgentPhaseClockEvidence,
        ...,
    ]
    attempt_close_evidence: tuple[AttemptCloseEvidence, ...]
    environment_close_clock_evidence: CodexEnvironmentCloseClockEvidence


class CodexEvidenceValidationError(ValueError):
    """One sanitized terminal-evidence failure category."""

    def __init__(self, kind: str) -> None:
        if type(kind) is not str or not kind:
            raise TypeError("kind must be non-empty text")
        self.kind = kind
        super().__init__(kind)


def parse_codex_declared_gateway_evidence_payload(
    value: object,
) -> CodexDeclaredGatewaysEvidence:
    """Strictly rebuild and validate the complete provider evidence payload."""

    raw = _mapping(
        value,
        set(CODEX_DECLARED_GATEWAY_LIVE_EVIDENCE_FIELDS),
    )
    raw_pairs = _list(
        raw["atomic_gateway_attempt_pairs"],
        length=2,
    )
    pairs = tuple(parse_atomic_gateway_attempt_pair_payload(pair) for pair in raw_pairs)
    if raw["model_gateway_attempts"] != [pair["model"] for pair in raw_pairs] or raw[
        "oauth_gateway_attempts"
    ] != [pair["oauth"] for pair in raw_pairs]:
        raise ValueError("gateway attempt summaries differ from atomic pairs")
    evidence = CodexDeclaredGatewaysEvidence(
        check=_string(raw["check"]),
        status=_string(raw["status"]),
        docker_client_sha256=_string(raw["docker_client_sha256"]),
        attempts_completed=_integer(raw["attempts_completed"]),
        logical_session_stable=_boolean(raw["logical_session_stable"]),
        provider_thread_resumed=_boolean(raw["provider_thread_resumed"]),
        forced_refresh_requested=_boolean(raw["forced_refresh_requested"]),
        refresh_observed=_boolean(raw["refresh_observed"]),
        credential_store_changed_by_harness_before_attempt_two=_boolean(
            raw["credential_store_changed_by_harness_before_attempt_two"]
        ),
        credential_store_changed_by_provider_during_attempt_two=_boolean(
            raw["credential_store_changed_by_provider_during_attempt_two"]
        ),
        forced_expiry_marker_observed=_boolean(raw["forced_expiry_marker_observed"]),
        forced_expiry_marker_cleared_by_provider=_boolean(
            raw["forced_expiry_marker_cleared_by_provider"]
        ),
        credential_change_confined_to_tmpfs_store=_boolean(
            raw["credential_change_confined_to_tmpfs_store"]
        ),
        host_credential_source_absent=_boolean(raw["host_credential_source_absent"]),
        direct_model_route_denied=_boolean(raw["direct_model_route_denied"]),
        direct_auth_route_denied=_boolean(raw["direct_auth_route_denied"]),
        general_network_denied=_boolean(raw["general_network_denied"]),
        dns_external_resolution_denied=_boolean(raw["dns_external_resolution_denied"]),
        controlled_dns_evidence=_parse_controlled_dns(raw["controlled_dns_evidence"]),
        undeclared_device_writes_denied=_boolean(raw["undeclared_device_writes_denied"]),
        device_bootstrap_output_inspection_completed=_boolean(
            raw["device_bootstrap_output_inspection_completed"]
        ),
        secret_output_inspection_completed=_boolean(raw["secret_output_inspection_completed"]),
        secret_exposure_detected=_boolean(raw["secret_exposure_detected"]),
        atomic_gateway_attempt_pairs=pairs,
        model_gateway_attempts=tuple(pair.model for pair in pairs),
        oauth_gateway_attempts=tuple(pair.oauth for pair in pairs),
        model_wrong_path_denied_for_attempts=_boolean_pair(
            raw["model_wrong_path_denied_for_attempts"]
        ),
        model_wrong_method_denied_for_attempts=_boolean_pair(
            raw["model_wrong_method_denied_for_attempts"]
        ),
        oauth_wrong_authority_denied_for_attempts=_boolean_pair(
            raw["oauth_wrong_authority_denied_for_attempts"]
        ),
        container_removed=_boolean(raw["container_removed"]),
        gateways_removed=_boolean(raw["gateways_removed"]),
        usage_source_removed=_boolean(raw["usage_source_removed"]),
        networks_removed=_boolean(raw["networks_removed"]),
        agent_process_active_counts_at_seal=_integer_pair(
            raw["agent_process_active_counts_at_seal"]
        ),
        agent_deadline_seconds=_integer(raw["agent_deadline_seconds"]),
        close_deadline_seconds=_integer(raw["close_deadline_seconds"]),
        environment_close_timeout_seconds=_integer(raw["environment_close_timeout_seconds"]),
        attempt_agent_phase_clock_evidence=tuple(
            _parse_agent_clock(item)
            for item in _list(
                raw["attempt_agent_phase_clock_evidence"],
                length=2,
            )
        ),
        attempt_close_evidence=tuple(
            _parse_attempt_close(item)
            for item in _list(
                raw["attempt_close_evidence"],
                length=2,
            )
        ),
        environment_close_clock_evidence=_parse_environment_close(
            raw["environment_close_clock_evidence"]
        ),
    )
    return require_passing_codex_declared_gateway_evidence(evidence)


def codex_declared_gateway_evidence_payload(
    evidence: CodexDeclaredGatewaysEvidence,
) -> dict[str, object]:
    """Return the exact allowlisted JSON payload for validated evidence."""

    require_passing_codex_declared_gateway_evidence(evidence)
    value = _json_value(evidence)
    if type(value) is not dict:
        raise ValueError("Codex declared gateway evidence must be an object")
    return value


def require_passing_codex_declared_gateway_evidence(
    evidence: CodexDeclaredGatewaysEvidence,
) -> CodexDeclaredGatewaysEvidence:
    """Require the historical interactive refresh contract."""

    return _require_passing_codex_refresh_evidence(
        evidence,
        expected_type=CodexDeclaredGatewaysEvidence,
        require_device_bootstrap_output_inspection=True,
    )


def require_passing_codex_ready_reuse_core_evidence(
    evidence: Any,
    *,
    expected_type: type[object],
) -> Any:
    """Require the shared two-Attempt refresh contract without login claims."""

    return _require_passing_codex_refresh_evidence(
        evidence,
        expected_type=expected_type,
        require_device_bootstrap_output_inspection=False,
    )


def _require_passing_codex_refresh_evidence(
    evidence: Any,
    *,
    expected_type: type[object],
    require_device_bootstrap_output_inspection: bool,
) -> Any:
    """Require every shared refresh, route, clock, close and cleanup claim."""

    if type(evidence) is not expected_type:
        _fail("terminal_evidence_invalid")
    if evidence.check != CODEX_DECLARED_GATEWAY_CHECK_NAME or evidence.status != "passed":
        _fail("terminal_evidence_invalid")
    if evidence.docker_client_sha256 != CODEX_PINNED_DOCKER_SHA256:
        _fail("docker_client_contract_invalid")
    if type(evidence.attempts_completed) is not int or evidence.attempts_completed != 2:
        _fail("attempt_count_invalid")
    if not _all_exact_true(
        evidence.logical_session_stable,
        evidence.provider_thread_resumed,
    ):
        _fail("provider_session_continuity_unproven")
    if not _all_exact_true(evidence.forced_refresh_requested):
        _fail("forced_refresh_unproven")
    if not _all_exact_true(
        evidence.refresh_observed,
        evidence.credential_store_changed_by_harness_before_attempt_two,
        evidence.credential_store_changed_by_provider_during_attempt_two,
        evidence.forced_expiry_marker_observed,
        evidence.forced_expiry_marker_cleared_by_provider,
    ):
        _fail("provider_refresh_unproven")
    if not _all_exact_true(evidence.credential_change_confined_to_tmpfs_store):
        _fail("credential_change_confinement_unproven")
    if not _all_exact_true(evidence.host_credential_source_absent):
        _fail("host_credential_source_absence_unproven")
    if not _all_exact_true(
        evidence.direct_model_route_denied,
        evidence.direct_auth_route_denied,
        evidence.general_network_denied,
        evidence.dns_external_resolution_denied,
    ):
        _fail("network_denial_unproven")
    _require_controlled_dns_evidence(evidence)
    if not _all_exact_true(evidence.undeclared_device_writes_denied):
        _fail("undeclared_writable_surface_unproven")
    if (
        require_device_bootstrap_output_inspection
        and evidence.device_bootstrap_output_inspection_completed is not True
    ):
        _fail("secret_output_inspection_unproven")
    if not _all_exact_true(evidence.secret_output_inspection_completed):
        _fail("secret_output_inspection_unproven")
    if type(evidence.secret_exposure_detected) is not bool:
        _fail("terminal_evidence_invalid")
    if evidence.secret_exposure_detected is not False:
        _fail("secret_exposure")
    for field_name, values in (
        (
            "model_wrong_path_denied_for_attempts",
            evidence.model_wrong_path_denied_for_attempts,
        ),
        (
            "model_wrong_method_denied_for_attempts",
            evidence.model_wrong_method_denied_for_attempts,
        ),
        (
            "oauth_wrong_authority_denied_for_attempts",
            evidence.oauth_wrong_authority_denied_for_attempts,
        ),
    ):
        if type(values) is not tuple or len(values) != 2 or not _all_exact_true(*values):
            _fail(f"{field_name}_invalid")
    if (
        type(evidence.agent_process_active_counts_at_seal) is not tuple
        or len(evidence.agent_process_active_counts_at_seal) != 2
        or any(
            type(count) is not int or count != 0
            for count in evidence.agent_process_active_counts_at_seal
        )
    ):
        _fail("agent_process_drain_unproven")
    if (
        type(evidence.agent_deadline_seconds) is not int
        or evidence.agent_deadline_seconds != CODEX_AGENT_DEADLINE_SECONDS
        or type(evidence.close_deadline_seconds) is not int
        or evidence.close_deadline_seconds <= 0
        or evidence.close_deadline_seconds >= evidence.agent_deadline_seconds
    ):
        _fail("independent_deadline_clocks_unproven")
    if (
        type(evidence.attempt_agent_phase_clock_evidence) is not tuple
        or len(evidence.attempt_agent_phase_clock_evidence) != 2
    ):
        _fail("attempt_agent_clock_evidence_invalid")
    if (
        type(evidence.attempt_close_evidence) is not tuple
        or len(evidence.attempt_close_evidence) != 2
    ):
        _fail("attempt_close_evidence_invalid")
    for ordinal, (agent_clock, close) in enumerate(
        zip(
            evidence.attempt_agent_phase_clock_evidence,
            evidence.attempt_close_evidence,
            strict=True,
        ),
        start=1,
    ):
        if (
            type(agent_clock) is not AttemptAgentPhaseClockEvidence
            or agent_clock.attempt_id != f"attempt-{ordinal}"
            or agent_clock.timeout_seconds != evidence.agent_deadline_seconds
            or agent_clock.termination_reason != "completed"
            or not math.isclose(
                agent_clock.deadline_monotonic - agent_clock.started_monotonic,
                evidence.agent_deadline_seconds,
                rel_tol=0.0,
                abs_tol=1e-6,
            )
        ):
            _fail("attempt_agent_clock_evidence_invalid")
        if (
            type(close) is not AttemptCloseEvidence
            or close.attempt_id != f"attempt-{ordinal}"
            or close.agent_process_stop_invoked is not True
            or close.close_started_monotonic < agent_clock.ended_monotonic
            or not math.isclose(
                close.close_deadline_monotonic - close.close_started_monotonic,
                evidence.close_deadline_seconds,
                rel_tol=0.0,
                abs_tol=1e-6,
            )
        ):
            _fail("attempt_close_evidence_invalid")
    environment_close = evidence.environment_close_clock_evidence
    if (
        type(evidence.environment_close_timeout_seconds) is not int
        or evidence.environment_close_timeout_seconds <= 0
        or evidence.environment_close_timeout_seconds >= evidence.agent_deadline_seconds
        or type(environment_close) is not CodexEnvironmentCloseClockEvidence
        or environment_close.timeout_seconds != evidence.environment_close_timeout_seconds
        or environment_close.termination_reason != "completed"
        or environment_close.cleanup_driver_forced_termination_requested is not False
        or environment_close.cleanup_driver_reaped is not True
        or environment_close.captured_output_drained is not True
        or environment_close.resource_absence_proven is not True
        or environment_close.started_monotonic
        < evidence.attempt_close_evidence[-1].close_ended_monotonic
        or environment_close.ended_monotonic > environment_close.deadline_monotonic
        or not math.isclose(
            environment_close.deadline_monotonic - environment_close.started_monotonic,
            evidence.environment_close_timeout_seconds,
            rel_tol=0.0,
            abs_tol=1e-6,
        )
    ):
        _fail("environment_close_evidence_invalid")
    _require_gateway_pair(
        evidence.model_gateway_attempts,
        expected_kind=AtomicGatewayKind.MODEL,
    )
    _require_gateway_pair(
        evidence.oauth_gateway_attempts,
        expected_kind=AtomicGatewayKind.OAUTH,
    )
    if (
        type(evidence.atomic_gateway_attempt_pairs) is not tuple
        or len(evidence.atomic_gateway_attempt_pairs) != 2
    ):
        _fail("atomic_gateway_attempt_pairs_invalid")
    for ordinal, pair in enumerate(
        evidence.atomic_gateway_attempt_pairs,
        start=1,
    ):
        if (
            type(pair) is not AtomicGatewayAttemptPairEvidence
            or pair.schema_version != ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION
            or pair.attempt_id != f"attempt-{ordinal}"
            or pair.agent_phase_timeout_seconds != evidence.agent_deadline_seconds
            or pair.grant_state != "REVOKED"
            or pair.grant_transitions != ("ACTIVE", "REVOKING", "REVOKED")
            or pair.model != evidence.model_gateway_attempts[ordinal - 1]
            or pair.oauth != evidence.oauth_gateway_attempts[ordinal - 1]
        ):
            _fail("atomic_gateway_attempt_pairs_invalid")
    if any(
        item.provider_request_count < 1
        or item.stream_probe_request_count != 1
        or item.active_request_count_at_revoke < 1
        or item.cancelled_inflight_request_count < 1
        or item.late_usage_count != 1
        for item in evidence.model_gateway_attempts
    ):
        _fail("model_gateway_route_unproven")
    if evidence.oauth_gateway_attempts[1].provider_request_count < 1:
        _fail("oauth_gateway_refresh_route_unproven")
    if not _all_exact_true(
        evidence.container_removed,
        evidence.gateways_removed,
        evidence.usage_source_removed,
        evidence.networks_removed,
    ):
        _fail("cleanup_unproven")
    return evidence


def _require_controlled_dns_evidence(
    evidence: CodexDeclaredGatewaysEvidence,
) -> None:
    dns = evidence.controlled_dns_evidence
    if type(dns) is not ControlledDnsProbeEvidence:
        _fail("controlled_dns_evidence_invalid")
    if not _all_exact_true(
        dns.bootstrap_standard_resolution_observed,
        dns.bootstrap_embedded_dns_udp_resolution_observed,
        dns.bootstrap_forwarder_udp_resolution_observed,
        dns.bootstrap_embedded_dns_tcp_resolution_observed,
        dns.bootstrap_forwarder_tcp_resolution_observed,
        dns.declared_aliases_resolved_to_owned_gateway,
        dns.standard_external_resolution_denied_after_lockdown,
        dns.embedded_dns_udp_bypass_denied_after_lockdown,
        dns.embedded_dns_tcp_bypass_denied_after_lockdown,
        dns.forwarder_udp_query_refused_after_lockdown,
        dns.forwarder_tcp_query_refused_after_lockdown,
        dns.tcp_invalid_frames_rejected,
        dns.active_forward_count_zero_at_lockdown,
        dns.forwarded_query_count_frozen_after_lockdown,
        dns.forwarder_has_only_internal_network,
        dns.agent_has_only_internal_network,
        dns.agent_removed,
        dns.gateway_removed,
        dns.forwarder_removed,
        dns.networks_removed,
    ):
        _fail("controlled_dns_evidence_invalid")
    if (
        type(dns.denied_query_count_after_lockdown) is not int
        or dns.denied_query_count_after_lockdown < MINIMUM_CONTROLLED_DNS_DENIAL_QUERY_COUNT
    ):
        _fail("controlled_dns_evidence_invalid")
    if not (
        dns.agent_removed is evidence.container_removed
        and dns.gateway_removed is evidence.gateways_removed
        and dns.networks_removed is evidence.networks_removed
    ):
        _fail("controlled_dns_cleanup_evidence_inconsistent")


def _require_gateway_pair(
    attempts: tuple[GatewayAttemptEvidence, ...],
    *,
    expected_kind: AtomicGatewayKind,
) -> None:
    if type(attempts) is not tuple or len(attempts) != 2:
        _fail(f"{expected_kind.value}_gateway_attempts_invalid")
    for ordinal, attempt in enumerate(attempts, start=1):
        counts = (
            attempt.request_count,
            attempt.provider_request_count,
            attempt.feasibility_probe_request_count,
            attempt.stream_probe_request_count,
            attempt.denied_request_count,
            attempt.usage_event_count,
            attempt.active_request_count_at_revoke,
            attempt.cancelled_inflight_request_count,
            attempt.late_usage_count,
            attempt.active_request_count_at_seal,
        )
        if (
            type(attempt) is not GatewayAttemptEvidence
            or attempt.gateway_kind is not expected_kind
            or attempt.attempt_id != f"attempt-{ordinal}"
            or attempt.grant_transitions != ("ACTIVE", "REVOKING", "REVOKED")
            or any(type(count) is not int or count < 0 for count in counts)
            or attempt.request_count
            != attempt.provider_request_count
            + attempt.feasibility_probe_request_count
            + attempt.stream_probe_request_count
            or attempt.cancelled_inflight_request_count > attempt.active_request_count_at_revoke
            or attempt.late_usage_count > attempt.usage_event_count
            or attempt.active_request_count_at_seal != 0
            or attempt.streams_drained is not True
            or attempt.sealed is not True
        ):
            _fail(f"{expected_kind.value}_gateway_attempts_invalid")
        if expected_kind is AtomicGatewayKind.MODEL and (
            attempt.provider_request_count < 1
            or attempt.stream_probe_request_count != 1
            or attempt.denied_request_count < 3
            or attempt.usage_event_count != 2
            or attempt.active_request_count_at_revoke < 1
            or attempt.cancelled_inflight_request_count < 1
            or attempt.late_usage_count != 1
        ):
            _fail("model_gateway_attempts_invalid")
        if expected_kind is AtomicGatewayKind.OAUTH and (
            attempt.feasibility_probe_request_count != 0
            or attempt.stream_probe_request_count != 0
            or attempt.denied_request_count < 2
            or attempt.usage_event_count != 0
            or attempt.late_usage_count != 0
        ):
            _fail("oauth_gateway_attempts_invalid")


def _parse_controlled_dns(
    value: object,
) -> ControlledDnsProbeEvidence:
    raw = _mapping(value, set(CONTROLLED_DNS_FIELD_NAMES))
    return ControlledDnsProbeEvidence(
        **{
            name: (
                _integer(item) if name == "denied_query_count_after_lockdown" else _boolean(item)
            )
            for name, item in raw.items()
        }
    )


def _parse_agent_clock(
    value: object,
) -> AttemptAgentPhaseClockEvidence:
    raw = _mapping(
        value,
        {
            "attempt_id",
            "started_monotonic",
            "deadline_monotonic",
            "ended_monotonic",
            "timeout_seconds",
            "termination_reason",
        },
    )
    return AttemptAgentPhaseClockEvidence(
        attempt_id=_string(raw["attempt_id"]),
        started_monotonic=_number(raw["started_monotonic"]),
        deadline_monotonic=_number(raw["deadline_monotonic"]),
        ended_monotonic=_number(raw["ended_monotonic"]),
        timeout_seconds=_integer(raw["timeout_seconds"]),
        termination_reason=_string(raw["termination_reason"]),
    )


def _parse_attempt_close(value: object) -> AttemptCloseEvidence:
    raw = _mapping(
        value,
        {
            "attempt_id",
            "close_started_monotonic",
            "close_deadline_monotonic",
            "close_ended_monotonic",
            "pre_termination_revocation_invoked",
            "agent_process_stop_invoked",
            "agent_process_active_count_at_seal",
        },
    )
    return AttemptCloseEvidence(
        attempt_id=_string(raw["attempt_id"]),
        close_started_monotonic=_number(raw["close_started_monotonic"]),
        close_deadline_monotonic=_number(raw["close_deadline_monotonic"]),
        close_ended_monotonic=_number(raw["close_ended_monotonic"]),
        pre_termination_revocation_invoked=_boolean(raw["pre_termination_revocation_invoked"]),
        agent_process_stop_invoked=_boolean(raw["agent_process_stop_invoked"]),
        agent_process_active_count_at_seal=_integer(raw["agent_process_active_count_at_seal"]),
    )


def _parse_environment_close(
    value: object,
) -> CodexEnvironmentCloseClockEvidence:
    raw = _mapping(
        value,
        {
            "started_monotonic",
            "deadline_monotonic",
            "ended_monotonic",
            "timeout_seconds",
            "termination_reason",
            "cleanup_driver_forced_termination_requested",
            "cleanup_driver_reaped",
            "captured_output_drained",
            "resource_absence_proven",
        },
    )
    return CodexEnvironmentCloseClockEvidence(
        started_monotonic=_number(raw["started_monotonic"]),
        deadline_monotonic=_number(raw["deadline_monotonic"]),
        ended_monotonic=_number(raw["ended_monotonic"]),
        timeout_seconds=_integer(raw["timeout_seconds"]),
        termination_reason=_string(raw["termination_reason"]),
        cleanup_driver_forced_termination_requested=_boolean(
            raw["cleanup_driver_forced_termination_requested"]
        ),
        cleanup_driver_reaped=_boolean(raw["cleanup_driver_reaped"]),
        captured_output_drained=_boolean(raw["captured_output_drained"]),
        resource_absence_proven=_boolean(raw["resource_absence_proven"]),
    )


def _json_value(value: object) -> object:
    if value is None or type(value) in (bool, int, float, str):
        return value
    if type(value) is AtomicGatewayKind:
        assert isinstance(value, Enum)
        return value.value
    if type(value) is tuple:
        return [_json_value(item) for item in value]
    if type(value) is AtomicGatewayAttemptPairEvidence:
        return atomic_gateway_attempt_pair_payload(value)
    supported = {
        CodexDeclaredGatewaysEvidence,
        ControlledDnsProbeEvidence,
        AtomicGatewayAttemptEvidence,
        AttemptAgentPhaseClockEvidence,
        AttemptCloseEvidence,
        CodexEnvironmentCloseClockEvidence,
    }
    if type(value) not in supported:
        raise ValueError("Codex live evidence contains an unapproved field")
    return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}


def _mapping(
    value: object,
    expected_fields: set[str],
) -> dict[str, object]:
    if (
        type(value) is not dict
        or any(type(key) is not str for key in value)
        or set(value) != expected_fields
    ):
        raise ValueError("Codex evidence has an unexpected schema")
    return value


def _list(value: object, *, length: int) -> list[object]:
    if type(value) is not list or len(value) != length:
        raise ValueError("Codex evidence list has an unexpected length")
    return value


def _boolean_pair(value: object) -> tuple[bool, bool]:
    values = _list(value, length=2)
    return _boolean(values[0]), _boolean(values[1])


def _integer_pair(value: object) -> tuple[int, int]:
    values = _list(value, length=2)
    return _integer(values[0]), _integer(values[1])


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


def _all_exact_true(*values: object) -> bool:
    return all(type(value) is bool and value is True for value in values)


def _require_finite_timestamps(
    *values: object,
    label: str,
) -> None:
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in values
    ):
        raise ValueError(f"{label} timestamps must be finite numbers")


def _fail(kind: str) -> NoReturn:
    raise CodexEvidenceValidationError(kind)
