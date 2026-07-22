from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    DestroyableCredentialSecretOwner,
)
from agent_memory_lab.authentication.official_oauth import (
    CredentialRotationRegistrationRecord,
)
from agent_memory_lab.implementations.execution.production_docker import (
    _project_authoritative_gateway_close,
)
from agent_memory_lab.model_gateway.policy import (
    AttemptBudgetAuthorization,
    AttemptGatewayPolicy,
    AttemptGatewayPolicyEvidence,
    BoundedLatencySummary,
    DeclaredRouteObservation,
    FixedWindowRatePolicy,
    GatewaySurfacePolicy,
    GatewaySurfacePolicyEvidence,
    HttpStatusCount,
    LimitEnforcementVerdict,
    SubscriptionUnlimitedBudgetPolicy,
    UnlimitedBudgetVerdict,
)
from agent_memory_lab.model_gateway.topology import (
    AllowedGatewayRoute,
    GatewayRouteMethod,
    GatewaySurface,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentPhaseUsageEvidence,
    AttemptGrantState,
    AuthoritativeGatewayCloseEvidence,
)
from agent_memory_lab.models.run_records import AttemptRecord, RunRecordEnvelope
from agent_memory_lab.run_records.encoding import encode_run_record_envelope
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
    filter_run_record_envelope,
)


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _model_runtime_observation_payload(
    *,
    provider: AgentProvider = AgentProvider.CODEX,
    inference_request_count: int = 0,
) -> dict[str, object]:
    inference_observed = inference_request_count > 0
    return {
        "schema_version": ("agent-memory-lab.gateway-model-runtime-observation/v3"),
        "provider": provider.value,
        "model_runtime": {
            "requested_model_id": "gpt-5",
            "resolved_model_id": "gpt-5",
            "model_request_parameters": [
                {
                    "name": "reasoning_effort",
                    "value_type": "string",
                    "value": "high",
                }
            ],
        },
        "inference_request_count": inference_request_count,
        "request_envelope_observed_count": inference_request_count,
        "response_model_observed_count": 0,
        "claude_stream_error_response_count": 0,
        "resolution_source": ("request_model_identity" if inference_observed else "not_observed"),
        "requested_model_observed_at_gateway": inference_observed,
        "resolved_model_observed_at_gateway": inference_observed,
        "inference_parameter_capture_complete": inference_observed,
        "raw_request_bodies_persisted": False,
        "local_catalog_fallback_request_count": 0,
        "local_catalog_fallback_request_counts_before_inference_request": (
            [0] * inference_request_count
        ),
    }


def _policy(
    *,
    model_target: str = "/backend-api/codex/responses",
) -> AttemptGatewayPolicy:
    return AttemptGatewayPolicy(
        policy_id="formal-policy-1",
        budget=SubscriptionUnlimitedBudgetPolicy(
            authorization=AttemptBudgetAuthorization.OAUTH_SUBSCRIPTION_UNLIMITED,
        ),
        model=GatewaySurfacePolicy(
            surface=GatewaySurface.MODEL,
            allowed_routes=(
                AllowedGatewayRoute(
                    surface=GatewaySurface.MODEL,
                    method=GatewayRouteMethod.POST,
                    target=model_target,
                ),
            ),
            max_provider_requests_per_attempt=10,
            max_concurrent_provider_requests=2,
            rate=FixedWindowRatePolicy(
                max_provider_requests=10,
                window_seconds=60,
            ),
        ),
        oauth=GatewaySurfacePolicy(
            surface=GatewaySurface.OAUTH,
            allowed_routes=(
                AllowedGatewayRoute(
                    surface=GatewaySurface.OAUTH,
                    method=GatewayRouteMethod.CONNECT,
                    target="auth.openai.com:443",
                ),
            ),
            max_provider_requests_per_attempt=4,
            max_concurrent_provider_requests=1,
            rate=FixedWindowRatePolicy(
                max_provider_requests=4,
                window_seconds=60,
            ),
        ),
    )


