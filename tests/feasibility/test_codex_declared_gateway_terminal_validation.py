"""Mutation tests for the Codex declared-gateway terminal gate."""

from __future__ import annotations

from dataclasses import fields, replace

import pytest

from tools.feasibility_checks._support.atomic_declared_gateway import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    GATEWAY_ATTEMPT_SCHEMA_VERSION,
    AtomicGatewayAttemptPairEvidence,
    AtomicGatewayKind,
)
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    ControlledDnsProbeEvidence,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (
    CHECK_NAME,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
    CodexDeclaredGatewaysEvidence,
    CodexDeclaredGatewaysRefreshCheckFailed,
    CodexEnvironmentCloseClockEvidence,
    GatewayAttemptEvidence,
    _require_passing_evidence,
)


def _gateway_attempt(kind: str, ordinal: int) -> GatewayAttemptEvidence:
    is_model = kind == "model"
    provider_requests = 1 if is_model or ordinal == 2 else 0
    stream_requests = 1 if is_model else 0
    return GatewayAttemptEvidence(
        schema_version=GATEWAY_ATTEMPT_SCHEMA_VERSION,
        gateway_kind=AtomicGatewayKind(kind),
        attempt_id=f"attempt-{ordinal}",
        grant_transitions=("ACTIVE", "REVOKING", "REVOKED"),
        request_count=provider_requests + stream_requests,
        provider_request_count=provider_requests,
        feasibility_probe_request_count=0,
        stream_probe_request_count=stream_requests,
        denied_request_count=3 if is_model else 2,
        usage_event_count=2 if is_model else 0,
        active_request_count_at_revoke=1 if is_model else 0,
        cancelled_inflight_request_count=1 if is_model else 0,
        late_usage_count=1 if is_model else 0,
        active_request_count_at_seal=0,
        streams_drained=True,
        sealed=True,
    )


def _passing_evidence() -> CodexDeclaredGatewaysEvidence:
    agent_clocks = tuple(
        AttemptAgentPhaseClockEvidence(
            attempt_id=f"attempt-{ordinal}",
            started_monotonic=float(ordinal * 100),
            deadline_monotonic=float(ordinal * 100 + 7200),
            ended_monotonic=float(ordinal * 100 + 3),
            timeout_seconds=7200,
            termination_reason="completed",
        )
        for ordinal in (1, 2)
    )
    close_clocks = tuple(
        AttemptCloseEvidence(
            attempt_id=f"attempt-{ordinal}",
            close_started_monotonic=agent_clocks[ordinal - 1].ended_monotonic,
            close_deadline_monotonic=agent_clocks[ordinal - 1].ended_monotonic + 30,
            close_ended_monotonic=agent_clocks[ordinal - 1].ended_monotonic + 1,
            pre_termination_revocation_invoked=False,
            agent_process_stop_invoked=True,
            agent_process_active_count_at_seal=0,
        )
        for ordinal in (1, 2)
    )
    model_attempts = tuple(_gateway_attempt("model", n) for n in (1, 2))
    oauth_attempts = tuple(_gateway_attempt("oauth", n) for n in (1, 2))
    atomic_pairs = tuple(
        AtomicGatewayAttemptPairEvidence(
            schema_version=ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
            attempt_id=f"attempt-{ordinal}",
            agent_phase_timeout_seconds=7200,
            grant_state="REVOKED",
            grant_transitions=("ACTIVE", "REVOKING", "REVOKED"),
            model=model_attempts[ordinal - 1],
            oauth=oauth_attempts[ordinal - 1],
        )
        for ordinal in (1, 2)
    )
    environment_close_started = close_clocks[-1].close_ended_monotonic + 1
    environment_close_clock = CodexEnvironmentCloseClockEvidence(
        started_monotonic=environment_close_started,
        deadline_monotonic=environment_close_started + 60,
        ended_monotonic=environment_close_started + 1,
        timeout_seconds=60,
        termination_reason="completed",
        cleanup_driver_forced_termination_requested=False,
        cleanup_driver_reaped=True,
        captured_output_drained=True,
        resource_absence_proven=True,
    )
    return CodexDeclaredGatewaysEvidence(
        check=CHECK_NAME,
        status="passed",
        docker_client_sha256=("d47cb47a20588824b34d3cbce275a12d2095e9ce5cce14cb467899d7c788b0a1"),
        attempts_completed=2,
        logical_session_stable=True,
        provider_thread_resumed=True,
        forced_refresh_requested=True,
        refresh_observed=True,
        credential_store_changed_by_harness_before_attempt_two=True,
        credential_store_changed_by_provider_during_attempt_two=True,
        forced_expiry_marker_observed=True,
        forced_expiry_marker_cleared_by_provider=True,
        credential_change_confined_to_tmpfs_store=True,
        host_credential_source_absent=True,
        direct_model_route_denied=True,
        direct_auth_route_denied=True,
        general_network_denied=True,
        dns_external_resolution_denied=True,
        controlled_dns_evidence=_passing_controlled_dns_evidence(),
        undeclared_device_writes_denied=True,
        device_bootstrap_output_inspection_completed=True,
        secret_output_inspection_completed=True,
        secret_exposure_detected=False,
        atomic_gateway_attempt_pairs=atomic_pairs,
        model_gateway_attempts=model_attempts,
        oauth_gateway_attempts=oauth_attempts,
        model_wrong_path_denied_for_attempts=(True, True),
        model_wrong_method_denied_for_attempts=(True, True),
        oauth_wrong_authority_denied_for_attempts=(True, True),
        container_removed=True,
        gateways_removed=True,
        usage_source_removed=True,
        networks_removed=True,
        agent_process_active_counts_at_seal=(0, 0),
        agent_deadline_seconds=7200,
        close_deadline_seconds=30,
        environment_close_timeout_seconds=60,
        attempt_agent_phase_clock_evidence=agent_clocks,
        attempt_close_evidence=close_clocks,
        environment_close_clock_evidence=environment_close_clock,
    )


