"""Bounded terminal gateway counters, using typed fakes and the actual module."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.model_gateway.policy import (
    BoundedLatencySummary,
    DeclaredRouteObservation,
    GatewayDenialCategory,
    GatewayDenialEvidence,
    HttpStatusCount,
    LimitEnforcementVerdict,
)
from tests.unit import test_authoritative_gateway_evidence as evidence_fixture
from tests.unit.test_calibration_activity_observability import gateway_context


def observed_context(*, local_denial=False, upstream429=False):
    """One forwarded request, plus an optional local refusal in the same window."""
    position, operation, phase, close, expected = gateway_context()
    policy = evidence_fixture._policy()
    policy = replace(
        policy,
        model=replace(policy.model, rate=replace(policy.model.rate, max_provider_requests=1)),
    )
    evidence = evidence_fixture._policy_evidence(policy, model_request_count=1)
    denied, forwarded429 = int(local_denial), int(upstream429)
    received = 1 + denied
    statuses = {200: 1 - forwarded429, 429: forwarded429 + denied}
    model = replace(
        evidence.model,
        declared_routes=(
            DeclaredRouteObservation(policy.model.allowed_routes[0], received, 1, denied),
        ),
        denials=(GatewayDenialEvidence(
            GatewayDenialCategory.RATE_LIMIT, policy.model.allowed_routes[0], 429, 1
        ),) if local_denial else (),
        status_counts=tuple(
            HttpStatusCount(code, count) for code, count in sorted(statuses.items()) if count
        ),
        received_request_count=received,
        denied_request_count=denied,
        provider_429_response_count=forwarded429,
        latency=BoundedLatencySummary(received, 1, 1, received),
        rate_limit_verdict=(LimitEnforcementVerdict.LIMIT_ENFORCED if local_denial
                            else LimitEnforcementVerdict.WITHIN_DECLARED_POLICY),
    )
    evidence = replace(evidence, policy_sha256=policy.canonical_sha256, model=model)
    policy_raw = policy.canonical_bytes.decode()
    evidence_raw = evidence.canonical_bytes(policy=policy).decode()
    close = replace(
        close,
        attempt_gateway_policy_canonical_json=policy_raw,
        attempt_gateway_policy_content_sha256=evidence_fixture._sha256(policy_raw),
        gateway_policy_evidence_canonical_json=evidence_raw,
        gateway_policy_evidence_content_sha256=evidence_fixture._sha256(evidence_raw),
    )
    operation._phase_evidence = replace(phase, authoritative_gateway_close=close)
    return position, operation, close, expected


@pytest.mark.parametrize("local,upstream", [(True, False), (False, True), (True, True)])
def test_local_denials_and_upstream429_remain_separate_and_can_coexist(local, upstream):
    position, operation, close, expected = observed_context(
        local_denial=local, upstream429=upstream
    )
    observed = runtime._observed_stopped_gateway_runtime(position, operation, **expected)
    summary = observed["gateway_admission"]
    model = summary["model"]
    assert observed["status"] == summary["status"] == "observed"
    assert observed["inference_request_count"] == observed["model_request_count"] == 1
    assert summary["policy_sha256"] == close.attempt_gateway_policy_content_sha256
    assert summary["policy_evidence_sha256"] == close.gateway_policy_evidence_content_sha256
    assert model["denied_request_count"] == int(local)
    assert model["provider_429_response_count"] == int(upstream)
    assert model["denials"] == (
        [{"category": "rate_limit", "response_status_code": 429, "count": 1}] if local else []
    )
    total429 = sum(item["count"] for item in model["status_counts"] if item["status_code"] == 429)
    assert total429 == int(local) + int(upstream)
    assert model["attempt_request_limit"] == 10 and model["rate_requests"] == 1
    assert model["rate_window_seconds"] == 60


@pytest.mark.parametrize("damage", ["policy_hash", "evidence_hash", "noncanonical_evidence"])
def test_invalid_canonical_hash_or_encoding_is_unknown_without_zero_counters(damage):
    position, operation, close, expected = observed_context(local_denial=True)
    if damage == "policy_hash":
        object.__setattr__(close, "attempt_gateway_policy_content_sha256", "0" * 64)
    elif damage == "evidence_hash":
        object.__setattr__(close, "gateway_policy_evidence_content_sha256", "0" * 64)
    else:
        raw = close.gateway_policy_evidence_canonical_json + " "
        object.__setattr__(close, "gateway_policy_evidence_canonical_json", raw)
        object.__setattr__(
            close, "gateway_policy_evidence_content_sha256", evidence_fixture._sha256(raw)
        )
    assert runtime._observed_terminal_gateway_admission(close) == {
        "status": "unavailable", "reason": "terminal_policy_evidence_unproven"
    }
    assert runtime._observed_stopped_gateway_runtime(position, operation, **expected) == {
        "status": "unavailable", "reason": "diagnostic_not_completed"
    }


def test_summary_is_bounded_and_cannot_export_routes_or_arbitrary_secret_attributes():
    position, operation, close, expected = observed_context(local_denial=True, upstream429=True)
    object.__setattr__(close, "authorization", "PRIVATE_AUTHORIZATION_SENTINEL")
    object.__setattr__(close, "raw_body", "PRIVATE_BODY_SENTINEL")
    observed = runtime._observed_stopped_gateway_runtime(position, operation, **expected)
    summary = observed["gateway_admission"]
    encoded = json.dumps(summary)
    assert len(encoded.encode()) <= 16384
    assert all(secret not in encoded for secret in (
        "PRIVATE_AUTHORIZATION_SENTINEL", "PRIVATE_BODY_SENTINEL",
        "/backend-api/codex/responses", "auth.openai.com",
    ))
    assert all(summary[name] is False for name in (
        "raw_headers_persisted", "raw_bodies_persisted", "raw_authorization_material_persisted"
    ))
    assert set(summary["model"]) == {
        "received_request_count", "provider_request_count", "denied_request_count",
        "requests_without_status_count", "maximum_observed_concurrent_provider_requests",
        "maximum_observed_provider_requests_in_rate_window", "active_request_count_at_seal",
        "provider_429_response_count", "attempt_request_limit", "concurrency_limit",
        "rate_requests", "rate_window_seconds", "rate_window_origin", "denials", "status_counts",
        "request_limit_verdict", "concurrency_limit_verdict", "rate_limit_verdict",
    }


@pytest.mark.parametrize("fault", ["exception", "overflow"])
def test_optional_summary_failure_preserves_every_existing_wire_and_usage_value(monkeypatch, fault):
    position, operation, _, expected = observed_context(local_denial=True)
    before = runtime._observed_stopped_gateway_runtime(position, operation, **expected)
    old_wire = {key: value for key, value in before.items() if key != "gateway_admission"}

    def dumps(*args, **kwargs):
        if fault == "exception":
            raise ValueError("PRIVATE_EXCEPTION_SENTINEL")
        return "x" * 16385
    monkeypatch.setattr(runtime, "json", SimpleNamespace(loads=json.loads, dumps=dumps))
    after = runtime._observed_stopped_gateway_runtime(position, operation, **expected)
    assert {key: after[key] for key in old_wire} == old_wire
    assert after["gateway_admission"]["status"] == "unavailable"
    assert "model" not in after["gateway_admission"]
    assert "PRIVATE_EXCEPTION_SENTINEL" not in json.dumps(after)


@pytest.mark.parametrize(
    "damage", ["wrong_operation", "session", "attempt", "unsealed", "worker_live", "partial_close"]
)
def test_nonowned_or_nonterminal_operation_never_falls_back_to_a_stale_success(monkeypatch, damage):
    position, operation, _, expected = observed_context(local_denial=True)
    if damage == "wrong_operation":
        position._active_diagnostic_operation = object()
    elif damage == "session":
        expected["session_id"] = "other-session"
    elif damage == "attempt":
        expected["attempt_id"] = "other-attempt"
    elif damage == "unsealed":
        object.__setattr__(operation.phase_evidence, "evidence_segment_sealed", False)
    elif damage == "worker_live":
        operation._done.clear()
    else:
        object.__setattr__(operation.phase_evidence, "authoritative_gateway_close", None)

    def stale_seal(_):
        pytest.fail("a stale position-level seal must never be read")

    monkeypatch.setattr(
        runtime.ProductionLearningPositionSource,
        "_last_phase_evidence", property(stale_seal), raising=False,
    )
    assert runtime._observed_stopped_gateway_runtime(position, operation, **expected) == {
        "status": "unavailable", "reason": "diagnostic_not_completed"
    }
