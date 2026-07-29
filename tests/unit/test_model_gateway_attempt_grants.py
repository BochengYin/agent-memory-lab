from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway import (
    GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION,
    AgentPhaseClock,
    AgentPhaseCloseBarrier,
    AgentPhaseCloseDiagnosedFailure,
    AgentPhaseCloseDeadlineExceeded,
    AgentPhaseCloseFailureReason,
    AgentPhaseCloseOperationFailed,
    AttemptGatewayPolicy,
    AttemptGatewayPolicyEvidence,
    AttemptGrantActivationFailed,
    AttemptGrantError,
    AttemptGrantNotActive,
    AttemptGrantNotQuiescent,
    AttemptGrantRegistry,
    AttemptGrantUsageSealMismatch,
    BoundedLatencySummary,
    CloseStreamDrainEvidence,
    DeclaredRouteObservation,
    FinalizationGatewayIsolationEvidence,
    FinalizationGatewayIsolationFailed,
    GatewayAttemptBinding,
    GatewayCancellationEvidence,
    GatewayGrantActivatedEvidence,
    GatewayGrantActivationRequest,
    GatewayModelRuntimeObservationEvidence,
    GatewayQuiescenceObservation,
    GatewayRequestNotFound,
    GatewayRevocationStartedEvidence,
    GatewaySurface,
    GatewaySurfacePolicy,
    GatewaySurfacePolicyEvidence,
    GatewayUsageSealEvidence,
    HttpStatusCount,
    LimitEnforcementVerdict,
    ModelResolutionObservationSource,
    ModelRuntimeDeclaration,
    ModelUsageDelta,
    ProcessQuiescenceObservation,
    UnknownAttemptGrant,
    UnlimitedBudgetVerdict,
    build_declared_gateway_bundle,
    build_subscription_attempt_gateway_policy,
    gateway_model_runtime_observation_payload,
    parse_gateway_model_runtime_observation_payload,
)
from agent_memory_lab.models.execution import AttemptGrantState
from agent_memory_lab.models.experiment import ModelRequestParameter


def build_registry(*, in_memory_test_ledger: bool = False) -> AttemptGrantRegistry:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="gateway@sha256:" + "c" * 64,
        agent_network_name="aml-agent-task-1",
        egress_network_name="aml-egress-task-1",
        deployment_container_name="aml-gateway-task-1",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )
    registry_type = (
        AttemptGrantRegistry._for_in_memory_contract_tests
        if in_memory_test_ledger
        else AttemptGrantRegistry
    )
    return registry_type(identity=identity, gateway_bundle=bundle)


def runtime() -> ModelRuntimeDeclaration:
    return ModelRuntimeDeclaration(
        requested_model_id="gpt-5.4",
        resolved_model_id="gpt-5.4",
        model_request_parameters=(
            ModelRequestParameter("reasoning_effort", "high"),
            ModelRequestParameter("temperature", 0.0),
        ),
    )


def test_codex_model_runtime_observation_uses_the_same_outbound_model_identity() -> None:
    declared = ModelRuntimeDeclaration(
        requested_model_id="gpt-5.3-codex",
        resolved_model_id="gpt-5.3-codex",
        model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
    )

    evidence = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CODEX,
        model_runtime=declared,
        inference_request_count=2,
        request_envelope_observed_count=2,
        response_model_observed_count=1,
        resolution_source=ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_count=2,
        local_catalog_fallback_request_counts_before_inference_request=(
            2,
            0,
        ),
    )

    assert evidence.model_runtime == declared
    assert evidence.inference_request_count == 2
    assert evidence.local_catalog_fallback_request_count == 2
    assert evidence.local_catalog_fallback_request_counts_before_inference_request == (2, 0)


def test_claude_model_runtime_observation_uses_every_response_model_identity() -> None:
    declared = ModelRuntimeDeclaration(
        requested_model_id="claude-sonnet-4-5",
        resolved_model_id="claude-sonnet-4-5-20250929",
        model_request_parameters=(
            ModelRequestParameter("max_tokens", 4096),
            ModelRequestParameter("temperature", 0.0),
        ),
    )

    evidence = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CLAUDE_CODE,
        model_runtime=declared,
        inference_request_count=2,
        request_envelope_observed_count=2,
        response_model_observed_count=2,
        resolution_source=ModelResolutionObservationSource.RESPONSE_ENVELOPE,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(
            0,
            0,
        ),
    )

    assert evidence.model_runtime == declared
    assert evidence.response_model_observed_count == 2


def test_claude_provider_error_can_have_no_response_model_identity() -> None:
    evidence = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CLAUDE_CODE,
        model_runtime=ModelRuntimeDeclaration(
            requested_model_id="claude-sonnet-4-5",
            resolved_model_id="claude-sonnet-4-5-20250929",
            model_request_parameters=(ModelRequestParameter("max_tokens", 4096),),
        ),
        inference_request_count=1,
        request_envelope_observed_count=1,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.NOT_OBSERVED,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=False,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(0,),
    )

    assert evidence.resolved_model_observed_at_gateway is False


def test_model_runtime_observation_rejects_impossible_catalog_order_claims() -> None:
    valid = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CODEX,
        model_runtime=ModelRuntimeDeclaration(
            requested_model_id="gpt-5.3-codex",
            resolved_model_id="gpt-5.3-codex",
            model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
        ),
        inference_request_count=1,
        request_envelope_observed_count=1,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_count=2,
        local_catalog_fallback_request_counts_before_inference_request=(1,),
    )

    for changes in (
        {"local_catalog_fallback_request_count": -1},
        {
            "local_catalog_fallback_request_counts_before_inference_request": (-1,),
        },
        {
            "local_catalog_fallback_request_counts_before_inference_request": (3,),
        },
        {
            "local_catalog_fallback_request_counts_before_inference_request": (),
        },
        {
            "local_catalog_fallback_request_counts_before_inference_request": (
                1,
                0,
            ),
        },
        {
            "provider": AgentProvider.CLAUDE_CODE,
            "model_runtime": ModelRuntimeDeclaration(
                requested_model_id="claude-sonnet-4-5",
                resolved_model_id="claude-sonnet-4-5-20250929",
                model_request_parameters=(ModelRequestParameter("max_tokens", 32000),),
            ),
            "response_model_observed_count": 1,
            "resolution_source": (ModelResolutionObservationSource.RESPONSE_ENVELOPE),
        },
    ):
        with pytest.raises(ValueError):
            replace(valid, **changes)


