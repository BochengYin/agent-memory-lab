from __future__ import annotations

import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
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
        provider=AgentProvider.CLAUDE_CODE,
        location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
        state=ProjectOAuthKeychainState.READY,
        generation=3,
        ready=True,
    )


def test_v5_entrypoint_requires_ready_before_docker_or_artifacts(
    monkeypatch,
    capsys,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_live_check,
    )

    events: list[str] = []

    class _Store:
        def require_ready(self, provider):
            assert provider is AgentProvider.CLAUDE_CODE
            events.append("ready_preflight")
            return _readiness()

    monkeypatch.setattr(
        ready_reuse_live_check,
        "_build_project_store",
        lambda _source: _Store(),
    )

    def docker_lookup(_name):
        events.append("docker_lookup")
        return None

    monkeypatch.setattr(ready_reuse_live_check.shutil, "which", docker_lookup)
    monkeypatch.setattr(
        ready_reuse_live_check.tempfile,
        "TemporaryDirectory",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("artifacts must not be created before Docker admission")
        ),
    )

    assert ready_reuse_live_check.main(_arguments(ready_reuse_live_check)) == 2

    assert events == ["ready_preflight", "docker_lookup"]
    assert json.loads(capsys.readouterr().out)["gate"] == "docker_cli_missing"


def test_v5_entrypoint_not_enrolled_blocks_before_docker(
    monkeypatch,
    capsys,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_live_check,
    )

    class _Store:
        def require_ready(self, _provider):
            raise ProjectOAuthKeychainStoreFailed("credential_not_enrolled")

    monkeypatch.setattr(
        ready_reuse_live_check,
        "_build_project_store",
        lambda _source: _Store(),
    )
    monkeypatch.setattr(
        ready_reuse_live_check.shutil,
        "which",
        lambda _name: (_ for _ in ()).throw(
            AssertionError("Docker must not be probed before READY")
        ),
    )

    assert ready_reuse_live_check.main(_arguments(ready_reuse_live_check)) == 2

    assert json.loads(capsys.readouterr().out) == {
        "schema_version": ("agent-memory-lab.claude-oauth-refresh-live/v5"),
        "check": "container_execution_claude_declared_gateways_refresh",
        "status": "blocked",
        "gate": "project_oauth_credential_not_ready",
    }


def test_v5_entrypoint_has_no_interactive_oauth_surface() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_live_check,
    )

    source = inspect.getsource(ready_reuse_live_check)

    assert "hidden_handoff" not in source
    assert "read_one_time_handoff" not in source
    assert "open_official_browser" not in source
    assert "bootstrap_subscription_login" not in source
    assert "subprocess.run" not in source


def test_v5_argument_parser_binds_exact_helper_hash_and_lock_root() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_live_check,
    )

    source = ready_reuse_live_check.parse_live_arguments(_arguments(ready_reuse_live_check))

    assert source.helper_executable == Path(_arguments(ready_reuse_live_check)[2])
    assert source.helper_content_sha256 == "a" * 64
    assert source.lock_root == Path(_arguments(ready_reuse_live_check)[6])


def test_v5_failure_payload_separates_cleanup_axes_and_emits_only_fixed_subphase() -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude import (
        ClaudeCleanupEvidence,
        ClaudeEnvironmentCloseClockEvidence,
    )
    from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
        ProjectOAuthInitialMaterializationPhase,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_live_check,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_diagnostics import (  # noqa: E501
        CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256,
        CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID,
        ClaudeReadyReuseMaterializationDiagnostic,
        ClaudeReadyReuseMaterializationRuntimeObservation,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        ClaudeReadyReuseExecutionFailed,
        ClaudeReadyReuseMaterializationSubphase,
    )

    error = ClaudeReadyReuseExecutionFailed(
        "project_oauth_materialization_failed_and_output_inspection_unproven",
        ClaudeCleanupEvidence(
            agent_container_removed=True,
            credential_store_destroyed=True,
            model_gateway_removed=True,
            oauth_gateway_removed=True,
            usage_source_removed=True,
            dns_forwarder_removed=True,
            networks_removed=True,
            captured_output_destroyed=True,
            cleanup_control_output_inspected=False,
            cleanup_control_output_secret_free=False,
        ),
        ClaudeEnvironmentCloseClockEvidence(
            started_monotonic=10.0,
            deadline_monotonic=70.0,
            ended_monotonic=11.0,
            timeout_seconds=60,
            termination_reason="completed",
            hard_deadline_watchdog_armed=True,
            cleanup_driver_forced_termination_requested=False,
            cleanup_driver_reaped=True,
            captured_output_drained=True,
            deadline_respected=True,
        ),
        materialization_subphase=(ClaudeReadyReuseMaterializationSubphase.INITIAL_GENERATION),
        materialization_diagnostic=ClaudeReadyReuseMaterializationDiagnostic(
            phase=ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS,
            observation=ClaudeReadyReuseMaterializationRuntimeObservation(
                platform_claude_connect_count=1,
                api_anthropic_denied_count=1,
                other_denied_count=0,
                credential_state_probe_completed=True,
                credential_file_exists=True,
                credential_root_closed=True,
                credential_metadata_valid=True,
                credential_required_fields_present=True,
                credential_scope_nonempty=True,
                credential_scope_contains_user_inference=False,
            ),
        ),
    )

    payload = ready_reuse_live_check._execution_failure_payload(error)

    assert payload == {
        "schema_version": ready_reuse_live_check.LIVE_SCHEMA_VERSION,
        "check": ready_reuse_live_check.CHECK_NAME,
        "status": "failed",
        "gate": ("project_oauth_materialization_failed" "_and_output_inspection_unproven"),
        "cleanup_proven": False,
        "physical_cleanup_proven": True,
        "cleanup_control_output_inspection_proven": False,
        "materialization_subphase": "initial_generation",
        "materialization_diagnostic_contract_id": (
            CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID
        ),
        "materialization_diagnostic_content_sha256": (
            CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256
        ),
        "materialization_internal_phase": "provider_refresh_process",
        "platform_claude_connect_count": 1,
        "api_anthropic_denied_count": 1,
        "other_denied_count": 0,
        "credential_state_probe_completed": True,
        "credential_file_exists": True,
        "credential_root_closed": True,
        "credential_metadata_valid": True,
        "credential_required_fields_present": True,
        "credential_scope_nonempty": True,
        "credential_scope_contains_user_inference": False,
    }
    assert "sk-ant-provider-secret" not in repr(payload)
    with pytest.raises(ValueError):
        ClaudeReadyReuseMaterializationSubphase("sk-ant-provider-secret")


