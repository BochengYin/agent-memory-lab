from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from agent_memory_lab.authentication.official_oauth import OAUTH_GATEWAY_URL
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only import (
    claude_live_runner,
    codex_live_runner,
    production_topology,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookLiveProvider,
    ProviderHookLiveGateFailed,
    build_provider_live_request,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    EXPECTED_HOOK_PROBE_HANDLER_SHA256,
    HOOK_PROBE_HOOK_IDS,
    build_provider_hook_probe_assets,
    probe_events_for_provider,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    DockerPrivateHookProbeStateLifecycle,
    ProductionHookRuntimeNames,
    build_production_hook_isolation_plan,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    CredentialFreeProductionHookProviderRuntime,
    ProductionProjectOAuthSourceBootstrap,
    build_default_production_hook_dependencies,
    build_production_hook_sidecar_manifest,
)
from tools.production_runtime_image.constants import DEFAULT_IMAGE_TAG


@pytest.mark.parametrize("provider", tuple(HookLiveProvider))
def test_sidecar_manifest_binds_the_exact_probe_without_secret_or_host_paths(
    provider: HookLiveProvider,
) -> None:
    request = build_provider_live_request(provider)
    assets = build_provider_hook_probe_assets(provider.value)

    manifest = build_production_hook_sidecar_manifest(
        request=request,
        probe_assets=assets,
    )

    handlers = manifest["handlers"]
    assert isinstance(handlers, list)
    assert (
        tuple(item["hook_id"] for item in handlers)
        == HOOK_PROBE_HOOK_IDS[: len(probe_events_for_provider(provider.value))]
    )
    assert tuple(item["native_event"] for item in handlers) == probe_events_for_provider(
        provider.value
    )
    assert all(
        item["source_path"] == "/opt/agent-memory-lab/hook-input/hook_probe.py"
        and item["handler_content_sha256"] == EXPECTED_HOOK_PROBE_HANDLER_SHA256
        and item["private_handler_path"] == f"/run/agent-memory-lab/hook-dispatch/handlers/{index}"
        and item["dispatch_policy"]["identity_source"] == "harness_dispatch_id"
        and item["dispatch_policy"]["deduplication_policy"]
        == "same_dispatch_id_transport_retry_only"
        and item["dispatch_policy"]["provider_exactly_once_claimed"] is False
        for index, item in enumerate(handlers)
    )
    assert next(item for item in handlers if item["native_event"] == "Stop")[
        "allowed_exit_codes"
    ] == [0, 2]
    serialized = json.dumps(manifest, sort_keys=True)
    assert request.context_nonce not in serialized
    assert request.initial_task_prompt not in serialized
    assert request.public_feedback_prompt not in serialized
    assert "/Users/" not in serialized
    assert "credential" not in serialized.casefold()


def test_default_dependency_builder_is_docker_lazy_and_closes_before_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_command(*_arguments: object, **_keywords: object) -> object:
        raise AssertionError("dependency construction must not issue a Docker command")

    monkeypatch.setattr(subprocess, "run", unexpected_command)

    runtime, private_state_factory = build_default_production_hook_dependencies(
        HookLiveProvider.CLAUDE
    )

    assert type(runtime) is CredentialFreeProductionHookProviderRuntime
    assert callable(private_state_factory)
    assert runtime.close_resources() is True
    assert runtime.close_resources() is False


def test_default_dependency_builder_never_installs_interactive_oauth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_system_ui() -> object:
        raise AssertionError("System OAuth UI must remain lazy until bootstrap")

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_hook_init_only.production_topology."
        "SystemOfficialOAuthUserInteraction",
        unexpected_system_ui,
    )

    runtime, _private_state_factory = build_default_production_hook_dependencies(
        HookLiveProvider.CODEX
    )

    assert runtime._oauth_bootstrap is None
    assert runtime.close_resources() is True


@pytest.mark.parametrize("provider", tuple(HookLiveProvider))
def test_enrollment_topology_binds_the_official_oauth_proxy_alias(
    monkeypatch: pytest.MonkeyPatch,
    provider: HookLiveProvider,
) -> None:
    """The route probe and the real provider process must resolve the same proxy."""

    image_content_id = "sha256:" + "a" * 64
    expected_oauth_alias = urlsplit(OAUTH_GATEWAY_URL).hostname
    assert expected_oauth_alias is not None

    class AliasObserved(RuntimeError):
        pass

    class Docker:
        def resolve_local_image(self, image_tag: str) -> object:
            assert image_tag == DEFAULT_IMAGE_TAG
            return SimpleNamespace(
                content_id=image_content_id,
                platform=production_topology.TARGET_PLATFORM,
            )

    def capture_bundle(**values: object) -> object:
        assert values["model_network_alias"] == "model"
        assert values["oauth_network_alias"] == expected_oauth_alias
        raise AliasObserved

    monkeypatch.setattr(
        production_topology,
        "_load_production_image_lock",
        lambda: SimpleNamespace(image_content_id=image_content_id),
    )
    monkeypatch.setattr(
        production_topology,
        "build_declared_gateway_bundle",
        capture_bundle,
    )
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = provider
    runtime._opened = False
    runtime._closed = False
    runtime._clock = lambda: 100.0
    runtime._docker = Docker()
    runtime._scope = "proxyalias"

    with pytest.raises(AliasObserved):
        runtime.open(
            request=build_provider_live_request(provider),
            probe_assets=build_provider_hook_probe_assets(provider.value),
            isolation_plan=build_production_hook_isolation_plan(),
        )


