from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, replace

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway.policy import (
    ATTEMPT_GATEWAY_EVIDENCE_SCHEMA_VERSION,
    ATTEMPT_GATEWAY_POLICY_SCHEMA_VERSION,
    AttemptBudgetAuthorization,
    AttemptGatewayPolicy,
    AttemptGatewayPolicyEvidence,
    BoundedLatencySummary,
    DeclaredRouteObservation,
    FixedWindowRatePolicy,
    GatewayDenialCategory,
    GatewayDenialEvidence,
    GatewaySurfacePolicy,
    GatewaySurfacePolicyEvidence,
    HttpStatusCount,
    LimitEnforcementVerdict,
    RateWindowOrigin,
    SubscriptionUnlimitedBudgetPolicy,
    UnlimitedBudgetVerdict,
    attempt_gateway_policy_evidence_payload,
    attempt_gateway_policy_payload,
    build_subscription_attempt_gateway_policy,
    parse_attempt_gateway_policy_evidence_payload,
    parse_attempt_gateway_policy_payload,
)
from agent_memory_lab.model_gateway.topology import GatewaySurface, build_declared_gateway_bundle


def gateway_bundle():
    identity = CodingTaskGatewayIdentity(
        identity_id="gateway-task-1",
        coding_task_id="task-1",
        provider=AgentProvider.CODEX,
    )
    return build_declared_gateway_bundle(
        identity=identity,
        image_ref="gateway@sha256:" + "c" * 64,
        agent_network_name="agent-network",
        egress_network_name="egress-network",
        deployment_container_name="gateway-container",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )


def policy() -> AttemptGatewayPolicy:
    return build_subscription_attempt_gateway_policy(
        policy_id="subscription-unlimited-v1",
        gateway_bundle=gateway_bundle(),
        model_max_provider_requests_per_attempt=20,
        model_max_concurrent_provider_requests=2,
        model_max_provider_requests_per_window=5,
        model_rate_window_seconds=60,
        oauth_max_provider_requests_per_attempt=4,
        oauth_max_concurrent_provider_requests=1,
        oauth_max_provider_requests_per_window=2,
        oauth_rate_window_seconds=60,
    )


def empty_surface_evidence(
    surface_policy: GatewaySurfacePolicy,
) -> GatewaySurfacePolicyEvidence:
    return GatewaySurfacePolicyEvidence(
        surface=surface_policy.surface,
        declared_routes=tuple(
            DeclaredRouteObservation(route, 0, 0, 0) for route in surface_policy.allowed_routes
        ),
        denials=(),
        status_counts=(),
        requests_without_status_count=0,
        received_request_count=0,
        provider_request_count=0,
        denied_request_count=0,
        maximum_observed_concurrent_provider_requests=0,
        maximum_observed_provider_requests_in_rate_window=0,
        active_request_count_at_seal=0,
        provider_429_response_count=0,
        latency=BoundedLatencySummary(0, 0, 0, 0),
        request_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        concurrency_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        monetary_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
        token_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
    )


def evidence() -> AttemptGatewayPolicyEvidence:
    admitted = policy()
    first, second = admitted.model.allowed_routes
    model = GatewaySurfacePolicyEvidence(
        surface=GatewaySurface.MODEL,
        declared_routes=(
            DeclaredRouteObservation(first, 2, 0, 2),
            DeclaredRouteObservation(second, 6, 5, 1),
        ),
        denials=(
            GatewayDenialEvidence(
                category=GatewayDenialCategory.LOCAL_CATALOG_FALLBACK,
                declared_route=first,
                response_status_code=404,
                count=2,
            ),
            GatewayDenialEvidence(
                category=GatewayDenialCategory.RATE_LIMIT,
                declared_route=second,
                response_status_code=429,
                count=1,
            ),
        ),
        status_counts=(
            HttpStatusCount(200, 4),
            HttpStatusCount(404, 2),
            HttpStatusCount(429, 2),
        ),
        requests_without_status_count=0,
        received_request_count=8,
        provider_request_count=5,
        denied_request_count=3,
        maximum_observed_concurrent_provider_requests=2,
        maximum_observed_provider_requests_in_rate_window=5,
        active_request_count_at_seal=0,
        provider_429_response_count=1,
        latency=BoundedLatencySummary(8, 1, 10, 30),
        request_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        concurrency_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        rate_limit_verdict=LimitEnforcementVerdict.LIMIT_ENFORCED,
        monetary_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
        token_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
    )
    return AttemptGatewayPolicyEvidence(
        policy_sha256=admitted.canonical_sha256,
        model=model,
        oauth=empty_surface_evidence(admitted.oauth),
    )


