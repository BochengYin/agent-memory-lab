from __future__ import annotations

import copy
from pathlib import Path

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
    ProjectOAuthSourceRuntimeConfiguration,
    build_project_oauth_source_runtime_configuration,
    parse_project_oauth_source_runtime_configuration,
    project_oauth_source_runtime_configuration_payload,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
)
from agent_memory_lab.models.experiment import RuntimeContractPin

_HELPER_PATH = Path("/Users/test/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain")
_LOCK_ROOT = Path("/Users/test/.agent-memory-lab/oauth/locks")


def _configuration() -> ProjectOAuthSourceRuntimeConfiguration:
    return build_project_oauth_source_runtime_configuration(
        helper_executable=_HELPER_PATH,
        helper_content_sha256="a" * 64,
        lock_root=_LOCK_ROOT,
    )


def test_project_oauth_source_runtime_configuration_binds_the_complete_source() -> None:
    configuration = _configuration()
    claude = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)
    codex = build_project_oauth_materialization_profile(AgentProvider.CODEX)

    assert configuration.platform == "darwin"
    assert configuration.helper_executable == _HELPER_PATH
    assert configuration.helper_content_sha256 == "a" * 64
    assert configuration.lock_root == _LOCK_ROOT
    assert configuration.keychain_state_contract.contract_id == (
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID
    )
    assert configuration.keychain_state_contract.content_sha256 == (
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256
    )
    assert configuration.keychain_helper_source_contract.contract_id == (
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID
    )
    assert configuration.keychain_helper_source_contract.content_sha256 == (
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256
    )
    assert configuration.document_pipe_contract.contract_id == (
        REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID
    )
    assert configuration.document_pipe_contract.content_sha256 == (
        REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
    )
    assert configuration.materialization_profiles == (
        RuntimeContractPin(
            claude.profile_contract_id,
            claude.profile_content_sha256,
        ),
        RuntimeContractPin(
            codex.profile_contract_id,
            codex.profile_content_sha256,
        ),
    )
    assert configuration.keychain_locations == (
        CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
        CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    )
    assert configuration.formal_run_implicit_enrollment is False
    assert configuration.formal_run_user_interaction is False
    assert configuration.ready_preflight_before_artifact is True
    assert configuration.profile.contract_id == (PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID)


def test_project_oauth_source_runtime_configuration_has_one_canonical_wire_shape() -> None:
    configuration = _configuration()
    payload = project_oauth_source_runtime_configuration_payload(configuration)

    assert set(payload) == {
        "schema_version",
        "profile_contract_id",
        "platform",
        "helper",
        "lock_root",
        "implementation_contracts",
        "materialization_profiles",
        "keychain_locations",
        "formal_run",
        "profile_content_sha256",
    }
    assert payload["helper"] == {
        "absolute_path": str(_HELPER_PATH),
        "content_sha256": "a" * 64,
    }
    assert payload["formal_run"] == {
        "implicit_enrollment": False,
        "ready_preflight_before_artifact": True,
        "user_interaction": False,
    }
    assert parse_project_oauth_source_runtime_configuration(payload) == (configuration)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda payload: payload.update({"helper_binary_path": payload["helper"]["absolute_path"]}),
        lambda payload: payload["helper"].update(
            {"helper_binary_sha256": payload["helper"]["content_sha256"]}
        ),
        lambda payload: payload["formal_run"].update({"official_oauth_user_interaction": False}),
        lambda payload: payload["formal_run"].update({"implicit_enrollment": True}),
        lambda payload: payload.update({"platform": "linux"}),
        lambda payload: payload["materialization_profiles"][0].update({"content_sha256": "f" * 64}),
        lambda payload: payload["keychain_locations"][0].update(
            {"service": "com.vendor.ambient-credential"}
        ),
        lambda payload: payload.update({"profile_content_sha256": "f" * 64}),
    ),
)
def test_project_oauth_source_runtime_parser_rejects_aliases_and_drift(
    mutate,
) -> None:
    payload = copy.deepcopy(project_oauth_source_runtime_configuration_payload(_configuration()))
    mutate(payload)

    with pytest.raises(ValueError):
        parse_project_oauth_source_runtime_configuration(payload)


def test_project_oauth_source_runtime_builder_rejects_unstable_inputs() -> None:
    with pytest.raises(ValueError, match="helper_executable"):
        build_project_oauth_source_runtime_configuration(
            helper_executable=Path("relative/agent-memory-lab-oauth-keychain"),
            helper_content_sha256="a" * 64,
            lock_root=_LOCK_ROOT,
        )
    with pytest.raises(ValueError, match="helper_content_sha256"):
        build_project_oauth_source_runtime_configuration(
            helper_executable=_HELPER_PATH,
            helper_content_sha256="not-a-digest",
            lock_root=_LOCK_ROOT,
        )
    with pytest.raises(ValueError, match="lock_root"):
        build_project_oauth_source_runtime_configuration(
            helper_executable=_HELPER_PATH,
            helper_content_sha256="a" * 64,
            lock_root=Path("relative/locks"),
        )
