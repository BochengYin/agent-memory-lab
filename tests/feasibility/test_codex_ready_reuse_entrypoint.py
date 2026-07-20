from __future__ import annotations

import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStoreFailed,
    ProjectOAuthReadinessReceipt,
)


def _arguments(module) -> list[str]:
    return [
        module.LIVE_ACKNOWLEDGEMENT,
        module.PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT,
        "/Users/test/.agent-memory-lab/oauth/bin/agent-memory-lab-oauth-keychain",
        module.PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT,
        "a" * 64,
        module.PROJECT_OAUTH_LOCK_ROOT_ARGUMENT,
        "/Users/test/.agent-memory-lab/oauth/locks",
    ]


def _readiness() -> ProjectOAuthReadinessReceipt:
    return ProjectOAuthReadinessReceipt(
        provider=AgentProvider.CODEX,
        location=CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
        state=ProjectOAuthKeychainState.READY,
        generation=3,
        ready=True,
    )


def test_v3_entrypoint_requires_ready_before_docker_or_artifacts(
    monkeypatch,
    capsys,
) -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse,
    )

    events: list[str] = []

    class _Store:
        def require_ready(self, provider):
            assert provider is AgentProvider.CODEX
            events.append("ready_preflight")
            return _readiness()

    monkeypatch.setattr(
        ready_reuse,
        "_build_project_store",
        lambda _source: _Store(),
    )

    def docker_lookup(_name):
        events.append("docker_lookup")
        return None

    monkeypatch.setattr(ready_reuse.shutil, "which", docker_lookup)

    assert ready_reuse.main(_arguments(ready_reuse)) == 2

    assert events == ["ready_preflight", "docker_lookup"]
    assert json.loads(capsys.readouterr().out)["gate"] == "docker_cli_missing"


def test_v3_entrypoint_not_enrolled_blocks_before_docker(
    monkeypatch,
    capsys,
) -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse,
    )

    class _Store:
        def require_ready(self, _provider):
            raise ProjectOAuthKeychainStoreFailed("credential_not_enrolled")

    monkeypatch.setattr(
        ready_reuse,
        "_build_project_store",
        lambda _source: _Store(),
    )
    monkeypatch.setattr(
        ready_reuse.shutil,
        "which",
        lambda _name: (_ for _ in ()).throw(
            AssertionError("Docker must not be probed before READY")
        ),
    )

    assert ready_reuse.main(_arguments(ready_reuse)) == 2

    assert json.loads(capsys.readouterr().out) == {
        "schema_version": ("agent-memory-lab.codex-declared-gateways-refresh-live/v3"),
        "check": "container_execution_codex_declared_gateways_refresh",
        "status": "blocked",
        "gate": "project_oauth_credential_not_ready",
    }


def test_v3_entrypoint_uncertain_blocks_before_docker(
    monkeypatch,
    capsys,
) -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse,
    )

    class _Store:
        def require_ready(self, _provider):
            raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain")

    monkeypatch.setattr(
        ready_reuse,
        "_build_project_store",
        lambda _source: _Store(),
    )
    monkeypatch.setattr(
        ready_reuse.shutil,
        "which",
        lambda _name: (_ for _ in ()).throw(
            AssertionError("Docker must not be probed before READY")
        ),
    )

    assert ready_reuse.main(_arguments(ready_reuse)) == 2

    assert json.loads(capsys.readouterr().out)["gate"] == (
        "project_oauth_credential_state_uncertain"
    )


def test_v3_entrypoint_has_no_login_browser_or_device_authorization_surface() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse,
    )

    source = inspect.getsource(ready_reuse)

    assert "device_authorization" not in source
    assert "device_auth" not in source
    assert "open_official_browser" not in source
    assert "subprocess.run" not in source
    assert "system_oauth_interaction" not in source


def test_v3_argument_parser_binds_exact_helper_hash_and_lock_root() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse,
    )

    source = ready_reuse.parse_live_arguments(_arguments(ready_reuse))

    assert source.helper_executable == Path(_arguments(ready_reuse)[2])
    assert source.helper_content_sha256 == "a" * 64
    assert source.lock_root == Path(_arguments(ready_reuse)[6])


def test_v3_entrypoint_rejects_any_extra_argument_before_state_access(
    monkeypatch,
    capsys,
) -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse,
    )

    monkeypatch.setattr(
        ready_reuse,
        "_build_project_store",
        lambda _source: (_ for _ in ()).throw(
            AssertionError("malformed arguments must not access state")
        ),
    )

    assert ready_reuse.main([*_arguments(ready_reuse), "--extra"]) == 2
    assert json.loads(capsys.readouterr().out)["gate"] == (
        "exact_live_acknowledgement_and_project_oauth_source_required"
    )


