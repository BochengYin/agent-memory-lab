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
    HookImplementationStrategy,
    HookLiveProvider,
    ProviderHookLiveGateFailed,
    build_provider_live_request,
    expected_provider_hook_cadence,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    PrivateContextNoncePlan,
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
    ProductionProjectOAuthEnrollmentBootstrap,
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


def test_codex_project_and_exact_hook_trust_are_preseeded_without_bypass() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def run(self, *arguments: str, **_keywords: object):
            self.calls.append(arguments)
            if len(self.calls) == 1:
                return subprocess.CompletedProcess(
                    arguments,
                    0,
                    "codex-project-proven\n",
                    "",
                )
            return subprocess.CompletedProcess(
                arguments,
                0,
                "codex-hook-trust-proven\n",
                "",
            )

    docker = RecordingDocker()
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CODEX
    runtime._docker = docker
    runtime._agent_container_name = "codex-agent"
    runtime._request = build_provider_live_request(HookLiveProvider.CODEX)

    runtime._prepare_codex_project()
    assert runtime._preseed_codex_hook_trust() is True

    assert len(docker.calls) == 2
    assert docker.calls[0][:7] == (
        "exec",
        "--user",
        "10001:10001",
        "codex-agent",
        "python3",
        "-c",
        production_topology._PREPARE_CODEX_PROJECT_SOURCE,
    )
    assert docker.calls[1][:7] == (
        "exec",
        "--user",
        "10001:10001",
        "codex-agent",
        "python3",
        "-c",
        production_topology._PRESEED_CODEX_HOOK_TRUST_SOURCE,
    )
    assert (
        docker.calls[1][8]
        == runtime._request.expected_probe_configuration_sha256
    )
    assert "--dangerously-bypass-hook-trust" not in (
        production_topology._PRESEED_CODEX_HOOK_TRUST_SOURCE
    )
    assert '"postToolUse"' in production_topology._PRESEED_CODEX_HOOK_TRUST_SOURCE
    assert '"sessionStart"' in production_topology._PRESEED_CODEX_HOOK_TRUST_SOURCE
    assert '"userPromptSubmit"' in production_topology._PRESEED_CODEX_HOOK_TRUST_SOURCE
    assert '"trusted_hash"' in production_topology._PRESEED_CODEX_HOOK_TRUST_SOURCE


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr"),
    (
        (1, "", ""),
        (0, "", ""),
        (0, "unexpected\n", ""),
        (0, "codex-hook-trust-proven\n", "unexpected"),
    ),
)
def test_codex_exact_hook_trust_preseed_fails_closed(
    returncode: int,
    stdout: str,
    stderr: str,
) -> None:
    class RecordingDocker:
        def run(self, *arguments: str, **_keywords: object):
            return subprocess.CompletedProcess(arguments, returncode, stdout, stderr)

    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CODEX
    runtime._docker = RecordingDocker()
    runtime._agent_container_name = "codex-agent"
    runtime._request = build_provider_live_request(HookLiveProvider.CODEX)

    assert runtime._preseed_codex_hook_trust() is False


def test_codex_project_configuration_and_trust_follow_oauth_materialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class Bootstrap:
        def bootstrap_official_user_assisted(self, **_arguments: object) -> bool:
            events.append("oauth")
            return True

    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CODEX
    runtime._oauth_bootstrap = Bootstrap()
    runtime._gateway_runtime = object()
    runtime._agent_container_id = "agent-id"
    runtime._agent_container_name = "agent-name"
    runtime._docker = object()
    runtime._opened = True
    runtime._closed = False
    runtime._probe_assets = build_provider_hook_probe_assets("codex")
    runtime._project_oauth_source_evidence = None
    runtime._isolated_oauth_bootstrap_proven = False
    monkeypatch.setattr(
        runtime,
        "_prepare_codex_project",
        lambda: events.append("project"),
    )
    monkeypatch.setattr(
        runtime,
        "_write_agent_configuration",
        lambda assets: events.append(f"configuration:{assets.provider}"),
    )
    monkeypatch.setattr(
        runtime,
        "_preseed_codex_hook_trust",
        lambda: events.append("trust") or True,
    )

    assert runtime.bootstrap_official_user_assisted() is True
    assert runtime._isolated_oauth_bootstrap_proven is True
    assert events == ["oauth", "project", "configuration:codex", "trust"]