def _surface_evidence(
    policy: GatewaySurfacePolicy,
    *,
    provider_request_count: int = 0,
    request_limit_verdict: LimitEnforcementVerdict = (
        LimitEnforcementVerdict.WITHIN_DECLARED_POLICY
    ),
) -> GatewaySurfacePolicyEvidence:
    return GatewaySurfacePolicyEvidence(
        surface=policy.surface,
        declared_routes=tuple(
            DeclaredRouteObservation(
                route=route,
                received_request_count=(provider_request_count if index == 0 else 0),
                provider_request_count=(provider_request_count if index == 0 else 0),
                denied_request_count=0,
            )
            for index, route in enumerate(policy.allowed_routes)
        ),
        denials=(),
        status_counts=(
            ()
            if provider_request_count == 0
            else (HttpStatusCount(status_code=200, count=provider_request_count),)
        ),
        requests_without_status_count=0,
        received_request_count=provider_request_count,
        provider_request_count=provider_request_count,
        denied_request_count=0,
        maximum_observed_concurrent_provider_requests=(min(provider_request_count, 1)),
        maximum_observed_provider_requests_in_rate_window=(
            min(provider_request_count, policy.rate.max_provider_requests)
        ),
        active_request_count_at_seal=0,
        provider_429_response_count=0,
        latency=(
            BoundedLatencySummary(0, 0, 0, 0)
            if provider_request_count == 0
            else BoundedLatencySummary(
                observed_request_count=provider_request_count,
                minimum_milliseconds=1,
                maximum_milliseconds=1,
                total_milliseconds=provider_request_count,
            )
        ),
        request_limit_verdict=request_limit_verdict,
        concurrency_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
        monetary_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
        token_budget_verdict=UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED,
    )


def _policy_evidence(
    policy: AttemptGatewayPolicy,
    *,
    model_request_count: int = 0,
    oauth_request_count: int = 0,
    model_request_limit_verdict: LimitEnforcementVerdict = (
        LimitEnforcementVerdict.WITHIN_DECLARED_POLICY
    ),
) -> AttemptGatewayPolicyEvidence:
    return AttemptGatewayPolicyEvidence(
        policy_sha256=policy.canonical_sha256,
        model=_surface_evidence(
            policy.model,
            provider_request_count=model_request_count,
            request_limit_verdict=model_request_limit_verdict,
        ),
        oauth=_surface_evidence(
            policy.oauth,
            provider_request_count=oauth_request_count,
        ),
    )


def _evidence() -> AuthoritativeGatewayCloseEvidence:
    policy = _policy()
    policy_evidence = _policy_evidence(policy)
    policy_json = policy.canonical_bytes.decode("utf-8")
    gateway_evidence_json = policy_evidence.canonical_bytes(policy=policy).decode("utf-8")
    policy_sha256 = policy.canonical_sha256
    transitions = (
        AttemptGrantState.ACTIVE,
        AttemptGrantState.REVOKING,
        AttemptGrantState.REVOKED,
    )
    observation_payload = _model_runtime_observation_payload()
    observation_json = _canonical(observation_payload)
    model_runtime_json = _canonical(observation_payload["model_runtime"])
    return AuthoritativeGatewayCloseEvidence(
        coding_task_id="task-1",
        gateway_identity_id="gateway-1",
        attempt_id="attempt-1",
        grant_id="grant-1",
        provider=AgentProvider.CODEX,
        model_runtime_content_sha256=_sha256(model_runtime_json),
        model_runtime_observation_content_sha256=_sha256(observation_json),
        model_runtime_observation_canonical_json=observation_json,
        attempt_gateway_policy_content_sha256=policy_sha256,
        attempt_gateway_policy_canonical_json=policy_json,
        gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        gateway_policy_evidence_canonical_json=gateway_evidence_json,
        gateway_policy_compliant=True,
        model_request_count=0,
        oauth_request_count=0,
        input_tokens=0,
        output_tokens=0,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
        model_cancelled_inflight_request_count=0,
        oauth_cancelled_inflight_request_count=0,
        late_model_usage_event_count=0,
        model_usage_event_count=0,
        unknown_late_usage_event_count=0,
        model_active_request_count_at_seal=0,
        oauth_active_request_count_at_seal=0,
        process_active_count_at_seal=0,
        agent_process_streams_drained=True,
        model_gateway_streams_drained=True,
        oauth_gateway_streams_drained=True,
        model_usage_segment_sealed=True,
        oauth_usage_segment_sealed=True,
        model_grant_state_transitions=transitions,
        oauth_grant_state_transitions=transitions,
    )