def test_v3_runtime_binds_production_image_and_acquires_after_tool_isolation(
    monkeypatch,
) -> None:
    from tests.feasibility.test_codex_ready_reuse_evidence import (
        _passing_evidence,
    )
    from tests.feasibility.test_codex_ready_reuse_live_evidence import (
        _runtime_binding,
        _source_runtime,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_runtime,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
        PINNED_DOCKER_EXECUTABLE,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
        CodexReadyReuseToolIsolationEvidence,
    )
    from tools.production_runtime_image.constants import TARGET_PLATFORM

    source = _source_runtime()
    binding = _runtime_binding(source)
    evidence = _passing_evidence()
    events: list[str] = []
    observed: dict[str, object] = {}

    class _Docker:
        executable = "/usr/local/bin/docker"

        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def run(self, *arguments, **_kwargs):
            if arguments[0] == "version":
                return subprocess.CompletedProcess([], 0, "27.0.0\n", "")
            if arguments[:2] == ("inspect", "--format"):
                return subprocess.CompletedProcess([], 0, "1" * 64 + "\n", "")
            raise AssertionError(arguments)

    class _Topology:
        def __init__(
            self,
            _docker,
            *,
            agent_image_content_id,
            infrastructure_image_content_id,
            raw_tool_mask_mount_options,
        ):
            observed["environment_image"] = agent_image_content_id
            observed["infrastructure_image"] = infrastructure_image_content_id
            observed["raw_tool_mask_mount_options"] = raw_tool_mask_mount_options
            self.agent_container = "aml-codex-agent-one"
            self.agent_image_content_id = agent_image_content_id

        def open(self) -> None:
            events.append("environment_open")

        def close(self):
            events.append("emergency_cleanup")
            return (True, True, True, True, True)

    class _Store:
        def acquire(self, provider):
            assert provider is AgentProvider.CODEX
            events.append("store_acquire")
            return object()

    lifecycle = object()
    monkeypatch.setattr(
        ready_reuse_runtime,
        "_verify_docker_client_contract",
        lambda: None,
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "IsolatedDockerClient",
        _Docker,
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "build_production_image_admission_requests",
        lambda: (object(), object()),
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "inspect_and_admit_container_image",
        lambda *_args, **_kwargs: SimpleNamespace(
            image_content_id=binding.agent_image_content_id,
            platform=TARGET_PLATFORM,
        ),
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "build_current_oauth_feasibility_runtime_binding",
        lambda *_args, **_kwargs: binding,
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "_DisposableDeclaredGatewayTopology",
        _Topology,
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "prove_codex_ready_reuse_tool_isolation",
        lambda *_args, **_kwargs: (
            events.append("tool_isolation")
            or CodexReadyReuseToolIsolationEvidence(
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
            )
        ),
    )

    def controller(**kwargs):
        observed["credential_plan"] = kwargs["plan"]
        return object()

    monkeypatch.setattr(
        ready_reuse_runtime,
        "ProjectOAuthCodingTaskCredentialController",
        controller,
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "CodexProjectOAuthReadyReuseLifecycle",
        lambda **_kwargs: lifecycle,
    )

    def execute(plan, _docker, topology, selected_lifecycle):
        assert topology.agent_image_content_id == (binding.agent_image_content_id)
        assert selected_lifecycle is lifecycle
        assert plan.source_runtime_configuration == source
        assert plan.readiness == _readiness()
        return evidence

    monkeypatch.setattr(
        ready_reuse_runtime,
        "execute_codex_ready_reuse_check",
        execute,
    )
    monkeypatch.setattr(
        ready_reuse_runtime,
        "serialize_codex_ready_reuse_live_result",
        lambda result, *, runtime_binding: (
            b'{"status":"passed"}\n' if result == evidence and runtime_binding == binding else b""
        ),
    )

    serialized = ready_reuse_runtime.execute_acknowledged_ready_reuse(
        source=source,
        store=_Store(),
        readiness=_readiness(),
        docker_executable=PINNED_DOCKER_EXECUTABLE,
    )

    assert serialized == b'{"status":"passed"}\n'
    assert observed["environment_image"] == binding.agent_image_content_id
    assert observed["infrastructure_image"] == binding.agent_image_content_id
    assert observed["raw_tool_mask_mount_options"] == (
        "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k"
    )
    assert events.index("environment_open") < events.index("tool_isolation")
    assert events.index("tool_isolation") < events.index("store_acquire")
    plan = observed["credential_plan"]
    assert plan.coding_task_id == "oauth-codex-refresh-feasibility"
    assert plan.gateway_identity.identity_id == ("oauth-codex-refresh-gateway")
    assert plan.target.agent_container_id == "1" * 64


def test_v3_runtime_rejects_nonpinned_docker_before_artifacts(
    monkeypatch,
) -> None:
    from tests.feasibility.test_codex_ready_reuse_live_evidence import (
        _source_runtime,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_runtime,
    )

    monkeypatch.setattr(
        ready_reuse_runtime.tempfile,
        "TemporaryDirectory",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("Docker artifacts must not precede client admission")
        ),
    )

    with pytest.raises(
        ready_reuse_runtime.CodexReadyReuseRuntimeBlocked,
        match="docker_client_contract_invalid",
    ):
        ready_reuse_runtime.execute_acknowledged_ready_reuse(
            source=_source_runtime(),
            store=object(),
            readiness=_readiness(),
            docker_executable="/tmp/unpinned-docker",
        )
