"""Shared fail-closed lifecycle for provider-native hook live adapters.

This module owns no provider credential and performs no external action at import
time.  A provider-specific runtime supplies the already-reviewed declared-gateway
and official user-assisted OAuth capabilities. The adapter keeps provider bytes
inside one bounded mutable owner, clears that owner without claiming Python heap
erasure, and closes every strategy through the same REVOKING barrier.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
    codex_workspace_write_seccomp_inspection_is_exact,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    ProjectOAuthProviderLifecycleEvidence,
)
from tools.feasibility_checks._support.container_credential_store import (
    CREDENTIAL_STORE_ROOT_CAPABILITIES,
    CREDENTIAL_STORE_TMPFS_OPTIONS,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PRIVATE_STOP_MARKER_PATH,
    PrivateContextNoncePlan,
    PrivateHookProbeStateDestroyEvidence,
    PrivateHookProbeStateStageEvidence,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
    ProviderHookLiveGateFailed,
    ProviderHookLiveRequest,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    ProviderHookProbeAssets,
)
from tools.production_runtime_image.constants import RAW_TOOL_ROOT

_SAFE_DOCKER_NAME_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
)
_CREDENTIAL_STORE_TMPFS_OPTIONS = f"{CREDENTIAL_STORE_TMPFS_OPTIONS},size=64m"
_INSPECTED_CREDENTIAL_STORE_ROOT_CAPABILITIES = tuple(
    f"CAP_{capability}" for capability in CREDENTIAL_STORE_ROOT_CAPABILITIES
)
_RAW_TOOL_MASK_MOUNT_OPTIONS = (
    f"type=tmpfs,destination={RAW_TOOL_ROOT},tmpfs-mode=0700,tmpfs-size=64k"
)
_CLOSE_BARRIER_OPERATIONS = frozenset(
    {
        "grant_revoke_started",
        "agent_processes_stopped",
        "inflight_requests_cancelled",
        "streams_drained",
        "quiescence_observed",
        "before_usage_seal_completed",
        "usage_sealed",
        "grant_revoked",
        "private_state_stage",
        "strategy_activation",
        "strategy_activation_precondition",
        "strategy_activation_deadline",
        "strategy_activation_dispatch_prefix",
        "strategy_activation_process_transport",
        "strategy_activation_gateway_activation",
    }
)
_RAW_TOOL_AGENT_BOUNDARY_SCRIPT = r"""
import os
import stat

root = "/opt/agent-memory-lab/raw-tools"
raw_tool = root + "/aiwiki-toolkit.pyz"
public_client = "/usr/local/bin/aiwiki-toolkit"
mediator_socket = "/run/agent-memory-lab/aiwiki-toolkit.sock"
observed = os.lstat(root)
raw_list_denied = False
raw_read_denied = False
try:
    os.listdir(root)
except OSError:
    raw_list_denied = True
try:
    descriptor = os.open(raw_tool, os.O_RDONLY | os.O_NOFOLLOW)
except OSError:
    raw_read_denied = True
else:
    os.close(descriptor)
valid = (
    stat.S_ISDIR(observed.st_mode)
    and stat.S_IMODE(observed.st_mode) == 0o700
    and observed.st_uid == 0
    and observed.st_gid == 0
    and os.path.ismount(root)
    and raw_list_denied
    and raw_read_denied
    and os.path.isfile(public_client)
    and os.access(public_client, os.X_OK)
    and not os.path.lexists(mediator_socket)
)
raise SystemExit(0 if valid else 1)
""".strip()
_PRIVATE_STATE_MAXIMUM_OUTPUT_BYTES = 4096
_PRIVATE_STATE_COMMAND_TIMEOUT_SECONDS = 20.0
_PRIVATE_STATE_NONCE_PATTERN = re.compile(rb"AML-HOOK-CONTEXT-[0-9a-f]{32}\n\Z")
_PRIVATE_STATE_STAGE_SCRIPT = r"""
import json, os, stat, sys

root = "/run/agent-memory-lab/hook-dispatch"
nonce_path = root + "/context-nonce"
stop_path = root + "/stop-probe-fired"
content = sys.stdin.buffer.read(129)
if (
    len(content) != 50
    or not content.startswith(b"AML-HOOK-CONTEXT-")
    or not content.endswith(b"\n")
):
    raise SystemExit(64)
if os.path.lexists(stop_path):
    raise SystemExit(65)
parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(parent)
finally:
    os.close(parent)
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
descriptor = os.open(nonce_path, flags, 0o600)
try:
    os.fchmod(descriptor, 0o600)
    os.fchown(descriptor, 0, 0)
    offset = 0
    while offset < len(content):
        written = os.write(descriptor, content[offset:])
        if written <= 0:
            raise OSError
        offset += written
    os.fsync(descriptor)
    opened = os.fstat(descriptor)
finally:
    os.close(descriptor)
parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(parent)
finally:
    os.close(parent)
observed = os.lstat(nonce_path)
valid = (
    stat.S_ISREG(opened.st_mode)
    and stat.S_ISREG(observed.st_mode)
    and stat.S_IMODE(opened.st_mode) == 0o600
    and stat.S_IMODE(observed.st_mode) == 0o600
    and opened.st_uid == observed.st_uid == 0
    and opened.st_gid == observed.st_gid == 0
    and opened.st_nlink == observed.st_nlink == 1
    and opened.st_dev == observed.st_dev
    and opened.st_ino == observed.st_ino
    and opened.st_size == observed.st_size == len(content)
)
if not valid:
    raise SystemExit(66)
print(json.dumps({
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
}, sort_keys=True, separators=(",", ":")))
""".strip()
_PRIVATE_STATE_DESTROY_SCRIPT = r"""
import json, os, stat

root = "/run/agent-memory-lab/hook-dispatch"
nonce_path = root + "/context-nonce"
stop_path = root + "/stop-probe-fired"
nonce = os.lstat(nonce_path)
if (
    not stat.S_ISREG(nonce.st_mode)
    or stat.S_IMODE(nonce.st_mode) != 0o600
    or nonce.st_uid != 0
    or nonce.st_gid != 0
    or nonce.st_nlink != 1
):
    raise SystemExit(64)
os.unlink(nonce_path)
stop_present = os.path.lexists(stop_path)
if stop_present:
    stop = os.lstat(stop_path)
    if (
        not stat.S_ISREG(stop.st_mode)
        or stat.S_IMODE(stop.st_mode) != 0o600
        or stop.st_uid != 0
        or stop.st_gid != 0
        or stop.st_nlink != 1
    ):
        raise SystemExit(65)
    os.unlink(stop_path)
parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(parent)
finally:
    os.close(parent)
nonce_absent = not os.path.lexists(nonce_path)
stop_absent = not os.path.lexists(stop_path)
if not nonce_absent or not stop_absent:
    raise SystemExit(66)
