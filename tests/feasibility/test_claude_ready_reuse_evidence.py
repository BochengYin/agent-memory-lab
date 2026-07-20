from __future__ import annotations

import copy

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
)
from tests.feasibility import test_claude_oauth_execution as legacy_fixtures


def _passing_evidence():
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
        CLAUDE_READY_REUSE_ATTEMPT_IDS,
        CLAUDE_READY_REUSE_CODING_TASK_ID,
        CLAUDE_READY_REUSE_GATEWAY_IDENTITY_ID,
        ClaudeProductionToolIsolationEvidence,
        ClaudeReadyReuseEvidence,
        ClaudeReadyReuseProviderRouteEvidence,
    )
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.project_source import (
        ProjectOAuthAttemptWritebackEvidence,
        build_project_oauth_lifecycle_evidence,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
        execute_claude_oauth_refresh_check,
    )

    clock = legacy_fixtures._Clock()
    legacy = execute_claude_oauth_refresh_check(
        legacy_fixtures._plan(legacy_fixtures._confirmed_gates()),
        legacy_fixtures._Capabilities(clock),
        clock=clock,
    )
    profile = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)
    lifecycle = build_project_oauth_lifecycle_evidence(
        provider=AgentProvider.CLAUDE_CODE,
        source_runtime_profile_contract_id=(PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID),
        source_runtime_profile_content_sha256="1" * 64,
        materialization_profile_contract_id=profile.profile_contract_id,
        materialization_profile_content_sha256=(profile.profile_content_sha256),
        coding_task_id=CLAUDE_READY_REUSE_CODING_TASK_ID,
        gateway_identity_id=CLAUDE_READY_REUSE_GATEWAY_IDENTITY_ID,
        registration_context_sha256="2" * 64,
        readiness_generation=7,
        initial_writeback_generation=8,
        initial_writeback_registered_value_count=3,
        attempt_writebacks=(
            ProjectOAuthAttemptWritebackEvidence(
                attempt_id=CLAUDE_READY_REUSE_ATTEMPT_IDS[0],
                registration_context_sha256="2" * 64,
                registered_value_count=3,
                generation=9,
            ),
            ProjectOAuthAttemptWritebackEvidence(
                attempt_id=CLAUDE_READY_REUSE_ATTEMPT_IDS[1],
                registration_context_sha256="2" * 64,
                registered_value_count=3,
                generation=10,
            ),
        ),
        release_generation=10,
    )
    return ClaudeReadyReuseEvidence(
        provider=legacy.provider,
        project_oauth_lifecycle=lifecycle,
        production_tool_isolation=ClaudeProductionToolIsolationEvidence(
            raw_tool_mask_mount_exact=True,
            agent_identity_exact=True,
            raw_tool_root_mount_present=True,
            raw_tool_root_owned_by_root=True,
            raw_tool_root_mode_0700=True,
            raw_tool_root_list_denied=True,
            raw_tool_read_denied=True,
            public_client_executable=True,
            mediator_socket_absent=True,
            public_client_denied_without_mediator=True,
        ),
        credential_store_initialized=legacy.credential_store_initialized,
        credential_capture_phases=legacy.credential_capture_phases,
        initial_credential_state=legacy.initial_credential_state,
        attempts=legacy.attempts,
        agent_phase_clocks=legacy.agent_phase_clocks,
        attempt_closes=legacy.attempt_closes,
        credential_refresh=legacy.credential_refresh,
        credential_confinement=legacy.credential_confinement,
        provider_routes=ClaudeReadyReuseProviderRouteEvidence(
            provider=legacy.provider,
            model_route_observed_for_attempts=(True, True),
            oauth_refresh_route_observed=True,
            direct_model_route_denied=True,
            direct_oauth_route_denied=True,
            general_network_denied=True,
        ),
        output_inspection=type(legacy.output_inspection)(
            scanner_initialized=True,
            inspections=tuple(
                item
                for item in legacy.output_inspection.inspections
                if item.surface.value != "subscription_bootstrap"
            ),
        ),
        cleanup=legacy.cleanup,
        environment_close_clock=legacy.environment_close_clock,
    )