def _rotation_registration(
    *,
    coding_task_id: str = "task-1",
    gateway_identity_id: str = "gateway-1",
    generation_id: str = "attempt-1:oauth-rotation",
) -> CredentialRotationRegistrationRecord:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    receipt = CredentialSecretRegistrar(
        secret_filter.credential_secret_registry_capability(),
        registration_context_sha256="c" * 64,
    ).register(
        owner=DestroyableCredentialSecretOwner((bytearray(b"opaque-rotated-test-token"),)),
        generation=CredentialSecretGeneration.OAUTH_ROTATION,
        generation_id=generation_id,
    )
    return CredentialRotationRegistrationRecord(
        coding_task_id=coding_task_id,
        gateway_identity_id=gateway_identity_id,
        secret_registration=receipt,
        after_agent_process_stop=True,
        before_agent_phase_seal=True,
        raw_process_output_persisted=False,
        bounded_secret_buffers_cleared=True,
    )


def _agent_phase_evidence(
    *,
    authoritative_gateway_close: AuthoritativeGatewayCloseEvidence | None,
    credential_rotation_registration: CredentialRotationRegistrationRecord | None,
) -> AgentPhaseEvidence:
    return AgentPhaseEvidence(
        attempt_id="attempt-1",
        grant_id="grant-1",
        evidence_segment_id="segment-1",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL,
        resolved_agent_phase_timeout_seconds=5,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=10,
        agent_deadline_monotonic=15,
        agent_ended_monotonic=11,
        close_started_monotonic=11,
        close_deadline_monotonic=13,
        close_ended_monotonic=12,
        model_usage=AgentPhaseUsageEvidence(usage_observed=authoritative_gateway_close is not None),
        authoritative_gateway_close=authoritative_gateway_close,
        credential_rotation_registration=credential_rotation_registration,
    )


def test_agent_phase_evidence_requires_gateway_close_for_credential_rotation() -> None:
    with pytest.raises(ValueError, match="authoritative gateway close"):
        _agent_phase_evidence(
            authoritative_gateway_close=None,
            credential_rotation_registration=_rotation_registration(),
        )


@pytest.mark.parametrize(
    ("coding_task_id", "gateway_identity_id"),
    (
        ("task-other", "gateway-1"),
        ("task-1", "gateway-other"),
    ),
)
def test_agent_phase_evidence_cross_binds_rotation_to_gateway_close_identity(
    coding_task_id: str,
    gateway_identity_id: str,
) -> None:
    with pytest.raises(ValueError, match="credential rotation registration"):
        _agent_phase_evidence(
            authoritative_gateway_close=_evidence(),
            credential_rotation_registration=_rotation_registration(
                coding_task_id=coding_task_id,
                gateway_identity_id=gateway_identity_id,
            ),
        )


def test_agent_phase_evidence_cross_binds_rotation_generation_to_attempt() -> None:
    with pytest.raises(ValueError, match="credential rotation generation"):
        _agent_phase_evidence(
            authoritative_gateway_close=_evidence(),
            credential_rotation_registration=_rotation_registration(
                generation_id="attempt-other:oauth-rotation"
            ),
        )


def test_authoritative_gateway_close_retains_full_canonical_policy_evidence() -> None:
    evidence = _evidence()

    payload = json.loads(evidence.gateway_policy_evidence_canonical_json)
    assert payload["model"]["latency"]["observed_request_count"] == 0
    assert payload["model"]["status_counts"] == []
    assert payload["model"]["provider_429_response_count"] == 0
    assert payload["model"]["denials"] == []
    assert evidence.gateway_policy_compliant is True


