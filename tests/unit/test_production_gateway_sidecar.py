from __future__ import annotations

import hashlib
from pathlib import PurePosixPath

from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE,
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
    build_production_gateway_sidecar_program,
)


def test_production_sidecar_is_one_bounded_digest_bound_program() -> None:
    encoded = PRODUCTION_GATEWAY_SIDECAR_SOURCE.encode("utf-8")

    assert 0 < len(encoded) <= 1024 * 1024
    assert hashlib.sha256(encoded).hexdigest() == PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    assert "tools/feasibility" not in PRODUCTION_GATEWAY_SIDECAR_SOURCE
    assert "tools.feasibility" not in PRODUCTION_GATEWAY_SIDECAR_SOURCE
    assert "console.log" not in PRODUCTION_GATEWAY_SIDECAR_SOURCE
    assert "console.error" not in PRODUCTION_GATEWAY_SIDECAR_SOURCE

    program = build_production_gateway_sidecar_program(
        node_executable=PurePosixPath("/usr/local/bin/node")
    )
    assert program.server_source == PRODUCTION_GATEWAY_SIDECAR_SOURCE
    assert program.server_source_sha256 == PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    assert program.node_executable == PurePosixPath("/usr/local/bin/node")


def test_source_contains_the_exact_three_surface_bindings_and_bounded_control_input() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE

    assert "modelServer.listen(modelPort, '0.0.0.0')" in source
    assert "oauthServer.listen(oauthPort, '0.0.0.0')" in source
    assert "controlServer.listen(controlPort, controlBindHost)" in source
    assert "controlBindHost !== '127.0.0.1'" in source
    assert "MAX_CONTROL_BYTES = 64 * 1024" in source
    assert "raw !== canonicalJson(payload)" in source


def test_progress_history_capacity_is_separate_from_bounded_control_pages() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE

    assert "MAX_PROGRESS_EVENTS_PER_PAGE = 256" in source
    assert "MAX_PROGRESS_BUFFER_EVENTS = 4096" in source
    assert "segment.progressEvents.length >= MAX_PROGRESS_BUFFER_EVENTS" in source
    assert ".slice(0, MAX_PROGRESS_EVENTS_PER_PAGE)" in source
    assert "function progressHistoryCapacityIsSufficient" in source
    assert "eventBound <= MAX_PROGRESS_BUFFER_EVENTS" in source


def test_source_orders_revoke_before_cancellation_drain_and_seal() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE
    revoke = source.index("function beginAttemptRevoke")
    cancel = source.index("function cancelAttemptInflight")
    drain = source.index("function attemptDrainResponse")
    seal = source.index("function sealAttemptUsage")

    assert revoke < cancel < drain < seal
    revoke_body = source[revoke:cancel]
    assert "attemptState = 'revoking'" in revoke_body
    assert "destroy" not in revoke_body


def test_source_has_known_request_usage_ownership_and_discards_unknown_late_usage() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE

    assert "record.segment" in source
    assert "record.segment !== currentAttemptSegment" in source
    assert "usageAttributionPoisoned = true" in source
    assert "usageAttributionPoisoned || unknownLateUsageEventCount !== 0" in source
    assert "unknown_late_usage_event_count: 0" in source
    assert "'attempt_activation'" in source
    assert "'bootstrap_activation'" in source
    assert "response.completed" in source
    assert "message_start" in source
    assert "message_delta" in source
    assert "message_stop" in source


def test_model_envelope_is_bounded_and_validated_before_any_provider_write() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE

    assert "MAX_MODEL_REQUEST_OBSERVATION_BYTES = 1024 * 1024" in source
    assert "function validateModelRequestEnvelope" in source
    assert "modelObservationPoisoned" in source
    assert "requestObservationBuffer.fill(0)" in source
    assert "provider_payload_base64" not in source
    validate = source.index("validateModelRequestEnvelope")
    provider_request = source.index("https.request", validate)
    assert validate < provider_request


def test_response_model_observation_is_bounded_and_poisoned_on_drift() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE

    assert "response_model_observed_count" in source
    assert "request_envelope_observed_count" in source
    assert "resolution_source" in source
    assert "message.model" in source
    assert "MAX_USAGE_LINE_BYTES = 4 * 1024 * 1024" in source
    assert "MAX_MODEL_RESPONSE_EVENT_BYTES = 4 * 1024 * 1024" in source
    assert "model_runtime_observation" in source


def test_limit_enforced_requires_reaching_the_exact_declared_limit() -> None:
    source = PRODUCTION_GATEWAY_SIDECAR_SOURCE

    assert "deniedCount > 0 && observed !== limit" in source
    assert "ledger.providerRequestCount + ledger.pendingRequestCount >=" in source
    assert "ledger.activeRequestCount + ledger.pendingRequestCount >=" in source
    assert "ledger.rateWindowCount + ledger.pendingRequestCount >=" in source