def test_model_runtime_observation_rejects_incomplete_or_persisted_claims() -> None:
    declared = ModelRuntimeDeclaration(
        requested_model_id="gpt-5.3-codex",
        resolved_model_id="gpt-5.3-codex",
        model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
    )
    valid = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CODEX,
        model_runtime=declared,
        inference_request_count=2,
        request_envelope_observed_count=2,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(
            0,
            0,
        ),
    )

    invalid_changes = (
        {"request_envelope_observed_count": 1},
        {"requested_model_observed_at_gateway": False},
        {"resolved_model_observed_at_gateway": False},
        {"inference_parameter_capture_complete": False},
        {"response_model_observed_count": 3},
        {"raw_request_bodies_persisted": True},
        {"resolution_source": ModelResolutionObservationSource.NOT_OBSERVED},
        {"resolution_source": ModelResolutionObservationSource.RESPONSE_ENVELOPE},
        {
            "model_runtime": replace(
                declared,
                resolved_model_id="gpt-5.3-codex-resolved-drift",
            )
        },
    )
    for changes in invalid_changes:
        with pytest.raises(ValueError):
            replace(valid, **changes)


def test_claude_model_runtime_observation_requires_matching_resolution_source() -> None:
    declared = ModelRuntimeDeclaration(
        requested_model_id="claude-sonnet-4-5",
        resolved_model_id="claude-sonnet-4-5-20250929",
        model_request_parameters=(ModelRequestParameter("max_tokens", 4096),),
    )
    valid = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CLAUDE_CODE,
        model_runtime=declared,
        inference_request_count=2,
        request_envelope_observed_count=2,
        response_model_observed_count=2,
        resolution_source=ModelResolutionObservationSource.RESPONSE_ENVELOPE,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(
            0,
            0,
        ),
    )

    for changes in (
        {"resolution_source": (ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY)},
        {"resolution_source": ModelResolutionObservationSource.NOT_OBSERVED},
        {"response_model_observed_count": 0},
    ):
        with pytest.raises(ValueError):
            replace(valid, **changes)

    partial = replace(valid, response_model_observed_count=1)
    assert partial.resolution_source is ModelResolutionObservationSource.RESPONSE_ENVELOPE


@pytest.mark.parametrize(
    ("provider", "declared"),
    (
        (
            AgentProvider.CODEX,
            ModelRuntimeDeclaration(
                requested_model_id="gpt-5.3-codex",
                resolved_model_id="gpt-5.3-codex",
                model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
            ),
        ),
        (
            AgentProvider.CLAUDE_CODE,
            ModelRuntimeDeclaration(
                requested_model_id="claude-sonnet-4-5",
                resolved_model_id="claude-sonnet-4-5-20250929",
                model_request_parameters=(ModelRequestParameter("max_tokens", 4096),),
            ),
        ),
    ),
)
def test_zero_inference_observation_is_explicitly_not_observed(
    provider: AgentProvider,
    declared: ModelRuntimeDeclaration,
) -> None:
    evidence = GatewayModelRuntimeObservationEvidence(
        provider=provider,
        model_runtime=declared,
        inference_request_count=0,
        request_envelope_observed_count=0,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.NOT_OBSERVED,
        requested_model_observed_at_gateway=False,
        resolved_model_observed_at_gateway=False,
        inference_parameter_capture_complete=False,
        raw_request_bodies_persisted=False,
    )

    assert (
        GatewayModelRuntimeObservationEvidence.from_canonical_bytes(evidence.canonical_bytes)
        == evidence
    )


def test_zero_inference_observation_rejects_false_proof_combinations() -> None:
    valid = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CODEX,
        model_runtime=ModelRuntimeDeclaration(
            requested_model_id="gpt-5.3-codex",
            resolved_model_id="gpt-5.3-codex",
            model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
        ),
        inference_request_count=0,
        request_envelope_observed_count=0,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.NOT_OBSERVED,
        requested_model_observed_at_gateway=False,
        resolved_model_observed_at_gateway=False,
        inference_parameter_capture_complete=False,
        raw_request_bodies_persisted=False,
    )

    for changes in (
        {"request_envelope_observed_count": 1},
        {"response_model_observed_count": 1},
        {"resolution_source": (ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY)},
        {"requested_model_observed_at_gateway": True},
        {"resolved_model_observed_at_gateway": True},
        {"inference_parameter_capture_complete": True},
        {"raw_request_bodies_persisted": True},
        {"local_catalog_fallback_request_counts_before_inference_request": (0,)},
    ):
        with pytest.raises(ValueError):
            replace(valid, **changes)


def test_model_runtime_observation_is_canonical_and_round_trippable() -> None:
    evidence = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CLAUDE_CODE,
        model_runtime=ModelRuntimeDeclaration(
            requested_model_id="claude-sonnet-4-5",
            resolved_model_id="claude-sonnet-4-5-20250929",
            model_request_parameters=(
                ModelRequestParameter("max_tokens", 4096),
                ModelRequestParameter("parallel_tool_calls", False),
                ModelRequestParameter("temperature", -0.0),
                ModelRequestParameter("verbosity", "high"),
            ),
        ),
        inference_request_count=1,
        request_envelope_observed_count=1,
        response_model_observed_count=1,
        resolution_source=ModelResolutionObservationSource.RESPONSE_ENVELOPE,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(0,),
    )

    payload = gateway_model_runtime_observation_payload(evidence)
    assert payload == {
        "schema_version": GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION,
        "provider": "claude_code",
        "model_runtime": {
            "requested_model_id": "claude-sonnet-4-5",
            "resolved_model_id": "claude-sonnet-4-5-20250929",
            "model_request_parameters": [
                {
                    "name": "max_tokens",
                    "value_type": "integer",
                    "value": "4096",
                },
                {
                    "name": "parallel_tool_calls",
                    "value_type": "boolean",
                    "value": False,
                },
                {
                    "name": "temperature",
                    "value_type": "float",
                    "value": "-0x0.0p+0",
                },
                {
                    "name": "verbosity",
                    "value_type": "string",
                    "value": "high",
                },
            ],
        },
        "inference_request_count": 1,
        "request_envelope_observed_count": 1,
        "response_model_observed_count": 1,
        "claude_stream_error_response_count": 0,
        "resolution_source": "response_envelope",
        "requested_model_observed_at_gateway": True,
        "resolved_model_observed_at_gateway": True,
        "inference_parameter_capture_complete": True,
        "raw_request_bodies_persisted": False,
        "local_catalog_fallback_request_count": 0,
        "local_catalog_fallback_request_counts_before_inference_request": [0],
    }
    expected_canonical = json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    assert evidence.canonical_bytes == expected_canonical
    assert evidence.canonical_sha256 == hashlib.sha256(expected_canonical).hexdigest()
    assert parse_gateway_model_runtime_observation_payload(payload) == evidence
    parsed = GatewayModelRuntimeObservationEvidence.from_canonical_bytes(evidence.canonical_bytes)
    assert parsed == evidence
    temperature = parsed.model_runtime.model_request_parameters[2].value
    assert type(temperature) is float
    assert math.copysign(1.0, temperature) == -1.0