def test_authoritative_gateway_close_rejects_noncanonical_or_wrong_hash_text() -> None:
    evidence = _evidence()

    with pytest.raises(ValueError, match="canonical"):
        replace(
            evidence,
            attempt_gateway_policy_canonical_json=(
                evidence.attempt_gateway_policy_canonical_json + " "
            ),
        )
    with pytest.raises(ValueError, match="SHA-256"):
        replace(evidence, gateway_policy_evidence_content_sha256="0" * 64)


def test_authoritative_gateway_close_rejects_mismatched_policy_binding() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.gateway_policy_evidence_canonical_json)
    payload["policy_sha256"] = "0" * 64
    gateway_evidence_json = _canonical(payload)

    with pytest.raises(ValueError, match="policy hash"):
        replace(
            evidence,
            gateway_policy_evidence_canonical_json=gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        )


def test_authoritative_gateway_close_rejects_rehashed_policy_extra_field() -> None:
    evidence = _evidence()
    policy_payload = json.loads(evidence.attempt_gateway_policy_canonical_json)
    policy_payload["raw_authorization_marker"] = "must-not-survive"
    policy_json = _canonical(policy_payload)
    policy_sha256 = _sha256(policy_json)
    evidence_payload = json.loads(evidence.gateway_policy_evidence_canonical_json)
    evidence_payload["policy_sha256"] = policy_sha256
    gateway_evidence_json = _canonical(evidence_payload)

    with pytest.raises(ValueError, match="unexpected schema"):
        replace(
            evidence,
            attempt_gateway_policy_canonical_json=policy_json,
            attempt_gateway_policy_content_sha256=policy_sha256,
            gateway_policy_evidence_canonical_json=gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        )


def test_authoritative_gateway_close_rejects_rehashed_evidence_extra_field() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.gateway_policy_evidence_canonical_json)
    payload["model"]["raw_provider_body"] = "must-not-survive"
    gateway_evidence_json = _canonical(payload)

    with pytest.raises(ValueError, match="surface evidence"):
        replace(
            evidence,
            gateway_policy_evidence_canonical_json=gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        )


@pytest.mark.parametrize(
    "raw_marker",
    (
        "raw_headers_persisted",
        "raw_bodies_persisted",
        "raw_authorization_material_persisted",
    ),
)
def test_authoritative_gateway_close_rejects_rehashed_raw_evidence_markers(
    raw_marker: str,
) -> None:
    evidence = _evidence()
    payload = json.loads(evidence.gateway_policy_evidence_canonical_json)
    payload["oauth"][raw_marker] = True
    gateway_evidence_json = _canonical(payload)

    with pytest.raises(ValueError, match="surface gateway evidence"):
        replace(
            evidence,
            gateway_policy_evidence_canonical_json=gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        )


def test_authoritative_gateway_close_rejects_cross_policy_evidence_copy() -> None:
    evidence = _evidence()
    copied_policy = _policy(model_target="/v1/copied-policy-route")
    copied_policy_json = copied_policy.canonical_bytes.decode("utf-8")
    payload = json.loads(evidence.gateway_policy_evidence_canonical_json)
    payload["policy_sha256"] = copied_policy.canonical_sha256
    copied_gateway_evidence_json = _canonical(payload)

    with pytest.raises(ValueError, match="routes do not match"):
        replace(
            evidence,
            attempt_gateway_policy_canonical_json=copied_policy_json,
            attempt_gateway_policy_content_sha256=copied_policy.canonical_sha256,
            gateway_policy_evidence_canonical_json=copied_gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(copied_gateway_evidence_json),
        )


