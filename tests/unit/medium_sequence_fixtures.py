"""Typed synthetic 300/20-per-60 policy evidence; no gateway/process runs."""
from dataclasses import replace
import json
from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy
from agent_memory_lab.models.execution import AgentPhaseUsageEvidence
from tests.unit.test_authoritative_gateway_evidence import _policy_evidence, _canonical, _sha256

def sequence_policy_phase(phase, *, cap=300, rate=20, window=60, count=None, concurrency=4):
    close = phase.authoritative_gateway_close
    count = close.model_request_count if count is None else count
    old = AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
    policy = replace(old, model=replace(old.model, max_provider_requests_per_attempt=cap,
        max_concurrent_provider_requests=concurrency, rate=replace(old.model.rate,
            max_provider_requests=rate, window_seconds=window)))
    evidence = _policy_evidence(policy, model_request_count=count)
    evidence_raw = evidence.canonical_bytes(policy=policy).decode()
    observation = json.loads(close.model_runtime_observation_canonical_json)
    for key in ('inference_request_count', 'request_envelope_observed_count'):
        observation[key] = count
    observation['local_catalog_fallback_request_counts_before_inference_request'] = [0] * count
    raw = _canonical(observation)
    close = replace(close, model_request_count=count, model_usage_event_count=count,
        attempt_gateway_policy_canonical_json=policy.canonical_bytes.decode(),
        attempt_gateway_policy_content_sha256=policy.canonical_sha256,
        gateway_policy_evidence_canonical_json=evidence_raw,
        gateway_policy_evidence_content_sha256=_sha256(evidence_raw),
        model_runtime_observation_canonical_json=raw,
        model_runtime_observation_content_sha256=_sha256(raw))
    usage = replace(phase.model_usage, model_request_count=count)
    changes = dict(authoritative_gateway_close=close, model_usage=usage)
    if count > 20:
        # Fifteen 60s windows fit the one900 parent; this fixture does not
        # claim the requests occurred in the former 40s timeline.
        rows = phase.process_transcript
        if len(rows) == 2:
            changes['process_transcript'] = (replace(rows[0], ended_monotonic=1830.0),
                replace(rows[1], started_monotonic=1831.0, ended_monotonic=1888.0))
        changes.update(agent_ended_monotonic=1890.0, close_started_monotonic=1890.0,
            close_deadline_monotonic=1920.0, close_ended_monotonic=1891.0)
    return replace(phase, **changes)