def test_model_runtime_observation_parser_rejects_noncanonical_or_extra_input() -> None:
    evidence = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CODEX,
        model_runtime=ModelRuntimeDeclaration(
            requested_model_id="gpt-5.3-codex",
            resolved_model_id="gpt-5.3-codex",
            model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
        ),
        inference_request_count=1,
        request_envelope_observed_count=1,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(0,),
    )
    payload = gateway_model_runtime_observation_payload(evidence)

    with pytest.raises(ValueError):
        parse_gateway_model_runtime_observation_payload(
            {**payload, "raw_request_body": "forbidden"}
        )
    with pytest.raises(ValueError, match="not canonical"):
        GatewayModelRuntimeObservationEvidence.from_canonical_bytes(
            json.dumps(payload).encode("utf-8")
        )
    duplicate_provider = evidence.canonical_bytes.replace(
        b'{"claude_stream_error_response_count":',
        b'{"provider":"codex","claude_stream_error_response_count":',
        1,
    )
    with pytest.raises(ValueError):
        GatewayModelRuntimeObservationEvidence.from_canonical_bytes(duplicate_provider)


def attempt_policy(registry: AttemptGrantRegistry) -> AttemptGatewayPolicy:
    return build_subscription_attempt_gateway_policy(
        policy_id="subscription-unlimited-v1",
        gateway_bundle=registry.gateway_bundle,
        model_max_provider_requests_per_attempt=100,
        model_max_concurrent_provider_requests=10,
        model_max_provider_requests_per_window=100,
        model_rate_window_seconds=60,
        oauth_max_provider_requests_per_attempt=20,
        oauth_max_concurrent_provider_requests=2,
        oauth_max_provider_requests_per_window=20,
        oauth_rate_window_seconds=60,
    )


def evidence_binding_for(grant) -> GatewayAttemptBinding:
    return GatewayAttemptBinding(
        coding_task_id=grant.identity.coding_task_id,
        gateway_identity_id=grant.identity.identity_id,
        attempt_id=grant.attempt_id,
        grant_id=grant.grant_id,
    )


def activation_for(request: GatewayGrantActivationRequest) -> GatewayGrantActivatedEvidence:
    return GatewayGrantActivatedEvidence(
        binding=request.binding,
        model_runtime=request.model_runtime,
        attempt_gateway_policy_sha256=request.attempt_gateway_policy.canonical_sha256,
        model_grant_state=AttemptGrantState.ACTIVE,
        oauth_grant_state=AttemptGrantState.ACTIVE,
        surfaces_activated_atomically=True,
        policy_activated_atomically=True,
    )


def activate_grant(
    registry: AttemptGrantRegistry,
    *,
    attempt_id: str,
    grant_id: str,
) -> object:
    return registry.activate(
        attempt_id=attempt_id,
        grant_id=grant_id,
        model_runtime=runtime(),
        attempt_gateway_policy=attempt_policy(registry),
        activate_gateway=activation_for,
    )


def finalization_isolation_for(request) -> FinalizationGatewayIsolationEvidence:
    return FinalizationGatewayIsolationEvidence(
        coding_task_id=request.coding_task_id,
        gateway_identity_id=request.gateway_identity_id,
        attempt_grant_created=False,
        model_gateway_available=False,
        external_network_available=False,
        model_usage=ModelUsageDelta.zero(),
    )


def usage_seal_for(
    grant,
    *,
    model_request_count: int,
    oauth_request_count: int = 0,
    model_cancelled_request_count: int = 0,
    oauth_cancelled_request_count: int = 0,
    late_model_usage_event_count: int = 0,
    model_usage: ModelUsageDelta | None = None,
) -> GatewayUsageSealEvidence:
    if model_request_count == 0:
        model_runtime_observation = GatewayModelRuntimeObservationEvidence(
            provider=grant.identity.provider,
            model_runtime=grant.model_runtime,
            inference_request_count=0,
            request_envelope_observed_count=0,
            response_model_observed_count=0,
            resolution_source=ModelResolutionObservationSource.NOT_OBSERVED,
            requested_model_observed_at_gateway=False,
            resolved_model_observed_at_gateway=False,
            inference_parameter_capture_complete=False,
            raw_request_bodies_persisted=False,
        )
    else:
        is_codex = grant.identity.provider is AgentProvider.CODEX
        model_runtime_observation = GatewayModelRuntimeObservationEvidence(
            provider=grant.identity.provider,
            model_runtime=grant.model_runtime,
            inference_request_count=model_request_count,
            request_envelope_observed_count=model_request_count,
            response_model_observed_count=(0 if is_codex else model_request_count),
            resolution_source=(
                ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY
                if is_codex
                else ModelResolutionObservationSource.RESPONSE_ENVELOPE
            ),
            requested_model_observed_at_gateway=True,
            resolved_model_observed_at_gateway=True,
            inference_parameter_capture_complete=True,
            raw_request_bodies_persisted=False,
            local_catalog_fallback_request_counts_before_inference_request=(
                (0,) * model_request_count
            ),
        )
    policy_evidence = AttemptGatewayPolicyEvidence(
        policy_sha256=grant.attempt_gateway_policy.canonical_sha256,
        model=_surface_policy_evidence(
            grant.attempt_gateway_policy.model,
            provider_request_count=model_request_count,
        ),
        oauth=_surface_policy_evidence(
            grant.attempt_gateway_policy.oauth,
            provider_request_count=oauth_request_count,
        ),
    )
    return GatewayUsageSealEvidence(
        binding=evidence_binding_for(grant),
        model_runtime=grant.model_runtime,
        model_runtime_observation=model_runtime_observation,
        attempt_gateway_policy_evidence=policy_evidence,
        model_usage=grant.model_usage if model_usage is None else model_usage,
        model_provider_request_count=model_request_count,
        oauth_provider_request_count=oauth_request_count,
        model_denied_request_count=0,
        oauth_denied_request_count=0,
        model_cancelled_inflight_request_count=model_cancelled_request_count,
        oauth_cancelled_inflight_request_count=oauth_cancelled_request_count,
        late_model_usage_event_count=late_model_usage_event_count,
        unknown_late_usage_event_count=0,
        model_active_request_count_at_seal=0,
        oauth_active_request_count_at_seal=0,
        model_streams_drained=True,
        oauth_streams_drained=True,
        model_usage_segment_sealed=True,
        oauth_usage_segment_sealed=True,
        model_grant_state=AttemptGrantState.REVOKED,
        oauth_grant_state=AttemptGrantState.REVOKED,
        model_grant_state_transitions=(
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        ),
        oauth_grant_state_transitions=(
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        ),
        model_usage_event_count=max(late_model_usage_event_count, model_request_count),
        raw_request_or_response_bodies_persisted=False,
        raw_authorization_material_persisted=False,
    )


