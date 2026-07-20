from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    codex_workspace_write_seccomp_security_opt,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only.claude_live_runner import (
    build_claude_production_hook_live_surface,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    PRIVATE_CONTEXT_NONCE_PATH,
    PRIVATE_STOP_MARKER_PATH,
    PrivateContextNoncePlan,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
    ProviderHookLiveGateFailed,
    build_provider_live_request,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    build_provider_hook_probe_assets,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    DockerPrivateHookProbeStateLifecycle,
    IsolatedDockerPrivateHookProbeStateCommandPort,
    PrivateStateBoundProductionHookRuntime,
    ProductionHookProviderCloseEvidence,
    ProductionHookRawCapture,
    ProductionHookRuntimeNames,
    ProductionHookStrategyPlan,
    ProductionHookTurnObservation,
    build_production_hook_isolation_plan,
)


def _docker_inspection(
    *,
    agent_cap_add: tuple[str, ...] = (
        "CAP_CHOWN",
        "CAP_DAC_READ_SEARCH",
        "CAP_KILL",
        "CAP_SETGID",
        "CAP_SETUID",
    ),
    agent_privileged: bool = False,
    agent_read_only_mount: bool = True,
    agent_security_options: tuple[str, ...] = ("no-new-privileges",),
    raw_tool_mask_size_bytes: int = 64 * 1024,
    sidecar_cap_add: tuple[str, ...] | None = None,
    sidecar_privileged: bool = False,
) -> str:
    return json.dumps(
        [
            {
                "Name": "/hook-sidecar",
                "Config": {"User": "0:0"},
                "HostConfig": {
                    "CapAdd": (list(sidecar_cap_add) if sidecar_cap_add is not None else None),
                    "CapDrop": ["ALL"],
                    "LogConfig": {"Type": "none"},
                    "NetworkMode": "none",
                    "Privileged": sidecar_privileged,
                    "ReadonlyRootfs": True,
                    "SecurityOpt": ["no-new-privileges"],
                    "Tmpfs": {
                        "/tmp": "rw,nosuid,nodev,noexec,mode=1777,size=16m",
                        "/run/agent-memory-lab/hook-dispatch": (
                            "rw,exec,nosuid,nodev,mode=0700,size=8m"
                        ),
                    },
                },
                "Mounts": [
                    {
                        "Destination": "/run/agent-memory-lab",
                        "Name": "hook-socket-volume",
                        "RW": True,
                        "Type": "volume",
                    },
                    {
                        "Destination": "/opt/agent-memory-lab/hook-input",
                        "Name": "hook-source-volume",
                        "RW": False,
                        "Type": "volume",
                    },
                ],
            },
            {
                "Name": "/agent-container",
                "Config": {"User": "10001:10001"},
                "HostConfig": {
                    "CapAdd": list(agent_cap_add),
                    "CapDrop": ["ALL"],
                    "LogConfig": {"Type": "none"},
                    "Mounts": [
                        {
                            "Type": "tmpfs",
                            "Target": "/opt/agent-memory-lab/raw-tools",
                            "TmpfsOptions": {
                                "SizeBytes": raw_tool_mask_size_bytes,
                                "Mode": 0o700,
                            },
                        }
                    ],
                    "NetworkMode": "aml-internal-network",
                    "Privileged": agent_privileged,
                    "ReadonlyRootfs": True,
                    "SecurityOpt": list(agent_security_options),
                    "Tmpfs": {},
                },
                "Mounts": [
                    {
                        "Destination": "/run/agent-memory-lab",
                        "Name": "hook-socket-volume",
                        "RW": not agent_read_only_mount,
                        "Type": "volume",
                    },
                    {
                        "Destination": "/opt/agent-memory-lab/raw-tools",
                        "RW": True,
                        "Source": "",
                        "Type": "tmpfs",
                    },
                ],
            },
        ],
        separators=(",", ":"),
        sort_keys=True,
    )


def _approved_codex_inspected_security_options() -> tuple[str, str]:
    profile_path = Path(codex_workspace_write_seccomp_security_opt().removeprefix("seccomp="))
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    inspected_profile = json.dumps(profile, separators=(",", ":"))
    return (f"seccomp={inspected_profile}", "no-new-privileges")


