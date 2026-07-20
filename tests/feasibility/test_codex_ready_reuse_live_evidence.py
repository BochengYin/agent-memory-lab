from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
    CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.project_source import (
    build_project_oauth_lifecycle_evidence,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tests.feasibility.test_codex_ready_reuse_evidence import (
    _passing_evidence,
)
from tools.production_runtime_image.constants import TARGET_PLATFORM
from tools.production_runtime_lock.oauth_binding import (
    build_oauth_feasibility_runtime_binding,
)


def _source_runtime(*, helper_sha256: str = "a" * 64):
    return build_project_oauth_source_runtime_configuration(
        helper_executable=Path(
            "/Users/test/.agent-memory-lab/oauth/bin/agent-memory-lab-oauth-keychain"
        ),
        helper_content_sha256=helper_sha256,
        lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
    )


def _runtime_binding(
    source=None,
    *,
    agent_image_content_id: str = CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
):
    selected = _source_runtime() if source is None else source
    return build_oauth_feasibility_runtime_binding(
        provider=AgentProvider.CODEX,
        harness_source_sha256="b" * 64,
        agent_image_content_id=agent_image_content_id,
        platform=TARGET_PLATFORM,
        cli_versions=(
            ContainerCliVersion(
                cli_id="codex",
                version="codex-cli 0.144.1",
                executable_path=PurePosixPath("/usr/local/bin/codex"),
            ),
        ),
        project_oauth_source=selected,
    )


def _bound_evidence(source=None):
    selected = _source_runtime() if source is None else source
    evidence = _passing_evidence()
    lifecycle = evidence.project_oauth_lifecycle
    return replace(
        evidence,
        project_oauth_lifecycle=build_project_oauth_lifecycle_evidence(
            provider=lifecycle.provider,
            source_runtime_profile_contract_id=selected.profile.contract_id,
            source_runtime_profile_content_sha256=(selected.profile.content_sha256),
            materialization_profile_contract_id=(lifecycle.materialization_profile_contract_id),
            materialization_profile_content_sha256=(
                lifecycle.materialization_profile_content_sha256
            ),
            coding_task_id=lifecycle.coding_task_id,
            gateway_identity_id=lifecycle.gateway_identity_id,
            registration_context_sha256=(lifecycle.registration_context_sha256),
            readiness_generation=lifecycle.readiness_generation,
            initial_writeback_generation=(lifecycle.initial_writeback_generation),
            initial_writeback_registered_value_count=(
                lifecycle.initial_writeback_registered_value_count
            ),
            attempt_writebacks=lifecycle.attempt_writebacks,
            release_generation=lifecycle.release_generation,
        ),
    )


def test_codex_v3_ready_live_result_binds_source_and_production_agent_image() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
        CodexReadyReuseLiveResult,
        parse_codex_ready_reuse_live_result,
        serialize_codex_ready_reuse_live_result,
    )

    source = _source_runtime()
    evidence = _bound_evidence(source)
    binding = _runtime_binding(source)

    serialized = serialize_codex_ready_reuse_live_result(
        evidence,
        runtime_binding=binding,
    )

    payload = json.loads(serialized)
    assert payload["schema_version"] == ("agent-memory-lab.codex-declared-gateways-refresh-live/v3")
    assert payload["runtime_binding"]["agent_image_content_id"] == (
        CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID
    )
    assert payload["runtime_binding"]["project_oauth_source"]["helper"] == {
        "absolute_path": str(source.helper_executable),
        "content_sha256": source.helper_content_sha256,
    }
    assert "device_bootstrap_output_inspection_completed" not in (payload["evidence"])
    assert parse_codex_ready_reuse_live_result(serialized) == (
        CodexReadyReuseLiveResult(
            evidence=evidence,
            runtime_binding=binding,
        )
    )


def test_codex_v3_ready_live_result_rejects_source_profile_mismatch() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
        serialize_codex_ready_reuse_live_result,
    )

    with pytest.raises(ValueError, match="Codex READY reuse live result"):
        serialize_codex_ready_reuse_live_result(
            _bound_evidence(_source_runtime(helper_sha256="d" * 64)),
            runtime_binding=_runtime_binding(_source_runtime()),
        )


def test_codex_v3_ready_live_result_rejects_nonproduction_agent_image() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
        serialize_codex_ready_reuse_live_result,
    )

    with pytest.raises(ValueError, match="Codex READY reuse live result"):
        serialize_codex_ready_reuse_live_result(
            _bound_evidence(),
            runtime_binding=_runtime_binding(
                agent_image_content_id="sha256:" + "c" * 64,
            ),
        )