def test_usage_seal_rejects_missing_claude_model_for_successful_response() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-claude-success-mismatch",
        grant_id="grant-claude-success-mismatch",
    )
    valid = usage_seal_for(grant, model_request_count=1)
    claude_without_response_model = GatewayModelRuntimeObservationEvidence(
        provider=AgentProvider.CLAUDE_CODE,
        model_runtime=valid.model_runtime,
        inference_request_count=1,
        request_envelope_observed_count=1,
        response_model_observed_count=0,
        resolution_source=ModelResolutionObservationSource.NOT_OBSERVED,
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=False,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_counts_before_inference_request=(0,),
    )

    with pytest.raises(
        ValueError,
        match=(
            "Claude response model or stream-error observations must match "
            "successful provider responses"
        ),
    ):
        replace(valid, model_runtime_observation=claude_without_response_model)


def _surface_policy_evidence(
    policy: GatewaySurfacePolicy,
    *,
    provider_request_count: int,
) -> GatewaySurfacePolicyEvidence:
    observations = tuple(
        DeclaredRouteObservation(
            route=route,
            received_request_count=(provider_request_count if index == 0 else 0),
            provider_request_count=(provider_request_count if index == 0 else 0),
            denied_request_count=0,
        )
        for index, route in enumerate(policy.allowed_routes)
    )
    return GatewaySurfacePolicyEvidence(
        surface=policy.surface,
        declared_routes=observations,
        denials=(),
        status_counts=(
            () if provider_request_count == 0 else (HttpStatusCount(200, provider_request_count),)
        ),
        requests_without_status_count=0,
        received_request_count=provider_request_count,
        provider_request_count=provider_request_count,
        denied_request_count=0,
        maximum_observed_concurrent_provider_requests=min(provider_request_count, 1),
        maximum_observed_provider_requests_in_rate_window=provider_request_count,
        active_request_count_at_seal=0,
        provider_429_response_count=0,
        latency=(
            BoundedLatencySummary(0, 0, 0, 0)
            if provider_request_count == 0
            else BoundedLatencySummary(
                provider_request_count,
                1,
                1,
                provider_request_count,
            )
        ),
        request_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        concurrency_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        monetary_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
        token_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
    )


def revocation_started_for(
    grant,
    *,
    model_active_request_count: int = 0,
    oauth_active_request_count: int = 0,
) -> GatewayRevocationStartedEvidence:
    return GatewayRevocationStartedEvidence(
        binding=evidence_binding_for(grant),
        model_grant_state=AttemptGrantState.REVOKING,
        oauth_grant_state=AttemptGrantState.REVOKING,
        model_new_requests_rejected=True,
        oauth_new_requests_rejected=True,
        surfaces_transitioned_atomically=True,
        model_active_request_count_at_revoke=model_active_request_count,
        oauth_active_request_count_at_revoke=oauth_active_request_count,
        model_cancellation_initiated_request_count=model_active_request_count,
        oauth_cancellation_initiated_request_count=oauth_active_request_count,
    )


def cancellation_for(
    grant,
    *,
    model_cancelled_request_count: int = 0,
    oauth_cancelled_request_count: int = 0,
) -> GatewayCancellationEvidence:
    return GatewayCancellationEvidence(
        binding=evidence_binding_for(grant),
        model_cancelled_inflight_request_count=model_cancelled_request_count,
        oauth_cancelled_inflight_request_count=oauth_cancelled_request_count,
        bulk_cancellation_complete=True,
    )


def stream_drain_for(
    grant,
    *,
    agent: bool = True,
    model: bool = True,
    oauth: bool = True,
) -> CloseStreamDrainEvidence:
    return CloseStreamDrainEvidence(
        binding=evidence_binding_for(grant),
        agent_process_streams_drained=agent,
        model_gateway_streams_drained=model,
        oauth_gateway_streams_drained=oauth,
    )


def quiescence_for(
    grant,
    *,
    model_active_request_count: int = 0,
    oauth_active_request_count: int = 0,
) -> GatewayQuiescenceObservation:
    return GatewayQuiescenceObservation(
        binding=evidence_binding_for(grant),
        model_active_request_count=model_active_request_count,
        oauth_active_request_count=oauth_active_request_count,
    )


def process_quiescence_for(
    grant,
    *,
    active_process_count: int = 0,
) -> ProcessQuiescenceObservation:
    return ProcessQuiescenceObservation(
        binding=evidence_binding_for(grant),
        active_process_count=active_process_count,
    )


def agent_clock_for(
    grant,
    *,
    timeout_seconds: int,
    monotonic_clock,
) -> AgentPhaseClock:
    return AgentPhaseClock.start(
        binding=evidence_binding_for(grant),
        timeout_seconds=timeout_seconds,
        monotonic_clock=monotonic_clock,
    )


def test_agent_resume_requires_an_exact_sidecar_activation_acknowledgement() -> None:
    registry = build_registry()
    seen_requests: list[GatewayGrantActivationRequest] = []

    def activate(request: GatewayGrantActivationRequest) -> GatewayGrantActivatedEvidence:
        seen_requests.append(request)
        return activation_for(request)

    grant = registry.activate(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=runtime(),
        attempt_gateway_policy=attempt_policy(registry),
        activate_gateway=activate,
    )

    assert seen_requests == [
        GatewayGrantActivationRequest(
            binding=grant.binding,
            model_runtime=runtime(),
            attempt_gateway_policy=attempt_policy(registry),
        )
    ]
    assert grant.state is AttemptGrantState.ACTIVE


def test_sidecar_activation_failure_is_typed_and_does_not_consume_the_grant_slot() -> None:
    registry = build_registry()

    def stale_activation(request: GatewayGrantActivationRequest) -> GatewayGrantActivatedEvidence:
        evidence = activation_for(request)
        return replace(
            evidence,
            binding=replace(request.binding, coding_task_id="task-other"),
        )

    with pytest.raises(AttemptGrantActivationFailed, match="did not match"):
        registry.activate(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=runtime(),
            attempt_gateway_policy=attempt_policy(registry),
            activate_gateway=stale_activation,
        )

    assert registry.current_grant is None

    def wrong_runtime_activation(
        request: GatewayGrantActivationRequest,
    ) -> GatewayGrantActivatedEvidence:
        return replace(
            activation_for(request),
            model_runtime=replace(request.model_runtime, resolved_model_id="gpt-5.4-other"),
        )

    with pytest.raises(AttemptGrantActivationFailed, match="did not match"):
        registry.activate(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=runtime(),
            attempt_gateway_policy=attempt_policy(registry),
            activate_gateway=wrong_runtime_activation,
        )

    def wrong_policy_activation(
        request: GatewayGrantActivationRequest,
    ) -> GatewayGrantActivatedEvidence:
        return replace(
            activation_for(request),
            attempt_gateway_policy_sha256="0" * 64,
        )

    with pytest.raises(AttemptGrantActivationFailed, match="did not match"):
        registry.activate(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=runtime(),
            attempt_gateway_policy=attempt_policy(registry),
            activate_gateway=wrong_policy_activation,
        )

    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    assert grant.state is AttemptGrantState.ACTIVE