def test_subscription_policy_is_explicit_immutable_and_canonical() -> None:
    admitted = policy()

    assert admitted.budget == SubscriptionUnlimitedBudgetPolicy(
        authorization=AttemptBudgetAuthorization.OAUTH_SUBSCRIPTION_UNLIMITED,
        monetary_limit_microusd=None,
        token_limit=None,
    )
    assert admitted.model.surface is GatewaySurface.MODEL
    assert admitted.oauth.surface is GatewaySurface.OAUTH
    assert admitted.model.allowed_routes == gateway_bundle().model.allowed_routes
    assert admitted.oauth.allowed_routes == gateway_bundle().oauth.allowed_routes
    assert admitted.model.rate.window_origin is RateWindowOrigin.ATTEMPT_ACTIVATION
    assert admitted.oauth.rate.window_origin is RateWindowOrigin.ATTEMPT_ACTIVATION
    assert admitted.canonical_sha256 == (
        "1e8f0408d6abb45c13c5545b411779209c2a9561909961a24d9999ca81705926"
    )
    assert AttemptGatewayPolicy.from_canonical_bytes(admitted.canonical_bytes) == admitted
    with pytest.raises(FrozenInstanceError):
        admitted.policy_id = "changed"  # type: ignore[misc]


def test_policy_projection_explicitly_serializes_unlimited_budget_as_null_limits() -> None:
    payload = attempt_gateway_policy_payload(policy())

    assert payload["schema_version"] == ATTEMPT_GATEWAY_POLICY_SCHEMA_VERSION
    assert payload["budget"] == {
        "authorization": "oauth_subscription_unlimited",
        "monetary_limit_microusd": None,
        "token_limit": None,
    }
    assert parse_attempt_gateway_policy_payload(payload) == policy()


@pytest.mark.parametrize(
    ("surface", "field", "replacement"),
    [
        ("model", "max_provider_requests_per_attempt", 21),
        ("model", "max_concurrent_provider_requests", 1),
        ("oauth", "max_provider_requests_per_attempt", 5),
        ("oauth", "max_concurrent_provider_requests", 2),
    ],
)
def test_every_request_or_concurrency_policy_mutation_changes_the_hash(
    surface: str,
    field: str,
    replacement: int,
) -> None:
    admitted = policy()
    changed_surface = replace(getattr(admitted, surface), **{field: replacement})
    changed = replace(admitted, **{surface: changed_surface})

    assert changed.canonical_sha256 != admitted.canonical_sha256


def test_rate_and_route_policy_mutations_change_the_hash() -> None:
    admitted = policy()
    changed_rate = replace(admitted.model.rate, window_seconds=61)
    with_rate = replace(admitted, model=replace(admitted.model, rate=changed_rate))

    assert with_rate.canonical_sha256 != admitted.canonical_sha256
    with pytest.raises(ValueError, match="canonical"):
        replace(admitted.model, allowed_routes=tuple(reversed(admitted.model.allowed_routes)))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: {**raw, "extra": True},
        lambda raw: {**raw, "schema_version": "wrong"},
        lambda raw: {**raw, "budget": {**raw["budget"], "token_limit": 1}},
        lambda raw: {
            **raw,
            "model": {**raw["model"], "max_provider_requests_per_attempt": True},
        },
        lambda raw: {
            **raw,
            "model": {**raw["model"], "max_concurrent_provider_requests": 0},
        },
        lambda raw: {
            **raw,
            "model": {**raw["model"], "surface": "oauth"},
        },
    ],
)
def test_policy_parser_rejects_schema_and_bound_mutations(mutate) -> None:
    with pytest.raises(ValueError):
        parse_attempt_gateway_policy_payload(mutate(attempt_gateway_policy_payload(policy())))


