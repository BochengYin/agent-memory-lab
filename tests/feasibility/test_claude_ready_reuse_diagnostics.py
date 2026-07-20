from __future__ import annotations

from dataclasses import replace

import pytest

from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_diagnostics import (  # noqa: E501
    CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256,
    CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID,
    ClaudeReadyReuseMaterializationDiagnostic,
    ClaudeReadyReuseMaterializationRuntimeObservation,
    claude_ready_reuse_materialization_diagnostic_content_sha256,
    parse_claude_materialization_runtime_observation,
)

_CREDENTIAL_PAYLOAD = {
    "credential_state_probe_completed": True,
    "credential_file_exists": True,
    "credential_root_closed": True,
    "credential_metadata_valid": True,
    "credential_required_fields_present": True,
    "credential_scope_nonempty": True,
    "credential_scope_contains_user_inference": False,
}


def _observation() -> ClaudeReadyReuseMaterializationRuntimeObservation:
    return parse_claude_materialization_runtime_observation(
        platform_claude_connect_count=1,
        api_anthropic_denied_count=1,
        other_denied_count=0,
        credential_payload=dict(_CREDENTIAL_PAYLOAD),
    )


def test_materialization_diagnostic_contract_is_exact_and_byte_pinned() -> None:
    assert CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID == (
        "claude-ready-reuse-materialization-diagnostic-v1"
    )
    assert CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256 == (
        "754dac296a5501d5b8e8e193b5d325f6bedcb2768b7b98ecb1c2abd72cecf5a9"
    )
    assert claude_ready_reuse_materialization_diagnostic_content_sha256() == (
        CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256
    )


@pytest.mark.parametrize(
    "payload",
    (
        {**_CREDENTIAL_PAYLOAD, "unexpected": False},
        {
            key: value
            for key, value in _CREDENTIAL_PAYLOAD.items()
            if key != "credential_file_exists"
        },
        {**_CREDENTIAL_PAYLOAD, "credential_file_exists": 1},
    ),
)
def test_materialization_diagnostic_parser_rejects_nonexact_boolean_payloads(
    payload: dict[str, object],
) -> None:
    with pytest.raises((TypeError, ValueError)):
        parse_claude_materialization_runtime_observation(
            platform_claude_connect_count=1,
            api_anthropic_denied_count=0,
            other_denied_count=0,
            credential_payload=payload,
        )


def test_uncompleted_probe_cannot_claim_any_credential_fact() -> None:
    payload = dict(_CREDENTIAL_PAYLOAD)
    payload["credential_state_probe_completed"] = False

    with pytest.raises(ValueError):
        parse_claude_materialization_runtime_observation(
            platform_claude_connect_count=0,
            api_anthropic_denied_count=0,
            other_denied_count=0,
            credential_payload=payload,
        )


def test_uncompleted_probe_cannot_be_attached_even_when_all_facts_are_false() -> None:
    observation = ClaudeReadyReuseMaterializationRuntimeObservation(
        platform_claude_connect_count=0,
        api_anthropic_denied_count=0,
        other_denied_count=0,
        credential_state_probe_completed=False,
        credential_file_exists=False,
        credential_root_closed=False,
        credential_metadata_valid=False,
        credential_required_fields_present=False,
        credential_scope_nonempty=False,
        credential_scope_contains_user_inference=False,
    )

    with pytest.raises(ValueError):
        ClaudeReadyReuseMaterializationDiagnostic(
            phase=ProjectOAuthInitialMaterializationPhase.STORE_PREPARE,
            observation=observation,
        )


def test_inference_scope_requires_present_nonempty_scopes() -> None:
    with pytest.raises(ValueError):
        replace(
            _observation(),
            credential_scope_nonempty=False,
            credential_scope_contains_user_inference=True,
        )


def test_nested_diagnostic_rejects_contract_or_phase_drift() -> None:
    diagnostic = ClaudeReadyReuseMaterializationDiagnostic(
        phase=ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS,
        observation=_observation(),
    )

    with pytest.raises(ValueError):
        replace(diagnostic, content_sha256="0" * 64)
    with pytest.raises(TypeError):
        ClaudeReadyReuseMaterializationDiagnostic(  # type: ignore[arg-type]
            phase="provider_refresh_process",
            observation=_observation(),
        )