def test_revoking_atomically_rejects_new_requests_and_late_usage_stays_with_old_attempt() -> None:
    registry = build_registry(in_memory_test_ledger=True)
    first = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    first.begin_request(GatewaySurface.MODEL, "model-request-1")
    first.record_model_usage("model-request-1", ModelUsageDelta(10, 2))

    assert first.begin_revoke() == ("model-request-1",)
    with pytest.raises(AttemptGrantNotActive, match="REVOKING"):
        first.begin_request(GatewaySurface.MODEL, "model-request-2")

    first.record_model_usage("model-request-1", ModelUsageDelta(0, 3))
    first.record_model_usage("model-request-1", ModelUsageDelta(0, 1))
    first.request_cancellation("model-request-1")
    first.close_request("model-request-1")
    evidence = registry.seal_revocation(
        grant_id="grant-1",
        gateway_quiescence=quiescence_for(first),
        process_quiescence=process_quiescence_for(first),
        stream_drain=stream_drain_for(first),
        gateway_revocation_started=revocation_started_for(
            first,
            model_active_request_count=1,
        ),
        gateway_cancellation=cancellation_for(
            first,
            model_cancelled_request_count=1,
        ),
        usage_seal=usage_seal_for(
            first,
            model_request_count=1,
            model_cancelled_request_count=1,
            late_model_usage_event_count=2,
        ),
    )

    assert evidence.grant_state is AttemptGrantState.REVOKED
    assert evidence.grant_state_transitions == (
        AttemptGrantState.ACTIVE,
        AttemptGrantState.REVOKING,
        AttemptGrantState.REVOKED,
    )
    assert evidence.model_usage.input_tokens == 10
    assert evidence.model_usage.output_tokens == 6
    assert evidence.late_model_usage_event_count == 2
    assert evidence.unknown_late_usage_event_count == 0
    assert evidence.model_gateway_active_request_count_at_seal == 0
    assert evidence.oauth_gateway_active_request_count_at_seal == 0
    assert evidence.model_request_count == 1
    assert evidence.oauth_request_count == 0
    assert evidence.model_runtime.requested_model_id == "gpt-5.4"
    assert evidence.model_runtime.resolved_model_id == "gpt-5.4"
    assert evidence.gateway_usage_seal.raw_authorization_material_persisted is False

    second = activate_grant(
        registry,
        attempt_id="attempt-2",
        grant_id="grant-2",
    )
    assert second.identity is first.identity
    assert second.attempt_id == "attempt-2"
    assert second.model_usage == ModelUsageDelta.zero()


def test_usage_is_never_inferred_or_transferred_to_current_grant() -> None:
    registry = build_registry(in_memory_test_ledger=True)
    activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")

    with pytest.raises(UnknownAttemptGrant, match="unknown grant"):
        registry.record_model_usage(
            grant_id="grant-does-not-exist",
            request_id="model-request-1",
            usage=ModelUsageDelta(1, 1),
        )

    assert registry.current_grant is not None
    assert registry.current_grant.model_usage == ModelUsageDelta.zero()


def test_usage_seal_rejects_raw_authorization_or_provider_bodies() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    safe = usage_seal_for(grant, model_request_count=0)

    with pytest.raises(ValueError, match="authorization material"):
        replace(safe, raw_authorization_material_persisted=True)
    with pytest.raises(ValueError, match="raw provider bodies"):
        replace(safe, raw_request_or_response_bodies_persisted=True)


def test_usage_seal_rejects_catalog_observation_policy_denial_drift() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-catalog-drift",
        grant_id="grant-catalog-drift",
    )
    safe = usage_seal_for(grant, model_request_count=1)
    drifted_observation = replace(
        safe.model_runtime_observation,
        local_catalog_fallback_request_count=1,
        local_catalog_fallback_request_counts_before_inference_request=(1,),
    )

    with pytest.raises(ValueError, match="catalog fallback"):
        replace(
            safe,
            model_runtime_observation=drifted_observation,
        )


def test_usage_requires_an_exact_known_model_request() -> None:
    registry = build_registry(in_memory_test_ledger=True)
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    grant.begin_request(GatewaySurface.OAUTH, "oauth-request-1")

    with pytest.raises(GatewayRequestNotFound, match="model request"):
        grant.record_model_usage("oauth-request-1", ModelUsageDelta(1, 1))

    with pytest.raises(GatewayRequestNotFound, match="unknown request"):
        grant.record_model_usage("missing-request", ModelUsageDelta(1, 1))


def test_grant_cannot_seal_until_gateway_and_process_counts_are_zero() -> None:
    registry = build_registry(in_memory_test_ledger=True)
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    grant.begin_request(GatewaySurface.MODEL, "request-1")
    grant.begin_revoke()

    with pytest.raises(AttemptGrantNotQuiescent, match="gateway active request count"):
        registry.seal_revocation(
            grant_id="grant-1",
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            gateway_cancellation=cancellation_for(grant),
            usage_seal=usage_seal_for(grant, model_request_count=1),
        )

    grant.request_cancellation("request-1")
    grant.close_request("request-1")
    with pytest.raises(AttemptGrantNotQuiescent, match="process active count"):
        registry.seal_revocation(
            grant_id="grant-1",
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant, active_process_count=1),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            gateway_cancellation=cancellation_for(
                grant,
                model_cancelled_request_count=1,
            ),
            usage_seal=usage_seal_for(
                grant,
                model_request_count=1,
                model_cancelled_request_count=1,
            ),
        )
    with pytest.raises(AttemptGrantNotQuiescent, match="streams are not drained"):
        registry.seal_revocation(
            grant_id="grant-1",
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant, agent=False),
            gateway_revocation_started=revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            gateway_cancellation=cancellation_for(
                grant,
                model_cancelled_request_count=1,
            ),
            usage_seal=usage_seal_for(
                grant,
                model_request_count=1,
                model_cancelled_request_count=1,
            ),
        )

    with pytest.raises(AttemptGrantNotQuiescent, match="observed gateway active request count"):
        registry.seal_revocation(
            grant_id="grant-1",
            gateway_quiescence=quiescence_for(grant, model_active_request_count=1),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            gateway_cancellation=cancellation_for(
                grant,
                model_cancelled_request_count=1,
            ),
            usage_seal=usage_seal_for(
                grant,
                model_request_count=1,
                model_cancelled_request_count=1,
            ),
        )

    mismatched_seal = replace(
        usage_seal_for(grant, model_request_count=1),
        binding=replace(evidence_binding_for(grant), grant_id="grant-other"),
    )
    with pytest.raises(AttemptGrantUsageSealMismatch, match="usage seal"):
        registry.seal_revocation(
            grant_id="grant-1",
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            gateway_cancellation=cancellation_for(
                grant,
                model_cancelled_request_count=1,
            ),
            usage_seal=mismatched_seal,
        )


@dataclass
class MutableClock:
    value: float

    def __call__(self) -> float:
        return self.value


