from __future__ import annotations

import copy
import hashlib
import json

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.oauth_feasibility_live_evidence.project_source import (
    ProjectOAuthAttemptWritebackEvidence,
    build_project_oauth_lifecycle_evidence,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
)
from tests.feasibility.test_codex_declared_gateway_terminal_validation import (
    _passing_evidence as _passing_legacy_evidence,
)


def _passing_evidence():
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
        CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
        CODEX_READY_REUSE_ATTEMPT_IDS,
        CODEX_READY_REUSE_CODING_TASK_ID,
        CODEX_READY_REUSE_GATEWAY_IDENTITY_ID,
        CodexReadyReuseEvidence,
    )

    legacy = _passing_legacy_evidence()
    profile = build_project_oauth_materialization_profile(AgentProvider.CODEX)
    lifecycle = build_project_oauth_lifecycle_evidence(
        provider=AgentProvider.CODEX,
        source_runtime_profile_contract_id=(PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID),
        source_runtime_profile_content_sha256="1" * 64,
        materialization_profile_contract_id=profile.profile_contract_id,
        materialization_profile_content_sha256=(profile.profile_content_sha256),
        coding_task_id=CODEX_READY_REUSE_CODING_TASK_ID,
        gateway_identity_id=CODEX_READY_REUSE_GATEWAY_IDENTITY_ID,
        registration_context_sha256="2" * 64,
        readiness_generation=7,
        initial_writeback_generation=8,
        initial_writeback_registered_value_count=3,
        attempt_writebacks=(
            ProjectOAuthAttemptWritebackEvidence(
                attempt_id=CODEX_READY_REUSE_ATTEMPT_IDS[0],
                registration_context_sha256="2" * 64,
                registered_value_count=3,
                generation=9,
            ),
            ProjectOAuthAttemptWritebackEvidence(
                attempt_id=CODEX_READY_REUSE_ATTEMPT_IDS[1],
                registration_context_sha256="2" * 64,
                registered_value_count=3,
                generation=10,
            ),
        ),
        release_generation=10,
    )
    return CodexReadyReuseEvidence(
        check=legacy.check,
        status=legacy.status,
        docker_client_sha256=legacy.docker_client_sha256,
        production_agent_image_content_id=(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
        raw_tools_masked=True,
        public_aiwiki_client_without_mediator_denied=True,
        user_interaction_capability_present=False,
        project_oauth_lifecycle=lifecycle,
        attempts_completed=legacy.attempts_completed,
        logical_session_stable=legacy.logical_session_stable,
        provider_thread_resumed=legacy.provider_thread_resumed,
        forced_refresh_requested=legacy.forced_refresh_requested,
        refresh_observed=legacy.refresh_observed,
        credential_store_changed_by_harness_before_attempt_two=(
            legacy.credential_store_changed_by_harness_before_attempt_two
        ),
        credential_store_changed_by_provider_during_attempt_two=(
            legacy.credential_store_changed_by_provider_during_attempt_two
        ),
        forced_expiry_marker_observed=(legacy.forced_expiry_marker_observed),
        forced_expiry_marker_cleared_by_provider=(legacy.forced_expiry_marker_cleared_by_provider),
        credential_change_confined_to_tmpfs_store=(
            legacy.credential_change_confined_to_tmpfs_store
        ),
        host_credential_source_absent=legacy.host_credential_source_absent,
        direct_model_route_denied=legacy.direct_model_route_denied,
        direct_auth_route_denied=legacy.direct_auth_route_denied,
        general_network_denied=legacy.general_network_denied,
        dns_external_resolution_denied=(legacy.dns_external_resolution_denied),
        controlled_dns_evidence=legacy.controlled_dns_evidence,
        undeclared_device_writes_denied=(legacy.undeclared_device_writes_denied),
        secret_output_inspection_completed=(legacy.secret_output_inspection_completed),
        secret_exposure_detected=legacy.secret_exposure_detected,
        atomic_gateway_attempt_pairs=legacy.atomic_gateway_attempt_pairs,
        model_gateway_attempts=legacy.model_gateway_attempts,
        oauth_gateway_attempts=legacy.oauth_gateway_attempts,
        model_wrong_path_denied_for_attempts=(legacy.model_wrong_path_denied_for_attempts),
        model_wrong_method_denied_for_attempts=(legacy.model_wrong_method_denied_for_attempts),
        oauth_wrong_authority_denied_for_attempts=(
            legacy.oauth_wrong_authority_denied_for_attempts
        ),
        container_removed=legacy.container_removed,
        gateways_removed=legacy.gateways_removed,
        usage_source_removed=legacy.usage_source_removed,
        networks_removed=legacy.networks_removed,
        agent_process_active_counts_at_seal=(legacy.agent_process_active_counts_at_seal),
        agent_deadline_seconds=legacy.agent_deadline_seconds,
        close_deadline_seconds=legacy.close_deadline_seconds,
        environment_close_timeout_seconds=(legacy.environment_close_timeout_seconds),
        attempt_agent_phase_clock_evidence=(legacy.attempt_agent_phase_clock_evidence),
        attempt_close_evidence=legacy.attempt_close_evidence,
        environment_close_clock_evidence=(legacy.environment_close_clock_evidence),
    )


def test_codex_v3_ready_reuse_payload_omits_every_interactive_login_claim() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
        parse_passing_oauth_feasibility_evidence_payload,
    )
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
        codex_ready_reuse_evidence_payload,
        parse_codex_ready_reuse_evidence_payload,
    )

    evidence = _passing_evidence()
    payload = codex_ready_reuse_evidence_payload(evidence)
    serialized = json.dumps(payload, sort_keys=True)

    assert "device_bootstrap" not in serialized
    assert "subscription_login" not in serialized
    assert "browser" not in serialized
    assert "user_interaction_completed" not in serialized
    assert payload["user_interaction_capability_present"] is False
    assert payload["raw_tools_masked"] is True
    assert payload["public_aiwiki_client_without_mediator_denied"] is True
    assert payload["production_agent_image_content_id"] == (
        "sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
    )
    assert parse_codex_ready_reuse_evidence_payload(payload) == evidence
    assert (
        parse_passing_oauth_feasibility_evidence_payload(
            payload,
            expected_provider=AgentProvider.CODEX,
        )
        == evidence
    )