def test_acknowledged_v5_uses_admitted_agent_image_and_project_controller(
    monkeypatch,
    capsys,
) -> None:
    from tests.feasibility.test_claude_ready_reuse_live_evidence import (
        _bound_evidence,
        _runtime_binding,
        _source_runtime,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_live_check,
    )
    from tools.production_runtime_image.constants import TARGET_PLATFORM

    source = _source_runtime()
    binding = _runtime_binding(source)
    evidence = _bound_evidence(source)
    observed: dict[str, object] = {}
    events: list[str] = []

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

    class _Environment:
        def __init__(self, **kwargs) -> None:
            observed["environment_image"] = kwargs["image_content_id"]
            observed["raw_tool_mask_mount_options"] = kwargs["raw_tool_mask_mount_options"]
            observed["oauth_gateway_name"] = kwargs["oauth_gateway_name"]
            self.agent_container_name = kwargs["agent_container_name"]
            self.model_gateway_name = kwargs["model_gateway_name"]
            self.oauth_gateway_name = kwargs["oauth_gateway_name"]

        def open(self) -> None:
            events.append("environment_open")
            observed["environment_opened"] = True

        @property
        def raw_tool_mask_mount_exact(self) -> bool:
            return True

        def emergency_cleanup(self):
            observed["emergency_cleanup"] = True
            return {"all": True}

    class _Store:
        def acquire(self, provider):
            assert provider is AgentProvider.CLAUDE_CODE
            events.append("store_acquire")
            return object()

    def controller(**kwargs):
        observed["credential_plan"] = kwargs["plan"]
        observed["transport"] = kwargs["transport"]
        return object()

    lifecycle = object()
    monkeypatch.setattr(ready_reuse_live_check, "IsolatedDockerClient", _Docker)
    monkeypatch.setattr(
        ready_reuse_live_check,
        "build_production_image_admission_requests",
        lambda: (object(), object()),
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "inspect_and_admit_container_image",
        lambda *_args, **_kwargs: SimpleNamespace(
            image_content_id=binding.agent_image_content_id,
            platform=TARGET_PLATFORM,
        ),
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "build_current_oauth_feasibility_runtime_binding",
        lambda *_args, **_kwargs: binding,
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "ClaudeDeclaredGatewayEnvironment",
        _Environment,
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "prove_claude_ready_reuse_tool_isolation",
        lambda *_args, **_kwargs: (
            events.append("tool_isolation") or evidence.production_tool_isolation
        ),
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "ProjectOAuthCodingTaskCredentialController",
        controller,
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "ClaudeProjectOAuthReadyReuseLifecycle",
        lambda **_kwargs: lifecycle,
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "ClaudeDeclaredGatewaysLiveCapabilities",
        lambda **_kwargs: object(),
    )

    def execute(plan, _capabilities, selected_lifecycle, **_kwargs):
        assert selected_lifecycle is lifecycle
        assert plan.source_runtime_configuration == source
        assert plan.readiness == _readiness()
        assert plan.production_tool_isolation == evidence.production_tool_isolation
        return evidence

    monkeypatch.setattr(
        ready_reuse_live_check,
        "execute_claude_ready_reuse_check",
        execute,
    )
    monkeypatch.setattr(
        ready_reuse_live_check,
        "serialize_claude_ready_reuse_live_result",
        lambda result, *, runtime_binding: (
            b'{"status":"passed"}\n' if result == evidence and runtime_binding == binding else b""
        ),
    )

    assert (
        ready_reuse_live_check.run_acknowledged(
            source=source,
            store=_Store(),
            readiness=_readiness(),
            docker_executable="/usr/local/bin/docker",
        )
        == 0
    )

    assert observed["environment_image"] == binding.agent_image_content_id
    assert observed["environment_opened"] is True
    assert observed["raw_tool_mask_mount_options"] == (
        "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k"
    )
    assert (
        observed["oauth_gateway_name"]
        == ready_reuse_live_check._official_oauth_gateway_network_alias()
        == "oauth"
    )
    assert events.index("environment_open") < events.index("tool_isolation")
    assert events.index("tool_isolation") < events.index("store_acquire")
    plan = observed["credential_plan"]
    assert plan.coding_task_id == "oauth-claude-code-refresh-feasibility"
    assert plan.gateway_identity.identity_id == ("oauth-claude-code-refresh-gateway")
    assert plan.target.agent_container_id == "1" * 64
    assert capsys.readouterr().out == '{"status":"passed"}\n'