def test_close_barrier_orders_revoke_stop_cancel_drain_seal_and_uses_fresh_clock() -> None:
    registry = build_registry(in_memory_test_ledger=True)
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    grant.begin_request(GatewaySurface.MODEL, "request-1")
    clock = MutableClock(100.0)
    agent_clock = agent_clock_for(
        grant,
        timeout_seconds=7200,
        monotonic_clock=clock,
    )
    clock.value = 101.0
    agent_evidence = agent_clock.stop()
    operations: list[str] = []

    def begin_gateway_revocation(
        grant_id: str,
        remaining: float,
    ) -> GatewayRevocationStartedEvidence:
        assert grant_id == "grant-1"
        assert remaining == pytest.approx(7.0)
        assert grant.state is AttemptGrantState.REVOKING
        operations.append("begin_gateway_revocation")
        return revocation_started_for(grant, model_active_request_count=1)

    def stop_processes(remaining: float) -> int:
        assert remaining == pytest.approx(7.0)
        assert grant.state is AttemptGrantState.REVOKING
        operations.append("stop_processes")
        clock.value += 1
        return 1

    def cancel_requests(
        grant_id: str,
        remaining: float,
    ) -> GatewayCancellationEvidence:
        assert grant_id == "grant-1"
        assert remaining == pytest.approx(6.0)
        operations.append("cancel_requests")
        grant.request_cancellation("request-1")
        grant.close_request("request-1")
        clock.value += 1
        return cancellation_for(grant, model_cancelled_request_count=1)

    def drain_streams(remaining: float) -> CloseStreamDrainEvidence:
        assert remaining == pytest.approx(5.0)
        operations.append("drain_streams")
        clock.value += 1
        return stream_drain_for(grant)

    def observe_process_quiescence(remaining: float) -> ProcessQuiescenceObservation:
        assert remaining == pytest.approx(4.0)
        operations.append("observe_process_quiescence")
        return process_quiescence_for(grant)

    def observe_gateway_quiescence(remaining: float) -> GatewayQuiescenceObservation:
        assert remaining == pytest.approx(4.0)
        operations.append("observe_gateway_quiescence")
        return quiescence_for(grant)

    def before_usage_seal(remaining: float) -> bool:
        assert remaining == pytest.approx(4.0)
        assert grant.state is AttemptGrantState.REVOKING
        operations.append("before_usage_seal")
        return True

    def seal_usage(grant_id: str, remaining: float) -> GatewayUsageSealEvidence:
        assert grant_id == "grant-1"
        assert remaining == pytest.approx(4.0)
        operations.append("seal_usage")
        return usage_seal_for(
            grant,
            model_request_count=1,
            model_cancelled_request_count=1,
        )

    close = AgentPhaseCloseBarrier(monotonic_clock=clock).close(
        registry=registry,
        grant_id="grant-1",
        agent_phase=agent_evidence,
        close_timeout_seconds=7,
        begin_gateway_revocation=begin_gateway_revocation,
        stop_processes=stop_processes,
        await_inflight_cancellation=cancel_requests,
        drain_streams=drain_streams,
        observe_process_quiescence=observe_process_quiescence,
        observe_gateway_quiescence=observe_gateway_quiescence,
        before_usage_seal=before_usage_seal,
        seal_usage_segment=seal_usage,
    )

    assert operations == [
        "begin_gateway_revocation",
        "stop_processes",
        "cancel_requests",
        "drain_streams",
        "observe_process_quiescence",
        "observe_gateway_quiescence",
        "before_usage_seal",
        "seal_usage",
    ]
    assert close.operations == (
        "grant_revoke_started",
        "agent_processes_stopped",
        "inflight_requests_cancelled",
        "streams_drained",
        "quiescence_observed",
        "before_usage_seal_completed",
        "usage_sealed",
        "grant_revoked",
    )
    assert close.agent_phase.resolved_timeout_seconds == 7200
    assert close.agent_phase.deadline_monotonic == 7300.0
    assert close.close_started_monotonic == 101.0
    assert close.close_deadline_monotonic == 108.0
    assert close.grant_evidence.grant_state is AttemptGrantState.REVOKED
    with pytest.raises(ValueError, match="same gateway Attempt binding"):
        replace(
            close,
            agent_phase=replace(
                close.agent_phase,
                binding=replace(close.agent_phase.binding, coding_task_id="task-other"),
            ),
        )


def test_close_deadline_failure_leaves_grant_revoking_and_blocks_next_attempt() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    clock = MutableClock(10.0)
    agent_clock = agent_clock_for(
        grant,
        timeout_seconds=2,
        monotonic_clock=clock,
    )
    clock.value = 12.0
    agent_evidence = agent_clock.stop()

    def stop_processes(remaining: float) -> int:
        assert remaining == pytest.approx(1.0)
        clock.value = 13.0
        return 1

    barrier = AgentPhaseCloseBarrier(monotonic_clock=clock)
    with pytest.raises(AgentPhaseCloseDeadlineExceeded) as captured:
        barrier.close(
            registry=registry,
            grant_id="grant-1",
            agent_phase=agent_evidence,
            close_timeout_seconds=1,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            stop_processes=stop_processes,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(
                grant,
                model_cancelled_request_count=1,
            ),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=1,
            ),
        )

    assert captured.value.grant_state is AttemptGrantState.REVOKING
    assert captured.value.attempt_id == "attempt-1"
    assert captured.value.grant_id == "grant-1"
    assert captured.value.partial_evidence is not None
    assert captured.value.partial_evidence.operations == (
        "grant_revoke_started",
        "agent_processes_stopped",
    )
    assert captured.value.partial_evidence.gateway_revocation_started is not None
    assert captured.value.partial_evidence.stopped_process_count == 1
    assert captured.value.partial_evidence.gateway_cancellation is None
    assert grant.state is AttemptGrantState.REVOKING


def test_close_callback_failure_is_typed_and_does_not_persist_callback_details() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    clock = MutableClock(10.0)
    agent_clock = agent_clock_for(
        grant,
        timeout_seconds=2,
        monotonic_clock=clock,
    )
    clock.value = 11.0

    def fail_stop(remaining: float) -> int:
        assert remaining == pytest.approx(5.0)
        raise OSError("provider detail with never-persist-this-value")

    with pytest.raises(AgentPhaseCloseOperationFailed) as captured:
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id="grant-1",
            agent_phase=agent_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(grant),
            stop_processes=fail_stop,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(grant),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=0,
            ),
        )

    assert captured.value.operation == "agent_processes_stopped"
    assert "never-persist-this-value" not in str(captured.value)
    assert captured.value.partial_evidence is not None
    assert captured.value.partial_evidence.operations == ("grant_revoke_started",)
    assert captured.value.partial_evidence.gateway_revocation_started is not None
    assert captured.value.partial_evidence.stopped_process_count is None
    assert grant.state is AttemptGrantState.REVOKING
    with pytest.raises(AttemptGrantNotActive, match="REVOKING"):
        activate_grant(
            registry,
            attempt_id="attempt-2",
            grant_id="grant-2",
        )