def test_isolated_docker_private_state_port_executes_only_sanitized_fixed_commands(
    tmp_path,
) -> None:
    docker_calls: list[list[str]] = []

    def docker_runner(arguments, **kwargs):
        docker_calls.append(arguments)
        if arguments[1:3] == ["container", "inspect"]:
            return subprocess.CompletedProcess(arguments, 0, _docker_inspection(), "")
        if arguments[1:4] == ["exec", "--user", "10001:10001"] or arguments[1:4] == [
            "exec",
            "--user",
            "0:0",
        ]:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        raise AssertionError(arguments)

    binary_calls: list[tuple[list[str], bytes]] = []

    def binary_runner(arguments, **kwargs):
        binary_calls.append((arguments, kwargs["input"]))
        if kwargs["input"]:
            payload = {
                "created_with_o_excl": True,
                "file_fsynced": True,
                "file_mode": "0600",
                "link_count_one": True,
                "opened_with_o_nofollow": True,
                "owner_gid": 0,
                "owner_uid": 0,
                "parent_fsynced": True,
                "stop_marker_absent_before_strategy": True,
                "stop_marker_reset_parent_fsynced": True,
            }
        else:
            payload = {
                "lstat_absence_proven": True,
                "parent_fsynced": True,
                "stop_marker_lstat_absence_proven": True,
                "stop_marker_parent_fsynced": True,
                "stop_marker_unlinked": True,
                "stop_marker_was_present": True,
                "unlinked": True,
            }
        return subprocess.CompletedProcess(
            arguments,
            0,
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode(),
            b"",
        )

    docker = IsolatedDockerClient(tmp_path / "docker", runner=docker_runner)
    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=docker,
        agent_provider=HookLiveProvider.CLAUDE,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
        process_runner=binary_runner,
    )
    lifecycle = DockerPrivateHookProbeStateLifecycle(port=port)
    plan = PrivateContextNoncePlan("AML-HOOK-CONTEXT-0123456789abcdef0123456789abcdef")

    assert lifecycle.prove_topology() is True
    assert lifecycle.stage(HookImplementationStrategy.CLI_RESUME, plan=plan).proves(plan)
    assert lifecycle.destroy(HookImplementationStrategy.CLI_RESUME, plan=plan).proves(plan)

    assert binary_calls[0][1] == plan.serialized_file_content
    assert binary_calls[1][1] == b""
    assert all(plan.context_nonce not in "\n".join(arguments) for arguments, _ in binary_calls)
    assert len(docker_calls) == 4
    assert docker_calls[0][1:5] == [
        "container",
        "inspect",
        "hook-sidecar",
        "agent-container",
    ]
    assert docker_calls[1][1:5] == [
        "exec",
        "--user",
        "10001:10001",
        "agent-container",
    ]
    assert "/opt/agent-memory-lab/raw-tools" in docker_calls[1][-1]