def _passing_controlled_dns_evidence() -> ControlledDnsProbeEvidence:
    return ControlledDnsProbeEvidence(
        bootstrap_standard_resolution_observed=True,
        bootstrap_embedded_dns_udp_resolution_observed=True,
        bootstrap_forwarder_udp_resolution_observed=True,
        bootstrap_embedded_dns_tcp_resolution_observed=True,
        bootstrap_forwarder_tcp_resolution_observed=True,
        declared_aliases_resolved_to_owned_gateway=True,
        standard_external_resolution_denied_after_lockdown=True,
        embedded_dns_udp_bypass_denied_after_lockdown=True,
        embedded_dns_tcp_bypass_denied_after_lockdown=True,
        forwarder_udp_query_refused_after_lockdown=True,
        forwarder_tcp_query_refused_after_lockdown=True,
        tcp_invalid_frames_rejected=True,
        active_forward_count_zero_at_lockdown=True,
        denied_query_count_after_lockdown=10,
        forwarded_query_count_frozen_after_lockdown=True,
        forwarder_has_only_internal_network=True,
        agent_has_only_internal_network=True,
        agent_removed=True,
        gateway_removed=True,
        forwarder_removed=True,
        networks_removed=True,
    )


def test_known_good_terminal_evidence_passes() -> None:
    evidence = _passing_evidence()

    assert _require_passing_evidence(evidence) is evidence


@pytest.mark.parametrize(
    "field_name",
    (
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
        "undeclared_device_writes_denied",
        "device_bootstrap_output_inspection_completed",
        "secret_output_inspection_completed",
        "container_removed",
        "gateways_removed",
        "usage_source_removed",
        "networks_removed",
    ),
)
@pytest.mark.parametrize("bad_value", (False, 1))
def test_every_required_true_boolean_is_exact_and_fail_closed(
    field_name: str,
    bad_value: object,
) -> None:
    evidence = replace(_passing_evidence(), **{field_name: bad_value})

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(evidence)


@pytest.mark.parametrize("bad_value", (True, 0, None))
def test_secret_exposure_flag_must_be_exactly_false(bad_value: object) -> None:
    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(_passing_evidence(), secret_exposure_detected=bad_value))


@pytest.mark.parametrize(
    "field_name",
    (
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
        "forwarded_query_count_frozen_after_lockdown",
        "forwarder_has_only_internal_network",
        "agent_has_only_internal_network",
        "agent_removed",
        "gateway_removed",
        "forwarder_removed",
        "networks_removed",
    ),
)
@pytest.mark.parametrize("bad_value", (False, 1))
def test_combined_gate_requires_every_controlled_dns_boolean_to_be_exact_true(
    field_name: str,
    bad_value: object,
) -> None:
    evidence = _passing_evidence()
    broken_dns = replace(
        evidence.controlled_dns_evidence,
        **{field_name: bad_value},
    )

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(evidence, controlled_dns_evidence=broken_dns))