def test_canonical_parser_rejects_duplicate_noncanonical_and_nonfinite_json() -> None:
    canonical = policy().canonical_bytes
    duplicate = canonical.replace(b'{"budget":', b'{"budget":null,"budget":', 1)

    with pytest.raises(ValueError, match="invalid"):
        AttemptGatewayPolicy.from_canonical_bytes(duplicate)
    with pytest.raises(ValueError, match="not canonical"):
        AttemptGatewayPolicy.from_canonical_bytes(json.dumps(json.loads(canonical)).encode())
    with pytest.raises(ValueError, match="invalid"):
        AttemptGatewayPolicy.from_canonical_bytes(canonical.replace(b"null", b"NaN", 1))
    with pytest.raises(ValueError, match="bounded"):
        AttemptGatewayPolicy.from_canonical_bytes(b" " * (64 * 1024 + 1))


def test_evidence_round_trips_exact_routes_status_latency_denials_and_verdicts() -> None:
    admitted = policy()
    observed = evidence()
    payload = attempt_gateway_policy_evidence_payload(observed, policy=admitted)

    assert payload["schema_version"] == ATTEMPT_GATEWAY_EVIDENCE_SCHEMA_VERSION
    assert payload["model"]["provider_429_response_count"] == 1  # type: ignore[index]
    assert payload["model"]["raw_headers_persisted"] is False  # type: ignore[index]
    assert observed.policy_compliant is True
    assert observed.canonical_sha256(policy=admitted) == (
        "941f560c187bd0c2fd765c152733db5f8388bad3d07755d1a50d1e7d4b8e7be6"
    )
    assert parse_attempt_gateway_policy_evidence_payload(payload, policy=admitted) == observed
    assert (
        AttemptGatewayPolicyEvidence.from_canonical_bytes(
            observed.canonical_bytes(policy=admitted),
            policy=admitted,
        )
        == observed
    )


def test_evidence_rejects_policy_hash_route_and_count_mutations() -> None:
    admitted = policy()
    observed = evidence()

    with pytest.raises(ValueError, match="policy hash"):
        replace(observed, policy_sha256="0" * 64).validate_against(admitted)
    with pytest.raises(ValueError, match="routes"):
        empty_model = empty_surface_evidence(admitted.model)
        replace(
            observed,
            model=replace(empty_model, declared_routes=empty_model.declared_routes[:1]),
        ).validate_against(admitted)
    with pytest.raises(ValueError, match="provider requests"):
        replace(observed.model, provider_request_count=4)
    with pytest.raises(ValueError, match="status counts"):
        replace(observed.model, status_counts=(HttpStatusCount(200, 2),))
    with pytest.raises(ValueError, match="latency summary"):
        replace(observed.model, latency=BoundedLatencySummary(3, 1, 10, 15))


def test_evidence_rejects_untrusted_denial_metadata_and_raw_material() -> None:
    admitted = policy()
    route = admitted.model.allowed_routes[0]

    with pytest.raises(ValueError, match="untrusted route"):
        GatewayDenialEvidence(GatewayDenialCategory.ROUTE_NOT_DECLARED, route, 403, 1)
    with pytest.raises(ValueError, match="exact declared route"):
        GatewayDenialEvidence(GatewayDenialCategory.RATE_LIMIT, None, 429, 1)
    with pytest.raises(ValueError, match="raw_headers"):
        replace(empty_surface_evidence(admitted.model), raw_headers_persisted=True)


def test_local_catalog_fallback_is_a_declared_model_get_404_denial() -> None:
    admitted = policy()
    catalog_route, inference_route = admitted.model.allowed_routes

    denial = GatewayDenialEvidence(
        GatewayDenialCategory.LOCAL_CATALOG_FALLBACK,
        catalog_route,
        404,
        2,
    )

    assert denial.declared_route == catalog_route
    assert denial.count == 2
    with pytest.raises(ValueError, match="local catalog fallback"):
        replace(denial, declared_route=inference_route)
    with pytest.raises(ValueError, match="local catalog fallback"):
        replace(denial, response_status_code=403)


def test_evidence_parser_rejects_extra_secret_shaped_fields_and_noncanonical_order() -> None:
    admitted = policy()
    payload = attempt_gateway_policy_evidence_payload(evidence(), policy=admitted)
    payload["model"]["authorization"] = "Bearer secret"  # type: ignore[index]
    with pytest.raises(ValueError, match="schema"):
        parse_attempt_gateway_policy_evidence_payload(payload, policy=admitted)

    payload = attempt_gateway_policy_evidence_payload(evidence(), policy=admitted)
    payload["model"]["status_counts"].reverse()  # type: ignore[index, union-attr]
    with pytest.raises(ValueError, match="invalid"):
        parse_attempt_gateway_policy_evidence_payload(payload, policy=admitted)


