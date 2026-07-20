from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider, CredentialBootstrapMethod
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT,
    CLAUDE_SUBSCRIPTION_SCOPES,
    CODEX_CREDENTIAL_DOCUMENT_CONTRACT,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
)
from agent_memory_lab.implementations.authentication import (
    project_oauth_materialization as profile_module,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    ProjectOAuthPayloadKind,
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
)


def test_claude_project_oauth_materialization_profile_is_exact() -> None:
    profile = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)

    assert profile.provider is AgentProvider.CLAUDE_CODE
    assert profile.profile_contract_id == "claude-code-project-oauth-source-v1"
    assert profile.profile_content_sha256 == (
        "7c247bf12eb9021b188c3ec5688e4c8e55b4e08d89a4dd9703634f3b668e8d38"
    )
    assert profile.bootstrap_method is CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
    assert profile.requested_scopes == CLAUDE_SUBSCRIPTION_SCOPES
    assert profile.container_credential_root == PurePosixPath("/credential-store/.claude")
    assert profile.credential_file_path == PurePosixPath(
        "/credential-store/.claude/.credentials.json"
    )
    assert profile.payload_kind is ProjectOAuthPayloadKind.CLAUDE_REFRESH_TOKEN_AND_GRANTED_SCOPES
    assert profile.credential_document_contract == CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT
    assert profile.keychain_location == CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
    _assert_shared_project_source_contract(profile)


def test_codex_project_oauth_materialization_profile_is_exact() -> None:
    profile = build_project_oauth_materialization_profile(AgentProvider.CODEX)

    assert profile.provider is AgentProvider.CODEX
    assert profile.profile_contract_id == "codex-project-oauth-source-v1"
    assert profile.profile_content_sha256 == (
        "07a7fe4c5c6f438a4cb19de1b8198320c9aab9b7cb5cafbb341d6b25b14255ae"
    )
    assert profile.bootstrap_method is CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
    assert profile.requested_scopes == ("openid", "profile")
    assert profile.container_credential_root == PurePosixPath("/credential-store/.codex")
    assert profile.credential_file_path == PurePosixPath("/credential-store/.codex/auth.json")
    assert profile.payload_kind is ProjectOAuthPayloadKind.CODEX_BYTE_EXACT_STRICT_AUTH_JSON
    assert profile.credential_document_contract == CODEX_CREDENTIAL_DOCUMENT_CONTRACT
    assert profile.keychain_location == CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION
    _assert_shared_project_source_contract(profile)


def test_project_oauth_materialization_profiles_are_frozen_deterministic_and_repr_safe() -> None:
    first = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)
    second = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)

    assert first == second
    assert hash(first) == hash(second)
    assert "synthetic-access-token" not in repr(first)
    assert "synthetic-refresh-token" not in repr(first)
    for forbidden_name in (
        "helper_binary_path",
        "helper_binary_sha256",
        "raw_credential",
        "user_interaction",
        "vendor_credential_source",
    ):
        assert not hasattr(first, forbidden_name)

    with pytest.raises(FrozenInstanceError):
        first.profile_contract_id = "mutated"  # type: ignore[misc]


def test_profile_hash_is_sensitive_to_a_bound_contract_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = build_project_oauth_materialization_profile(AgentProvider.CODEX)

    monkeypatch.setattr(
        profile_module,
        "REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256",
        "f" * 64,
    )
    changed = build_project_oauth_materialization_profile(AgentProvider.CODEX)

    assert changed.document_pipe_contract_sha256 == "f" * 64
    assert changed.profile_content_sha256 != original.profile_content_sha256


def test_profile_builder_rejects_values_outside_the_two_provider_contract() -> None:
    with pytest.raises(ValueError, match="provider must be an AgentProvider"):
        build_project_oauth_materialization_profile("codex")  # type: ignore[arg-type]


def _assert_shared_project_source_contract(profile: object) -> None:
    assert profile.ambient_provider_credential_source_read is False
    assert profile.project_credential_source_read is True
    assert profile.host_credential_source_mounted is False
    assert profile.project_credential_source_persisted is True
    assert profile.raw_credential_values_persisted_in_run_artifacts is False
    assert profile.keychain_state_contract_id == PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID
    assert profile.keychain_state_contract_sha256 == PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256
    assert (
        profile.keychain_helper_source_contract_id
        == PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID
    )
    assert (
        profile.keychain_helper_source_contract_sha256
        == PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256
    )
    assert profile.document_pipe_contract_id == REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID
    assert profile.document_pipe_contract_sha256 == REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