def test_default_dependency_builder_uses_only_the_explicit_project_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_command(*_arguments: object, **_keywords: object) -> object:
        raise AssertionError("source dependency construction must not read Keychain or Docker")

    monkeypatch.setattr(subprocess, "run", unexpected_command)
    source = build_project_oauth_source_runtime_configuration(
        helper_executable=(tmp_path / "bin" / "agent-memory-lab-oauth-keychain"),
        helper_content_sha256="f" * 64,
        lock_root=tmp_path / "locks",
    )

    runtime, _private_state_factory = build_default_production_hook_dependencies(
        HookLiveProvider.CLAUDE,
        project_oauth_source=source,
    )

    assert type(runtime._oauth_bootstrap) is (ProductionProjectOAuthSourceBootstrap)
    assert runtime._oauth_bootstrap._source_runtime_configuration == source
    assert type(runtime._oauth_bootstrap._project_store._backend) is (
        MacOSProjectOAuthKeychainBackend
    )
    assert runtime.close_resources() is True


def test_codex_source_initializer_create_argv_keeps_docker_default_seccomp() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.create_calls: list[tuple[str, ...]] = []

        def create_container(self, *arguments: str) -> str:
            self.create_calls.append(arguments)
            return "source-init-container-id"

        def run(self, *arguments: str, **_keywords: object):
            return subprocess.CompletedProcess(arguments, 0, "", "")

        def force_remove_container(self, *_arguments: object, **_keywords: object) -> bool:
            return True

    docker = RecordingDocker()
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CODEX
    runtime._scope = "sourceinitscope"
    runtime._docker = docker
    runtime._agent_image_content_id = "sha256:" + "a" * 64
    content = build_provider_hook_probe_assets("codex").executables[0].content

    runtime._populate_hook_source(
        source_volume="aml-hook-source",
        content=content,
    )

    assert len(docker.create_calls) == 1
    source_init_create = docker.create_calls[0]
    security_options = tuple(
        source_init_create[index + 1]
        for index, value in enumerate(source_init_create[:-1])
        if value == "--security-opt"
    )
    assert security_options == ("no-new-privileges",)
    assert "--privileged" not in source_init_create
    assert "--cap-add" not in source_init_create
    assert not any(
        "unconfined" in value.casefold() or "bypass" in value.casefold()
        for value in source_init_create
    )


def test_runtime_isolation_passes_the_provider_to_the_topology_validator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    class RecordingDocker:
        def run(self, *arguments: str, **_keywords: object):
            assert arguments == (
                "container",
                "inspect",
                "hook-sidecar",
                "agent",
            )
            return subprocess.CompletedProcess(arguments, 0, "[]", "")

    def validate_topology(value: object, **keywords: object) -> bool:
        assert value == []
        calls.append(keywords)
        return True

    monkeypatch.setattr(
        production_topology,
        "_private_state_topology_is_exact",
        validate_topology,
    )
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CODEX
    runtime._docker = RecordingDocker()
    runtime._sidecar_container_id = "sidecar-id"
    runtime._agent_container_id = "agent-id"
    runtime._sidecar_container_name = "hook-sidecar"
    runtime._agent_container_name = "agent"

    assert runtime._prove_runtime_isolation() is True
    assert calls == [
        {
            "agent_provider": HookLiveProvider.CODEX,
            "agent_container_name": "agent",
            "hook_sidecar_container_name": "hook-sidecar",
        }
    ]


