import json
from dataclasses import replace

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway.bootstrap import (
    GatewayBootstrapActivatedEvidence,
    GatewayBootstrapBinding,
    GatewayBootstrapCancellationEvidence,
    GatewayBootstrapCloseEvidence,
    GatewayBootstrapClosePartialEvidence,
    GatewayBootstrapDrainEvidence,
    GatewayBootstrapQuiescenceEvidence,
    GatewayBootstrapRevocationEvidence,
    GatewayBootstrapState,
    OAuthBootstrapGatewayPolicy,
    oauth_bootstrap_policy_payload,
    parse_oauth_bootstrap_policy_payload,
)
from agent_memory_lab.model_gateway.policy import (
    FixedWindowRatePolicy,
    LimitEnforcementVerdict,
    RateWindowOrigin,
)
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle


def policy() -> OAuthBootstrapGatewayPolicy:
    identity = CodingTaskGatewayIdentity("gateway-task-1", "task-1", AgentProvider.CODEX)
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="gateway@sha256:" + "a" * 64,
        agent_network_name="agent-network",
        egress_network_name="egress-network",
        deployment_container_name="gateway-container",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )
    return OAuthBootstrapGatewayPolicy(
        policy_id="oauth-bootstrap-v1",
        allowed_oauth_routes=bundle.oauth.allowed_routes,
        max_provider_requests=10,
        max_concurrent_provider_requests=2,
        rate=FixedWindowRatePolicy(
            max_provider_requests=5,
            window_seconds=60,
            window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
        ),
        work_timeout_seconds=300,
        close_timeout_seconds=5,
    )


def close_evidence() -> GatewayBootstrapCloseEvidence:
    admitted = policy()
    binding = GatewayBootstrapBinding("task-1", "gateway-task-1", "bootstrap-1")
    revocation = GatewayBootstrapRevocationEvidence(
        binding=binding,
        state=GatewayBootstrapState.BOOTSTRAP_REVOKING,
        oauth_new_requests_rejected=True,
        model_surface_available=False,
        oauth_active_request_count_at_revoke=1,
        oauth_cancellation_initiated_request_count=1,
    )
    return GatewayBootstrapCloseEvidence(
        binding=binding,
        policy_sha256=admitted.canonical_sha256,
        state_transitions=(
            GatewayBootstrapState.BOOTSTRAP,
            GatewayBootstrapState.BOOTSTRAP_REVOKING,
            GatewayBootstrapState.NONE,
        ),
        revocation=revocation,
        cancellation=GatewayBootstrapCancellationEvidence(binding, 1, True),
        drain=GatewayBootstrapDrainEvidence(binding, True),
        quiescence=GatewayBootstrapQuiescenceEvidence(binding, 0),
        oauth_received_request_count=2,
        oauth_provider_request_count=2,
        oauth_denied_request_count=0,
        oauth_request_limit_denied_count=0,
        oauth_concurrency_limit_denied_count=0,
        oauth_rate_limit_denied_count=0,
        maximum_observed_concurrent_oauth_provider_requests=1,
        maximum_observed_oauth_provider_requests_in_rate_window=2,
        request_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        concurrency_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        model_provider_request_count=0,
        close_timeout_seconds=5,
        close_started_monotonic=10.0,
        close_deadline_monotonic=15.0,
        close_ended_monotonic=14.0,
    )


def test_bootstrap_policy_is_oauth_only_and_canonical() -> None:
    admitted = policy()

    assert admitted.model_surface_available is False
    assert admitted.rate.window_origin is RateWindowOrigin.BOOTSTRAP_ACTIVATION
    assert all(route.surface.value == "oauth" for route in admitted.allowed_oauth_routes)
    assert len(admitted.canonical_sha256) == 64
    assert OAuthBootstrapGatewayPolicy.from_canonical_bytes(admitted.canonical_bytes) == admitted


def test_bootstrap_policy_binds_independent_work_and_close_clocks() -> None:
    admitted = policy()

    assert admitted.work_timeout_seconds == 300
    assert admitted.close_timeout_seconds == 5
    assert replace(admitted, work_timeout_seconds=301).canonical_sha256 != admitted.canonical_sha256
    assert replace(admitted, close_timeout_seconds=6).canonical_sha256 != admitted.canonical_sha256

    with pytest.raises(ValueError, match="work_timeout_seconds"):
        replace(admitted, work_timeout_seconds=0)
    with pytest.raises(ValueError, match="close_timeout_seconds"):
        replace(admitted, close_timeout_seconds=0)
    with pytest.raises(ValueError, match="bootstrap activation"):
        replace(
            admitted,
            rate=replace(
                admitted.rate,
                window_origin=RateWindowOrigin.ATTEMPT_ACTIVATION,
            ),
        )