@pytest.mark.parametrize("surface", ("model", "oauth"))
def test_authoritative_gateway_close_cross_binds_provider_request_counts(
    surface: str,
) -> None:
    evidence = _evidence()
    policy = AttemptGatewayPolicy.from_canonical_bytes(
        evidence.attempt_gateway_policy_canonical_json.encode("utf-8")
    )
    policy_evidence = _policy_evidence(
        policy,
        model_request_count=1 if surface == "model" else 0,
        oauth_request_count=1 if surface == "oauth" else 0,
    )
    gateway_evidence_json = policy_evidence.canonical_bytes(policy=policy).decode("utf-8")

    with pytest.raises(ValueError, match="provider request counts"):
        replace(
            evidence,
            gateway_policy_evidence_canonical_json=gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        )


@pytest.mark.parametrize(
    "field_name",
    (
        "model_active_request_count_at_seal",
        "oauth_active_request_count_at_seal",
    ),
)
def test_authoritative_gateway_close_cross_binds_active_request_counts(
    field_name: str,
) -> None:
    with pytest.raises(ValueError, match="active request counts"):
        replace(_evidence(), **{field_name: 1})


def test_authoritative_gateway_close_cross_binds_policy_compliance() -> None:
    evidence = _evidence()
    policy = AttemptGatewayPolicy.from_canonical_bytes(
        evidence.attempt_gateway_policy_canonical_json.encode("utf-8")
    )
    policy_evidence = _policy_evidence(
        policy,
        model_request_count=11,
        model_request_limit_verdict=LimitEnforcementVerdict.POLICY_VIOLATION,
    )
    gateway_evidence_json = policy_evidence.canonical_bytes(policy=policy).decode("utf-8")
    observation_payload = _model_runtime_observation_payload(
        inference_request_count=11,
    )
    observation_json = _canonical(observation_payload)

    with pytest.raises(ValueError, match="policy compliance"):
        replace(
            evidence,
            model_runtime_observation_canonical_json=observation_json,
            model_runtime_observation_content_sha256=_sha256(observation_json),
            model_request_count=11,
            gateway_policy_evidence_canonical_json=gateway_evidence_json,
            gateway_policy_evidence_content_sha256=_sha256(gateway_evidence_json),
        )


def test_authoritative_gateway_close_requires_compliant_policy_evidence() -> None:
    with pytest.raises(ValueError, match="policy_compliant"):
        replace(_evidence(), gateway_policy_compliant=False)


def _replace_observation_payload(
    evidence: AuthoritativeGatewayCloseEvidence,
    payload: dict[str, object],
) -> AuthoritativeGatewayCloseEvidence:
    canonical = _canonical(payload)
    return replace(
        evidence,
        model_runtime_observation_canonical_json=canonical,
        model_runtime_observation_content_sha256=_sha256(canonical),
    )


def test_authoritative_gateway_close_rejects_nested_count_tamper_after_rehash() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.model_runtime_observation_canonical_json)
    payload.update(
        {
            "inference_request_count": 1,
            "request_envelope_observed_count": 1,
            "resolution_source": "request_model_identity",
            "requested_model_observed_at_gateway": True,
            "resolved_model_observed_at_gateway": True,
            "inference_parameter_capture_complete": True,
            "local_catalog_fallback_request_counts_before_inference_request": [0],
        }
    )

    with pytest.raises(ValueError, match="request counts"):
        _replace_observation_payload(evidence, payload)


def test_authoritative_gateway_close_rejects_rehashed_catalog_denial_mismatch() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.model_runtime_observation_canonical_json)
    payload["local_catalog_fallback_request_count"] = 1

    with pytest.raises(ValueError, match="catalog fallback"):
        _replace_observation_payload(evidence, payload)


def test_authoritative_gateway_close_rejects_catalog_sequence_length_tamper() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.model_runtime_observation_canonical_json)
    payload["local_catalog_fallback_request_counts_before_inference_request"] = [0]

    with pytest.raises(ValueError, match="payload"):
        _replace_observation_payload(evidence, payload)


def test_authoritative_gateway_close_rejects_rehashed_observation_extra_field() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.model_runtime_observation_canonical_json)
    payload["raw_provider_marker"] = "must-not-survive"

    with pytest.raises(ValueError, match="payload"):
        _replace_observation_payload(evidence, payload)