def test_policy_violation_is_preserved_as_a_noncompliant_verdict() -> None:
    admitted = policy()
    violated = replace(
        admitted,
        model=replace(
            admitted.model,
            rate=replace(admitted.model.rate, max_provider_requests=2),
        ),
    )
    observed = replace(
        evidence(),
        policy_sha256=violated.canonical_sha256,
        model=replace(
            evidence().model,
            rate_limit_verdict=LimitEnforcementVerdict.POLICY_VIOLATION,
        ),
    )

    observed.validate_against(violated)
    assert observed.policy_compliant is False


def test_terminal_surface_evidence_rejects_nonzero_active_count() -> None:
    with pytest.raises(ValueError, match="cannot seal active"):
        replace(evidence().model, active_request_count_at_seal=1)


@pytest.mark.parametrize(
    "field",
    (
        "maximum_observed_concurrent_provider_requests",
        "maximum_observed_provider_requests_in_rate_window",
    ),
)
def test_surface_provider_maxima_cannot_exceed_provider_request_count(field: str) -> None:
    with pytest.raises(ValueError, match="maxima"):
        replace(empty_surface_evidence(policy().oauth), **{field: 1})


def test_each_limit_verdict_must_match_its_own_dimension() -> None:
    admitted = policy()
    observed = evidence()

    with pytest.raises(ValueError, match="omits matching"):
        replace(
            observed.model,
            rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        )
    with pytest.raises(ValueError, match="requires matching"):
        replace(
            empty_surface_evidence(admitted.oauth),
            concurrency_limit_verdict=LimitEnforcementVerdict.LIMIT_ENFORCED,
        )
    with pytest.raises(ValueError, match="reached declared limit"):
        replace(
            observed,
            model=replace(
                observed.model,
                maximum_observed_provider_requests_in_rate_window=4,
            ),
        ).validate_against(admitted)
    lower_rate_policy = replace(
        admitted,
        model=replace(
            admitted.model,
            rate=replace(admitted.model.rate, max_provider_requests=2),
        ),
    )
    with pytest.raises(ValueError, match="rate window"):
        replace(
            observed,
            policy_sha256=lower_rate_policy.canonical_sha256,
        ).validate_against(lower_rate_policy)
    lower_concurrency_policy = replace(
        admitted,
        model=replace(admitted.model, max_concurrent_provider_requests=1),
    )
    with pytest.raises(ValueError, match="concurrency"):
        replace(
            observed,
            policy_sha256=lower_concurrency_policy.canonical_sha256,
        ).validate_against(lower_concurrency_policy)

    lower_request_policy = replace(
        admitted,
        model=replace(
            admitted.model,
            max_provider_requests_per_attempt=2,
            rate=replace(admitted.model.rate, max_provider_requests=2),
        ),
    )
    with pytest.raises(ValueError, match="Attempt request"):
        replace(
            observed,
            policy_sha256=lower_request_policy.canonical_sha256,
        ).validate_against(lower_request_policy)


def test_unlimited_budget_verdict_cannot_coexist_with_budget_denials() -> None:
    model = evidence().model
    denial = replace(
        model.denials[1],
        category=GatewayDenialCategory.MONETARY_BUDGET_POLICY,
    )
    with pytest.raises(ValueError, match="authorized-unlimited"):
        replace(
            model,
            denials=(model.denials[0], denial),
            rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        )
    with pytest.raises(ValueError, match="requires matching budget"):
        replace(
            empty_surface_evidence(policy().oauth),
            token_budget_verdict=UnlimitedBudgetVerdict.POLICY_VIOLATION,
        )


def test_policy_constructor_rejects_wrong_surfaces_and_out_of_bounds_values() -> None:
    admitted = policy()
    with pytest.raises(ValueError, match="model surface"):
        replace(admitted, model=admitted.oauth)
    with pytest.raises(ValueError, match="from 1"):
        replace(admitted.model, max_provider_requests_per_attempt=0)
    with pytest.raises(ValueError, match="cannot exceed"):
        replace(
            admitted.model,
            rate=FixedWindowRatePolicy(
                max_provider_requests=21,
                window_seconds=60,
            ),
        )
    with pytest.raises(ValueError, match="Attempt activation"):
        replace(
            admitted.model,
            rate=replace(
                admitted.model.rate,
                window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
            ),
        )