def test_explicit_codex_enrollment_does_not_touch_its_destroyed_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap = object.__new__(ProductionProjectOAuthEnrollmentBootstrap)
    monkeypatch.setattr(
        ProductionProjectOAuthEnrollmentBootstrap,
        "bootstrap_official_user_assisted",
        lambda self, **_arguments: True,
    )
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CODEX
    runtime._oauth_bootstrap = bootstrap
    runtime._gateway_runtime = object()
    runtime._agent_container_id = "destroyed-by-enrollment"
    runtime._agent_container_name = "agent-name"
    runtime._docker = object()
    runtime._opened = True
    runtime._closed = False
    runtime._probe_assets = build_provider_hook_probe_assets("codex")
    runtime._project_oauth_source_evidence = None
    runtime._isolated_oauth_bootstrap_proven = False
    monkeypatch.setattr(
        runtime,
        "_prepare_codex_project",
        lambda: pytest.fail("destroyed enrollment Agent must not be touched"),
    )

    assert runtime.bootstrap_official_user_assisted() is True
    assert runtime._isolated_oauth_bootstrap_proven is True


def test_codex_hook_configuration_is_not_presented_to_oauth_before_bootstrap() -> None:
    source = Path(production_topology.__file__).read_text(encoding="utf-8")
    open_body = source.split(
        "    def open(\n",
        1,
    )[1].split(
        "    def build_private_state(\n",
        1,
    )[0]

    assert "if self._provider is HookLiveProvider.CLAUDE:" in open_body
    assert "self._prepare_codex_project()" not in open_body


def test_dispatch_evidence_export_crosses_sidecar_fifo_barrier_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def run(self, *arguments: str, **_keywords: object):
            self.calls.append(arguments)
            if len(self.calls) == 1:
                return subprocess.CompletedProcess(arguments, 0, "barrier-proven\n", "")
            return subprocess.CompletedProcess(arguments, 0, "sealed-evidence", "")

    docker = RecordingDocker()
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CLAUDE
    runtime._docker = docker
    runtime._sidecar_container_id = "sidecar-id"
    runtime._sidecar_container_name = "sidecar-name"
    runtime._request = build_provider_live_request(HookLiveProvider.CLAUDE)
    expected = object()
    monkeypatch.setattr(
        production_topology,
        "parse_sanitized_hook_dispatch_evidence",
        lambda serialized, *, expected_coding_task_id: expected,
    )

    observed, audit = runtime._read_hook_dispatch_evidence(
        timeout_seconds=10.0,
        audit_strategy=None,
    )

    assert observed is expected
    assert audit is None
    assert len(docker.calls) == 2
    assert docker.calls[0][:7] == (
        "exec",
        "--user",
        "0:0",
        "sidecar-name",
        "python3",
        "-c",
        production_topology._HOOK_DISPATCH_FIFO_BARRIER_SOURCE,
    )
    assert docker.calls[0][7] == production_topology._HOOK_DISPATCH_SOCKET_PATH
    assert docker.calls[1][5:] == (
        production_topology._HOOK_SERVER_PATH,
        "--export-evidence",
    )


def test_dispatch_evidence_export_rejects_an_unproven_sidecar_fifo_barrier() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def run(self, *arguments: str, **_keywords: object):
            self.calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 0, "unexpected\n", "")

    docker = RecordingDocker()
    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._provider = HookLiveProvider.CLAUDE
    runtime._docker = docker
    runtime._sidecar_container_id = "sidecar-id"
    runtime._sidecar_container_name = "sidecar-name"
    runtime._request = build_provider_live_request(HookLiveProvider.CLAUDE)

    with pytest.raises(RuntimeError, match="FIFO barrier failed"):
        runtime._read_hook_dispatch_evidence(
            timeout_seconds=10.0,
            audit_strategy=None,
        )

    assert len(docker.calls) == 1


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

    request = build_provider_live_request(provider)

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
        identity = values["identity"]
        assert identity.coding_task_id == f"h2-{provider.value}-hook-probe"
        assert identity.identity_id == f"h2-gateway-{provider.value}-proxyalias"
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
            request=request,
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