def test_authoritative_gateway_close_rejects_cross_provider_observation_copy() -> None:
    evidence = _evidence()
    payload = _model_runtime_observation_payload(provider=AgentProvider.CLAUDE_CODE)

    with pytest.raises(ValueError, match="formal provider"):
        _replace_observation_payload(evidence, payload)


def test_authoritative_gateway_close_rejects_raw_request_body_claim_after_rehash() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.model_runtime_observation_canonical_json)
    payload["raw_request_bodies_persisted"] = True

    with pytest.raises(ValueError, match="payload"):
        _replace_observation_payload(evidence, payload)


def test_authoritative_gateway_close_cross_binds_model_runtime_hash() -> None:
    evidence = _evidence()
    payload = json.loads(evidence.model_runtime_observation_canonical_json)
    payload["model_runtime"].update(
        {
            "requested_model_id": "gpt-5-copied",
            "resolved_model_id": "gpt-5-copied",
        }
    )

    with pytest.raises(ValueError, match="model_runtime_content_sha256"):
        _replace_observation_payload(evidence, payload)


def test_formal_record_encoding_retains_gateway_model_observation_preimage() -> None:
    from tests.integration.test_run_recorder import attempt_record

    attempt = attempt_record()
    gateway = replace(
        _evidence(),
        attempt_id=attempt.attempt_id,
        grant_id=attempt.phase_evidence.grant_id,
    )
    phase = replace(
        attempt.phase_evidence,
        model_usage=AgentPhaseUsageEvidence(usage_observed=True),
        authoritative_gateway_close=gateway,
    )
    envelope = RunRecordEnvelope(
        schema_version=1,
        record_id="record-model-runtime-observation",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 17, tzinfo=UTC),
        task_position=attempt.task_position,
        payload=replace(attempt, phase_evidence=phase),
    )

    assert filter_run_record_envelope(
        envelope,
        RejectingExactValueRunRecordSecretFilter(),
    ) is envelope
    encoded = json.loads(encode_run_record_envelope(envelope))
    retained = encoded["payload"]["phase_evidence"]["authoritative_gateway_close"]
    assert retained["provider"] == "codex"
    assert retained["model_runtime_observation_content_sha256"] == (
        gateway.model_runtime_observation_content_sha256
    )
    assert json.loads(retained["model_runtime_observation_canonical_json"]) == json.loads(
        gateway.model_runtime_observation_canonical_json
    )


def test_formal_record_encoding_excludes_rotation_registration_capability() -> None:
    from tests.integration.test_run_recorder import attempt_record

    attempt = attempt_record()
    gateway = replace(
        _evidence(),
        attempt_id=attempt.attempt_id,
        grant_id=attempt.phase_evidence.grant_id,
    )
    rotation = _rotation_registration(
        coding_task_id=gateway.coding_task_id,
        gateway_identity_id=gateway.gateway_identity_id,
        generation_id=f"{attempt.attempt_id}:oauth-rotation",
    )
    phase = replace(
        attempt.phase_evidence,
        model_usage=AgentPhaseUsageEvidence(usage_observed=True),
        authoritative_gateway_close=gateway,
        credential_rotation_registration=rotation,
    )
    envelope = RunRecordEnvelope(
        schema_version=1,
        record_id="record-rotation-registration",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 20, tzinfo=UTC),
        task_position=attempt.task_position,
        payload=replace(attempt, phase_evidence=phase),
    )

    encoded = json.loads(encode_run_record_envelope(envelope))
    registration = encoded["payload"]["phase_evidence"][
        "credential_rotation_registration"
    ]["secret_registration"]
    assert set(registration) == {
        "generation",
        "generation_id",
        "raw_owner_destroyed",
        "registered_value_count",
        "registration_context_sha256",
        "secret_registration_completed",
    }
    assert "_authority" not in registration