print(json.dumps({
    "lstat_absence_proven": nonce_absent,
    "parent_fsynced": True,
    "stop_marker_lstat_absence_proven": stop_absent,
    "stop_marker_parent_fsynced": True,
    "stop_marker_unlinked": stop_present,
    "stop_marker_was_present": stop_present,
    "unlinked": True,
}, sort_keys=True, separators=(",", ":")))
""".strip()
_PRIVATE_STATE_AGENT_ABSENCE_SCRIPT = (
    "import os; raise SystemExit(0 if not os.path.lexists("
    "'/run/agent-memory-lab/hook-dispatch/context-nonce') else 1)"
)


@dataclass(frozen=True)
class ProductionHookIsolationPlan:
    """The one admitted container boundary for H2 production-image evidence."""

    agent_user: str = "10001:10001"
    agent_read_only: bool = True
    agent_network_mode: str = "internal-declared-gateways-only"
    agent_hook_socket_mount_read_only: bool = True
    agent_home_storage: str = "tmpfs"
    agent_workspace_storage: str = "tmpfs"
    agent_credential_storage: str = "tmpfs"
    sidecar_user: str = "0:0"
    sidecar_read_only: bool = True
    sidecar_network_mode: str = "none"
    sidecar_private_state_storage: str = "tmpfs"
    host_mounts: tuple[str, ...] = ()
    log_driver: str = "none"
    codex_agent_seccomp_contract_id: str = CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID
    codex_agent_seccomp_profile_content_sha256: str = CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256

    def __post_init__(self) -> None:
        if (
            self.agent_user,
            self.agent_read_only,
            self.agent_network_mode,
            self.agent_hook_socket_mount_read_only,
            self.agent_home_storage,
            self.agent_workspace_storage,
            self.agent_credential_storage,
            self.sidecar_user,
            self.sidecar_read_only,
            self.sidecar_network_mode,
            self.sidecar_private_state_storage,
            self.host_mounts,
            self.log_driver,
            self.codex_agent_seccomp_contract_id,
            self.codex_agent_seccomp_profile_content_sha256,
        ) != (
            "10001:10001",
            True,
            "internal-declared-gateways-only",
            True,
            "tmpfs",
            "tmpfs",
            "tmpfs",
            "0:0",
            True,
            "none",
            "tmpfs",
            (),
            "none",
            CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
            CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
        ):
            raise ValueError("production hook isolation plan must remain exact")

    def build_agent_create_options(
        self,
        *,
        provider: HookLiveProvider,
        internal_network_name: str,
        socket_volume_name: str,
        codex_seccomp_security_opt: str | None = None,
    ) -> tuple[str, ...]:
        """Build the security-relevant Docker options for the Agent container."""

        if type(provider) is not HookLiveProvider:
            raise ValueError("Agent create provider must be exact")
        if provider is HookLiveProvider.CODEX:
            if (
                type(codex_seccomp_security_opt) is not str
                or not codex_seccomp_security_opt.startswith("seccomp=/")
                or "\x00" in codex_seccomp_security_opt
                or any(
                    forbidden in codex_seccomp_security_opt.casefold()
                    for forbidden in ("unconfined", "bypass")
                )
            ):
                raise ValueError("Codex Agent create requires one staged seccomp security option")
        elif codex_seccomp_security_opt is not None:
            raise ValueError("the staged Codex seccomp option is Codex-only")
        _require_docker_name(internal_network_name, label="internal network")
        _require_docker_name(socket_volume_name, label="hook socket volume")
        provider_seccomp_options = (
            ("--security-opt", codex_seccomp_security_opt)
            if provider is HookLiveProvider.CODEX
            else ()
        )
        return (
            "--read-only",
            "--network",
            internal_network_name,
            "--user",
            self.agent_user,
            "--cap-drop",
            "ALL",
            *tuple(
                argument
                for capability in CREDENTIAL_STORE_ROOT_CAPABILITIES
                for argument in ("--cap-add", capability)
            ),
            *provider_seccomp_options,
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "512",
            "--memory",
            "2g",
            "--cpus",
            "2",
            "--tmpfs",
            "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=64m",
            "--tmpfs",
            "/workspace:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700,size=256m",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777,size=64m",
            "--tmpfs",
            _CREDENTIAL_STORE_TMPFS_OPTIONS,
            "--mount",
            _RAW_TOOL_MASK_MOUNT_OPTIONS,
            "--mount",
            (f"type=volume,source={socket_volume_name},destination=/run/agent-memory-lab,readonly"),
            "--log-driver",
            self.log_driver,
        )

    def build_sidecar_create_options(
        self,
        *,
        socket_volume_name: str,
        source_volume_name: str,
    ) -> tuple[str, ...]:
        """Build the root-private, networkless hook-sidecar Docker options."""

        _require_docker_name(socket_volume_name, label="hook socket volume")
        _require_docker_name(source_volume_name, label="hook source volume")
        return (
            "--read-only",
            "--network",
            self.sidecar_network_mode,
            "--user",
            self.sidecar_user,
            "--group-add",
            "10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=16m",
            "--tmpfs",
            "/run/agent-memory-lab/hook-dispatch:rw,exec,nosuid,nodev,mode=0700,size=8m",
            "--mount",
            f"type=volume,source={socket_volume_name},destination=/run/agent-memory-lab",
            "--mount",
            (
                f"type=volume,source={source_volume_name},"
                "destination=/opt/agent-memory-lab/hook-input,readonly"
            ),
            "--log-driver",
            self.log_driver,
        )


def build_production_hook_isolation_plan() -> ProductionHookIsolationPlan:
    """Return a fresh immutable copy of the exact H2 container boundary."""

    return ProductionHookIsolationPlan()


@dataclass(frozen=True)
class ProductionHookRuntimeNames:
    """Opaque disposable names needed to build exact provider Docker exec argv."""

    agent_container_name: str
    model_gateway_name: str
    oauth_gateway_name: str

    def __post_init__(self) -> None:
        values = (
            self.agent_container_name,
            self.model_gateway_name,
            self.oauth_gateway_name,
        )
        for label, value in zip(
            ("agent container", "model gateway", "OAuth gateway"),
            values,
            strict=True,
        ):
            _require_docker_name(value, label=label)
        if len(set(values)) != len(values):
            raise ValueError("production hook runtime names must differ")


DeferredResumeBuilder = Callable[[str], tuple[str, ...]]


@dataclass(frozen=True)
class ProductionHookStrategyPlan:
    """Exact host-side command plan for one provider implementation strategy."""

    provider: HookLiveProvider
    strategy: HookImplementationStrategy
    docker_exec_argument_sets: tuple[tuple[str, ...], ...]
    prompts: tuple[str, str]
    context_nonce: str
    hard_timeout_seconds: int
    maximum_model_turns: int
    resume_requires_first_turn_identity: bool = False
    deferred_resume_builder: DeferredResumeBuilder | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        if type(self.provider) is not HookLiveProvider:
            raise ValueError("strategy provider must be exact")
        if type(self.strategy) is not HookImplementationStrategy:
            raise ValueError("strategy kind must be exact")
        if (
            type(self.docker_exec_argument_sets) is not tuple
            or not self.docker_exec_argument_sets
            or any(
                type(arguments) is not tuple
                or not arguments
                or any(
                    type(value) is not str or not value or "\x00" in value for value in arguments
                )
                for arguments in self.docker_exec_argument_sets
            )
        ):
            raise ValueError("strategy Docker exec arguments are invalid")
        if (
            type(self.prompts) is not tuple
            or len(self.prompts) != 2
            or any(
                type(prompt) is not str or not prompt or "\x00" in prompt for prompt in self.prompts
            )
        ):
            raise ValueError("strategy prompts are invalid")
        if not isinstance(self.context_nonce, str) or not self.context_nonce.startswith(
            "AML-HOOK-CONTEXT-"
        ):
            raise ValueError("strategy context nonce is invalid")
        if type(self.hard_timeout_seconds) is not int or self.hard_timeout_seconds != 300:
            raise ValueError("strategy hard timeout must match H2")
        if type(self.maximum_model_turns) is not int or self.maximum_model_turns != 5:
            raise ValueError("strategy model-turn bound must match H2")
        if type(self.resume_requires_first_turn_identity) is not bool:
            raise ValueError("resume identity flag must be exact")
        if self.resume_requires_first_turn_identity != (self.deferred_resume_builder is not None):
            raise ValueError("deferred resume builder and identity flag must agree")

    def build_deferred_resume_arguments(self, provider_identity: str) -> tuple[str, ...]:
        """Resolve only Codex CLI-resume argv after its first sanitized thread id."""

        if self.deferred_resume_builder is None:
            raise RuntimeError("strategy has no deferred resume command")
        arguments = self.deferred_resume_builder(provider_identity)
        if type(arguments) is not tuple or not arguments:
            raise RuntimeError("deferred resume command is invalid")
        return arguments


@dataclass
class ProductionHookRawCapture:
    """The only bounded owner allowed to carry provider process bytes."""

    turn_outputs: tuple[bytearray, ...]
    stderr: bytearray

    def __post_init__(self) -> None:
        if (
            type(self.turn_outputs) is not tuple
            or len(self.turn_outputs) != 2
            or any(type(value) is not bytearray or not value for value in self.turn_outputs)
            or type(self.stderr) is not bytearray
        ):
            raise ValueError("production hook raw capture is invalid")

    def release_owned_buffers(self) -> None:
        """Clear the mutable owner; this is not a whole-process memory-erasure claim."""

        for value in (*self.turn_outputs, self.stderr):
            value[:] = b"\x00" * len(value)
            value.clear()


@dataclass(frozen=True)
class ProductionHookTurnObservation:
    """Provider-neutral effect bits retained after raw output destruction."""

    provider_identity_sha256: str
    model_turn_count: int
    tool_action_count: int
    assistant_message_count: int
    context_effect_observed_by_event: tuple[tuple[str, bool], ...]

    def __post_init__(self) -> None:
        if (
            type(self.provider_identity_sha256) is not str
            or len(self.provider_identity_sha256) != 64
            or any(
                character not in "0123456789abcdef" for character in self.provider_identity_sha256
            )
        ):
            raise ValueError("provider identity digest is invalid")
        for name in ("model_turn_count", "tool_action_count", "assistant_message_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if (
            type(self.context_effect_observed_by_event) is not tuple
            or tuple(event for event, _observed in self.context_effect_observed_by_event)
            != CONTEXT_EFFECT_EVENTS
            or any(
                type(observed) is not bool
                for _event, observed in self.context_effect_observed_by_event
            )
        ):
            raise ValueError("context effect observations must cover the exact four events")


@dataclass(frozen=True)
class ProductionHookProviderCloseEvidence:
    """Provider-neutral proof that the authoritative close barrier reached REVOKED."""

    barrier_completed: bool
    provider_lifecycle_end_observed: bool
    sealed_and_revoked: bool

    def __post_init__(self) -> None:
        if not all(
            type(value) is bool and value is True
            for value in (
                self.barrier_completed,
                self.provider_lifecycle_end_observed,
                self.sealed_and_revoked,
            )
        ):
            raise ValueError("production hook provider close evidence is incomplete")


@dataclass(frozen=True)
class ProductionHookStrategyCloseEvidence:
    """Bind provider REVOKED evidence to exact nested-tmpfs destruction evidence."""

    provider: ProductionHookProviderCloseEvidence
    private_state: PrivateHookProbeStateDestroyEvidence

    def __post_init__(self) -> None:
        if (
            type(self.provider) is not ProductionHookProviderCloseEvidence
            or type(self.private_state) is not PrivateHookProbeStateDestroyEvidence
        ):
            raise ValueError("production hook strategy close evidence is invalid")

    def proves(self, plan: PrivateContextNoncePlan) -> bool:
        return (
            type(plan) is PrivateContextNoncePlan
            and self.provider.barrier_completed is True
            and self.provider.provider_lifecycle_end_observed is True
            and self.provider.sealed_and_revoked is True
            and self.private_state.proves(plan) is True
        )


class ProductionHookRuntime(Protocol):
    """Provider-local Docker/gateway/OAuth port; it accepts no host credential."""

    def open(
        self,
        *,
        request: ProviderHookLiveRequest,
        probe_assets: ProviderHookProbeAssets,
        isolation_plan: ProductionHookIsolationPlan,
    ) -> ProductionHookRuntimeNames: ...

    def prove_declared_routes(self) -> bool: ...

    def bootstrap_official_user_assisted(self) -> bool: ...

    def supports_long_lived_command_contract(self) -> bool: ...

    def activate_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        hard_timeout_seconds: int,
    ) -> bool: ...

    def execute_strategy(
        self,
        plan: ProductionHookStrategyPlan,
    ) -> ProductionHookRawCapture: ...

    def stage_private_hook_probe_state(
        self,
        strategy: HookImplementationStrategy,
        *,
        plan: PrivateContextNoncePlan,
    ) -> PrivateHookProbeStateStageEvidence: ...

    def close_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        plan: PrivateContextNoncePlan,
    ) -> ProductionHookStrategyCloseEvidence: ...

    def export_sanitized_capture(
        self,
        strategy: HookImplementationStrategy,
        *,
        turn_observations: tuple[ProductionHookTurnObservation, ...],
        private_hook_probe_state_stage_evidence: PrivateHookProbeStateStageEvidence,
        private_hook_probe_state_destroy_evidence: PrivateHookProbeStateDestroyEvidence,
        provider_lifecycle_end_observed: bool,
    ) -> bytes: ...

    def validate_model_gateway_capture(
        self,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool: ...

    def close_resources(self) -> bool: ...

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence: ...


class PrivateHookProbeStateCommandPort(Protocol):
    """Small sanitized command interface to one already-open Docker topology."""

    def prove_nested_tmpfs_boundary(self) -> bool: ...

    def stage_private_state(self, serialized_nonce: bytes) -> bytes: ...

    def prove_agent_private_path_absent(self, *, as_root: bool) -> bool: ...

    def destroy_private_state(self) -> bytes: ...


BinaryProcessRunner = Callable[..., subprocess.CompletedProcess[bytes]]


class IsolatedDockerPrivateHookProbeStateCommandPort:
    """Execute fixed private-state scripts through one credential-free Docker client."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        agent_provider: HookLiveProvider,
        agent_container_name: str,
        hook_sidecar_container_name: str,
        process_runner: BinaryProcessRunner = subprocess.run,
    ) -> None:
        if not isinstance(docker, IsolatedDockerClient):
            raise TypeError("docker must be an IsolatedDockerClient")
        if type(agent_provider) is not HookLiveProvider:
            raise TypeError("Agent provider must be exact")
        _require_docker_name(agent_container_name, label="Agent container")
        _require_docker_name(hook_sidecar_container_name, label="hook sidecar container")
        if agent_container_name == hook_sidecar_container_name:
            raise ValueError("Agent and hook sidecar containers must differ")
        if not callable(process_runner):
            raise TypeError("process_runner must be callable")
        self._docker = docker
        self._agent_provider = agent_provider
        self._agent_container_name = agent_container_name
        self._hook_sidecar_container_name = hook_sidecar_container_name
        self._process_runner = process_runner

    def prove_nested_tmpfs_boundary(self) -> bool:
        try:
            completed = self._docker.run(
                "container",
                "inspect",
                self._hook_sidecar_container_name,
                self._agent_container_name,
                check=False,
            )
            if completed.returncode != 0 or completed.stderr or len(completed.stdout) > 1024 * 1024:
                return False
            value = json.loads(
                completed.stdout,
                object_pairs_hook=_strict_private_state_object,
                parse_constant=lambda _constant: (_ for _ in ()).throw(ValueError()),
            )
            if not _private_state_topology_is_exact(
                value,
                agent_provider=self._agent_provider,
                agent_container_name=self._agent_container_name,
                hook_sidecar_container_name=self._hook_sidecar_container_name,
            ):
                return False
            raw_tool_boundary = self._docker.run(
                "exec",
                "--user",
                "10001:10001",
                self._agent_container_name,
                "python3",
                "-c",
                _RAW_TOOL_AGENT_BOUNDARY_SCRIPT,
                check=False,
                timeout_seconds=_PRIVATE_STATE_COMMAND_TIMEOUT_SECONDS,
            )
            return (
                raw_tool_boundary.returncode == 0
                and raw_tool_boundary.stdout == ""
                and raw_tool_boundary.stderr == ""
            )
        except BaseException:
            return False

    def stage_private_state(self, serialized_nonce: bytes) -> bytes:
        if (
            type(serialized_nonce) is not bytes
            or _PRIVATE_STATE_NONCE_PATTERN.fullmatch(serialized_nonce) is None
        ):
            raise ValueError("private context nonce bytes are invalid")
        return self._run_sidecar_script(
            _PRIVATE_STATE_STAGE_SCRIPT,
            input_bytes=serialized_nonce,
        )

    def prove_agent_private_path_absent(self, *, as_root: bool) -> bool:
        if type(as_root) is not bool:
            raise TypeError("as_root must be an exact bool")
        try:
            completed = self._docker.run(
                "exec",
                "--user",
                "0:0" if as_root else "10001:10001",
                self._agent_container_name,
                "python3",
                "-c",
                _PRIVATE_STATE_AGENT_ABSENCE_SCRIPT,
                check=False,
                timeout_seconds=_PRIVATE_STATE_COMMAND_TIMEOUT_SECONDS,
            )
        except BaseException:
            return False
        return completed.returncode == 0 and completed.stdout == "" and completed.stderr == ""

    def destroy_private_state(self) -> bytes:
        return self._run_sidecar_script(
            _PRIVATE_STATE_DESTROY_SCRIPT,
            input_bytes=b"",
        )

    def _run_sidecar_script(self, script: str, *, input_bytes: bytes) -> bytes:
        try:
            completed = self._process_runner(
                [
                    self._docker.executable,
                    "exec",
                    "--interactive",
                    "--user",
                    "0:0",
                    self._hook_sidecar_container_name,
                    "python3",
                    "-c",
                    script,
                ],
                input=input_bytes,
                capture_output=True,
                timeout=_PRIVATE_STATE_COMMAND_TIMEOUT_SECONDS,
                check=False,
                env=self._docker.subprocess_environment(),
            )
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("private hook probe state command failed") from None
        if (
            type(completed.stdout) is not bytes
            or type(completed.stderr) is not bytes
            or completed.returncode != 0
            or completed.stderr
            or not 1 <= len(completed.stdout) <= _PRIVATE_STATE_MAXIMUM_OUTPUT_BYTES
        ):
            raise RuntimeError("private hook probe state command failed")
        return completed.stdout