def test_close_retains_only_an_allowlisted_usage_seal_rejection_reason() -> None:
    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    clock = MutableClock(10.0)
    agent_clock = agent_clock_for(grant, timeout_seconds=2, monotonic_clock=clock)
    clock.value = 11.0

    with pytest.raises(AgentPhaseCloseOperationFailed) as captured:
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id=grant.grant_id,
            agent_phase=agent_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(grant),
            stop_processes=lambda remaining: 0,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(grant),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: (_ for _ in ()).throw(
                AgentPhaseCloseDiagnosedFailure(
                    AgentPhaseCloseFailureReason.MODEL_OBSERVATION_POISONED
                )
            ),
        )

    partial = captured.value.partial_evidence
    assert partial is not None
    assert partial.failed_operation == "usage_sealed"
    assert partial.failure_reason is AgentPhaseCloseFailureReason.MODEL_OBSERVATION_POISONED
    assert partial.operations == (
        "grant_revoke_started",
        "agent_processes_stopped",
        "inflight_requests_cancelled",
        "streams_drained",
        "quiescence_observed",
        "before_usage_seal_completed",
    )


def test_close_callback_base_exception_preserves_the_completed_safe_prefix() -> None:
    class FatalCallback(BaseException):
        pass

    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    clock = MutableClock(10.0)
    agent_clock = agent_clock_for(grant, timeout_seconds=2, monotonic_clock=clock)
    clock.value = 11.0

    with pytest.raises(AgentPhaseCloseOperationFailed) as captured:
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id=grant.grant_id,
            agent_phase=agent_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(grant),
            stop_processes=lambda remaining: (_ for _ in ()).throw(FatalCallback()),
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(grant),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=0,
            ),
        )

    assert captured.value.operation == "agent_processes_stopped"
    assert captured.value.partial_evidence is not None
    assert captured.value.partial_evidence.operations == ("grant_revoke_started",)


def test_close_deadline_takes_precedence_when_a_callback_raises_at_deadline() -> None:
    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    clock = MutableClock(10.0)
    agent_clock = agent_clock_for(grant, timeout_seconds=2, monotonic_clock=clock)
    clock.value = 11.0

    def fail_stop_at_deadline(remaining: float) -> int:
        assert remaining == pytest.approx(5.0)
        clock.value = 16.0
        raise OSError("discarded callback detail")

    with pytest.raises(AgentPhaseCloseDeadlineExceeded) as captured:
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id=grant.grant_id,
            agent_phase=agent_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(grant),
            stop_processes=fail_stop_at_deadline,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(grant),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=0,
            ),
        )

    assert captured.value.partial_evidence is not None
    assert captured.value.partial_evidence.failed_operation == "agent_processes_stopped"
    assert captured.value.partial_evidence.operations == ("grant_revoke_started",)


def test_gateway_revocation_must_be_acknowledged_before_process_stop() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    clock = MutableClock(20.0)
    agent_clock = agent_clock_for(
        grant,
        timeout_seconds=2,
        monotonic_clock=clock,
    )
    clock.value = 21.0
    process_stop_called = False

    def fail_gateway_revocation(
        grant_id: str,
        remaining: float,
    ) -> GatewayRevocationStartedEvidence:
        assert grant_id == "grant-1"
        assert remaining == pytest.approx(5.0)
        raise OSError("raw sidecar detail")

    def stop_processes(remaining: float) -> int:
        nonlocal process_stop_called
        process_stop_called = True
        return 0

    with pytest.raises(AgentPhaseCloseOperationFailed) as captured:
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id="grant-1",
            agent_phase=agent_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=fail_gateway_revocation,
            stop_processes=stop_processes,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(grant),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=0,
            ),
        )

    assert captured.value.operation == "grant_revoke_started"
    assert captured.value.partial_evidence is not None
    assert captured.value.partial_evidence.operations == ()
    assert captured.value.partial_evidence.gateway_revocation_started is None
    assert process_stop_called is False
    assert grant.state is AttemptGrantState.REVOKING


def test_close_barrier_refuses_unproven_stream_drain() -> None:
    registry = build_registry(in_memory_test_ledger=True)
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    grant.begin_request(GatewaySurface.MODEL, "request-1")
    clock = MutableClock(10.0)
    agent_clock = agent_clock_for(
        grant,
        timeout_seconds=2,
        monotonic_clock=clock,
    )
    clock.value = 11.0

    with pytest.raises(AgentPhaseCloseOperationFailed, match="streams_drained") as captured:
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id="grant-1",
            agent_phase=agent_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            stop_processes=lambda remaining: 1,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(
                grant,
                model_cancelled_request_count=1,
            ),
            drain_streams=lambda remaining: stream_drain_for(grant, model=False),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=1,
            ),
        )

    assert grant.state is AttemptGrantState.REVOKING
    assert captured.value.partial_evidence is not None
    assert captured.value.partial_evidence.operations == (
        "grant_revoke_started",
        "agent_processes_stopped",
        "inflight_requests_cancelled",
    )
    assert captured.value.partial_evidence.stream_drain is None


def test_close_rejects_an_agent_clock_from_another_attempt_before_revoking() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    clock = MutableClock(10.0)
    wrong_clock = AgentPhaseClock.start(
        binding=replace(
            grant.binding,
            coding_task_id="task-other",
            gateway_identity_id="gateway-other",
        ),
        timeout_seconds=2,
        monotonic_clock=clock,
    )
    clock.value = 11.0

    with pytest.raises(ValueError, match="same AttemptGrant"):
        AgentPhaseCloseBarrier(monotonic_clock=clock).close(
            registry=registry,
            grant_id="grant-1",
            agent_phase=wrong_clock.stop(),
            close_timeout_seconds=5,
            begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(grant),
            stop_processes=lambda remaining: 0,
            await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(grant),
            drain_streams=lambda remaining: stream_drain_for(grant),
            observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
            observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
            before_usage_seal=lambda remaining: True,
            seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
                grant,
                model_request_count=0,
            ),
        )

    assert grant.state is AttemptGrantState.ACTIVE