def test_isolated_docker_private_state_port_rejects_writable_agent_parent_mount(
    tmp_path,
) -> None:
    def runner(arguments, **kwargs):
        if arguments[1:3] == ["exec", "--user"]:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return subprocess.CompletedProcess(
            arguments,
            0,
            _docker_inspection(agent_read_only_mount=False),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=HookLiveProvider.CLAUDE,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is False


def test_isolated_docker_private_state_port_rejects_nonexact_raw_tool_mask(
    tmp_path,
) -> None:
    def runner(arguments, **kwargs):
        if arguments[1:3] == ["exec", "--user"]:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return subprocess.CompletedProcess(
            arguments,
            0,
            _docker_inspection(raw_tool_mask_size_bytes=128 * 1024),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=HookLiveProvider.CLAUDE,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is False


@pytest.mark.parametrize(
    "unsafe_case",
    (
        "extra-fowner",
        "extra-dac-override",
        "missing-capability",
        "privileged",
        "duplicate",
        "lowercase",
        "reordered",
    ),
)
def test_isolated_docker_private_state_port_rejects_nonexact_agent_capabilities(
    tmp_path,
    unsafe_case: str,
) -> None:
    exact = [
        "CAP_CHOWN",
        "CAP_DAC_READ_SEARCH",
        "CAP_KILL",
        "CAP_SETGID",
        "CAP_SETUID",
    ]
    privileged = False
    if unsafe_case == "extra-fowner":
        exact.append("CAP_FOWNER")
    elif unsafe_case == "extra-dac-override":
        exact.append("CAP_DAC_OVERRIDE")
    elif unsafe_case == "missing-capability":
        exact.remove("CAP_KILL")
    elif unsafe_case == "privileged":
        privileged = True
    elif unsafe_case == "duplicate":
        exact.append("CAP_CHOWN")
    elif unsafe_case == "lowercase":
        exact[0] = "cap_chown"
    else:
        exact[0], exact[1] = exact[1], exact[0]

    def runner(arguments, **kwargs):
        if arguments[1:3] == ["exec", "--user"]:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return subprocess.CompletedProcess(
            arguments,
            0,
            _docker_inspection(
                agent_cap_add=tuple(exact),
                agent_privileged=privileged,
            ),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=HookLiveProvider.CLAUDE,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is False


@pytest.mark.parametrize("unsafe_case", ("agent-capabilities", "privileged"))
def test_isolated_docker_private_state_port_rejects_sidecar_capability_escalation(
    tmp_path,
    unsafe_case: str,
) -> None:
    sidecar_cap_add = (
        (
            "CAP_CHOWN",
            "CAP_DAC_READ_SEARCH",
            "CAP_KILL",
            "CAP_SETGID",
            "CAP_SETUID",
        )
        if unsafe_case == "agent-capabilities"
        else None
    )

    def runner(arguments, **kwargs):
        if arguments[1:3] == ["exec", "--user"]:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return subprocess.CompletedProcess(
            arguments,
            0,
            _docker_inspection(
                sidecar_cap_add=sidecar_cap_add,
                sidecar_privileged=unsafe_case == "privileged",
            ),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=HookLiveProvider.CLAUDE,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is False


@pytest.mark.parametrize("unsafe_mutation", ("security-option", "private-tmpfs-option"))
def test_isolated_docker_private_state_port_rejects_extra_unsafe_sidecar_options(
    tmp_path,
    unsafe_mutation: str,
) -> None:
    inspection = json.loads(_docker_inspection())
    sidecar_host = inspection[0]["HostConfig"]
    if unsafe_mutation == "security-option":
        sidecar_host["SecurityOpt"].append("seccomp=unconfined")
    else:
        sidecar_host["Tmpfs"]["/run/agent-memory-lab/hook-dispatch"] += ",suid"

    def runner(arguments, **kwargs):
        return subprocess.CompletedProcess(
            arguments,
            0,
            json.dumps(inspection, separators=(",", ":"), sort_keys=True),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=HookLiveProvider.CLAUDE,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is False


def test_isolated_docker_private_state_port_accepts_real_codex_seccomp_inspection(
    tmp_path,
) -> None:
    def runner(arguments, **kwargs):
        if arguments[1:3] == ["exec", "--user"]:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return subprocess.CompletedProcess(
            arguments,
            0,
            _docker_inspection(agent_security_options=_approved_codex_inspected_security_options()),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=HookLiveProvider.CODEX,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is True


@pytest.mark.parametrize(
    "unsafe_case",
    (
        "claude-with-codex-seccomp",
        "codex-without-seccomp",
        "codex-with-profile-drift",
        "codex-with-extra-option",
        "codex-unconfined",
    ),
)
def test_isolated_docker_private_state_port_rejects_nonexact_provider_security(
    tmp_path,
    unsafe_case: str,
) -> None:
    provider = HookLiveProvider.CODEX
    security_options = list(_approved_codex_inspected_security_options())
    if unsafe_case == "claude-with-codex-seccomp":
        provider = HookLiveProvider.CLAUDE
    elif unsafe_case == "codex-without-seccomp":
        security_options = ["no-new-privileges"]
    elif unsafe_case == "codex-with-profile-drift":
        profile = json.loads(security_options[0].removeprefix("seccomp="))
        profile["defaultErrnoRet"] = 2
        security_options[0] = "seccomp=" + json.dumps(
            profile,
            separators=(",", ":"),
        )
    elif unsafe_case == "codex-with-extra-option":
        security_options.append("apparmor=unconfined")
    else:
        security_options[0] = "seccomp=unconfined"

    def runner(arguments, **kwargs):
        return subprocess.CompletedProcess(
            arguments,
            0,
            _docker_inspection(agent_security_options=tuple(security_options)),
            "",
        )

    port = IsolatedDockerPrivateHookProbeStateCommandPort(
        docker=IsolatedDockerClient(tmp_path / "docker", runner=runner),
        agent_provider=provider,
        agent_container_name="agent-container",
        hook_sidecar_container_name="hook-sidecar",
    )

    assert port.prove_nested_tmpfs_boundary() is False


class _PrivateStateCommandPort:
    def __init__(self, *, topology_proven: bool = True) -> None:
        self.topology_proven = topology_proven
        self.events: list[object] = []

    def prove_nested_tmpfs_boundary(self) -> bool:
        self.events.append("topology")
        return self.topology_proven

    def stage_private_state(self, serialized_nonce: bytes) -> bytes:
        self.events.append(("stage", serialized_nonce))
        return json.dumps(
            {
                "created_with_o_excl": True,
                "file_fsynced": True,
                "file_mode": "0600",
                "link_count_one": True,
                "opened_with_o_nofollow": True,
                "owner_gid": 0,
                "owner_uid": 0,
                "parent_fsynced": True,
                "stop_marker_absent_before_strategy": True,
                "stop_marker_reset_parent_fsynced": True,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")

    def prove_agent_private_path_absent(self, *, as_root: bool) -> bool:
        self.events.append(("agent-absence", as_root))
        return True

    def destroy_private_state(self) -> bytes:
        self.events.append("destroy")
        return json.dumps(
            {
                "lstat_absence_proven": True,
                "parent_fsynced": True,
                "stop_marker_lstat_absence_proven": True,
                "stop_marker_parent_fsynced": True,
                "stop_marker_unlinked": True,
                "stop_marker_was_present": True,
                "unlinked": True,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")


def test_private_state_lifecycle_proves_exact_stage_and_destroy_from_real_runtime_port() -> None:
    port = _PrivateStateCommandPort()
    lifecycle = DockerPrivateHookProbeStateLifecycle(port=port)
    strategy = HookImplementationStrategy.CLI_RESUME
    plan = PrivateContextNoncePlan("AML-HOOK-CONTEXT-0123456789abcdef0123456789abcdef")

    assert lifecycle.prove_topology() is True
    staged = lifecycle.stage(strategy, plan=plan)
    destroyed = lifecycle.destroy(strategy, plan=plan)

    assert staged.context_nonce_sha256 == plan.context_nonce_sha256
    assert staged.private_path == PRIVATE_CONTEXT_NONCE_PATH
    assert staged.link_count_one is True
    assert staged.agent_nonce_file_not_visible is True
    assert staged.socket_volume_nonce_file_absent is True
    assert staged.stop_marker_path == PRIVATE_STOP_MARKER_PATH
    assert destroyed.context_nonce_sha256 == plan.context_nonce_sha256
    assert destroyed.stop_marker_was_present is True
    assert destroyed.stop_marker_unlinked is True
    assert port.events == [
        "topology",
        ("stage", plan.serialized_file_content),
        ("agent-absence", False),
        ("agent-absence", True),
        "destroy",
    ]


@pytest.mark.parametrize(
    "mutator",
    (
        lambda value: {**value, "owner_uid": 10001},
        lambda value: {**value, "link_count_one": False},
        lambda value: {**value, "unexpected": True},
    ),
)
def test_private_state_lifecycle_rejects_untrusted_stage_claims(mutator) -> None:
    class InvalidPort(_PrivateStateCommandPort):
        def stage_private_state(self, serialized_nonce: bytes) -> bytes:
            valid = json.loads(super().stage_private_state(serialized_nonce))
            return json.dumps(mutator(valid), separators=(",", ":"), sort_keys=True).encode()

    lifecycle = DockerPrivateHookProbeStateLifecycle(port=InvalidPort())
    assert lifecycle.prove_topology() is True

    with pytest.raises(ValueError, match="stage evidence"):
        lifecycle.stage(
            HookImplementationStrategy.CLI_RESUME,
            plan=PrivateContextNoncePlan("AML-HOOK-CONTEXT-fedcba9876543210fedcba9876543210"),
        )


class _ProviderRuntime:
    def __init__(self) -> None:
        self.events: list[str] = []

    def open(self, *, request, probe_assets, isolation_plan) -> ProductionHookRuntimeNames:
        assert request.provider is HookLiveProvider.CLAUDE
        assert probe_assets.provider == "claude"
        assert isolation_plan == build_production_hook_isolation_plan()
        self.events.append("provider-open")
        return ProductionHookRuntimeNames(
            agent_container_name="claude-agent",
            model_gateway_name="claude-model",
            oauth_gateway_name="claude-oauth",
        )

    def prove_declared_routes(self) -> bool:
        return True

    def bootstrap_official_user_assisted(self) -> bool:
        return True

    def supports_long_lived_command_contract(self) -> bool:
        return True

    def activate_strategy(self, strategy, *, hard_timeout_seconds: int) -> bool:
        return True

    def execute_strategy(self, plan: ProductionHookStrategyPlan) -> ProductionHookRawCapture:
        raise AssertionError("not used by this contract test")

    def close_strategy(self, strategy, *, before_usage_seal):
        assert before_usage_seal(1.0) is True
        return ProductionHookProviderCloseEvidence(
            barrier_completed=True,
            provider_lifecycle_end_observed=True,
            sealed_and_revoked=True,
        )

    def export_sanitized_capture(
        self,
        strategy,
        *,
        turn_observations: tuple[ProductionHookTurnObservation, ...],
        private_hook_probe_state_stage_evidence,
        private_hook_probe_state_destroy_evidence,
        provider_lifecycle_end_observed,
    ) -> bytes:
        raise AssertionError("not used by this contract test")

    def validate_model_gateway_capture(self, strategy, capture: bytes) -> bool:
        return True

    def close_resources(self) -> bool:
        self.events.append("provider-close")
        return True


def test_private_state_bound_runtime_rejects_provider_identity_mismatch_before_open() -> None:
    provider_runtime = _ProviderRuntime()
    runtime = PrivateStateBoundProductionHookRuntime(
        provider=HookLiveProvider.CLAUDE,
        provider_runtime=provider_runtime,
        private_state_factory=lambda _names: DockerPrivateHookProbeStateLifecycle(
            port=_PrivateStateCommandPort()
        ),
    )

    with pytest.raises(ValueError, match="input is invalid"):
        runtime.open(
            request=build_provider_live_request(HookLiveProvider.CODEX),
            probe_assets=build_provider_hook_probe_assets("codex"),
            isolation_plan=build_production_hook_isolation_plan(),
        )

    assert provider_runtime.events == []
    assert runtime.close_resources() is True


def test_private_state_bound_runtime_is_lazy_and_binds_topology_before_open_returns() -> None:
    provider_runtime = _ProviderRuntime()
    port = _PrivateStateCommandPort()
    factory_calls: list[ProductionHookRuntimeNames] = []

    def build_private_state(names: ProductionHookRuntimeNames):
        factory_calls.append(names)
        return DockerPrivateHookProbeStateLifecycle(port=port)

    runtime = PrivateStateBoundProductionHookRuntime(
        provider=HookLiveProvider.CLAUDE,
        provider_runtime=provider_runtime,
        private_state_factory=build_private_state,
    )
    assert provider_runtime.events == []
    assert factory_calls == []

    request = build_provider_live_request(HookLiveProvider.CLAUDE)
    names = runtime.open(
        request=request,
        probe_assets=build_provider_hook_probe_assets("claude"),
        isolation_plan=build_production_hook_isolation_plan(),
    )

    assert names.agent_container_name == "claude-agent"
    assert provider_runtime.events == ["provider-open"]
    assert factory_calls == [names]
    assert port.events == ["topology"]
    assert runtime.close_resources() is True
    assert provider_runtime.events == ["provider-open", "provider-close"]


def test_private_state_bound_runtime_reports_exact_sidecar_mount_gate() -> None:
    provider_runtime = _ProviderRuntime()
    runtime = PrivateStateBoundProductionHookRuntime(
        provider=HookLiveProvider.CLAUDE,
        provider_runtime=provider_runtime,
        private_state_factory=lambda _names: DockerPrivateHookProbeStateLifecycle(
            port=_PrivateStateCommandPort(topology_proven=False)
        ),
    )
    request = build_provider_live_request(HookLiveProvider.CLAUDE)

    with pytest.raises(ProviderHookLiveGateFailed) as raised:
        runtime.open(
            request=request,
            probe_assets=build_provider_hook_probe_assets("claude"),
            isolation_plan=build_production_hook_isolation_plan(),
        )

    assert raised.value.kind == "hook_sidecar_mount_unproven"
    assert raised.value.strategy is None
    assert runtime.close_resources() is True


def test_private_state_bound_runtime_closes_provider_after_partial_open_failure() -> None:
    class PartialOpenRuntime(_ProviderRuntime):
        def open(self, *, request, probe_assets, isolation_plan):
            self.events.append("provider-open-partial")
            raise RuntimeError("untrusted-provider-detail")

    provider_runtime = PartialOpenRuntime()
    runtime = PrivateStateBoundProductionHookRuntime(
        provider=HookLiveProvider.CLAUDE,
        provider_runtime=provider_runtime,
        private_state_factory=lambda _names: (_ for _ in ()).throw(AssertionError()),
    )

    with pytest.raises(RuntimeError, match="untrusted-provider-detail"):
        runtime.open(
            request=build_provider_live_request(HookLiveProvider.CLAUDE),
            probe_assets=build_provider_hook_probe_assets("claude"),
            isolation_plan=build_production_hook_isolation_plan(),
        )

    assert runtime.close_resources() is True
    assert provider_runtime.events == ["provider-open-partial", "provider-close"]


def test_private_state_bound_runtime_attempts_provider_cleanup_when_nonce_is_active() -> None:
    provider_runtime = _ProviderRuntime()
    lifecycle = DockerPrivateHookProbeStateLifecycle(port=_PrivateStateCommandPort())
    runtime = PrivateStateBoundProductionHookRuntime(
        provider=HookLiveProvider.CLAUDE,
        provider_runtime=provider_runtime,
        private_state_factory=lambda _names: lifecycle,
    )
    request = build_provider_live_request(HookLiveProvider.CLAUDE)
    runtime.open(
        request=request,
        probe_assets=build_provider_hook_probe_assets("claude"),
        isolation_plan=build_production_hook_isolation_plan(),
    )
    plan = PrivateContextNoncePlan(request.context_nonce)
    runtime.stage_private_hook_probe_state(
        HookImplementationStrategy.CLI_RESUME,
        plan=plan,
    )

    assert runtime.close_resources() is False
    assert provider_runtime.events[-1] == "provider-close"


def test_claude_surface_can_cross_default_mount_gate_only_with_paired_live_dependencies() -> None:
    provider_runtime = _ProviderRuntime()
    port = _PrivateStateCommandPort()
    surface = build_claude_production_hook_live_surface(
        provider_runtime=provider_runtime,
        private_state_factory=lambda _names: DockerPrivateHookProbeStateLifecycle(port=port),
    )

    with pytest.raises(ProviderHookLiveGateFailed) as raised:
        surface.run(build_provider_live_request(HookLiveProvider.CLAUDE))

    assert raised.value.kind == "live_execution_failed"
    assert provider_runtime.events == ["provider-open"]
    assert port.events[0] == "topology"
    assert any(event == "destroy" for event in port.events)
    assert surface.close() is True
    assert provider_runtime.events == ["provider-open", "provider-close"]


def test_provider_surface_rejects_half_configured_live_dependency_pair() -> None:
    with pytest.raises(ValueError, match="must be paired"):
        build_claude_production_hook_live_surface(provider_runtime=_ProviderRuntime())