@pytest.mark.parametrize("bad_value", (True, 9, 10.0, None))
def test_combined_gate_requires_ten_typed_dual_stack_dns_denials(
    bad_value: object,
) -> None:
    evidence = _passing_evidence()
    broken_dns = replace(
        evidence.controlled_dns_evidence,
        denied_query_count_after_lockdown=bad_value,
    )

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(evidence, controlled_dns_evidence=broken_dns))


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    (
        ("agent_deadline_seconds", True),
        ("agent_deadline_seconds", 7200.0),
        ("close_deadline_seconds", True),
        ("close_deadline_seconds", 30.0),
        ("environment_close_timeout_seconds", True),
        ("environment_close_timeout_seconds", 60.0),
    ),
)
def test_deadline_types_are_exact_integers(field_name: str, bad_value: object) -> None:
    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(_passing_evidence(), **{field_name: bad_value}))


@pytest.mark.parametrize("kind", ("model", "oauth"))
@pytest.mark.parametrize("ordinal", (0, 1))
def test_every_attempt_requires_post_revoke_denial(kind: str, ordinal: int) -> None:
    evidence = _passing_evidence()
    field_name = f"{kind}_gateway_attempts"
    attempts = list(getattr(evidence, field_name))
    attempts[ordinal] = replace(attempts[ordinal], denied_request_count=0)

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(evidence, **{field_name: tuple(attempts)}))


def test_agent_and_close_clocks_must_be_separate_and_ordered() -> None:
    evidence = _passing_evidence()
    clocks = list(evidence.attempt_agent_phase_clock_evidence)
    with pytest.raises(ValueError, match="derive from the Agent clock start"):
        replace(
            clocks[0],
            deadline_monotonic=clocks[0].deadline_monotonic - 1,
        )

    close = list(evidence.attempt_close_evidence)
    close[0] = replace(
        close[0],
        close_started_monotonic=(
            evidence.attempt_agent_phase_clock_evidence[0].ended_monotonic - 0.1
        ),
    )
    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(evidence, attempt_close_evidence=tuple(close)))


def test_environment_close_requires_its_own_completed_watchdog_and_starts_after_attempt_close() -> (
    None
):
    evidence = _passing_evidence()
    environment_close = evidence.environment_close_clock_evidence
    forced = replace(
        environment_close,
        termination_reason="forced",
        cleanup_driver_forced_termination_requested=True,
    )
    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="environment_close_evidence_invalid",
    ):
        _require_passing_evidence(replace(evidence, environment_close_clock_evidence=forced))

    overlapping = replace(
        environment_close,
        started_monotonic=evidence.attempt_close_evidence[-1].close_ended_monotonic - 0.1,
        deadline_monotonic=(
            evidence.attempt_close_evidence[-1].close_ended_monotonic
            - 0.1
            + environment_close.timeout_seconds
        ),
    )
    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="environment_close_evidence_invalid",
    ):
        _require_passing_evidence(replace(evidence, environment_close_clock_evidence=overlapping))


def test_each_gateway_attempt_is_bound_to_the_canonical_agent_deadline() -> None:
    evidence = _passing_evidence()
    pairs = list(evidence.atomic_gateway_attempt_pairs)
    pairs[1] = replace(pairs[1], agent_phase_timeout_seconds=30)

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(evidence, atomic_gateway_attempt_pairs=tuple(pairs)))


def test_every_attempt_must_record_agent_process_stop_before_seal() -> None:
    evidence = _passing_evidence()
    close = list(evidence.attempt_close_evidence)
    close[1] = replace(close[1], agent_process_stop_invoked=False)

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(replace(evidence, attempt_close_evidence=tuple(close)))


def test_terminal_schema_factory_mentions_every_evidence_field() -> None:
    """Make additions to the terminal envelope force an explicit test-factory update."""

    assert set(vars(_passing_evidence())) == {
        field.name for field in fields(CodexDeclaredGatewaysEvidence)
    }