def test_bootstrap_policy_parser_rejects_extra_duplicate_noncanonical_and_nonfinite_json() -> None:
    admitted = policy()
    payload = oauth_bootstrap_policy_payload(admitted)

    with pytest.raises(ValueError, match="schema"):
        parse_oauth_bootstrap_policy_payload({**payload, "extra": True})

    canonical = admitted.canonical_bytes
    duplicate = canonical.replace(
        b'{"allowed_oauth_routes":',
        b'{"allowed_oauth_routes":null,"allowed_oauth_routes":',
        1,
    )
    with pytest.raises(ValueError, match="invalid"):
        OAuthBootstrapGatewayPolicy.from_canonical_bytes(duplicate)
    with pytest.raises(ValueError, match="not canonical"):
        OAuthBootstrapGatewayPolicy.from_canonical_bytes(json.dumps(json.loads(canonical)).encode())
    with pytest.raises(ValueError, match="invalid"):
        OAuthBootstrapGatewayPolicy.from_canonical_bytes(
            canonical.replace(b'"work_timeout_seconds":300', b'"work_timeout_seconds":NaN')
        )
    with pytest.raises(ValueError, match="bounded"):
        OAuthBootstrapGatewayPolicy.from_canonical_bytes(b" " * (64 * 1024 + 1))


def test_bootstrap_activation_exposes_oauth_but_never_model() -> None:
    admitted = policy()
    evidence = GatewayBootstrapActivatedEvidence(
        binding=GatewayBootstrapBinding("task-1", "gateway-task-1", "bootstrap-1"),
        policy_sha256=admitted.canonical_sha256,
        state=GatewayBootstrapState.BOOTSTRAP,
        oauth_surface_available=True,
        model_surface_available=False,
        work_timeout_seconds=admitted.work_timeout_seconds,
        work_started_monotonic=10.0,
        work_deadline_monotonic=310.0,
    )

    with pytest.raises(ValueError, match="OAuth only"):
        replace(evidence, model_surface_available=True)


def test_bootstrap_close_has_exact_transition_and_an_independent_clock() -> None:
    evidence = close_evidence()

    assert evidence.state_transitions[-1] is GatewayBootstrapState.NONE
    with pytest.raises(ValueError, match="transition"):
        replace(
            evidence,
            state_transitions=(GatewayBootstrapState.BOOTSTRAP, GatewayBootstrapState.NONE),
        )
    with pytest.raises(ValueError, match="own clock"):
        replace(evidence, close_deadline_monotonic=16.0)


def test_bootstrap_close_rejects_model_forwarding_and_unquiesced_oauth() -> None:
    evidence = close_evidence()

    with pytest.raises(ValueError, match="model requests"):
        replace(evidence, model_provider_request_count=1)
    with pytest.raises(ValueError, match="active OAuth"):
        replace(evidence.quiescence, oauth_active_request_count=1)
    with pytest.raises(ValueError, match="match"):
        replace(
            evidence,
            cancellation=replace(evidence.cancellation, oauth_cancelled_request_count=0),
        )


def test_bootstrap_partial_close_preserves_only_the_validated_safe_prefix() -> None:
    evidence = close_evidence()
    partial = GatewayBootstrapClosePartialEvidence(
        binding=evidence.binding,
        policy_sha256=evidence.policy_sha256,
        completed_operations=(
            "bootstrap_begin_revoke",
            "bootstrap_cancel_inflight",
        ),
        failed_operation="bootstrap_drain_streams",
        revocation=evidence.revocation,
        cancellation=evidence.cancellation,
        drain=None,
        quiescence=None,
        close_timeout_seconds=5,
        close_started_monotonic=10.0,
        close_deadline_monotonic=15.0,
        close_ended_monotonic=15.0,
    )

    assert partial.completed_operations[-1] == "bootstrap_cancel_inflight"
    with pytest.raises(ValueError, match="safe prefix"):
        replace(
            partial,
            completed_operations=("bootstrap_begin_revoke", "bootstrap_drain_streams"),
        )
    with pytest.raises(ValueError, match="presence"):
        replace(partial, drain=evidence.drain)


def test_bootstrap_policy_evidence_binds_each_finite_limit_dimension() -> None:
    evidence = close_evidence()
    evidence.validate_against(policy())

    with pytest.raises(ValueError, match="rate verdict"):
        replace(
            evidence,
            oauth_received_request_count=6,
            oauth_provider_request_count=6,
            maximum_observed_oauth_provider_requests_in_rate_window=6,
        ).validate_against(policy())
    with pytest.raises(ValueError, match="maxima"):
        replace(evidence, maximum_observed_concurrent_oauth_provider_requests=3)
    with pytest.raises(ValueError, match="bounded"):
        replace(evidence, oauth_received_request_count=1_000_001)
    with pytest.raises(ValueError, match="reached declared limit"):
        replace(
            evidence,
            oauth_received_request_count=3,
            oauth_denied_request_count=1,
            oauth_request_limit_denied_count=1,
            request_limit_verdict=LimitEnforcementVerdict.LIMIT_ENFORCED,
        ).validate_against(policy())