def _attempt_with_gateway_identity(
    attempt: AttemptRecord,
    *,
    coding_task_id: str,
    gateway_identity_id: str,
) -> AttemptRecord:
    if type(attempt) is not AttemptRecord:
        raise TypeError("attempt must be an AttemptRecord")
    gateway = replace(
        _evidence(),
        coding_task_id=coding_task_id,
        gateway_identity_id=gateway_identity_id,
        attempt_id=attempt.attempt_id,
        grant_id=attempt.phase_evidence.grant_id,
    )
    return replace(
        attempt,
        phase_evidence=replace(
            attempt.phase_evidence,
            model_usage=AgentPhaseUsageEvidence(usage_observed=True),
            authoritative_gateway_close=gateway,
        ),
    )


def test_position_journal_rejects_gateway_evidence_for_another_coding_task(
    tmp_path: Path,
) -> None:
    from agent_memory_lab.run_records.recorder import PositionJournalStateError
    from tests.integration.test_run_recorder import (
        attempt_record,
        prepared_position,
        record_attempt,
    )

    position = prepared_position(tmp_path)
    attempt = _attempt_with_gateway_identity(
        attempt_record(),
        coding_task_id="task-2",
        gateway_identity_id="gateway-1",
    )

    with pytest.raises(PositionJournalStateError, match="coding task"):
        record_attempt(position, attempt)


def test_position_journal_requires_one_stable_gateway_identity_per_coding_task(
    tmp_path: Path,
) -> None:
    from agent_memory_lab.run_records.recorder import PositionJournalStateError
    from tests.integration.test_run_recorder import (
        attempt_record,
        prepared_position,
        record_attempt,
    )

    position = prepared_position(tmp_path)
    first = _attempt_with_gateway_identity(
        attempt_record(passed=False, publish_feedback=True),
        coding_task_id="task-1",
        gateway_identity_id="gateway-a",
    )
    record_attempt(position, first)
    second = _attempt_with_gateway_identity(
        attempt_record(
            attempt_number=2,
            input_feedback_source_attempt_id=first.attempt_id,
        ),
        coding_task_id="task-1",
        gateway_identity_id="gateway-b",
    )

    with pytest.raises(PositionJournalStateError, match="gateway identity"):
        record_attempt(position, second)


def test_production_projection_retains_the_entire_validated_gateway_ledger(
    tmp_path: Path,
) -> None:
    from tests.unit.test_production_docker_runtime import _gateway_profile
    from tests.unit.test_production_gateway_runtime import (
        FakeClock,
        FakeGatewayControlRunner,
        build_runtime,
        complete_oauth_bootstrap,
    )

    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    profile = _gateway_profile(tmp_path)
    activated = runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=profile.model_runtime,
        attempt_gateway_policy=profile.attempt_gateway_policy,
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=5.0,
    )
    assert activated.grant.attempt_gateway_policy == profile.attempt_gateway_policy
    clock.value = 101.0
    close = runtime.close_attempt(
        grant_id="grant-1",
        close_timeout_seconds=7,
        stop_agent_processes=lambda _remaining: 2,
        drain_agent_process_streams=lambda _remaining: True,
        observe_agent_process_count=lambda _remaining: 0,
        before_usage_seal=lambda _remaining: True,
    )

    projected = _project_authoritative_gateway_close(
        profile=profile,
        grant=close.grant_evidence,
    )

    assert projected.attempt_gateway_policy_canonical_json == (
        profile.attempt_gateway_policy.canonical_bytes.decode("utf-8")
    )
    assert projected.gateway_policy_evidence_canonical_json == (
        close.grant_evidence.gateway_policy_evidence.canonical_bytes(
            policy=profile.attempt_gateway_policy
        ).decode("utf-8")
    )
    assert projected.provider is profile.provider
    assert projected.model_runtime_observation_content_sha256 == (
        close.grant_evidence.model_runtime_observation.canonical_sha256
    )
    assert projected.model_runtime_observation_canonical_json == (
        close.grant_evidence.model_runtime_observation.canonical_bytes.decode("utf-8")
    )
    ledger = json.loads(projected.gateway_policy_evidence_canonical_json)
    assert ledger["model"]["status_counts"]
    assert "provider_429_response_count" in ledger["model"]
    assert "latency" in ledger["model"]
    assert "denials" in ledger["model"]