def test_real_credential_free_claude_two_strategy_activations_are_proven(
    tmp_path: Path,
) -> None:
    docker_executable = shutil.which("docker")
    if docker_executable is None:
        pytest.skip("Docker CLI is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-activation",
        docker_executable=docker_executable,
    )
    try:
        daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
        agent_image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (RuntimeError, subprocess.SubprocessError):
        pytest.skip("local Docker fixture is unavailable")
    if daemon.returncode != 0 or agent_image is None:
        pytest.skip("local Docker fixture is unavailable")

    class CredentialFreeBootstrapProbe:
        def bootstrap_official_user_assisted(
            self,
            *,
            gateway_runtime,
            **_arguments: object,
        ) -> bool:
            activated = gateway_runtime.open_oauth_bootstrap(
                bootstrap_id="credential-free-activation-probe"
            )
            closed = gateway_runtime.close_oauth_bootstrap()
            return activated.binding == closed.binding

    runtime, private_state_factory = build_default_production_hook_dependencies(
        HookLiveProvider.CLAUDE,
        oauth_bootstrap=CredentialFreeBootstrapProbe(),
    )
    request = build_provider_live_request(HookLiveProvider.CLAUDE)
    private_state = None
    cleanup_proven = False
    try:
        names = runtime.open(
            request=request,
            probe_assets=build_provider_hook_probe_assets("claude"),
            isolation_plan=build_production_hook_isolation_plan(),
        )
        private_state = private_state_factory(names)
        assert private_state.prove_topology() is True
        nonce_plan = PrivateContextNoncePlan(request.context_nonce)
        stage = private_state.stage(
            HookImplementationStrategy.CLI_RESUME,
            plan=nonce_plan,
        )
        assert stage.proves(nonce_plan) is True
        assert runtime.prove_declared_routes() is True
        assert runtime.bootstrap_official_user_assisted() is True
        activation_failures: list[str] = []
        gateway = runtime._gateway_runtime
        assert gateway is not None
        original_activate_attempt = gateway.activate_attempt

        def capture_activation_failure(**arguments: object) -> object:
            try:
                return original_activate_attempt(**arguments)
            except BaseException as error:
                activation_failures.append(type(error).__name__)
                raise

        gateway.activate_attempt = capture_activation_failure  # type: ignore[method-assign]

        assert (
            runtime.activate_strategy(
                HookImplementationStrategy.CLI_RESUME,
                hard_timeout_seconds=request.hard_timeout_seconds,
            )
            is True
        ), (runtime.activation_failure_stage, activation_failures)
        hook_id_by_event = dict(
            zip(
                production_topology.probe_events_for_provider("claude"),
                HOOK_PROBE_HOOK_IDS,
                strict=False,
            )
        )
        dispatch_source = r"""
import json
import subprocess
import sys

event = sys.argv[1]
payload = {
    "hook_event_name": event,
    "session_id": "credential-free-dispatch-probe",
}
if event == "PostToolUse":
    payload["tool_name"] = "Bash"
    payload["tool_response"] = {"status": "synthetic"}
completed = subprocess.run(
    [
        "/opt/agent-memory-lab/bin/hook-dispatch-relay",
        "--provider-id", "claude-code",
        "--contribution-id", "agent-memory-lab-context-stop-probe",
        "--hook-id", sys.argv[2],
    ],
    input=(json.dumps(payload, sort_keys=True) + "\n").encode("utf-8"),
    capture_output=True,
    check=False,
)
allowed = {0, 2} if event == "Stop" else {0}
raise SystemExit(0 if completed.returncode in allowed else 71)
"""
        first_order, _first_counts = expected_provider_hook_cadence(
            "claude",
            HookImplementationStrategy.CLI_RESUME.value,
        )
        for event in first_order:
            dispatched = docker.run(
                "exec",
                "--user",
                "10001:10001",
                names.agent_container_name,
                "python3",
                "-c",
                dispatch_source,
                event,
                hook_id_by_event[event],
                check=False,
            )
            assert (dispatched.returncode, dispatched.stdout, dispatched.stderr) == (
                0,
                "",
                "",
            )
        destroyed_before_seal = []

        def finish_dispatch_before_usage_seal(remaining: float) -> bool:
            destroyed = private_state.destroy(
                HookImplementationStrategy.CLI_RESUME,
                plan=nonce_plan,
            )
            destroyed_before_seal.append(destroyed)
            return destroyed.proves(nonce_plan) is True and (
                runtime._finish_strategy_dispatch_range(
                    HookImplementationStrategy.CLI_RESUME,
                    timeout_seconds=remaining,
                )
                is True
            )

        first_close = gateway.close_attempt(
            grant_id="h2-claude-cli_resume-grant",
            close_timeout_seconds=20,
            stop_agent_processes=lambda _remaining: 0,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=finish_dispatch_before_usage_seal,
        )
        assert first_close.operations[-1] == "grant_revoked"
        assert len(destroyed_before_seal) == 1
        runtime._active_strategy = None
        runtime._active_attempt_id = None
        runtime._active_grant_id = None
        runtime._active_process_transport = None
        second_stage = private_state.stage(
            HookImplementationStrategy.LONG_LIVED_PROCESS,
            plan=nonce_plan,
        )
        assert second_stage.proves(nonce_plan) is True

        assert (
            runtime.activate_strategy(
                HookImplementationStrategy.LONG_LIVED_PROCESS,
                hard_timeout_seconds=request.hard_timeout_seconds,
            )
            is True
        ), (runtime.activation_failure_stage, activation_failures)
    finally:
        cleanup_proven = runtime.close_resources()

    assert cleanup_proven is True