def test_claude_v5_ready_reuse_payload_has_no_interactive_login_claims() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
        parse_passing_oauth_feasibility_evidence_payload,
    )
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
        claude_ready_reuse_evidence_payload,
        parse_claude_ready_reuse_evidence_payload,
    )

    evidence = _passing_evidence()
    payload = claude_ready_reuse_evidence_payload(evidence)

    assert "subscription_login" not in payload
    assert "subscription_login_route_observed" not in payload["provider_routes"]
    assert payload["production_tool_isolation"] == {
        "raw_tool_mask_mount_exact": True,
        "agent_identity_exact": True,
        "raw_tool_root_mount_present": True,
        "raw_tool_root_owned_by_root": True,
        "raw_tool_root_mode_0700": True,
        "raw_tool_root_list_denied": True,
        "raw_tool_read_denied": True,
        "public_client_executable": True,
        "mediator_socket_absent": True,
        "public_client_denied_without_mediator": True,
    }
    assert [item["surface"] for item in payload["output_inspection"]["inspections"]] == [
        "attempt_1",
        "attempt_2",
        "terminal_control",
    ]
    assert payload["project_oauth_lifecycle"]["coding_task_id"] == (
        "oauth-claude-code-refresh-feasibility"
    )
    assert [
        item["attempt_id"] for item in payload["project_oauth_lifecycle"]["attempt_writebacks"]
    ] == [
        "oauth-claude-code-refresh-attempt-1",
        "oauth-claude-code-refresh-attempt-2",
    ]
    assert parse_claude_ready_reuse_evidence_payload(payload) == evidence
    assert (
        parse_passing_oauth_feasibility_evidence_payload(
            payload,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )
        == evidence
    )


def test_current_dispatcher_rejects_historical_claude_v4_evidence() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
        claude_oauth_refresh_evidence_payload,
        parse_passing_oauth_feasibility_evidence_payload,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
        execute_claude_oauth_refresh_check,
    )

    clock = legacy_fixtures._Clock()
    historical = execute_claude_oauth_refresh_check(
        legacy_fixtures._plan(legacy_fixtures._confirmed_gates()),
        legacy_fixtures._Capabilities(clock),
        clock=clock,
    )

    with pytest.raises(ValueError, match="Claude READY reuse evidence"):
        parse_passing_oauth_feasibility_evidence_payload(
            claude_oauth_refresh_evidence_payload(historical),
            expected_provider=AgentProvider.CLAUDE_CODE,
        )


def test_claude_v5_lifecycle_rejects_h2_or_nonsequential_writebacks() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
        claude_ready_reuse_evidence_payload,
        parse_claude_ready_reuse_evidence_payload,
    )

    payload = claude_ready_reuse_evidence_payload(_passing_evidence())
    mutated = copy.deepcopy(payload)
    mutated["project_oauth_lifecycle"]["attempt_writebacks"][0][
        "attempt_id"
    ] = "h2-claude-cli-resume-attempt"
    with pytest.raises(ValueError, match="Claude READY reuse evidence"):
        parse_claude_ready_reuse_evidence_payload(mutated)

    mutated = copy.deepcopy(payload)
    mutated["project_oauth_lifecycle"]["attempt_writebacks"][1]["generation"] += 1
    with pytest.raises(ValueError, match="Claude READY reuse evidence"):
        parse_claude_ready_reuse_evidence_payload(mutated)


def test_claude_v5_preserves_independent_agent_and_close_deadlines() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
        claude_ready_reuse_evidence_payload,
        parse_claude_ready_reuse_evidence_payload,
    )

    payload = claude_ready_reuse_evidence_payload(_passing_evidence())
    assert [item["timeout_seconds"] for item in payload["agent_phase_clocks"]] == [7200, 7200]
    assert [item["close_timeout_seconds"] for item in payload["attempt_closes"]] == [30, 30]

    payload["attempt_closes"][0]["close_started_monotonic"] = payload["agent_phase_clocks"][0][
        "started_monotonic"
    ]
    payload["attempt_closes"][0]["close_deadline_monotonic"] = (
        payload["attempt_closes"][0]["close_started_monotonic"] + 30
    )
    payload["attempt_closes"][0]["close_ended_monotonic"] = (
        payload["attempt_closes"][0]["close_started_monotonic"] + 1
    )
    with pytest.raises(ValueError, match="Claude READY reuse evidence"):
        parse_claude_ready_reuse_evidence_payload(payload)