@pytest.mark.parametrize(
    ("runner_module", "driver_type", "provider"),
    (
        (
            claude_live_runner,
            claude_live_runner.ClaudeProviderNativeHookLiveDriver,
            HookLiveProvider.CLAUDE,
        ),
        (
            codex_live_runner,
            codex_live_runner.CodexProviderNativeHookLiveDriver,
            HookLiveProvider.CODEX,
        ),
    ),
)
def test_default_driver_uses_the_mount_proven_dependency_builder_after_run_starts(
    monkeypatch: pytest.MonkeyPatch,
    runner_module,
    driver_type,
    provider: HookLiveProvider,
) -> None:
    events: list[str] = []

    class ProviderRuntime:
        def open(self, *, request, probe_assets, isolation_plan):
            del request, probe_assets, isolation_plan
            events.append("provider-open")

            return ProductionHookRuntimeNames(
                agent_container_name=f"{provider.value}-agent",
                model_gateway_name=f"{provider.value}-model",
                oauth_gateway_name=f"{provider.value}-oauth",
            )

        def prove_declared_routes(self) -> bool:
            events.append("declared-routes")
            return False

        def close_resources(self) -> bool:
            events.append("provider-close")
            return True

        def __getattr__(self, _name: str):
            raise AssertionError("the driver must stop at the declared-route gate")

    class PrivateStatePort:
        def prove_nested_tmpfs_boundary(self) -> bool:
            events.append("nested-tmpfs")
            return True

        def stage_private_state(self, serialized_nonce: bytes) -> bytes:
            del serialized_nonce
            raise AssertionError

        def prove_agent_private_path_absent(self, *, as_root: bool) -> bool:
            del as_root
            raise AssertionError

        def destroy_private_state(self) -> bytes:
            raise AssertionError

    def build_dependencies(
        exact_provider: HookLiveProvider,
        *,
        project_oauth_source=None,
    ):
        assert exact_provider is provider
        assert project_oauth_source is None
        events.append("dependencies")
        return (
            ProviderRuntime(),
            lambda _names: DockerPrivateHookProbeStateLifecycle(port=PrivateStatePort()),
        )

    monkeypatch.setattr(
        runner_module,
        "build_default_production_hook_dependencies",
        build_dependencies,
    )
    driver = driver_type()

    with pytest.raises(ProviderHookLiveGateFailed) as raised:
        driver.run(build_provider_live_request(provider))

    assert raised.value.kind == "declared_gateway_route_unproven"
    assert events == [
        "dependencies",
        "provider-open",
        "nested-tmpfs",
        "declared-routes",
    ]
    assert driver.close() is True
    assert events[-1] == "provider-close"


@pytest.mark.parametrize("provider", tuple(HookLiveProvider))
def test_real_credential_free_default_topology_opens_proves_routes_and_cleans(
    tmp_path: Path,
    provider: HookLiveProvider,
) -> None:
    docker_executable = shutil.which("docker")
    if docker_executable is None:
        pytest.skip("Docker CLI is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-readiness",
        docker_executable=docker_executable,
    )
    try:
        daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
        agent_image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (RuntimeError, subprocess.SubprocessError):
        pytest.skip("local Docker fixture is unavailable")
    if daemon.returncode != 0 or agent_image is None:
        pytest.skip("local Docker fixture is unavailable")

    bootstrap_calls: list[tuple[HookLiveProvider, str, str]] = []

    class CredentialFreeBootstrapProbe:
        def bootstrap_official_user_assisted(
            self,
            *,
            provider,
            agent_container_id,
            agent_container_name,
            gateway_runtime,
            docker,
        ) -> bool:
            assert gateway_runtime.deployment_closed is False
            assert docker.executable
            assert (
                gateway_runtime.gateway_bundle.deployment.image_ref
                == f"agent-memory-lab-runtime@{agent_image.content_id}"
            )
            inspection = json.loads(
                docker.run(
                    "container",
                    "inspect",
                    agent_container_id,
                    gateway_runtime.container.container_id,
                ).stdout
            )
            assert [item["Image"] for item in inspection] == [
                agent_image.content_id,
                agent_image.content_id,
            ]
            bootstrap_calls.append((provider, agent_container_id, agent_container_name))
            return False

    runtime, private_state_factory = build_default_production_hook_dependencies(
        provider,
        oauth_bootstrap=CredentialFreeBootstrapProbe(),
    )
    cleanup_proven = False
    try:
        names = runtime.open(
            request=build_provider_live_request(provider),
            probe_assets=build_provider_hook_probe_assets(provider.value),
            isolation_plan=build_production_hook_isolation_plan(),
        )

        assert private_state_factory(names).prove_topology() is True
        assert runtime.prove_declared_routes() is True
        assert runtime.bootstrap_official_user_assisted() is False
        assert len(bootstrap_calls) == 1
        observed_provider, agent_container_id, agent_container_name = bootstrap_calls[0]
        assert observed_provider is provider
        assert len(agent_container_id) == 64
        assert agent_container_name == names.agent_container_name
    finally:
        cleanup_proven = runtime.close_resources()

    assert cleanup_proven is True
    assert runtime.close_resources() is False