def test_sidecar_authoritative_ledger_seals_real_usage_without_a_fake_host_mirror() -> None:
    registry = build_registry()
    grant = activate_grant(
        registry,
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    with pytest.raises(AttemptGrantNotActive, match="sidecar ledger is authoritative"):
        grant.begin_request(GatewaySurface.MODEL, "must-not-be-host-mirrored")
    clock = MutableClock(20.0)
    agent_clock = agent_clock_for(
        grant,
        timeout_seconds=7200,
        monotonic_clock=clock,
    )
    clock.value = 21.0

    close = AgentPhaseCloseBarrier(monotonic_clock=clock).close(
        registry=registry,
        grant_id="grant-1",
        agent_phase=agent_clock.stop(),
        close_timeout_seconds=5,
        begin_gateway_revocation=lambda grant_id, remaining: revocation_started_for(
            grant,
            model_active_request_count=1,
        ),
        stop_processes=lambda remaining: 1,
        await_inflight_cancellation=lambda grant_id, remaining: cancellation_for(
            grant,
            model_cancelled_request_count=1,
        ),
        drain_streams=lambda remaining: stream_drain_for(grant),
        observe_process_quiescence=lambda remaining: process_quiescence_for(grant),
        observe_gateway_quiescence=lambda remaining: quiescence_for(grant),
        before_usage_seal=lambda remaining: True,
        seal_usage_segment=lambda grant_id, remaining: usage_seal_for(
            grant,
            model_request_count=1,
            model_cancelled_request_count=1,
            late_model_usage_event_count=1,
            model_usage=ModelUsageDelta(12, 3, cache_read_input_tokens=4),
        ),
    )

    assert close.grant_evidence.model_request_count == 1
    assert close.grant_evidence.model_cancelled_inflight_request_count == 1
    assert close.grant_evidence.late_model_usage_event_count == 1
    assert close.grant_evidence.model_usage == ModelUsageDelta(
        12,
        3,
        cache_read_input_tokens=4,
    )
    assert registry.current_grant is None


@pytest.mark.parametrize(
    "stale_evidence",
    ("revocation", "cancellation", "quiescence", "process", "drain", "seal"),
)
def test_sidecar_authoritative_chain_rejects_stale_attempt_evidence(
    stale_evidence: str,
) -> None:
    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    grant.begin_revoke()
    stale_binding = replace(grant.binding, attempt_id="attempt-other")
    revocation = revocation_started_for(grant)
    cancellation = cancellation_for(grant)
    quiescence = quiescence_for(grant)
    process_quiescence = process_quiescence_for(grant)
    drain = stream_drain_for(grant)
    seal = usage_seal_for(grant, model_request_count=0)
    if stale_evidence == "revocation":
        revocation = replace(revocation, binding=stale_binding)
    elif stale_evidence == "cancellation":
        cancellation = replace(cancellation, binding=stale_binding)
    elif stale_evidence == "quiescence":
        quiescence = replace(quiescence, binding=stale_binding)
    elif stale_evidence == "process":
        process_quiescence = replace(process_quiescence, binding=stale_binding)
    elif stale_evidence == "drain":
        drain = replace(drain, binding=stale_binding)
    else:
        seal = replace(seal, binding=stale_binding)

    with pytest.raises(AttemptGrantError):
        registry.seal_revocation(
            grant_id=grant.grant_id,
            gateway_quiescence=quiescence,
            process_quiescence=process_quiescence,
            stream_drain=drain,
            gateway_revocation_started=revocation,
            gateway_cancellation=cancellation,
            usage_seal=seal,
        )


@pytest.mark.parametrize(
    ("binding_field", "stale_value"),
    (
        ("coding_task_id", "task-other"),
        ("gateway_identity_id", "gateway-other"),
        ("grant_id", "grant-other"),
    ),
)
def test_sidecar_terminal_seal_rejects_every_cross_task_binding_dimension(
    binding_field: str,
    stale_value: str,
) -> None:
    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    grant.begin_revoke()
    seal = usage_seal_for(grant, model_request_count=0)
    stale_binding = replace(seal.binding, **{binding_field: stale_value})

    with pytest.raises(AttemptGrantUsageSealMismatch, match="usage seal"):
        registry.seal_revocation(
            grant_id=grant.grant_id,
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(grant),
            gateway_cancellation=cancellation_for(grant),
            usage_seal=replace(seal, binding=stale_binding),
        )


def test_sidecar_terminal_seal_rejects_runtime_cancel_and_usage_inconsistency() -> None:
    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    grant.begin_revoke()

    with pytest.raises(AttemptGrantUsageSealMismatch, match="cancellation"):
        registry.seal_revocation(
            grant_id=grant.grant_id,
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(
                grant,
                model_active_request_count=1,
            ),
            gateway_cancellation=cancellation_for(grant),
            usage_seal=usage_seal_for(grant, model_request_count=1),
        )

    wrong_runtime = replace(runtime(), resolved_model_id="gpt-5.4-other")
    zero_request_usage_seal = usage_seal_for(grant, model_request_count=0)
    with pytest.raises(AttemptGrantUsageSealMismatch, match="usage seal"):
        registry.seal_revocation(
            grant_id=grant.grant_id,
            gateway_quiescence=quiescence_for(grant),
            process_quiescence=process_quiescence_for(grant),
            stream_drain=stream_drain_for(grant),
            gateway_revocation_started=revocation_started_for(grant),
            gateway_cancellation=cancellation_for(grant),
            usage_seal=replace(
                zero_request_usage_seal,
                model_runtime=wrong_runtime,
                model_runtime_observation=replace(
                    zero_request_usage_seal.model_runtime_observation,
                    model_runtime=wrong_runtime,
                ),
            ),
        )


def test_sidecar_terminal_schema_rejects_unsealed_or_impossible_usage() -> None:
    registry = build_registry()
    grant = activate_grant(registry, attempt_id="attempt-1", grant_id="grant-1")
    safe = usage_seal_for(grant, model_request_count=0)

    with pytest.raises(ValueError, match="REVOKED transitions"):
        replace(safe, model_grant_state=AttemptGrantState.REVOKING)
    with pytest.raises(ValueError, match="late model usage"):
        replace(safe, late_model_usage_event_count=1, model_usage_event_count=0)
    with pytest.raises(ValueError, match="unknown late usage"):
        replace(safe, unknown_late_usage_event_count=1)
    with pytest.raises(ValueError, match="active requests"):
        replace(safe, model_active_request_count_at_seal=1)


def test_finalization_creates_no_grant_and_reports_zero_model_usage() -> None:
    registry = build_registry()

    evidence = registry.enter_finalization(
        observe_gateway_isolation=finalization_isolation_for,
    )

    assert evidence.attempt_grant_created is False
    assert evidence.model_gateway_available is False
    assert evidence.external_network_available is False
    assert evidence.model_usage == ModelUsageDelta.zero()
    assert registry.current_grant is None
    with pytest.raises(AttemptGrantNotActive, match="finalization"):
        activate_grant(
            registry,
            attempt_id="attempt-1",
            grant_id="grant-1",
        )


def test_finalization_rejects_a_stale_gateway_isolation_observation() -> None:
    registry = build_registry()

    def stale_observation(request) -> FinalizationGatewayIsolationEvidence:
        return replace(
            finalization_isolation_for(request),
            gateway_identity_id="gateway-other",
        )

    with pytest.raises(FinalizationGatewayIsolationFailed, match="did not match"):
        registry.enter_finalization(observe_gateway_isolation=stale_observation)

    assert registry.current_grant is None