def test_current_dispatcher_rejects_historical_codex_v2_evidence() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
        codex_declared_gateway_evidence_payload,
        parse_passing_oauth_feasibility_evidence_payload,
    )

    with pytest.raises(ValueError, match="Codex READY reuse evidence"):
        parse_passing_oauth_feasibility_evidence_payload(
            codex_declared_gateway_evidence_payload(_passing_legacy_evidence()),
            expected_provider=AgentProvider.CODEX,
        )


def test_codex_v3_rejects_rehashed_wrong_task_or_attempt_identity() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
        codex_ready_reuse_evidence_payload,
        parse_codex_ready_reuse_evidence_payload,
    )

    payload = codex_ready_reuse_evidence_payload(_passing_evidence())
    for path, value in (
        (("coding_task_id",), "h2-codex-hook-probe"),
        (
            ("attempt_writebacks", 1, "attempt_id"),
            "h2-codex-long-lived-process-attempt",
        ),
    ):
        mutated = copy.deepcopy(payload)
        lifecycle = mutated["project_oauth_lifecycle"]
        target = lifecycle
        for item in path[:-1]:
            target = target[item]
        target[path[-1]] = value
        lifecycle["canonical_evidence_sha256"] = hashlib.sha256(
            json.dumps(
                {
                    key: item
                    for key, item in lifecycle.items()
                    if key != "canonical_evidence_sha256"
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

        with pytest.raises(ValueError, match="Codex READY reuse evidence"):
            parse_codex_ready_reuse_evidence_payload(mutated)


@pytest.mark.parametrize(
    "field,value",
    (
        ("raw_tools_masked", False),
        ("public_aiwiki_client_without_mediator_denied", False),
        ("user_interaction_capability_present", True),
    ),
)
def test_codex_v3_rejects_unsafe_production_agent_isolation(
    field: str,
    value: bool,
) -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
        codex_ready_reuse_evidence_payload,
        parse_codex_ready_reuse_evidence_payload,
    )

    payload = codex_ready_reuse_evidence_payload(_passing_evidence())
    payload[field] = value

    with pytest.raises(ValueError, match="Codex READY reuse evidence"):
        parse_codex_ready_reuse_evidence_payload(payload)


def test_codex_v3_keeps_agent_and_close_deadlines_independent() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
        codex_ready_reuse_evidence_payload,
        parse_codex_ready_reuse_evidence_payload,
    )

    payload = codex_ready_reuse_evidence_payload(_passing_evidence())

    assert payload["agent_deadline_seconds"] == 7200
    assert payload["close_deadline_seconds"] == 30
    assert [item["grant_transitions"] for item in payload["atomic_gateway_attempt_pairs"]] == [
        ["ACTIVE", "REVOKING", "REVOKED"]
    ] * 2

    payload["attempt_close_evidence"][0]["close_started_monotonic"] = payload[
        "attempt_agent_phase_clock_evidence"
    ][0]["started_monotonic"]
    with pytest.raises(ValueError, match="Codex READY reuse evidence"):
        parse_codex_ready_reuse_evidence_payload(payload)