class DockerPrivateHookProbeStateLifecycle:
    """Own one strategy's nonce/Stop state through a sanitized Docker command port."""

    def __init__(self, *, port: PrivateHookProbeStateCommandPort) -> None:
        for method_name in (
            "prove_nested_tmpfs_boundary",
            "stage_private_state",
            "prove_agent_private_path_absent",
            "destroy_private_state",
        ):
            if not callable(getattr(port, method_name, None)):
                raise TypeError("private hook probe state port is incomplete")
        self._port = port
        self._topology_proven = False
        self._active: tuple[HookImplementationStrategy, PrivateContextNoncePlan] | None = None

    @property
    def active(self) -> bool:
        return self._active is not None

    def prove_topology(self) -> bool:
        try:
            proven = self._port.prove_nested_tmpfs_boundary() is True
        except BaseException:
            proven = False
        self._topology_proven = proven
        return proven

    def stage(
        self,
        strategy: HookImplementationStrategy,
        *,
        plan: PrivateContextNoncePlan,
    ) -> PrivateHookProbeStateStageEvidence:
        if (
            self._topology_proven is not True
            or type(strategy) is not HookImplementationStrategy
            or type(plan) is not PrivateContextNoncePlan
            or self._active is not None
        ):
            raise RuntimeError("private hook probe state cannot be staged")
        self._active = (strategy, plan)
        try:
            raw = self._port.stage_private_state(plan.serialized_file_content)
            value = _parse_private_state_evidence(
                raw,
                expected_fields={
                    "created_with_o_excl",
                    "file_fsynced",
                    "file_mode",
                    "link_count_one",
                    "opened_with_o_nofollow",
                    "owner_gid",
                    "owner_uid",
                    "parent_fsynced",
                    "stop_marker_absent_before_strategy",
                    "stop_marker_reset_parent_fsynced",
                },
                label="stage",
            )
            if (
                value
                != {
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
                or any(
                    type(value[name]) is not bool
                    for name in (
                        "created_with_o_excl",
                        "file_fsynced",
                        "link_count_one",
                        "opened_with_o_nofollow",
                        "parent_fsynced",
                        "stop_marker_absent_before_strategy",
                        "stop_marker_reset_parent_fsynced",
                    )
                )
                or type(value["file_mode"]) is not str
                or any(type(value[name]) is not int for name in ("owner_gid", "owner_uid"))
            ):
                raise ValueError("private hook probe state stage evidence is invalid")
            agent_absent = self._port.prove_agent_private_path_absent(as_root=False) is True
            parent_volume_absent = self._port.prove_agent_private_path_absent(as_root=True) is True
            return PrivateHookProbeStateStageEvidence(
                context_nonce_sha256=plan.context_nonce_sha256,
                private_path=plan.private_path,
                file_mode="0600",
                owner_uid=0,
                owner_gid=0,
                created_with_o_excl=True,
                opened_with_o_nofollow=True,
                link_count_one=True,
                file_fsynced=True,
                parent_fsynced=True,
                agent_nonce_file_not_visible=agent_absent,
                socket_volume_nonce_file_absent=parent_volume_absent,
                stop_marker_path=PRIVATE_STOP_MARKER_PATH,
                stop_marker_absent_before_strategy=True,
                stop_marker_reset_parent_fsynced=True,
            )
        except BaseException as error:
            if isinstance(error, (RuntimeError, ValueError)):
                raise
            raise ValueError("private hook probe state stage evidence is invalid") from None

    def destroy(
        self,
        strategy: HookImplementationStrategy,
        *,
        plan: PrivateContextNoncePlan,
    ) -> PrivateHookProbeStateDestroyEvidence:
        if self._active != (strategy, plan):
            raise RuntimeError("private hook probe state identity changed")
        raw = self._port.destroy_private_state()
        value = _parse_private_state_evidence(
            raw,
            expected_fields={
                "lstat_absence_proven",
                "parent_fsynced",
                "stop_marker_lstat_absence_proven",
                "stop_marker_parent_fsynced",
                "stop_marker_unlinked",
                "stop_marker_was_present",
                "unlinked",
            },
            label="destroy",
        )
        required_true = (
            "lstat_absence_proven",
            "parent_fsynced",
            "stop_marker_lstat_absence_proven",
            "stop_marker_parent_fsynced",
            "unlinked",
        )
        if (
            any(value[name] is not True for name in required_true)
            or type(value["stop_marker_was_present"]) is not bool
            or type(value["stop_marker_unlinked"]) is not bool
            or value["stop_marker_unlinked"] is not value["stop_marker_was_present"]
        ):
            raise ValueError("private hook probe state destroy evidence is invalid")
        evidence = PrivateHookProbeStateDestroyEvidence(
            context_nonce_sha256=plan.context_nonce_sha256,
            private_path=plan.private_path,
            unlinked=True,
            parent_fsynced=True,
            lstat_absence_proven=True,
            stop_marker_path=PRIVATE_STOP_MARKER_PATH,
            stop_marker_was_present=value["stop_marker_was_present"],
            stop_marker_unlinked=value["stop_marker_unlinked"],
            stop_marker_parent_fsynced=True,
            stop_marker_lstat_absence_proven=True,
        )
        self._active = None
        return evidence


class ProductionHookProviderRuntime(Protocol):
    """Provider operations after its Docker topology has mounted the sidecar."""

    def open(
        self,
        *,
        request: ProviderHookLiveRequest,
        probe_assets: ProviderHookProbeAssets,
        isolation_plan: ProductionHookIsolationPlan,
    ) -> ProductionHookRuntimeNames: ...

    def prove_declared_routes(self) -> bool: ...

    def bootstrap_official_user_assisted(self) -> bool: ...

    def supports_long_lived_command_contract(self) -> bool: ...

    def activate_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        hard_timeout_seconds: int,
    ) -> bool: ...

    def execute_strategy(self, plan: ProductionHookStrategyPlan) -> ProductionHookRawCapture: ...

    def close_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        before_usage_seal: Callable[[float], bool],
    ) -> ProductionHookProviderCloseEvidence: ...

    def export_sanitized_capture(
        self,
        strategy: HookImplementationStrategy,
        *,
        turn_observations: tuple[ProductionHookTurnObservation, ...],
        private_hook_probe_state_stage_evidence: PrivateHookProbeStateStageEvidence,
        private_hook_probe_state_destroy_evidence: PrivateHookProbeStateDestroyEvidence,
        provider_lifecycle_end_observed: bool,
    ) -> bytes: ...

    def validate_model_gateway_capture(
        self,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool: ...

    def close_resources(self) -> bool: ...

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence: ...


PrivateHookProbeStateFactory = Callable[
    [ProductionHookRuntimeNames],
    DockerPrivateHookProbeStateLifecycle,
]


class PrivateStateBoundProductionHookRuntime:
    """Bind provider operations to the exact nested-tmpfs state module before OAuth."""

    def __init__(
        self,
        *,
        provider: HookLiveProvider,
        provider_runtime: ProductionHookProviderRuntime,
        private_state_factory: PrivateHookProbeStateFactory,
    ) -> None:
        if type(provider) is not HookLiveProvider:
            raise ValueError("private-state runtime provider must be exact")
        if not callable(private_state_factory):
            raise TypeError("private-state runtime factory must be callable")
        self._provider = provider
        self._provider_runtime = provider_runtime
        self._private_state_factory = private_state_factory
        self._private_state: DockerPrivateHookProbeStateLifecycle | None = None
        self._open_attempted = False
        self._provider_opened = False
        self._closed = False

    def open(
        self,
        *,
        request: ProviderHookLiveRequest,
        probe_assets: ProviderHookProbeAssets,
        isolation_plan: ProductionHookIsolationPlan,
    ) -> ProductionHookRuntimeNames:
        if (
            type(request) is not ProviderHookLiveRequest
            or request.provider is not self._provider
            or type(probe_assets) is not ProviderHookProbeAssets
            or probe_assets.provider != self._provider.value
            or isolation_plan != build_production_hook_isolation_plan()
        ):
            raise ValueError("private-state runtime input is invalid")
        if self._open_attempted or self._closed:
            raise RuntimeError("private-state runtime is single-use")
        self._open_attempted = True
        self._provider_opened = True
        names = self._provider_runtime.open(
            request=request,
            probe_assets=probe_assets,
            isolation_plan=isolation_plan,
        )
        if type(names) is not ProductionHookRuntimeNames:
            raise RuntimeError("provider runtime names are unavailable")
        try:
            private_state = self._private_state_factory(names)
            if (
                type(private_state) is not DockerPrivateHookProbeStateLifecycle
                or private_state.prove_topology() is not True
            ):
                raise ValueError
        except BaseException:
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=None,
                kind="hook_sidecar_mount_unproven",
            ) from None
        self._private_state = private_state
        return names

    def prove_declared_routes(self) -> bool:
        self._require_open()
        return self._provider_runtime.prove_declared_routes() is True

    def bootstrap_official_user_assisted(self) -> bool:
        self._require_open()
        return self._provider_runtime.bootstrap_official_user_assisted() is True

    @property
    def bootstrap_failure_stage(self) -> str | None:
        return getattr(self._provider_runtime, "bootstrap_failure_stage", None)

    def supports_long_lived_command_contract(self) -> bool:
        self._require_open()
        return self._provider_runtime.supports_long_lived_command_contract() is True

    def activate_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        hard_timeout_seconds: int,
    ) -> bool:
        self._require_open()
        return (
            self._provider_runtime.activate_strategy(
                strategy,
                hard_timeout_seconds=hard_timeout_seconds,
            )
            is True
        )

    @property
    def activation_failure_stage(self) -> str | None:
        return getattr(self._provider_runtime, "activation_failure_stage", None)

    def execute_strategy(self, plan: ProductionHookStrategyPlan) -> ProductionHookRawCapture:
        self._require_open()
        return self._provider_runtime.execute_strategy(plan)

    def stage_private_hook_probe_state(
        self,
        strategy: HookImplementationStrategy,
        *,
        plan: PrivateContextNoncePlan,
    ) -> PrivateHookProbeStateStageEvidence:
        return self._require_private_state().stage(strategy, plan=plan)

    def close_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        plan: PrivateContextNoncePlan,
    ) -> ProductionHookStrategyCloseEvidence:
        private_state = self._require_private_state()
        destroyed: PrivateHookProbeStateDestroyEvidence | None = None

        def destroy_before_usage_seal(_remaining: float) -> bool:
            nonlocal destroyed
            if destroyed is not None:
                return False
            evidence = private_state.destroy(strategy, plan=plan)
            if (
                type(evidence) is not PrivateHookProbeStateDestroyEvidence
                or evidence.proves(plan) is not True
            ):
                return False
            destroyed = evidence
            return True

        provider = self._provider_runtime.close_strategy(
            strategy,
            before_usage_seal=destroy_before_usage_seal,
        )
        if type(provider) is not ProductionHookProviderCloseEvidence or destroyed is None:
            raise RuntimeError("production hook close evidence is unavailable")
        return ProductionHookStrategyCloseEvidence(
            provider=provider,
            private_state=destroyed,
        )

    def export_sanitized_capture(
        self,
        strategy: HookImplementationStrategy,
        *,
        turn_observations: tuple[ProductionHookTurnObservation, ...],
        private_hook_probe_state_stage_evidence: PrivateHookProbeStateStageEvidence,
        private_hook_probe_state_destroy_evidence: PrivateHookProbeStateDestroyEvidence,
        provider_lifecycle_end_observed: bool,
    ) -> bytes:
        self._require_open()
        return self._provider_runtime.export_sanitized_capture(
            strategy,
            turn_observations=turn_observations,
            private_hook_probe_state_stage_evidence=(private_hook_probe_state_stage_evidence),
            private_hook_probe_state_destroy_evidence=(private_hook_probe_state_destroy_evidence),
            provider_lifecycle_end_observed=provider_lifecycle_end_observed,
        )

    def validate_model_gateway_capture(
        self,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool:
        self._require_open()
        return self._provider_runtime.validate_model_gateway_capture(strategy, capture) is True

    def close_resources(self) -> bool:
        if self._closed:
            return False
        self._closed = True
        private_state = self._private_state
        private_state_closed = private_state is None or not private_state.active
        if not self._provider_opened:
            return private_state_closed
        try:
            provider_closed = self._provider_runtime.close_resources() is True
        except BaseException:
            provider_closed = False
        return private_state_closed and provider_closed

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        if self._closed is not True:
            raise RuntimeError("project OAuth source lifecycle evidence requires close")
        return self._provider_runtime.project_oauth_source_lifecycle_evidence()

    def _require_open(self) -> None:
        if self._private_state is None or self._closed:
            raise RuntimeError("private-state runtime is not open")

    def _require_private_state(self) -> DockerPrivateHookProbeStateLifecycle:
        self._require_open()
        assert self._private_state is not None
        return self._private_state


StrategyPlanBuilder = Callable[
    [ProviderHookLiveRequest, HookImplementationStrategy, ProductionHookRuntimeNames],
    ProductionHookStrategyPlan,
]
TurnSanitizer = Callable[[bytearray, str], ProductionHookTurnObservation]


class ProductionHookAdapter:
    """Run exact commands and own the common strategy close barrier."""

    def __init__(
        self,
        *,
        provider: HookLiveProvider,
        runtime: ProductionHookRuntime,
        strategy_plan_builder: StrategyPlanBuilder,
        turn_sanitizer: TurnSanitizer,
    ) -> None:
        if type(provider) is not HookLiveProvider:
            raise ValueError("production hook adapter provider must be exact")
        if not callable(strategy_plan_builder) or not callable(turn_sanitizer):
            raise TypeError("production hook adapter callbacks must be callable")
        self._provider = provider
        self._runtime = runtime
        self._strategy_plan_builder = strategy_plan_builder
        self._turn_sanitizer = turn_sanitizer
        self._request: ProviderHookLiveRequest | None = None
        self._runtime_names: ProductionHookRuntimeNames | None = None
        self._opened = False
        self._closed = False
        self._active_strategy: HookImplementationStrategy | None = None
        self._active_nonce_plan: PrivateContextNoncePlan | None = None
        self._captures: dict[HookImplementationStrategy, bytes] = {}
        self._cleanup_failure_operation: str | None = None

    @property
    def cleanup_failure_operation(self) -> str | None:
        """Return one fixed, secret-free close stage after failed cleanup."""

        return self._cleanup_failure_operation

    def open(
        self,
        request: ProviderHookLiveRequest,
        probe_assets: ProviderHookProbeAssets,
    ) -> None:
        if (
            type(request) is not ProviderHookLiveRequest
            or request.provider is not self._provider
            or type(probe_assets) is not ProviderHookProbeAssets
            or probe_assets.provider != self._provider.value
        ):
            raise ValueError("production hook adapter input is invalid")
        if self._opened or self._closed:
            raise RuntimeError("production hook adapter is single-use")
        if (
            request.host_mounts != ()
            or request.host_credential_path is not None
            or request.persist_raw_provider_output is not False
        ):
            raise ValueError("production hook request weakens isolation")
        names = self._runtime.open(
            request=request,
            probe_assets=probe_assets,
            isolation_plan=build_production_hook_isolation_plan(),
        )
        if type(names) is not ProductionHookRuntimeNames:
            raise RuntimeError("production hook runtime names are unavailable")
        self._runtime_names = names
        self._request = request
        self._opened = True

    def prove_declared_routes(
        self,
        *,
        docker: object,
        request: ProviderHookLiveRequest,
    ) -> bool:
        self._require_bound_call(docker=docker, request=request)
        return self._runtime.prove_declared_routes() is True

    def bootstrap_isolated(
        self,
        *,
        docker: object,
        request: ProviderHookLiveRequest,
    ) -> bool:
        self._require_bound_call(docker=docker, request=request)
        return self._runtime.bootstrap_official_user_assisted() is True

    @property
    def bootstrap_failure_stage(self) -> str | None:
        return getattr(self._runtime, "bootstrap_failure_stage", None)

    def run_strategy(
        self,
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
    ) -> bytes:
        self._require_request(request)
        if type(strategy) is not HookImplementationStrategy or strategy in self._captures:
            raise ValueError("production hook strategy is invalid or repeated")
        if self._active_strategy is not None:
            raise RuntimeError("another production hook strategy is active")
        if (
            strategy is HookImplementationStrategy.LONG_LIVED_PROCESS
            and self._runtime.supports_long_lived_command_contract() is not True
        ):
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind="long_lived_strategy_unsupported",
            )
        names = self._runtime_names
        assert names is not None
        plan = self._strategy_plan_builder(request, strategy, names)
        if (
            type(plan) is not ProductionHookStrategyPlan
            or plan.provider is not self._provider
            or plan.strategy is not strategy
        ):
            raise RuntimeError("production hook strategy plan changed identity")
        self._active_strategy = strategy
        nonce_plan = PrivateContextNoncePlan(request.context_nonce)
        self._active_nonce_plan = nonce_plan
        stage_evidence: PrivateHookProbeStateStageEvidence | None = None
        raw_capture: ProductionHookRawCapture | None = None
        execution_failed = False
        execution_gate_failure: ProviderHookLiveGateFailed | None = None
        close_evidence: ProductionHookStrategyCloseEvidence | None = None
        try:
            stage_evidence = self._runtime.stage_private_hook_probe_state(
                strategy,
                plan=nonce_plan,
            )
            stage_proven = (
                type(stage_evidence) is PrivateHookProbeStateStageEvidence
                and stage_evidence.proves(nonce_plan) is True
            )
            if not stage_proven:
                self._cleanup_failure_operation = "private_state_stage"
                execution_failed = True
            elif (
                self._runtime.activate_strategy(
                    strategy,
                    hard_timeout_seconds=request.hard_timeout_seconds,
                )
                is not True
            ):
                activation_stage = getattr(
                    self._runtime,
                    "activation_failure_stage",
                    None,
                )
                self._cleanup_failure_operation = (
                    f"strategy_activation_{activation_stage}"
                    if activation_stage
                    in {
                        "precondition",
                        "deadline",
                        "dispatch_prefix",
                        "process_transport",
                        "gateway_activation",
                    }
                    else "strategy_activation"
                )
                execution_failed = True
            else:
                raw_capture = self._runtime.execute_strategy(plan)
                if type(raw_capture) is not ProductionHookRawCapture:
                    execution_failed = True
        except ProviderHookLiveGateFailed as error:
            execution_gate_failure = error
            execution_failed = True
        except BaseException:
            execution_failed = True
        finally:
            close_evidence = self._close_active_strategy(strategy)
        if execution_failed or raw_capture is None:
            if raw_capture is not None:
                raw_capture.release_owned_buffers()
            if close_evidence is None:
                raise ProviderHookLiveGateFailed(
                    provider=self._provider,
                    strategy=strategy,
                    kind="cleanup_unproven",
                )
            if execution_gate_failure is not None:
                raise execution_gate_failure
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind=(
                    "context_injection_unproven"
                    if type(stage_evidence) is not PrivateHookProbeStateStageEvidence
                    or stage_evidence.proves(nonce_plan) is not True
                    else "live_execution_failed"
                ),
            )

        observations: tuple[ProductionHookTurnObservation, ...] | None = None
        try:
            observations = tuple(
                self._turn_sanitizer(turn, request.context_nonce)
                for turn in raw_capture.turn_outputs
            )
            if (
                len({item.provider_identity_sha256 for item in observations}) != 1
                or not all(
                    any(dict(item.context_effect_observed_by_event)[event] for item in observations)
                    for event in CONTEXT_EFFECT_EVENTS
                )
                or not 2
                <= sum(item.model_turn_count for item in observations)
                <= request.maximum_model_turns_per_scenario
            ):
                observations = None
        except BaseException:
            observations = None
        finally:
            raw_capture.release_owned_buffers()

        capture: bytes | None = None
        capture_gate_failure: ProviderHookLiveGateFailed | None = None
        capture_failure_kind = "sanitized_capture_state_unproven"
        if (
            observations is not None
            and stage_evidence is not None
            and close_evidence is not None
            and close_evidence.private_state.stop_marker_unlinked is True
        ):
            try:
                capture = self._runtime.export_sanitized_capture(
                    strategy,
                    turn_observations=observations,
                    private_hook_probe_state_stage_evidence=stage_evidence,
                    private_hook_probe_state_destroy_evidence=(close_evidence.private_state),
                    provider_lifecycle_end_observed=(
                        close_evidence.provider.provider_lifecycle_end_observed
                    ),
                )
                if type(capture) is not bytes or not capture:
                    capture = None
                    capture_failure_kind = "sanitized_capture_export_unproven"
            except ProviderHookLiveGateFailed as error:
                capture_gate_failure = error
                capture = None
            except BaseException:
                capture = None
                capture_failure_kind = "sanitized_capture_export_unproven"
        if close_evidence is None:
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind="cleanup_unproven",
            )
        if capture_gate_failure is not None:
            raise capture_gate_failure
        if capture is None:
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind=(
                    "provider_turn_observation_unproven"
                    if observations is None
                    else capture_failure_kind
                ),
            )
        self._captures[strategy] = capture
        return capture

    def validate_strategy_capture(
        self,
        *,
        docker: object,
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool:
        self._require_bound_call(docker=docker, request=request)
        if (
            type(strategy) is not HookImplementationStrategy
            or type(capture) is not bytes
            or self._captures.get(strategy) != capture
        ):
            return False
        return self._runtime.validate_model_gateway_capture(strategy, capture) is True

    def close(self) -> bool:
        if self._closed:
            return False
        self._closed = True
        barrier_proven = True
        if self._active_strategy is not None:
            strategy = self._active_strategy
            barrier_proven = self._close_active_strategy(strategy) is not None
        try:
            resources_closed = self._runtime.close_resources() is True
        except BaseException:
            resources_closed = False
        if not resources_closed and self._cleanup_failure_operation is None:
            self._cleanup_failure_operation = "resource_cleanup"
        return barrier_proven and resources_closed

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        if self._closed is not True:
            raise RuntimeError("project OAuth source lifecycle evidence requires close")
        return self._runtime.project_oauth_source_lifecycle_evidence()

    def _require_bound_call(
        self,
        *,
        docker: object,
        request: ProviderHookLiveRequest,
    ) -> None:
        if docker is not self:
            raise ValueError("production hook composition identity changed")
        self._require_request(request)

    def _require_request(self, request: ProviderHookLiveRequest) -> None:
        if not self._opened or self._closed or request is not self._request:
            raise RuntimeError("production hook adapter is not open for this request")

    def _close_active_strategy(
        self,
        strategy: HookImplementationStrategy,
    ) -> ProductionHookStrategyCloseEvidence | None:
        plan = self._active_nonce_plan
        if plan is None:
            return None
        try:
            evidence = self._runtime.close_strategy(strategy, plan=plan)
        except BaseException as error:
            partial = getattr(error, "partial_evidence", None)
            failed_operation = getattr(partial, "failed_operation", None)
            if self._cleanup_failure_operation is None:
                self._cleanup_failure_operation = (
                    failed_operation
                    if type(failed_operation) is str
                    and failed_operation in _CLOSE_BARRIER_OPERATIONS
                    else "strategy_close"
                )
            return None
        if (
            type(evidence) is not ProductionHookStrategyCloseEvidence
            or evidence.proves(plan) is not True
        ):
            return None
        self._active_nonce_plan = None
        self._active_strategy = None
        return evidence


class DeclaredGatewayHookSubstrateGateRuntime:
    """Fail closed when the provider topology cannot supply a live sidecar mount."""

    def __init__(self, provider: HookLiveProvider) -> None:
        if type(provider) is not HookLiveProvider:
            raise ValueError("declared-gateway hook gate provider must be exact")
        self._provider = provider

    def open(
        self,
        *,
        request: ProviderHookLiveRequest,
        probe_assets: ProviderHookProbeAssets,
        isolation_plan: ProductionHookIsolationPlan,
    ) -> ProductionHookRuntimeNames:
        if (
            request.provider is not self._provider
            or probe_assets.provider != self._provider.value
            or isolation_plan != build_production_hook_isolation_plan()
        ):
            raise ValueError("declared-gateway hook gate input is invalid")
        raise ProviderHookLiveGateFailed(
            provider=self._provider,
            strategy=None,
            kind="hook_sidecar_mount_unproven",
        )

    def close_resources(self) -> bool:
        return True

    def __getattr__(self, _name: str) -> object:
        raise RuntimeError("declared-gateway hook gate cannot cross the live boundary")


def _require_docker_name(value: str, *, label: str) -> None:
    if (
        not isinstance(value, str)
        or not value
        or not value[0].isalnum()
        or len(value) > 128
        or any(character not in _SAFE_DOCKER_NAME_CHARACTERS for character in value)
    ):
        raise ValueError(f"{label} is invalid")


def _private_state_topology_is_exact(
    value: object,
    *,
    agent_provider: HookLiveProvider,
    agent_container_name: str,
    hook_sidecar_container_name: str,
) -> bool:
    if type(agent_provider) is not HookLiveProvider:
        return False
    if type(value) is not list or len(value) != 2:
        return False
    containers: dict[str, dict[str, object]] = {}
    for raw in value:
        if type(raw) is not dict:
            return False
        name = raw.get("Name")
        if type(name) is not str:
            return False
        containers[name.removeprefix("/")] = raw
    if set(containers) != {agent_container_name, hook_sidecar_container_name}:
        return False
    sidecar = containers[hook_sidecar_container_name]
    agent = containers[agent_container_name]
    if not _container_security_is_exact(
        sidecar,
        expected_user="0:0",
        expected_cap_add=None,
        codex_seccomp_required=False,
    ):
        return False
    if not _container_security_is_exact(
        agent,
        expected_user="10001:10001",
        expected_cap_add=_INSPECTED_CREDENTIAL_STORE_ROOT_CAPABILITIES,
        codex_seccomp_required=agent_provider is HookLiveProvider.CODEX,
    ):
        return False
    sidecar_host = sidecar.get("HostConfig")
    agent_host = agent.get("HostConfig")
    if type(sidecar_host) is not dict or type(agent_host) is not dict:
        return False
    if sidecar_host.get("NetworkMode") != "none":
        return False
    agent_network = agent_host.get("NetworkMode")
    if (
        type(agent_network) is not str
        or not agent_network
        or agent_network in {"bridge", "default", "host", "none"}
    ):
        return False
    sidecar_tmpfs = sidecar_host.get("Tmpfs")
    agent_tmpfs = agent_host.get("Tmpfs")
    if type(sidecar_tmpfs) is not dict or type(agent_tmpfs) is not dict:
        return False
    if (
        set(sidecar_tmpfs)
        != {
            "/tmp",
            "/run/agent-memory-lab/hook-dispatch",
        }
        or "/run/agent-memory-lab/hook-dispatch" in agent_tmpfs
    ):
        return False
    private_options = sidecar_tmpfs["/run/agent-memory-lab/hook-dispatch"]
    if type(private_options) is not str:
        return False
    option_set = frozenset(private_options.lower().split(","))
    expected_private_options = frozenset(
        {
            "rw",
            "exec",
            "nosuid",
            "nodev",
            "mode=0700",
        }
    )
    if option_set not in {
        expected_private_options | {"size=8m"},
        expected_private_options | {"size=8388608"},
    }:
        return False
    sidecar_mounts = _mounts_by_destination(sidecar.get("Mounts"))
    agent_mounts = _mounts_by_destination(agent.get("Mounts"))
    if sidecar_mounts is None or agent_mounts is None:
        return False
    if set(sidecar_mounts) != {
        "/run/agent-memory-lab",
        "/opt/agent-memory-lab/hook-input",
    } or set(agent_mounts) != {
        "/run/agent-memory-lab",
        str(RAW_TOOL_ROOT),
    }:
        return False
    sidecar_socket = sidecar_mounts["/run/agent-memory-lab"]
    source = sidecar_mounts["/opt/agent-memory-lab/hook-input"]
    agent_socket = agent_mounts["/run/agent-memory-lab"]
    raw_tool_mask = agent_mounts[str(RAW_TOOL_ROOT)]
    if any(mount.get("Type") != "volume" for mount in (sidecar_socket, source, agent_socket)):
        return False
    configured_agent_mounts = agent_host.get("Mounts")
    if (
        raw_tool_mask.get("Type") != "tmpfs"
        or raw_tool_mask.get("Source") != ""
        or raw_tool_mask.get("RW") is not True
        or type(configured_agent_mounts) is not list
        or sum(
            type(mount) is dict
            and mount.get("Type") == "tmpfs"
            and mount.get("Target") == str(RAW_TOOL_ROOT)
            and mount.get("TmpfsOptions") == {"SizeBytes": 64 * 1024, "Mode": 0o700}
            for mount in configured_agent_mounts
        )
        != 1
    ):
        return False
    socket_volume = sidecar_socket.get("Name")
    source_volume = source.get("Name")
    return (
        type(socket_volume) is str
        and bool(socket_volume)
        and agent_socket.get("Name") == socket_volume
        and type(source_volume) is str
        and bool(source_volume)
        and source_volume != socket_volume
        and sidecar_socket.get("RW") is True
        and source.get("RW") is False
        and agent_socket.get("RW") is False
    )


def _container_security_is_exact(
    container: dict[str, object],
    *,
    expected_user: str,
    expected_cap_add: tuple[str, ...] | None,
    codex_seccomp_required: bool,
) -> bool:
    config = container.get("Config")
    host = container.get("HostConfig")
    if type(config) is not dict or type(host) is not dict:
        return False
    security_options = host.get("SecurityOpt")
    inspected_cap_add = host.get("CapAdd")
    cap_add_is_exact = (
        inspected_cap_add is None
        if expected_cap_add is None
        else inspected_cap_add == list(expected_cap_add)
    )
    return (
        config.get("User") == expected_user
        and host.get("ReadonlyRootfs") is True
        and host.get("CapDrop") == ["ALL"]
        and cap_add_is_exact
        and host.get("Privileged") is False
        and _security_options_are_exact(
            security_options,
            codex_seccomp_required=codex_seccomp_required,
        )
        and type(host.get("LogConfig")) is dict
        and host["LogConfig"].get("Type") == "none"
    )


def _security_options_are_exact(
    value: object,
    *,
    codex_seccomp_required: bool,
) -> bool:
    no_new_privileges_options = {
        "no-new-privileges",
        "no-new-privileges:true",
    }
    if not codex_seccomp_required:
        return type(value) is list and len(value) == 1 and value[0] in no_new_privileges_options
    if type(value) is not list or len(value) != 2:
        return False
    no_new_privileges = [option for option in value if option in no_new_privileges_options]
    seccomp_options = [
        option for option in value if type(option) is str and option.startswith("seccomp=")
    ]
    return (
        len(no_new_privileges) == 1
        and len(seccomp_options) == 1
        and codex_workspace_write_seccomp_inspection_is_exact(seccomp_options[0])
    )


def _mounts_by_destination(
    raw_mounts: object,
) -> dict[str, dict[str, object]] | None:
    if type(raw_mounts) is not list or any(type(item) is not dict for item in raw_mounts):
        return None
    mounts: dict[str, dict[str, object]] = {}
    for item in raw_mounts:
        destination = item.get("Destination")
        if type(destination) is not str or destination in mounts:
            return None
        mounts[destination] = item
    return mounts


def _parse_private_state_evidence(
    serialized: object,
    *,
    expected_fields: set[str],
    label: str,
) -> dict[str, object]:
    try:
        if type(serialized) is not bytes or not 1 <= len(serialized) <= 4096:
            raise ValueError
        value = json.loads(
            serialized,
            object_pairs_hook=_strict_private_state_object,
            parse_constant=lambda _constant: (_ for _ in ()).throw(ValueError()),
        )
        if type(value) is not dict or set(value) != expected_fields:
            raise ValueError
    except (UnicodeError, ValueError, TypeError, OverflowError):
        raise ValueError(f"private hook probe state {label} evidence is invalid") from None
    return value


def _strict_private_state_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError("duplicate or invalid private-state evidence key")
        result[key] = value
    return result
