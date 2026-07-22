"""Disposable Docker topology for the acknowledged H2 provider-hook live check.

Construction is Docker-lazy.  ``open`` admits the exact local production Agent
image, starts the production declared-gateway sidecar, mounts one root-owned hook
sidecar behind an Agent-read-only socket volume, and installs only the pinned
synthetic provider configuration. Official OAuth is materialized only into the
opened Agent tmpfs; bounded provider processes never receive a host credential
source.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from shutil import which
from typing import Protocol
from urllib.parse import urlsplit

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationPlan,
    CredentialSecretRegistrar,
    OfficialOAuthMaterializationContract,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import (
    OAUTH_GATEWAY_URL,
    CredentialRotationObservationPoint,
    OAuthBootstrapInteractionUnavailable,
    OfficialOAuthUserInteraction,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
    ProjectOAuthReadinessReceipt,
    ProjectOAuthReleaseReceipt,
)
from agent_memory_lab.cli.production_runtime import (
    build_production_official_oauth_materialization_contract,
)
from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessResult,
    run_bounded_subprocess,
)
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    staged_codex_workspace_write_seccomp_security_opt,
)
from agent_memory_lab.execution.hook_dispatch_evidence import (
    SanitizedHookDispatchEntry,
    SanitizedHookDispatchEvidence,
    parse_sanitized_hook_dispatch_evidence,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    ProjectOAuthAttemptWritebackEvidence,
    ProjectOAuthProviderLifecycleEvidence,
    ProviderHookDispatchAuditEvidence,
    build_project_oauth_provider_lifecycle_evidence,
    parse_provider_hook_dispatch_audit_evidence,
)
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
    PROVIDER_PROCESS_STOP_COUNT_MODE,
    build_provider_process_control_python_arguments,
)
from agent_memory_lab.implementations.agents.codex.agent import _parse_codex_turn
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_MODEL_ID,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthAttemptCredentialRotation,
    ProjectOAuthCodingTaskCredentialController,
    ProjectOAuthInitialCredentialMaterialization,
)
from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from agent_memory_lab.implementations.authentication.project_oauth_enrollment import (
    ProjectOAuthEnrollmentExecutionReceipt,
    ProjectOAuthEnrollmentExecutor,
    ProjectOAuthEnrollmentFailed,
    ProjectOAuthEnrollmentFailureKind,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    DockerOfficialOAuthBootstrapExecutor,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerOfficialOAuthTransport,
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.implementations.execution.system_oauth_interaction import (
    SystemOfficialOAuthUserInteraction,
)
from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseCloseEvidence,
    GatewayUsageSealEvidence,
    ModelRuntimeDeclaration,
)
from agent_memory_lab.model_gateway.bootstrap import (
    GatewayBootstrapActivatedEvidence,
    GatewayBootstrapCloseEvidence,
    GatewayBootstrapClosePartialEvidence,
    OAuthBootstrapGatewayPolicy,
)
from agent_memory_lab.model_gateway.policy import (
    FixedWindowRatePolicy,
    GatewayDenialCategory,
    RateWindowOrigin,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    build_production_gateway_sidecar_program,
)
from agent_memory_lab.model_gateway.runtime import (
    GatewayBootstrapControlError,
    ProductionDeclaredGatewayRuntime,
)
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from tools.feasibility_checks._support.container_local_codex_official_oauth import (
    ContainerLocalCodexOfficialOAuthProcessRunner,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_hook_init_only.claude_stream_json_session import (
    ClaudeStreamJsonProcessSession,
    ClaudeStreamJsonSessionPort,
    ClaudeStreamJsonTurnResult,
)
from tools.feasibility_checks.container_execution_hook_init_only.codex_app_server_session import (
    CodexAppServerProcessSession,
    CodexAppServerSessionPort,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PrivateContextNoncePlan,
    PrivateHookProbeStateDestroyEvidence,
    PrivateHookProbeStateStageEvidence,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    SANITIZED_CAPTURE_SCHEMA_VERSION,
    HookImplementationStrategy,
    HookLiveProvider,
    ProviderHookLiveGateFailed,
    ProviderHookLiveRequest,
    ProviderHookStrategyEvidence,
    SessionEndNativeHookStatus,
    expected_provider_hook_cadence,
    parse_provider_hook_sanitized_capture,
    sanitized_capture_failure_kind,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256,
    EXPECTED_HOOK_PROBE_HANDLER_SHA256,
    HOOK_PROBE_CONTRIBUTION_ID,
    HOOK_PROBE_HOOK_IDS,
    ProviderHookProbeAssets,
    probe_events_for_provider,
    validate_provider_hook_probe_assets,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    DockerPrivateHookProbeStateLifecycle,
    IsolatedDockerPrivateHookProbeStateCommandPort,
    PrivateHookProbeStateFactory,
    ProductionHookIsolationPlan,
    ProductionHookProviderCloseEvidence,
    ProductionHookProviderRuntime,
    ProductionHookRawCapture,
    ProductionHookRuntimeNames,
    ProductionHookStrategyPlan,
    ProductionHookTurnObservation,
    _private_state_topology_is_exact,
    build_production_hook_isolation_plan,
)
from tools.production_runtime_image.constants import (
    DEFAULT_IMAGE_TAG,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.lock import (
    ProductionImageLock,
    load_production_image_lock,
)
from tools.production_runtime_image.runtime.hook_dispatch_mediator_server import (
    STRATEGY_DISPATCH_EVIDENCE_SCHEMA_VERSION,
)

_OWNERSHIP_LABEL = "agent-memory-lab.feasibility-hook-live-topology"
_HOOK_SERVER_PATH = "/opt/agent-memory-lab/runtime/hook_dispatch_mediator_server.py"
_HOOK_DISPATCH_SOCKET_PATH = "/run/agent-memory-lab/hook-dispatch.sock"
_HOOK_SOURCE_PATH = "/opt/agent-memory-lab/hook-input/hook_probe.py"
_MAXIMUM_INSPECTION_BYTES = 1024 * 1024
_TOPOLOGY_OPERATION_TIMEOUT_SECONDS = 30.0
_HOOK_SOCKET_WAIT_SECONDS = 5.0
_AGENT_PHASE_TIMEOUT_SECONDS = 7200
_AGENT_PHASE_CLOSE_TIMEOUT_SECONDS = 20
_PROVIDER_PROCESS_TERMINATION_TIMEOUT_SECONDS = 10.0
_MAXIMUM_PROVIDER_OUTPUT_BYTES = 16 * 1024 * 1024
_MAXIMUM_PROVIDER_INPUT_BYTES = 256 * 1024
_PROVIDER_ID = {
    HookLiveProvider.CLAUDE: "claude-code",
    HookLiveProvider.CODEX: "codex",
}
_NATIVE_HOOK_CONTRACT_VERSION = {
    HookLiveProvider.CLAUDE: "claude-code-2.1.185-hooks",
    HookLiveProvider.CODEX: "codex-cli-0.144.1-hooks",
}


ProductionHookDispatchAuditEvidence = ProviderHookDispatchAuditEvidence


_HOOK_DISPATCH_FIFO_BARRIER_SOURCE = r"""
import socket
import sys

expected = b'{"schema_version":1,"status":"failed"}\n'
content = bytearray()
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(float(sys.argv[2]))
    client.connect(sys.argv[1])
    client.sendall(b"{}\n")
    while b"\n" not in content and len(content) <= 4096:
        chunk = client.recv(4096)
        if not chunk:
            break
        content.extend(chunk)
if bytes(content) != expected:
    raise SystemExit(70)
sys.stdout.write("barrier-proven\n")
"""


_ROUTE_PROBE_SOURCE = r"""
const net = require('net');
function probe(host, port) {
  return new Promise(resolve => {
    const socket = net.connect(port, host);
    let finished = false;
    function done(connected) {
      if (finished) return;
      finished = true;
      socket.destroy();
      resolve(connected);
    }
    socket.setTimeout(750, () => done(false));
    socket.on('connect', () => done(true));
    socket.on('error', () => done(false));
  });
}
Promise.all([
  probe(process.argv[1], 8080),
  probe(process.argv[2], 8082),
  probe(process.argv[1], 8090),
  probe('1.1.1.1', 443),
]).then(values => {
  process.stdout.write(JSON.stringify({
    model_gateway_reachable: values[0],
    oauth_gateway_reachable: values[1],
    harness_control_unreachable: !values[2],
    general_internet_unreachable: !values[3],
  }));
}).catch(() => process.exit(70));
""".strip()
_WRITE_VOLUME_ASSET_SOURCE = r"""
import base64, os, sys

target = "/source/hook_probe.py"
content = base64.b64decode(sys.argv[1].encode("ascii"), validate=True)
descriptor = os.open(
    target,
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
    0o500,
)
try:
    offset = 0
    while offset < len(content):
        written = os.write(descriptor, content[offset:])
        if written <= 0:
            raise OSError
        offset += written
    os.fchmod(descriptor, 0o500)
    os.fchown(descriptor, 0, 0)
    os.fsync(descriptor)
finally:
    os.close(descriptor)
parent = os.open("/source", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
try:
    os.fsync(parent)
finally:
    os.close(parent)
""".strip()
_WRITE_AGENT_CONFIGURATION_SOURCE = r"""
import base64, os, pathlib, sys

relative = pathlib.PurePosixPath(sys.argv[1])
if relative.is_absolute() or ".." in relative.parts or not relative.parts:
    raise SystemExit(64)
root = pathlib.Path("/workspace")
target = root.joinpath(*relative.parts)
target.parent.mkdir(parents=True, exist_ok=True)
content = base64.b64decode(sys.argv[2].encode("ascii"), validate=True)
descriptor = os.open(
    target,
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
    0o444,
)
try:
    offset = 0
    while offset < len(content):
        written = os.write(descriptor, content[offset:])
        if written <= 0:
            raise OSError
        offset += written
    os.fchmod(descriptor, 0o444)
    os.fchown(descriptor, 10001, 10001)
    os.fsync(descriptor)
finally:
    os.close(descriptor)
""".strip()
_PREPARE_CODEX_PROJECT_SOURCE = r"""
import pathlib, subprocess, sys

root = pathlib.Path("/workspace")
initialized = subprocess.run(
    ["git", "init", "--quiet", str(root)],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    check=False,
    timeout=float(sys.argv[1]),
)
if initialized.returncode != 0 or initialized.stdout or initialized.stderr:
    raise SystemExit(70)
resolved = subprocess.run(
    ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    check=False,
    timeout=float(sys.argv[1]),
)
if (
    resolved.returncode != 0
    or resolved.stdout != b"/workspace\n"
    or resolved.stderr
):
    raise SystemExit(71)
sys.stdout.write("codex-project-proven\n")
""".strip()
_PRESEED_CODEX_HOOK_TRUST_SOURCE = r"""
import hashlib, json, os, pathlib, re, select, subprocess, sys, time

deadline = time.monotonic() + float(sys.argv[1])
expected_sha256 = sys.argv[2]
source_path = pathlib.Path("/workspace/.codex/hooks.json")
content = source_path.read_bytes()
if hashlib.sha256(content).hexdigest() != expected_sha256:
    raise SystemExit(64)
declared = json.loads(content)
if type(declared) is not dict or set(declared) != {"hooks"}:
    raise SystemExit(65)
expected_events = {
    "postToolUse",
    "sessionStart",
    "stop",
    "userPromptSubmit",
}
process = subprocess.Popen(
    ["codex", "app-server", "--listen", "stdio://"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    env=os.environ.copy(),
)
if process.stdin is None or process.stdout is None or process.stderr is None:
    raise SystemExit(66)

def send(value):
    payload = json.dumps(
        value,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8") + b"\n"
    process.stdin.write(payload)
    process.stdin.flush()

def response(request_id):
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        readable, _, _ = select.select([process.stdout], [], [], remaining)
        if not readable:
            raise TimeoutError
        line = process.stdout.readline(1024 * 1024 + 1)
        if not line or len(line) > 1024 * 1024 or not line.endswith(b"\n"):
            raise ValueError
        value = json.loads(line)
        if type(value) is not dict:
            raise ValueError
        if value.get("id") != request_id:
            continue
        if "error" in value or "result" not in value:
            raise ValueError
        return value["result"]

def hook_entries(request_id):
    send(
        {
            "id": request_id,
            "method": "hooks/list",
            "params": {"cwds": ["/workspace"]},
        }
    )
    result = response(request_id)
    if type(result) is not dict or set(result) != {"data"}:
        raise ValueError
    data = result["data"]
    if type(data) is not list or len(data) != 1 or type(data[0]) is not dict:
        raise ValueError
    hooks = data[0].get("hooks")
    if type(hooks) is not list or len(hooks) != 4:
        raise ValueError
    projected = {}
    for hook in hooks:
        if (
            type(hook) is not dict
            or hook.get("sourcePath") != str(source_path)
            or hook.get("source") != "project"
            or hook.get("isManaged") is not False
            or hook.get("enabled") is not True
            or type(hook.get("key")) is not str
            or type(hook.get("eventName")) is not str
            or type(hook.get("currentHash")) is not str
            or re.fullmatch(r"sha256:[0-9a-f]{64}", hook["currentHash"]) is None
        ):
            raise ValueError
        projected[hook["eventName"]] = (
            hook["key"],
            hook["currentHash"],
            hook.get("trustStatus"),
        )
    if set(projected) != expected_events:
        raise ValueError
    return projected

try:
    send(
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "capabilities": {
                    "experimentalApi": False,
                    "optOutNotificationMethods": [
                        "account/updated",
                        "account/rateLimits/updated",
                        "app/list/updated",
                        "configWarning",
                        "remoteControl/status/changed",
                        "skills/changed",
                    ],
                },
                "clientInfo": {
                    "name": "agent-memory-lab-h2-hook-trust",
                    "title": "Agent Memory Lab H2 Hook Trust",
                    "version": "1",
                },
            },
        }
    )
    initialized = response(1)
    if type(initialized) is not dict:
        raise ValueError
    send({"method": "initialized"})
    send(
        {
            "id": 2,
            "method": "config/batchWrite",
            "params": {
                "edits": [
                    {
                        "keyPath": "projects",
                        "mergeStrategy": "upsert",
                        "value": {
                            "/workspace": {
                                "trust_level": "trusted",
                            }
                        },
                    }
                ],
                "reloadUserConfig": True,
            },
        }
    )
    if type(response(2)) is not dict:
        raise ValueError
    before = hook_entries(3)
    state = {
        key: {"enabled": True, "trusted_hash": current_hash}
        for key, current_hash, _trust_status in before.values()
    }
    send(
        {
            "id": 4,
            "method": "config/batchWrite",
            "params": {
                "edits": [
                    {
                        "keyPath": "hooks.state",
                        "mergeStrategy": "upsert",
                        "value": state,
                    }
                ],
                "reloadUserConfig": True,
            },
        }
    )
    if type(response(4)) is not dict:
        raise ValueError
    after = hook_entries(5)
    if (
        {
            event: (key, current_hash)
            for event, (key, current_hash, _status) in before.items()
        }
        != {
            event: (key, current_hash)
            for event, (key, current_hash, _status) in after.items()
        }
        or any(status != "trusted" for _key, _hash, status in after.values())
    ):
        raise ValueError
finally:
    try:
        process.stdin.close()
    except OSError:
        pass
    if process.poll() is None:
        process.kill()
    remaining = max(0.1, deadline - time.monotonic())
    process.wait(timeout=remaining)
    stdout_tail = bytearray(process.stdout.read(1024 * 1024 + 1))
    stderr = bytearray(process.stderr.read(1024 * 1024 + 1))
    if len(stdout_tail) > 1024 * 1024 or len(stderr) > 1024 * 1024:
        raise SystemExit(72)
    stdout_tail[:] = b"\x00" * len(stdout_tail)
    stderr[:] = b"\x00" * len(stderr)
    stdout_tail.clear()
    stderr.clear()
sys.stdout.write("codex-hook-trust-proven\n")
""".strip()


class ProductionHookProviderProcessCommandPort(Protocol):
    """Bounded process and fixed container-control operations for one Agent."""

    def execute_bounded(
        self,
        arguments: tuple[str, ...],
        *,
        input_bytes: bytes | None,
        timeout_seconds: float,
    ) -> BoundedSubprocessResult: ...

    def open_codex_app_server(
        self,
        arguments: tuple[str, ...],
    ) -> CodexAppServerSessionPort: ...

    def open_claude_stream_session(
        self,
        arguments: tuple[str, ...],
    ) -> ClaudeStreamJsonSessionPort: ...

    def stop_provider_processes(self, *, timeout_seconds: float) -> int: ...

    def observe_provider_process_count(self, *, timeout_seconds: float) -> int: ...


class DockerProductionHookProviderProcessCommandPort:
    """Run provider Docker exec commands without exposing a credential source."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        agent_container_name: str,
        process_runner: Callable[..., BoundedSubprocessResult] = run_bounded_subprocess,
    ) -> None:
        if not isinstance(docker, IsolatedDockerClient):
            raise TypeError("docker must be an IsolatedDockerClient")
        if (
            type(agent_container_name) is not str
            or not agent_container_name
            or "\x00" in agent_container_name
        ):
            raise ValueError("agent_container_name is invalid")
        if not callable(process_runner):
            raise TypeError("process_runner must be callable")
        self._docker = docker
        self._agent_container_name = agent_container_name
        self._process_runner = process_runner

    def execute_bounded(
        self,
        arguments: tuple[str, ...],
        *,
        input_bytes: bytes | None,
        timeout_seconds: float,
    ) -> BoundedSubprocessResult:
        return self._process_runner(
            (self._docker.executable, *arguments),
            timeout_seconds=timeout_seconds,
            termination_timeout_seconds=(_PROVIDER_PROCESS_TERMINATION_TIMEOUT_SECONDS),
            output_limit_bytes=_MAXIMUM_PROVIDER_OUTPUT_BYTES,
            input_bytes=input_bytes,
            input_limit_bytes=_MAXIMUM_PROVIDER_INPUT_BYTES,
            environment=self._docker.subprocess_environment(),
        )

    def open_codex_app_server(
        self,
        arguments: tuple[str, ...],
    ) -> CodexAppServerProcessSession:
        return CodexAppServerProcessSession(
            arguments=(self._docker.executable, *arguments),
            environment=self._docker.subprocess_environment(),
            output_limit_bytes=_MAXIMUM_PROVIDER_OUTPUT_BYTES,
            input_limit_bytes=_MAXIMUM_PROVIDER_INPUT_BYTES,
        )

    def open_claude_stream_session(
        self,
        arguments: tuple[str, ...],
    ) -> ClaudeStreamJsonProcessSession:
        return ClaudeStreamJsonProcessSession(
            arguments=(self._docker.executable, *arguments),
            environment=self._docker.subprocess_environment(),
            output_limit_bytes=_MAXIMUM_PROVIDER_OUTPUT_BYTES,
            input_limit_bytes=_MAXIMUM_PROVIDER_INPUT_BYTES,
        )

    def stop_provider_processes(self, *, timeout_seconds: float) -> int:
        return self._run_fixed_count_script(
            mode=PROVIDER_PROCESS_STOP_COUNT_MODE,
            timeout_seconds=timeout_seconds,
        )

    def observe_provider_process_count(self, *, timeout_seconds: float) -> int:
        return self._run_fixed_count_script(
            mode=PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
            timeout_seconds=timeout_seconds,
        )

    def _run_fixed_count_script(
        self,
        *,
        mode: str,
        timeout_seconds: float,
    ) -> int:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
        ):
            raise ValueError("provider process control timeout must be positive")
        completed = self._docker.run(
            "exec",
            "--user",
            "0:0",
            self._agent_container_name,
            *build_provider_process_control_python_arguments(mode=mode),
            check=False,
            timeout_seconds=timeout_seconds,
        )
        raw = completed.stdout.strip()
        if completed.returncode != 0 or completed.stderr or not raw.isdecimal() or len(raw) > 12:
            raise RuntimeError("provider process control evidence is unavailable")
        return int(raw)


class ProductionHookProviderProcessTransport:
    """Own two bounded provider turns and retain only lifecycle proof after close."""

    def __init__(
        self,
        *,
        provider: HookLiveProvider,
        command_port: ProductionHookProviderProcessCommandPort,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(provider) is not HookLiveProvider:
            raise ValueError("provider process transport provider must be exact")
        for method_name in (
            "execute_bounded",
            "stop_provider_processes",
            "observe_provider_process_count",
        ):
            if not callable(getattr(command_port, method_name, None)):
                raise TypeError("provider process command port is incomplete")
        if provider is HookLiveProvider.CODEX and not callable(
            getattr(command_port, "open_codex_app_server", None)
        ):
            raise TypeError("Codex provider process command port is incomplete")
        if provider is HookLiveProvider.CLAUDE and not callable(
            getattr(command_port, "open_claude_stream_session", None)
        ):
            raise TypeError("Claude provider process command port is incomplete")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._provider = provider
        self._port = command_port
        self._clock = monotonic_clock
        self._output_evidence = []
        self._execution_attempted = False
        self._execution_lifecycle_unproven = False
        self._claude_stream_session: ClaudeStreamJsonSessionPort | None = None
        self._codex_app_server: CodexAppServerSessionPort | None = None

    def execute(
        self,
        plan: ProductionHookStrategyPlan,
        *,
        deadline_monotonic: float | None = None,
    ) -> ProductionHookRawCapture:
        if (
            type(plan) is not ProductionHookStrategyPlan
            or plan.provider is not self._provider
            or self._execution_attempted
        ):
            raise RuntimeError("provider process plan is unavailable or repeated")
        self._execution_attempted = True
        now = self._clock()
        deadline = (
            now + float(plan.hard_timeout_seconds)
            if deadline_monotonic is None
            else _require_monotonic_deadline(deadline_monotonic)
        )
        if deadline > now + plan.hard_timeout_seconds:
            raise ValueError("provider execution deadline exceeds the strategy bound")
        if plan.strategy is HookImplementationStrategy.CLI_RESUME:
            return self._execute_cli_resume(plan, deadline=deadline)
        if self._provider is HookLiveProvider.CLAUDE:
            return self._execute_claude_long_lived(plan, deadline=deadline)
        return self._execute_codex_long_lived(plan, deadline=deadline)

    def stop_provider_processes(self, remaining_seconds: float) -> int:
        remaining = _require_remaining_seconds(remaining_seconds)
        claude_stream_stopped = (
            0
            if self._claude_stream_session is None
            else self._claude_stream_session.stop(remaining)
        )
        app_server_stopped = (
            0 if self._codex_app_server is None else self._codex_app_server.stop(remaining)
        )
        container_stopped = self._port.stop_provider_processes(timeout_seconds=remaining)
        return claude_stream_stopped + app_server_stopped + container_stopped

    def drain_provider_streams(self, remaining_seconds: float) -> bool:
        remaining = _require_remaining_seconds(remaining_seconds)
        claude_stream_drained = True
        if self._claude_stream_session is not None:
            claude_stream_drained = self._claude_stream_session.drain(remaining)
            evidence = self._claude_stream_session.output_evidence
            if evidence is None:
                self._execution_lifecycle_unproven = True
            else:
                self._output_evidence.append(evidence)
        app_server_drained = True
        if self._codex_app_server is not None:
            app_server_drained = self._codex_app_server.drain(remaining)
            evidence = self._codex_app_server.output_evidence
            if evidence is None:
                self._execution_lifecycle_unproven = True
            else:
                self._output_evidence.append(evidence)
        return (
            self._execution_lifecycle_unproven is False
            and claude_stream_drained
            and app_server_drained
            and all(evidence.lifecycle_proven for evidence in self._output_evidence)
        )

    def observe_provider_process_count(self, remaining_seconds: float) -> int:
        return self._port.observe_provider_process_count(
            timeout_seconds=_require_remaining_seconds(remaining_seconds)
        )

    def _execute_cli_resume(
        self,
        plan: ProductionHookStrategyPlan,
        *,
        deadline: float,
    ) -> ProductionHookRawCapture:
        argument_sets = list(plan.docker_exec_argument_sets)
        first = self._execute_one(
            argument_sets[0],
            timeout_seconds=self._remaining_execution(deadline),
        )
        outputs = [first.stdout]
        if plan.resume_requires_first_turn_identity:
            if self._provider is not HookLiveProvider.CODEX or len(argument_sets) != 1:
                raise RuntimeError("deferred resume contract is invalid")
            first_identity = _parse_codex_turn(first.stdout).thread_id
            argument_sets.append(plan.build_deferred_resume_arguments(first_identity))
        if len(argument_sets) != 2:
            raise RuntimeError("CLI resume requires exactly two provider processes")
        second = self._execute_one(
            argument_sets[1],
            timeout_seconds=self._remaining_execution(deadline),
        )
        outputs.append(second.stdout)
        if self._provider is HookLiveProvider.CODEX:
            first_identity = _parse_codex_turn(first.stdout).thread_id
            if _parse_codex_turn(second.stdout).thread_id != first_identity:
                raise RuntimeError("Codex provider thread identity changed")
        return ProductionHookRawCapture(
            turn_outputs=tuple(bytearray(value.encode("utf-8")) for value in outputs),
            stderr=bytearray(),
        )

    def _execute_claude_long_lived(
        self,
        plan: ProductionHookStrategyPlan,
        *,
        deadline: float,
    ) -> ProductionHookRawCapture:
        if len(plan.docker_exec_argument_sets) != 1:
            raise RuntimeError("Claude long-lived process requires one command")
        try:
            session = self._port.open_claude_stream_session(
                plan.docker_exec_argument_sets[0]
            )
        except BaseException:
            self._execution_lifecycle_unproven = True
            raise
        if any(
            not callable(getattr(session, method_name, None))
            for method_name in ("run_two_turns", "stop", "drain")
        ):
            self._execution_lifecycle_unproven = True
            raise RuntimeError("Claude stream-json process session is invalid")
        self._claude_stream_session = session
        result = session.run_two_turns(
            plan.prompts,
            timeout_seconds=self._remaining_execution(deadline),
        )
        if type(result) is not ClaudeStreamJsonTurnResult:
            raise RuntimeError("Claude stream-json canonical projection is invalid")
        return ProductionHookRawCapture(
            turn_outputs=tuple(
                bytearray(value.encode("utf-8"))
                for value in result.canonical_turn_outputs
            ),
            stderr=bytearray(),
        )

    def _execute_codex_long_lived(
        self,
        plan: ProductionHookStrategyPlan,
        *,
        deadline: float,
    ) -> ProductionHookRawCapture:
        if len(plan.docker_exec_argument_sets) != 1:
            raise RuntimeError("Codex long-lived process requires one command")
        try:
            session = self._port.open_codex_app_server(plan.docker_exec_argument_sets[0])
        except BaseException:
            self._execution_lifecycle_unproven = True
            raise
        if any(
            not callable(getattr(session, method_name, None))
            for method_name in ("run_two_turns", "stop", "drain")
        ):
            self._execution_lifecycle_unproven = True
            raise RuntimeError("Codex app-server process session is invalid")
        self._codex_app_server = session
        result = session.run_two_turns(
            plan.prompts,
            timeout_seconds=self._remaining_execution(deadline),
        )
        first_identity = _parse_codex_turn(result.canonical_turn_outputs[0]).thread_id
        second_identity = _parse_codex_turn(result.canonical_turn_outputs[1]).thread_id
        if first_identity != result.thread_id or second_identity != result.thread_id:
            raise RuntimeError("Codex app-server canonical projection changed identity")
        return ProductionHookRawCapture(
            turn_outputs=tuple(
                bytearray(value.encode("utf-8")) for value in result.canonical_turn_outputs
            ),
            stderr=bytearray(),
        )

    def _remaining_execution(self, deadline: float) -> float:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise RuntimeError("provider execution deadline expired")
        return remaining

    def _execute_one(
        self,
        arguments: tuple[str, ...],
        *,
        timeout_seconds: float,
        input_bytes: bytes | None = None,
    ) -> BoundedSubprocessResult:
        try:
            result = self._port.execute_bounded(
                arguments,
                input_bytes=input_bytes,
                timeout_seconds=timeout_seconds,
            )
        except BaseException as error:
            evidence = getattr(error, "output_evidence", None)
            if evidence is None:
                self._execution_lifecycle_unproven = True
            else:
                self._output_evidence.append(evidence)
            raise
        if type(result) is not BoundedSubprocessResult:
            self._execution_lifecycle_unproven = True
            raise RuntimeError("bounded provider process result is invalid")
        self._output_evidence.append(result.output_evidence)
        if (
            result.returncode != 0
            or not result.stdout
            or result.output_evidence.lifecycle_proven is not True
        ):
            raise RuntimeError("bounded provider process failed")
        return result


ProviderProcessTransportFactory = Callable[
    [HookLiveProvider, IsolatedDockerClient, str, Callable[[], float]],
    ProductionHookProviderProcessTransport,
]


class ProductionHookOAuthBootstrapPort(Protocol):
    """Trusted next-slice seam for official OAuth inside the opened topology."""

    def bootstrap_official_user_assisted(
        self,
        *,
        provider: HookLiveProvider,
        agent_container_id: str,
        agent_container_name: str,
        gateway_runtime: ProductionDeclaredGatewayRuntime,
        docker: IsolatedDockerClient,
    ) -> bool: ...


class ProductionOAuthBootstrapExecutor(Protocol):
    """Narrow injected executor seam; it accepts no host credential source."""

    def execute(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        arguments: tuple[str, ...],
        timeout_seconds: float,
        secret_registrar: CredentialSecretRegistrar,
    ) -> CredentialBootstrapEvidence: ...


OAuthInteractionFactory = Callable[[], OfficialOAuthUserInteraction]
OAuthExecutorFactory = Callable[
    [
        OfficialOAuthMaterializationContract,
        IsolatedDockerClient,
        OfficialOAuthUserInteraction,
    ],
    ProductionOAuthBootstrapExecutor,
]


@dataclass(frozen=True)
class ProductionOAuthBootstrapRecord:
    """Secret-free setup/cleanup evidence for one isolated OAuth lifecycle."""

    provider: HookLiveProvider
    activation: GatewayBootstrapActivatedEvidence
    credential: CredentialBootstrapEvidence
    close: GatewayBootstrapCloseEvidence

    def __post_init__(self) -> None:
        if (
            type(self.provider) is not HookLiveProvider
            or type(self.activation) is not GatewayBootstrapActivatedEvidence
            or type(self.credential) is not CredentialBootstrapEvidence
            or type(self.close) is not GatewayBootstrapCloseEvidence
            or self.activation.binding != self.close.binding
            or self.credential.coding_task_id != self.activation.binding.coding_task_id
            or self.credential.gateway_identity_id != self.activation.binding.gateway_identity_id
        ):
            raise ValueError("production OAuth bootstrap record is mismatched")


@dataclass(frozen=True)
class ProductionProjectOAuthEnrollmentRecord:
    """Secret-free proof that one disposable login became a reusable source."""

    provider: HookLiveProvider
    activation: GatewayBootstrapActivatedEvidence
    enrollment: ProjectOAuthEnrollmentExecutionReceipt
    close: GatewayBootstrapCloseEvidence

    def __post_init__(self) -> None:
        if (
            type(self.provider) is not HookLiveProvider
            or type(self.activation) is not GatewayBootstrapActivatedEvidence
            or type(self.enrollment) is not ProjectOAuthEnrollmentExecutionReceipt
            or type(self.close) is not GatewayBootstrapCloseEvidence
            or self.activation.binding != self.close.binding
            or self.enrollment.provider is not _agent_provider(self.provider)
            or self.enrollment.credential_container_destruction_proven is not True
            or self.enrollment.project_credential_source_persisted is not True
        ):
            raise ValueError("production project OAuth enrollment record is mismatched")


class ProjectOAuthEnrollmentBootstrapCloseStatus(str, Enum):
    """Closed, secret-free result vocabulary for the bootstrap-close leg."""

    CLOSED = "closed"
    PARTIAL = "partial"
    FAILED = "failed"
    EVIDENCE_MISMATCHED = "evidence_mismatched"


class ProjectOAuthEnrollmentBootstrapCloseOperation(str, Enum):
    """Exact operation names already admitted by bootstrap partial evidence."""

    BEGIN_REVOKE = "bootstrap_begin_revoke"
    CANCEL_INFLIGHT = "bootstrap_cancel_inflight"
    DRAIN_STREAMS = "bootstrap_drain_streams"
    OBSERVE_QUIESCENCE = "bootstrap_observe_quiescence"
    SEAL = "bootstrap_seal"


@dataclass(frozen=True)
class ProjectOAuthEnrollmentCleanupDiagnostic:
    """Fixed failure-leg evidence; it cannot carry provider or credential data."""

    credential_container_absence_proven: bool
    bootstrap_close_status: ProjectOAuthEnrollmentBootstrapCloseStatus
    bootstrap_close_failed_operation: ProjectOAuthEnrollmentBootstrapCloseOperation | None

    def __post_init__(self) -> None:
        if type(self.credential_container_absence_proven) is not bool:
            raise TypeError("credential_container_absence_proven must be bool")
        if type(self.bootstrap_close_status) is not ProjectOAuthEnrollmentBootstrapCloseStatus:
            raise TypeError(
                "bootstrap_close_status must be " "ProjectOAuthEnrollmentBootstrapCloseStatus"
            )
        if self.bootstrap_close_status is ProjectOAuthEnrollmentBootstrapCloseStatus.PARTIAL:
            if (
                type(self.bootstrap_close_failed_operation)
                is not ProjectOAuthEnrollmentBootstrapCloseOperation
            ):
                raise ValueError("partial bootstrap close diagnostic requires one failed operation")
        elif self.bootstrap_close_failed_operation is not None:
            raise ValueError(
                "non-partial bootstrap close diagnostic cannot name a failed operation"
            )
        if (
            self.credential_container_absence_proven is True
            and self.bootstrap_close_status is ProjectOAuthEnrollmentBootstrapCloseStatus.CLOSED
        ):
            raise ValueError("successful cleanup cannot produce a failure diagnostic")

    @property
    def canonical_payload(self) -> dict[str, object]:
        return {
            "bootstrap_close_failed_operation": (
                None
                if self.bootstrap_close_failed_operation is None
                else self.bootstrap_close_failed_operation.value
            ),
            "bootstrap_close_status": self.bootstrap_close_status.value,
            "credential_container_absence_proven": (self.credential_container_absence_proven),
        }


class ProductionProjectOAuthEnrollmentBootstrap:
    """Run one explicit login, destroy its Agent container, then persist READY."""

    def __init__(
        self,
        *,
        project_store: ProjectOAuthKeychainStore,
        interaction_factory: OAuthInteractionFactory = SystemOfficialOAuthUserInteraction,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(project_store) is not ProjectOAuthKeychainStore:
            raise TypeError("project_store must be a ProjectOAuthKeychainStore")
        if not callable(interaction_factory):
            raise TypeError("interaction_factory must be callable")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._project_store = project_store
        self._interaction_factory = interaction_factory
        self._clock = monotonic_clock
        self._secret_filters: list[RejectingExactValueRunRecordSecretFilter] = []
        self._record: ProductionProjectOAuthEnrollmentRecord | None = None
        self._failure_kind: ProjectOAuthEnrollmentFailureKind | None = None
        self._operator_diagnostic_kind: OfficialOAuthOperatorDiagnosticKind | None = None
        self._cleanup_diagnostic: ProjectOAuthEnrollmentCleanupDiagnostic | None = None
        self._attempted = False

    @property
    def record(self) -> ProductionProjectOAuthEnrollmentRecord | None:
        return self._record

    @property
    def failure_kind(self) -> ProjectOAuthEnrollmentFailureKind | None:
        return self._failure_kind

    @property
    def operator_diagnostic_kind(self) -> OfficialOAuthOperatorDiagnosticKind | None:
        return self._operator_diagnostic_kind

    @property
    def cleanup_diagnostic(self) -> ProjectOAuthEnrollmentCleanupDiagnostic | None:
        return self._cleanup_diagnostic

    def bootstrap_official_user_assisted(
        self,
        *,
        provider: HookLiveProvider,
        agent_container_id: str,
        agent_container_name: str,
        gateway_runtime: ProductionDeclaredGatewayRuntime,
        docker: IsolatedDockerClient,
    ) -> bool:
        """Use UI only here; no formal or H2 reuse path calls this class."""

        del agent_container_name
        if (
            type(provider) is not HookLiveProvider
            or not isinstance(docker, IsolatedDockerClient)
            or self._attempted
        ):
            return False
        exact_provider = _agent_provider(provider)
        identity = gateway_runtime.gateway_bundle.identity
        if identity.provider is not exact_provider:
            return False
        self._attempted = True
        self._failure_kind = ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
        self._operator_diagnostic_kind = None
        self._cleanup_diagnostic = None
        contract = build_production_official_oauth_materialization_contract(exact_provider)
        profile = build_project_oauth_materialization_profile(exact_provider)
        target = ContainerCredentialStoreTarget(
            agent_container_id=agent_container_id,
            gateway_identity=identity,
        )
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        self._secret_filters.append(secret_filter)
        interaction = self._interaction_factory()
        docker_path = _resolved_docker_executable(docker)
        executor = ProjectOAuthEnrollmentExecutor(
            official_contract=contract,
            project_profile=profile,
            official_transport=SubprocessDockerOfficialOAuthTransport(
                docker_executable=docker_path,
                process_runner=(
                    ContainerLocalCodexOfficialOAuthProcessRunner(
                        environment_allowlist=docker.subprocess_environment(),
                    )
                    if exact_provider is AgentProvider.CODEX
                    else None
                ),
            ),
            enrollment_export_transport=SubprocessDockerReusableOAuthTransport(
                docker_executable=docker_path,
            ),
            interaction=interaction,
            project_store=self._project_store,
            secret_registry=secret_filter.credential_secret_registry_capability(),
        )
        activation: GatewayBootstrapActivatedEvidence | None = None
        close: GatewayBootstrapCloseEvidence | None = None
        close_attempted = False

        def destroy_container_and_close_gateway(timeout_seconds: float) -> bool:
            nonlocal close, close_attempted
            if close_attempted:
                return False
            close_attempted = True
            if (
                isinstance(timeout_seconds, bool)
                or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0
            ):
                self._cleanup_diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
                    credential_container_absence_proven=False,
                    bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.FAILED),
                    bootstrap_close_failed_operation=None,
                )
                return False
            try:
                cleanup_started = self._clock()
                if (
                    isinstance(cleanup_started, bool)
                    or not isinstance(cleanup_started, (int, float))
                    or not math.isfinite(cleanup_started)
                ):
                    raise ValueError
                cleanup_deadline = float(cleanup_started) + float(timeout_seconds)
                if not math.isfinite(cleanup_deadline):
                    raise ValueError
            except BaseException:
                self._cleanup_diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
                    credential_container_absence_proven=False,
                    bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.FAILED),
                    bootstrap_close_failed_operation=None,
                )
                return False
            try:
                removed = (
                    docker.force_remove_container(
                        agent_container_id,
                        absolute_deadline_monotonic=cleanup_deadline,
                    )
                    is True
                )
            except BaseException:
                removed = False
            try:
                close = gateway_runtime.close_oauth_bootstrap(
                    parent_deadline_monotonic=cleanup_deadline,
                )
            except GatewayBootstrapControlError as error:
                partial = error.partial_evidence
                self._cleanup_diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
                    credential_container_absence_proven=removed,
                    bootstrap_close_status=(
                        ProjectOAuthEnrollmentBootstrapCloseStatus.PARTIAL
                        if type(partial) is GatewayBootstrapClosePartialEvidence
                        else ProjectOAuthEnrollmentBootstrapCloseStatus.FAILED
                    ),
                    bootstrap_close_failed_operation=(
                        ProjectOAuthEnrollmentBootstrapCloseOperation(partial.failed_operation)
                        if type(partial) is GatewayBootstrapClosePartialEvidence
                        else None
                    ),
                )
                return False
            except BaseException:
                self._cleanup_diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
                    credential_container_absence_proven=removed,
                    bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.FAILED),
                    bootstrap_close_failed_operation=None,
                )
                return False
            close_is_exact = (
                type(close) is GatewayBootstrapCloseEvidence
                and close.binding == activation.binding
                and timeout_seconds > 0
            )
            if not close_is_exact:
                self._cleanup_diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
                    credential_container_absence_proven=removed,
                    bootstrap_close_status=(
                        ProjectOAuthEnrollmentBootstrapCloseStatus.EVIDENCE_MISMATCHED
                    ),
                    bootstrap_close_failed_operation=None,
                )
                return False
            if not removed:
                self._cleanup_diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
                    credential_container_absence_proven=False,
                    bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.CLOSED),
                    bootstrap_close_failed_operation=None,
                )
                return False
            return True

        try:
            try:
                activation = gateway_runtime.open_oauth_bootstrap(
                    bootstrap_id=(f"{identity.coding_task_id}:project-oauth-enrollment")
                )
                if type(activation) is not GatewayBootstrapActivatedEvidence:
                    self._failure_kind = (
                        ProjectOAuthEnrollmentFailureKind.OAUTH_BOOTSTRAP_ACTIVATION_FAILED
                    )
                    return False
                enrollment = executor.enroll(
                    target=target,
                    destroy_credential_container=(destroy_container_and_close_gateway),
                    cleanup_timeout_seconds=(_TOPOLOGY_OPERATION_TIMEOUT_SECONDS),
                    absolute_work_deadline_monotonic=(
                        activation.work_deadline_monotonic
                    ),
                )
            except BaseException as error:
                self._failure_kind = (
                    ProjectOAuthEnrollmentFailureKind.OAUTH_BOOTSTRAP_ACTIVATION_FAILED
                    if activation is None
                    else _project_oauth_enrollment_failure_kind(error)
                )
                self._operator_diagnostic_kind = (
                    None
                    if activation is None
                    else _project_oauth_enrollment_operator_diagnostic_kind(error)
                )
                raise
        finally:
            if (
                activation is not None
                and not close_attempted
                and destroy_container_and_close_gateway(_TOPOLOGY_OPERATION_TIMEOUT_SECONDS)
                is not True
            ):
                self._failure_kind = ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
                self._operator_diagnostic_kind = None
                raise ProjectOAuthEnrollmentFailed(
                    "project_oauth_enrollment_container_cleanup_unproven"
                ) from None
        if type(close) is not GatewayBootstrapCloseEvidence or close.binding != activation.binding:
            self._failure_kind = ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
            self._operator_diagnostic_kind = None
            return False
        self._record = ProductionProjectOAuthEnrollmentRecord(
            provider=provider,
            activation=activation,
            enrollment=enrollment,
            close=close,
        )
        self._failure_kind = None
        self._operator_diagnostic_kind = None
        return True


def _project_oauth_enrollment_failure_kind(
    error: BaseException,
) -> ProjectOAuthEnrollmentFailureKind:
    if isinstance(error, ProjectOAuthEnrollmentFailed):
        return ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
    if isinstance(error, OAuthBootstrapInteractionUnavailable):
        return ProjectOAuthEnrollmentFailureKind.EXPLICIT_USER_INTERACTION_FAILED
    if isinstance(error, OfficialOAuthDockerTransportFailed):
        return {
            OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED: (
                ProjectOAuthEnrollmentFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED
            ),
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE: (
                ProjectOAuthEnrollmentFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            ),
            OfficialOAuthDockerFailureKind.CREDENTIAL_CAPTURE_FAILED: (
                ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
            ),
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED: (
                ProjectOAuthEnrollmentFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
            ),
            OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED: (
                ProjectOAuthEnrollmentFailureKind.CREDENTIAL_SCAN_FAILED
            ),
            OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED: (
                ProjectOAuthEnrollmentFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
            ),
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE: (
                ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
            ),
        }[error.kind]
    if isinstance(error, ProjectOAuthKeychainStoreFailed):
        return ProjectOAuthEnrollmentFailureKind.PROJECT_CREDENTIAL_PERSIST_FAILED
    return ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE


def _project_oauth_enrollment_operator_diagnostic_kind(
    error: BaseException,
) -> OfficialOAuthOperatorDiagnosticKind | None:
    """Project only one exact fixed diagnostic; never inspect exception text."""

    diagnostic = getattr(error, "operator_diagnostic_kind", None)
    return diagnostic if type(diagnostic) is OfficialOAuthOperatorDiagnosticKind else None


@dataclass(frozen=True)
class ProductionProjectOAuthSourceRecord:
    """Actual READY read, tmpfs materialization, and immediate durable writeback."""

    provider: HookLiveProvider
    readiness: ProjectOAuthReadinessReceipt
    activation: GatewayBootstrapActivatedEvidence
    credential: CredentialBootstrapEvidence
    initial_materialization: ProjectOAuthInitialCredentialMaterialization
    close: GatewayBootstrapCloseEvidence

    def __post_init__(self) -> None:
        exact_provider = _agent_provider(self.provider)
        plan = self.initial_materialization.materialization_result.plan
        if (
            type(self.provider) is not HookLiveProvider
            or type(self.readiness) is not ProjectOAuthReadinessReceipt
            or self.readiness.provider is not exact_provider
            or self.readiness.ready is not True
            or type(self.activation) is not GatewayBootstrapActivatedEvidence
            or type(self.credential) is not CredentialBootstrapEvidence
            or type(self.initial_materialization)
            is not ProjectOAuthInitialCredentialMaterialization
            or type(self.close) is not GatewayBootstrapCloseEvidence
            or self.activation.binding != self.close.binding
            or plan.provider is not exact_provider
            or self.credential.bootstrap_method
            is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
            or self.credential.coding_task_id != plan.coding_task_id
            or self.credential.gateway_identity_id != plan.gateway_identity.identity_id
            or self.credential.project_credential_source_read is not True
            or self.credential.ambient_provider_credential_source_read is not False
            or self.credential.host_credential_source_mounted is not False
            or self.credential.project_credential_source_persisted is not True
        ):
            raise ValueError("production project OAuth source record is mismatched")


ReusableOAuthTransportFactory = Callable[
    [IsolatedDockerClient],
    SubprocessDockerReusableOAuthTransport,
]


class ProductionProjectOAuthSourceBootstrap:
    """Materialize one pre-enrolled project source without OAuth UI."""

    def __init__(
        self,
        *,
        project_store: ProjectOAuthKeychainStore,
        source_runtime_configuration: ProjectOAuthSourceRuntimeConfiguration,
        transport_factory: ReusableOAuthTransportFactory | None = None,
    ) -> None:
        if type(project_store) is not ProjectOAuthKeychainStore:
            raise TypeError("project_store must be a ProjectOAuthKeychainStore")
        if type(source_runtime_configuration) is not ProjectOAuthSourceRuntimeConfiguration:
            raise TypeError(
                "source_runtime_configuration must be a ProjectOAuthSourceRuntimeConfiguration"
            )
        if transport_factory is not None and not callable(transport_factory):
            raise TypeError("transport_factory must be callable or None")
        self._project_store = project_store
        self._source_runtime_configuration = source_runtime_configuration
        self._transport_factory = transport_factory or _build_reusable_oauth_transport
        self._secret_filters: list[RejectingExactValueRunRecordSecretFilter] = []
        self._record: ProductionProjectOAuthSourceRecord | None = None
        self._controller: ProjectOAuthCodingTaskCredentialController | None = None
        self._attempt_rotations: dict[str, ProjectOAuthAttemptCredentialRotation] = {}
        self._release: ProjectOAuthReleaseReceipt | None = None
        self._attempted = False
        self._failure_phase: ProjectOAuthInitialMaterializationPhase | None = None

    @property
    def record(self) -> ProductionProjectOAuthSourceRecord | None:
        return self._record

    @property
    def release(self) -> ProjectOAuthReleaseReceipt | None:
        return self._release

    @property
    def failure_phase(self) -> ProjectOAuthInitialMaterializationPhase | None:
        """Return only the closed initial-materialization phase after failure."""

        return self._failure_phase

    def attempt_rotation(
        self,
        attempt_id: str,
    ) -> ProjectOAuthAttemptCredentialRotation | None:
        return self._attempt_rotations.get(attempt_id)

    def bootstrap_official_user_assisted(
        self,
        *,
        provider: HookLiveProvider,
        agent_container_id: str,
        agent_container_name: str,
        gateway_runtime: ProductionDeclaredGatewayRuntime,
        docker: IsolatedDockerClient,
    ) -> bool:
        """Legacy port name; this implementation is non-interactive project reuse."""

        del agent_container_name
        if (
            type(provider) is not HookLiveProvider
            or not isinstance(docker, IsolatedDockerClient)
            or self._attempted
        ):
            return False
        exact_provider = _agent_provider(provider)
        identity = gateway_runtime.gateway_bundle.identity
        if identity.provider is not exact_provider:
            return False
        self._attempted = True
        readiness = self._project_store.require_ready(exact_provider)
        profile = build_project_oauth_materialization_profile(exact_provider)
        target = ContainerCredentialStoreTarget(
            agent_container_id=agent_container_id,
            gateway_identity=identity,
        )
        plan = build_provider_credential_plan(
            identity=identity,
            target=target,
            profile_contract_id=profile.profile_contract_id,
            profile_content_sha256=profile.profile_content_sha256,
            requested_scopes=profile.requested_scopes,
            bootstrap_method=profile.bootstrap_method,
        )
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        self._secret_filters.append(secret_filter)
        controller: ProjectOAuthCodingTaskCredentialController | None = None
        activation: GatewayBootstrapActivatedEvidence | None = None
        close: GatewayBootstrapCloseEvidence | None = None
        try:
            controller = ProjectOAuthCodingTaskCredentialController(
                lease=self._project_store.acquire(exact_provider),
                plan=plan,
                transport=self._transport_factory(docker),
                secret_registrar=CredentialSecretRegistrar(
                    secret_filter.credential_secret_registry_capability(),
                    registration_context_sha256=(credential_registration_context_sha256(plan)),
                ),
            )
            activation = gateway_runtime.open_oauth_bootstrap(
                bootstrap_id=f"{identity.coding_task_id}:project-oauth-source"
            )
            if type(activation) is not GatewayBootstrapActivatedEvidence:
                raise RuntimeError("project OAuth source activation is unavailable")
            initial = controller.materialize_and_persist_initial_generation(
                absolute_work_deadline_monotonic=(
                    activation.work_deadline_monotonic
                )
            )
        except BaseException:
            if controller is not None:
                self._failure_phase = controller.initial_materialization_phase
            if controller is not None:
                controller.abandon()
            raise
        finally:
            if activation is not None:
                try:
                    close = gateway_runtime.close_oauth_bootstrap()
                except BaseException:
                    if controller is not None:
                        controller.abandon()
                    raise
        if type(close) is not GatewayBootstrapCloseEvidence or close.binding != activation.binding:
            controller.abandon()
            return False
        safe = initial.materialization_result.evidence
        credential = CredentialBootstrapEvidence.registered(
            plan=plan,
            secret_registration=initial.initial_secret_registration,
            credential_materialized_in_isolated_store=(
                safe.credential_materialized_in_isolated_store
            ),
            ambient_provider_credential_source_read=(safe.ambient_provider_credential_source_read),
            project_credential_source_read=safe.project_credential_source_read,
            host_credential_source_mounted=safe.host_credential_source_mounted,
            project_credential_source_persisted=(safe.project_credential_source_persisted),
            raw_credential_values_persisted_in_run_artifacts=(
                safe.raw_credential_values_persisted_in_run_artifacts
            ),
            raw_process_output_persisted=safe.raw_process_output_persisted,
            bounded_secret_buffers_cleared=safe.bounded_secret_buffers_cleared,
        )
        self._record = ProductionProjectOAuthSourceRecord(
            provider=provider,
            readiness=readiness,
            activation=activation,
            credential=credential,
            initial_materialization=initial,
            close=close,
        )
        self._controller = controller
        return True

    def persist_attempt_rotation(
        self,
        *,
        attempt_id: str,
        timeout_seconds: float,
    ) -> bool:
        controller = self._controller
        if controller is None or self._release is not None:
            return False
        rotation = controller.register_and_persist_attempt_rotation(
            attempt_id=attempt_id,
            observation_point=CredentialRotationObservationPoint(
                agent_processes_stopped=True,
                agent_phase_seal_started=False,
            ),
            timeout_seconds=timeout_seconds,
        )
        if type(rotation) is not ProjectOAuthAttemptCredentialRotation:
            return False
        self._attempt_rotations[attempt_id] = rotation
        return True

    def release_after_container_destruction(
        self,
        *,
        destruction_proven: bool,
    ) -> bool:
        controller = self._controller
        if controller is None:
            return False
        receipt = controller.release_after_materialization_destroyed(
            destruction_proven=destruction_proven,
        )
        if type(receipt) is not ProjectOAuthReleaseReceipt:
            return False
        self._release = receipt
        return (
            receipt.state is ProjectOAuthKeychainState.READY
            and receipt.rotation_writeback_completed is True
            and receipt.materialization_destruction_proven is True
        )

    def abandon(self) -> None:
        controller = self._controller
        if controller is not None:
            controller.abandon()

    def lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        record = self._record
        release = self._release
        controller = self._controller
        if (
            type(record) is not ProductionProjectOAuthSourceRecord
            or type(release) is not ProjectOAuthReleaseReceipt
            or type(controller) is not ProjectOAuthCodingTaskCredentialController
        ):
            raise RuntimeError("project OAuth source lifecycle evidence is unavailable")
        plan = record.initial_materialization.materialization_result.plan
        attempts: list[ProjectOAuthAttemptWritebackEvidence] = []
        for strategy in HookImplementationStrategy:
            attempt_id = f"h2-{record.provider.value}-{strategy.value}-attempt"
            rotation = self._attempt_rotations.get(attempt_id)
            if type(rotation) is not ProjectOAuthAttemptCredentialRotation:
                raise RuntimeError("project OAuth Attempt writeback evidence is unavailable")
            registration = rotation.registration_record
            attempts.append(
                ProjectOAuthAttemptWritebackEvidence(
                    implementation_strategy=strategy.value,
                    attempt_id=attempt_id,
                    registration_context_sha256=(
                        registration.secret_registration.registration_context_sha256
                    ),
                    registered_value_count=(
                        registration.secret_registration.registered_value_count
                    ),
                    state=rotation.writeback_commit.state.value,
                    generation=rotation.writeback_commit.generation,
                    rotation_writeback_completed=(
                        rotation.writeback_commit.rotation_writeback_completed
                    ),
                    after_agent_process_stop=(registration.after_agent_process_stop),
                    before_agent_phase_seal=(registration.before_agent_phase_seal),
                )
            )
        initial = record.initial_materialization
        source = record.credential
        return build_project_oauth_provider_lifecycle_evidence(
            provider=record.provider.value,
            source_runtime_profile_contract_id=(
                self._source_runtime_configuration.profile.contract_id
            ),
            source_runtime_profile_content_sha256=(
                self._source_runtime_configuration.profile.content_sha256
            ),
            profile_contract_id=plan.profile_contract_id,
            profile_content_sha256=plan.profile_content_sha256,
            coding_task_id=plan.coding_task_id,
            registration_context_sha256=(
                initial.initial_writeback_secret_registration.registration_context_sha256
            ),
            readiness_state=record.readiness.state.value,
            readiness_generation=controller.acquired_ready_generation,
            initial_writeback_state=(initial.initial_writeback_commit.state.value),
            initial_writeback_generation=(initial.initial_writeback_commit.generation),
            initial_writeback_registered_value_count=(
                initial.initial_writeback_secret_registration.registered_value_count
            ),
            initial_writeback_completed=(
                initial.initial_writeback_commit.rotation_writeback_completed
            ),
            attempt_writebacks=tuple(attempts),
            release_state=release.state.value,
            release_generation=release.generation,
            release_rotation_writeback_completed=(release.rotation_writeback_completed),
            materialization_destruction_proven=(release.materialization_destruction_proven),
            ambient_provider_credential_source_read=(
                source.ambient_provider_credential_source_read
            ),
            project_credential_source_read=(source.project_credential_source_read),
            host_credential_source_mounted=(source.host_credential_source_mounted),
            project_credential_source_persisted=(source.project_credential_source_persisted),
            raw_credential_values_persisted_in_run_artifacts=(
                source.raw_credential_values_persisted_in_run_artifacts
            ),
        )


class ProductionOfficialOAuthBootstrap:
    """Materialize only the official provider credential into opened Agent tmpfs."""

    def __init__(
        self,
        *,
        interaction_factory: OAuthInteractionFactory = SystemOfficialOAuthUserInteraction,
        executor_factory: OAuthExecutorFactory | None = None,
    ) -> None:
        if not callable(interaction_factory):
            raise TypeError("interaction_factory must be callable")
        if executor_factory is not None and not callable(executor_factory):
            raise TypeError("executor_factory must be callable or None")
        self._interaction_factory = interaction_factory
        self._executor_factory = executor_factory or _build_default_oauth_executor
        self._secret_filters: list[RejectingExactValueRunRecordSecretFilter] = []
        self._record: ProductionOAuthBootstrapRecord | None = None
        self._attempted = False

    @property
    def record(self) -> ProductionOAuthBootstrapRecord | None:
        return self._record

    def bootstrap_official_user_assisted(
        self,
        *,
        provider: HookLiveProvider,
        agent_container_id: str,
        agent_container_name: str,
        gateway_runtime: ProductionDeclaredGatewayRuntime,
        docker: IsolatedDockerClient,
    ) -> bool:
        if (
            type(provider) is not HookLiveProvider
            or type(agent_container_name) is not str
            or not agent_container_name
            or not isinstance(docker, IsolatedDockerClient)
            or self._attempted
        ):
            return False
        identity = gateway_runtime.gateway_bundle.identity
        exact_provider = _agent_provider(provider)
        if identity.provider is not exact_provider:
            return False
        self._attempted = True
        contract = build_production_official_oauth_materialization_contract(exact_provider)
        bootstrap_id = f"{identity.coding_task_id}:h2-oauth-bootstrap"
        activation: GatewayBootstrapActivatedEvidence | None = None
        credential: CredentialBootstrapEvidence | None = None
        close: GatewayBootstrapCloseEvidence | None = None
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        self._secret_filters.append(secret_filter)
        try:
            activation = gateway_runtime.open_oauth_bootstrap(bootstrap_id=bootstrap_id)
            if type(activation) is not GatewayBootstrapActivatedEvidence:
                return False
            target = ContainerCredentialStoreTarget(
                agent_container_id=agent_container_id,
                gateway_identity=identity,
            )
            plan = build_provider_credential_plan(
                identity=identity,
                target=target,
                profile_contract_id=contract.profile_contract_id,
                profile_content_sha256=contract.profile_content_sha256,
                requested_scopes=contract.requested_scopes,
                bootstrap_method=contract.bootstrap_method,
            )
            registrar = CredentialSecretRegistrar(
                secret_filter.credential_secret_registry_capability(),
                registration_context_sha256=credential_registration_context_sha256(plan),
            )
            interaction = self._interaction_factory()
            executor = self._executor_factory(contract, docker, interaction)
            credential = executor.execute(
                target=target,
                arguments=contract.official_cli_arguments,
                timeout_seconds=gateway_runtime.remaining_oauth_bootstrap_work_seconds(),
                secret_registrar=registrar,
            )
            if not _credential_evidence_matches_plan(credential, plan):
                return False
        finally:
            if activation is not None:
                close = gateway_runtime.close_oauth_bootstrap()
        if (
            credential is None
            or type(close) is not GatewayBootstrapCloseEvidence
            or close.binding != activation.binding
        ):
            return False
        self._record = ProductionOAuthBootstrapRecord(
            provider=provider,
            activation=activation,
            credential=credential,
            close=close,
        )
        return True


def build_production_hook_sidecar_manifest(
    *,
    request: ProviderHookLiveRequest,
    probe_assets: ProviderHookProbeAssets,
) -> dict[str, object]:
    """Build the secret-free manifest consumed by the production hook sidecar."""

    if (
        type(request) is not ProviderHookLiveRequest
        or type(probe_assets) is not ProviderHookProbeAssets
        or probe_assets.provider != request.provider.value
    ):
        raise ValueError("hook sidecar manifest input is invalid")
    validate_provider_hook_probe_assets(probe_assets)
    if (
        probe_assets.probe_configuration_sha256
        != EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[request.provider.value]
        or probe_assets.probe_configuration_sha256 != request.expected_probe_configuration_sha256
        or probe_assets.probe_handler_sha256 != EXPECTED_HOOK_PROBE_HANDLER_SHA256
        or probe_assets.probe_handler_sha256 != request.expected_probe_handler_sha256
        or len(probe_assets.executables) != 1
    ):
        raise ValueError("hook sidecar assets differ from the H2 pins")
    provider_id = _PROVIDER_ID[request.provider]
    native_contract = _NATIVE_HOOK_CONTRACT_VERSION[request.provider]
    events = probe_events_for_provider(request.provider.value)
    handlers: list[dict[str, object]] = []
    for index, (hook_id, native_event) in enumerate(
        zip(HOOK_PROBE_HOOK_IDS[: len(events)], events, strict=True)
    ):
        handlers.append(
            {
                "allowed_exit_codes": [0, 2] if native_event == "Stop" else [0],
                "contribution_id": HOOK_PROBE_CONTRIBUTION_ID,
                "dispatch_policy": {
                    "cadence_effect_evidence": None,
                    "deduplication_policy": ("same_dispatch_id_transport_retry_only"),
                    "effect_policy": "context_only_read_only",
                    "identity_source": "harness_dispatch_id",
                    "native_hook_contract_version": native_contract,
                    "provider_exactly_once_claimed": False,
                    "provider_id": provider_id,
                },
                "effect_policy": "context_only_read_only",
                "handler_content_sha256": probe_assets.probe_handler_sha256,
                "hook_id": hook_id,
                "input_limit_bytes": 64 * 1024,
                "native_event": native_event,
                "output_limit_bytes": 64 * 1024,
                "private_handler_path": (f"/run/agent-memory-lab/hook-dispatch/handlers/{index}"),
                "provider_id": provider_id,
                "source_path": _HOOK_SOURCE_PATH,
                "termination_timeout_seconds": 1.0,
                "timeout_seconds": 5.0,
            }
        )
    return {
        "coding_task_id": f"h2-{request.provider.value}-hook-probe",
        "handlers": handlers,
        "schema_version": 1,
    }


class CredentialFreeProductionHookProviderRuntime:
    """Own one disposable H2 topology through OAuth, execution, and revoke."""

    def __init__(
        self,
        *,
        provider: HookLiveProvider,
        oauth_bootstrap: ProductionHookOAuthBootstrapPort | None = None,
        process_transport_factory: ProviderProcessTransportFactory | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(provider) is not HookLiveProvider:
            raise ValueError("production hook topology provider must be exact")
        if oauth_bootstrap is not None and not callable(
            getattr(oauth_bootstrap, "bootstrap_official_user_assisted", None)
        ):
            raise TypeError("oauth_bootstrap must implement ProductionHookOAuthBootstrapPort")
        if process_transport_factory is not None and not callable(process_transport_factory):
            raise TypeError("process_transport_factory must be callable or None")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._provider = provider
        self._oauth_bootstrap = oauth_bootstrap
        self._clock = monotonic_clock
        self._process_transport_factory = (
            process_transport_factory or _build_default_process_transport
        )
        self._temporary_directory = tempfile.TemporaryDirectory(
            prefix=f"aml-h2-{provider.value}-docker-client-"
        )
        self._docker = IsolatedDockerClient(
            Path(self._temporary_directory.name),
        )
        self._scope = uuid.uuid4().hex[:16]
        self._gateway_runtime: ProductionDeclaredGatewayRuntime | None = None
        self._agent_image_content_id: str | None = None
        self._agent_container_name = f"aml-h2-{provider.value}-agent-{self._scope}"
        self._sidecar_container_name = f"aml-h2-{provider.value}-hook-{self._scope}"
        self._agent_container_id: str | None = None
        self._sidecar_container_id: str | None = None
        self._agent_creation_attempted = False
        self._sidecar_creation_attempted = False
        self._volumes: list[str] = []
        self._runtime_names: ProductionHookRuntimeNames | None = None
        self._request: ProviderHookLiveRequest | None = None
        self._probe_assets: ProviderHookProbeAssets | None = None
        self._active_strategy: HookImplementationStrategy | None = None
        self._active_attempt_id: str | None = None
        self._active_grant_id: str | None = None
        self._active_process_transport: ProductionHookProviderProcessTransport | None = None
        self._close_evidence: dict[HookImplementationStrategy, AgentPhaseCloseEvidence] = {}
        self._project_oauth_rotation_by_strategy: dict[
            HookImplementationStrategy, ProjectOAuthAttemptCredentialRotation
        ] = {}
        self._dispatch_prefix: tuple[SanitizedHookDispatchEntry, ...] = ()
        self._dispatch_start_by_strategy: dict[HookImplementationStrategy, int] = {}
        self._dispatches_by_strategy: dict[
            HookImplementationStrategy, tuple[SanitizedHookDispatchEntry, ...]
        ] = {}
        self._dispatch_audit_by_strategy: dict[
            HookImplementationStrategy, ProductionHookDispatchAuditEvidence
        ] = {}
        self._sanitized_capture_by_strategy: dict[HookImplementationStrategy, bytes] = {}
        self._provider_execution_deadline: float | None = None
        self._activation_failure_stage: str | None = None
        self._declared_routes_proven = False
        self._isolated_oauth_bootstrap_proven = False
        self._project_oauth_source_evidence: CredentialBootstrapEvidence | None = None
        self._opened = False
        self._closed = False

    @property
    def activation_failure_stage(self) -> str | None:
        return self._activation_failure_stage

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
            raise ValueError("production hook topology input is invalid")
        if self._opened or self._closed:
            raise RuntimeError("production hook topology is single-use")
        self._opened = True
        self._request = request
        self._probe_assets = probe_assets
        self._provider_execution_deadline = self._clock() + request.hard_timeout_seconds
        validate_provider_hook_probe_assets(probe_assets)
        lock = _load_production_image_lock()
        try:
            agent_image = self._docker.resolve_local_image(DEFAULT_IMAGE_TAG)
        except BaseException:
            agent_image = None
        if (
            agent_image is None
            or agent_image.content_id != lock.image_content_id
            or agent_image.platform != TARGET_PLATFORM
        ):
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=None,
                kind="pinned_image_missing",
            )
        self._agent_image_content_id = agent_image.content_id
        model_alias = "model"
        oauth_alias = _official_oauth_gateway_network_alias()
        identity = CodingTaskGatewayIdentity(
            identity_id=f"h2-gateway-{self._provider.value}-{self._scope}",
            coding_task_id=f"h2-{self._provider.value}-hook-probe",
            provider=_agent_provider(self._provider),
        )
        bundle = build_declared_gateway_bundle(
            identity=identity,
            image_ref=f"agent-memory-lab-runtime@{agent_image.content_id}",
            agent_network_name=(f"aml-h2-{self._provider.value}-internal-{self._scope}"),
            egress_network_name=(f"aml-h2-{self._provider.value}-egress-{self._scope}"),
            deployment_container_name=(f"aml-h2-{self._provider.value}-gateway-{self._scope}"),
            model_network_alias=model_alias,
            oauth_network_alias=oauth_alias,
        )
        bootstrap_policy = OAuthBootstrapGatewayPolicy(
            policy_id=f"h2-{self._provider.value}-oauth-bootstrap-v1",
            allowed_oauth_routes=bundle.oauth.allowed_routes,
            max_provider_requests=32,
            max_concurrent_provider_requests=4,
            rate=FixedWindowRatePolicy(
                max_provider_requests=32,
                window_seconds=300,
                window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
            ),
            work_timeout_seconds=request.hard_timeout_seconds,
            close_timeout_seconds=20,
        )
        self._gateway_runtime = ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=bundle,
            sidecar_program=build_production_gateway_sidecar_program(),
            oauth_bootstrap_policy=bootstrap_policy,
            cleanup_identity_id=(f"h2-cleanup-{self._provider.value}-{self._scope}"),
            production_run_id=f"h2-run-{self._provider.value}-{self._scope}",
            command_runner=self._run_gateway_command,
            absolute_deadline_command_runner=(
                self._run_gateway_command_at_deadline
            ),
            monotonic_clock=self._clock,
            operation_timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
            cleanup_timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
        )
        socket_volume = self._create_volume("socket")
        source_volume = self._create_volume("source")
        self._populate_hook_source(
            source_volume=source_volume,
            content=probe_assets.executables[0].content,
        )
        manifest = build_production_hook_sidecar_manifest(
            request=request,
            probe_assets=probe_assets,
        )
        self._sidecar_creation_attempted = True
        self._sidecar_container_id = self._docker.create_container(
            "create",
            "--name",
            self._sidecar_container_name,
            "--label",
            f"{_OWNERSHIP_LABEL}={self._scope}",
            "--pull",
            "never",
            *isolation_plan.build_sidecar_create_options(
                socket_volume_name=socket_volume,
                source_volume_name=source_volume,
            ),
            "--workdir",
            "/workspace",
            "--env",
            (
                "AGENT_MEMORY_LAB_HOOK_MANIFEST_B64="
                + base64.b64encode(
                    json.dumps(
                        manifest,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).decode("ascii")
            ),
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            agent_image.content_id,
            "python3",
            _HOOK_SERVER_PATH,
        )
        agent_environment = _agent_environment(self._provider)
        self._agent_creation_attempted = True

        def create_agent_container(
            codex_seccomp_security_opt: str | None,
        ) -> str:
            return self._docker.create_container(
                "create",
                "--name",
                self._agent_container_name,
                "--label",
                f"{_OWNERSHIP_LABEL}={self._scope}",
                "--pull",
                "never",
                *isolation_plan.build_agent_create_options(
                    provider=self._provider,
                    internal_network_name=(self._gateway_runtime.agent_network_name),
                    socket_volume_name=socket_volume,
                    codex_seccomp_security_opt=(codex_seccomp_security_opt),
                ),
                *tuple(
                    item
                    for name, value in agent_environment
                    for item in ("--env", f"{name}={value}")
                ),
                "--workdir",
                "/workspace",
                agent_image.content_id,
                "python3",
                "-c",
                "import time; time.sleep(300)",
            )

        if self._provider is HookLiveProvider.CODEX:
            with staged_codex_workspace_write_seccomp_security_opt() as security_opt:
                self._agent_container_id = create_agent_container(security_opt)
        else:
            self._agent_container_id = create_agent_container(None)
        self._docker.run("start", self._sidecar_container_id)
        self._docker.run("start", self._agent_container_id)
        self._wait_for_hook_socket()
        if self._provider is HookLiveProvider.CLAUDE:
            self._write_agent_configuration(probe_assets)
        names = ProductionHookRuntimeNames(
            agent_container_name=self._agent_container_name,
            model_gateway_name=model_alias,
            oauth_gateway_name=oauth_alias,
        )
        self._runtime_names = names
        return names

    def build_private_state(
        self,
        names: ProductionHookRuntimeNames,
    ) -> DockerPrivateHookProbeStateLifecycle:
        if (
            not self._opened
            or self._closed
            or names is not self._runtime_names
            or self._agent_container_id is None
            or self._sidecar_container_id is None
        ):
            raise RuntimeError("production hook private-state topology is unavailable")
        return DockerPrivateHookProbeStateLifecycle(
            port=IsolatedDockerPrivateHookProbeStateCommandPort(
                docker=self._docker,
                agent_provider=self._provider,
                agent_container_name=self._agent_container_name,
                hook_sidecar_container_name=self._sidecar_container_name,
            )
        )

    def prove_declared_routes(self) -> bool:
        if (
            not self._opened
            or self._closed
            or self._runtime_names is None
            or self._agent_container_id is None
            or self._gateway_runtime is None
        ):
            return False
        try:
            completed = self._docker.run(
                "exec",
                self._agent_container_name,
                "node",
                "-e",
                _ROUTE_PROBE_SOURCE,
                self._runtime_names.model_gateway_name,
                self._runtime_names.oauth_gateway_name,
                check=False,
                timeout_seconds=10.0,
            )
            if (
                completed.returncode != 0
                or completed.stderr
                or not 1 <= len(completed.stdout.encode("utf-8")) <= 4096
            ):
                return False
            observed = json.loads(
                completed.stdout,
                object_pairs_hook=_unique_object,
                parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
            )
            proven = observed == {
                "general_internet_unreachable": True,
                "harness_control_unreachable": True,
                "model_gateway_reachable": True,
                "oauth_gateway_reachable": True,
            }
            self._declared_routes_proven = proven
            return proven
        except BaseException:
            return False

    def bootstrap_official_user_assisted(self) -> bool:
        """Invoke the injected credential capability; H2 admits project reuse only."""

        bootstrap = self._oauth_bootstrap
        gateway_runtime = self._gateway_runtime
        agent_container_id = self._agent_container_id
        if (
            bootstrap is None
            or not self._opened
            or self._closed
            or gateway_runtime is None
            or agent_container_id is None
        ):
            return False
        try:
            proven = (
                bootstrap.bootstrap_official_user_assisted(
                    provider=self._provider,
                    agent_container_id=agent_container_id,
                    agent_container_name=self._agent_container_name,
                    gateway_runtime=gateway_runtime,
                    docker=self._docker,
                )
                is True
            )
            if proven and type(bootstrap) is ProductionProjectOAuthSourceBootstrap:
                record = bootstrap.record
                if (
                    type(record) is not ProductionProjectOAuthSourceRecord
                    or record.credential.bootstrap_method
                    is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
                ):
                    return False
                self._project_oauth_source_evidence = record.credential
            if (
                proven
                and self._provider is HookLiveProvider.CODEX
                and type(bootstrap) is not ProductionProjectOAuthEnrollmentBootstrap
            ):
                probe_assets = self._probe_assets
                if type(probe_assets) is not ProviderHookProbeAssets:
                    return False
                self._prepare_codex_project()
                self._write_agent_configuration(probe_assets)
                proven = self._preseed_codex_hook_trust()
            self._isolated_oauth_bootstrap_proven = proven
            return proven
        except BaseException:
            return False

    @property
    def bootstrap_failure_stage(self) -> str | None:
        bootstrap = self._oauth_bootstrap
        if type(bootstrap) is not ProductionProjectOAuthSourceBootstrap:
            return None
        phase = bootstrap.failure_phase
        if type(phase) is not ProjectOAuthInitialMaterializationPhase:
            return None
        return phase.value

    def supports_long_lived_command_contract(self) -> bool:
        return True

    def activate_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        hard_timeout_seconds: int,
    ) -> bool:
        self._activation_failure_stage = None
        gateway = self._gateway_runtime
        if (
            type(strategy) is not HookImplementationStrategy
            or type(hard_timeout_seconds) is not int
            or hard_timeout_seconds != 300
            or not self._opened
            or self._closed
            or gateway is None
            or self._agent_container_id is None
            or self._active_strategy is not None
        ):
            self._activation_failure_stage = "precondition"
            return False
        if self._provider_execution_deadline is None:
            self._provider_execution_deadline = self._clock() + hard_timeout_seconds
        if self._clock() >= self._provider_execution_deadline:
            self._activation_failure_stage = "deadline"
            return False
        if (
            self._sidecar_container_id is not None
            and self._begin_strategy_dispatch_range(
                strategy,
                timeout_seconds=(self._provider_execution_deadline - self._clock()),
            )
            is not True
        ):
            self._activation_failure_stage = "dispatch_prefix"
            return False
        try:
            transport = self._process_transport_factory(
                self._provider,
                self._docker,
                self._agent_container_name,
                self._clock,
            )
            if type(transport) is not ProductionHookProviderProcessTransport:
                self._activation_failure_stage = "process_transport"
                return False
            attempt_id = f"h2-{self._provider.value}-{strategy.value}-attempt"
            grant_id = f"h2-{self._provider.value}-{strategy.value}-grant"
            gateway.activate_attempt(
                attempt_id=attempt_id,
                grant_id=grant_id,
                model_runtime=_h2_model_runtime(self._provider),
                attempt_gateway_policy=build_subscription_attempt_gateway_policy(
                    policy_id=(
                        f"h2-{self._provider.value}-{strategy.value}-subscription-attempt-policy-v1"
                    ),
                    gateway_bundle=gateway.gateway_bundle,
                    model_max_provider_requests_per_attempt=100,
                    model_max_concurrent_provider_requests=4,
                    model_max_provider_requests_per_window=20,
                    model_rate_window_seconds=60,
                    oauth_max_provider_requests_per_attempt=20,
                    oauth_max_concurrent_provider_requests=2,
                    oauth_max_provider_requests_per_window=10,
                    oauth_rate_window_seconds=60,
                ),
                agent_phase_timeout_seconds=_AGENT_PHASE_TIMEOUT_SECONDS,
                control_timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
            )
        except BaseException:
            self._activation_failure_stage = "gateway_activation"
            return False
        self._active_strategy = strategy
        self._active_attempt_id = attempt_id
        self._active_grant_id = grant_id
        self._active_process_transport = transport
        return True

    def execute_strategy(
        self,
        plan: ProductionHookStrategyPlan,
    ) -> ProductionHookRawCapture:
        transport = self._active_process_transport
        if (
            type(plan) is not ProductionHookStrategyPlan
            or plan.provider is not self._provider
            or plan.strategy is not self._active_strategy
            or transport is None
        ):
            raise RuntimeError("production provider strategy is not active")
        return transport.execute(
            plan,
            deadline_monotonic=self._provider_execution_deadline,
        )

    def close_strategy(
        self,
        strategy: HookImplementationStrategy,
        *,
        before_usage_seal: Callable[[float], bool],
    ) -> ProductionHookProviderCloseEvidence:
        gateway = self._gateway_runtime
        transport = self._active_process_transport
        attempt_id = self._active_attempt_id
        grant_id = self._active_grant_id
        if (
            type(strategy) is not HookImplementationStrategy
            or strategy is not self._active_strategy
            or not callable(before_usage_seal)
            or gateway is None
            or transport is None
            or attempt_id is None
            or grant_id is None
        ):
            raise RuntimeError("production provider strategy close is unavailable")

        def complete_before_usage_seal(remaining_seconds: float) -> bool:
            callback_deadline = self._clock() + _require_remaining_seconds(remaining_seconds)
            if before_usage_seal(remaining_seconds) is not True:
                return False
            if strategy not in self._dispatch_start_by_strategy:
                return self._sidecar_container_id is None
            remaining = callback_deadline - self._clock()
            if remaining <= 0:
                return False
            return self._finish_strategy_dispatch_range(
                strategy,
                timeout_seconds=remaining,
            )

        def stop_processes_then_persist_rotation(
            remaining_seconds: float,
        ) -> int:
            deadline = self._clock() + _require_remaining_seconds(remaining_seconds)
            stopped_count = transport.stop_provider_processes(remaining_seconds)
            if type(stopped_count) is not int or stopped_count < 0:
                raise RuntimeError("provider stop count is invalid")
            bootstrap = self._oauth_bootstrap
            remaining = deadline - self._clock()
            if (
                type(bootstrap) is not ProductionProjectOAuthSourceBootstrap
                or remaining <= 0
                or bootstrap.persist_attempt_rotation(
                    attempt_id=attempt_id,
                    timeout_seconds=remaining,
                )
                is not True
            ):
                raise RuntimeError("project OAuth rotation writeback is unavailable")
            if type(bootstrap.record) is ProductionProjectOAuthSourceRecord:
                rotation = bootstrap.attempt_rotation(attempt_id)
                if type(rotation) is not ProjectOAuthAttemptCredentialRotation:
                    raise RuntimeError("project OAuth rotation receipt is unavailable")
                self._project_oauth_rotation_by_strategy[strategy] = rotation
            return stopped_count

        close = gateway.close_attempt(
            grant_id=grant_id,
            close_timeout_seconds=_AGENT_PHASE_CLOSE_TIMEOUT_SECONDS,
            stop_agent_processes=stop_processes_then_persist_rotation,
            drain_agent_process_streams=transport.drain_provider_streams,
            observe_agent_process_count=transport.observe_provider_process_count,
            before_usage_seal=complete_before_usage_seal,
        )
        if type(close) is not AgentPhaseCloseEvidence or close.operations != (
            "grant_revoke_started",
            "agent_processes_stopped",
            "inflight_requests_cancelled",
            "streams_drained",
            "quiescence_observed",
            "before_usage_seal_completed",
            "usage_sealed",
            "grant_revoked",
        ):
            raise RuntimeError("authoritative provider close evidence is unavailable")
        self._close_evidence[strategy] = close
        self._active_strategy = None
        self._active_attempt_id = None
        self._active_grant_id = None
        self._active_process_transport = None
        return ProductionHookProviderCloseEvidence(
            barrier_completed=True,
            provider_lifecycle_end_observed=True,
            sealed_and_revoked=True,
        )

    def _begin_strategy_dispatch_range(
        self,
        strategy: HookImplementationStrategy,
        *,
        timeout_seconds: float,
    ) -> bool:
        if strategy in self._dispatch_start_by_strategy or strategy in self._dispatches_by_strategy:
            return False
        try:
            observed, audit = self._read_hook_dispatch_evidence(
                timeout_seconds=timeout_seconds,
                audit_strategy=None,
            )
        except BaseException:
            return False
        if (
            audit is not None
            or observed.dispatches != self._dispatch_prefix
            or observed.dispatch_count != len(self._dispatch_prefix)
        ):
            return False
        self._dispatch_start_by_strategy[strategy] = observed.dispatch_count
        return True

    def _finish_strategy_dispatch_range(
        self,
        strategy: HookImplementationStrategy,
        *,
        timeout_seconds: float,
    ) -> bool:
        start = self._dispatch_start_by_strategy.get(strategy)
        if start is None or strategy in self._dispatches_by_strategy:
            return False
        try:
            observed, audit = self._read_hook_dispatch_evidence(
                timeout_seconds=timeout_seconds,
                audit_strategy=strategy,
            )
        except BaseException:
            return False
        if (
            audit is None
            or audit.implementation_strategy != strategy.value
            or start != len(self._dispatch_prefix)
            or observed.dispatch_count < start
            or observed.dispatches[:start] != self._dispatch_prefix
        ):
            return False
        strategy_dispatches = observed.dispatches[start:]
        if not self._strategy_dispatches_are_exact(
            strategy,
            strategy_dispatches,
            first_sequence=start + 1,
        ):
            return False
        self._dispatches_by_strategy[strategy] = strategy_dispatches
        self._dispatch_audit_by_strategy[strategy] = audit
        self._dispatch_prefix = observed.dispatches
        return True

    def _strategy_dispatches_are_exact(
        self,
        strategy: HookImplementationStrategy,
        dispatches: tuple[SanitizedHookDispatchEntry, ...],
        *,
        first_sequence: int,
    ) -> bool:
        expected_order, _expected_counts = expected_provider_hook_cadence(
            self._provider.value,
            strategy.value,
        )
        expected_hook_by_event = dict(
            zip(
                probe_events_for_provider(self._provider.value),
                HOOK_PROBE_HOOK_IDS,
                strict=False,
            )
        )
        return (
            tuple(item.native_event for item in dispatches) == expected_order
            and tuple(item.dispatch_sequence for item in dispatches)
            == tuple(range(first_sequence, first_sequence + len(dispatches)))
            and len({item.hook_dispatch_id for item in dispatches}) == len(dispatches)
            and sum(
                item.native_event == "Stop" and item.handler_exit_code == 2 for item in dispatches
            )
            == 1
            and all(
                item.provider_id == _PROVIDER_ID[self._provider]
                and item.contribution_id == HOOK_PROBE_CONTRIBUTION_ID
                and item.hook_id == expected_hook_by_event.get(item.native_event)
                and item.provider_native_event_id_present is False
                and item.terminal_status == "completed"
                and item.handler_exit_code in ({0, 2} if item.native_event == "Stop" else {0})
                for item in dispatches
            )
        )

    def _read_hook_dispatch_evidence(
        self,
        *,
        timeout_seconds: float,
        audit_strategy: HookImplementationStrategy | None,
    ) -> tuple[
        SanitizedHookDispatchEvidence,
        ProductionHookDispatchAuditEvidence | None,
    ]:
        if self._sidecar_container_id is None or self._request is None:
            raise RuntimeError("hook dispatch sidecar evidence is unavailable")
        deadline = time.monotonic() + min(
            _TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
            _require_remaining_seconds(timeout_seconds),
        )
        barrier_timeout = deadline - time.monotonic()
        if barrier_timeout <= 0:
            raise RuntimeError("hook dispatch sidecar FIFO barrier failed")
        barrier = self._docker.run(
            "exec",
            "--user",
            "0:0",
            self._sidecar_container_name,
            "python3",
            "-c",
            _HOOK_DISPATCH_FIFO_BARRIER_SOURCE,
            _HOOK_DISPATCH_SOCKET_PATH,
            str(barrier_timeout),
            check=False,
            timeout_seconds=barrier_timeout,
        )
        if (
            barrier.returncode != 0
            or barrier.stdout != "barrier-proven\n"
            or barrier.stderr
        ):
            raise RuntimeError("hook dispatch sidecar FIFO barrier failed")
        export_timeout = deadline - time.monotonic()
        if export_timeout <= 0:
            raise RuntimeError("hook dispatch sidecar evidence export failed")
        arguments = [
            "exec",
            "--user",
            "0:0",
            self._sidecar_container_name,
            "python3",
            _HOOK_SERVER_PATH,
            "--export-evidence",
        ]
        if audit_strategy is not None:
            arguments.extend(("--audit-strategy", audit_strategy.value))
        completed = self._docker.run(
            *arguments,
            check=False,
            timeout_seconds=export_timeout,
        )
        serialized = completed.stdout.encode("utf-8")
        if (
            completed.returncode != 0
            or completed.stderr
            or not serialized
            or len(serialized) > _MAXIMUM_INSPECTION_BYTES
        ):
            raise RuntimeError("hook dispatch sidecar evidence export failed")
        expected_coding_task_id = f"h2-{self._provider.value}-hook-probe"
        if audit_strategy is None:
            return (
                parse_sanitized_hook_dispatch_evidence(
                    serialized,
                    expected_coding_task_id=expected_coding_task_id,
                ),
                None,
            )
        return _parse_strategy_dispatch_evidence(
            serialized,
            expected_coding_task_id=expected_coding_task_id,
            expected_provider=self._provider,
            expected_strategy=audit_strategy,
        )

    def export_sanitized_capture(
        self,
        strategy: HookImplementationStrategy,
        *,
        turn_observations: tuple[ProductionHookTurnObservation, ...],
        private_hook_probe_state_stage_evidence,
        private_hook_probe_state_destroy_evidence,
        provider_lifecycle_end_observed: bool,
    ) -> bytes:
        request = self._request
        close = self._close_evidence.get(strategy)
        dispatches = self._dispatches_by_strategy.get(strategy)
        audit = self._dispatch_audit_by_strategy.get(strategy)
        source = self._project_oauth_source_evidence
        if (
            type(strategy) is not HookImplementationStrategy
            or request is None
            or close is None
            or dispatches is None
            or audit is None
            or type(source) is not CredentialBootstrapEvidence
            or source.bootstrap_method
            is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
            or type(self._project_oauth_rotation_by_strategy.get(strategy))
            is not ProjectOAuthAttemptCredentialRotation
            or strategy in self._sanitized_capture_by_strategy
            or type(turn_observations) is not tuple
            or len(turn_observations) != 2
            or any(
                type(observation) is not ProductionHookTurnObservation
                for observation in turn_observations
            )
            or type(private_hook_probe_state_stage_evidence)
            is not PrivateHookProbeStateStageEvidence
            or type(private_hook_probe_state_destroy_evidence)
            is not PrivateHookProbeStateDestroyEvidence
            or provider_lifecycle_end_observed is not True
        ):
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind="sanitized_capture_state_unproven",
            )
        nonce_plan = PrivateContextNoncePlan(request.context_nonce)
        if (
            private_hook_probe_state_stage_evidence.proves(nonce_plan) is not True
            or private_hook_probe_state_destroy_evidence.proves(nonce_plan) is not True
            or private_hook_probe_state_destroy_evidence.stop_marker_was_present is not True
            or len({observation.provider_identity_sha256 for observation in turn_observations}) != 1
        ):
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind="context_injection_unproven",
            )
        grant = close.grant_evidence
        expected_model_runtime = _h2_model_runtime(self._provider)
        if (
            grant.model_runtime != expected_model_runtime
            or grant.model_request_count <= 0
            or grant.raw_provider_output_persisted is not False
            or _gateway_model_runtime_observation_is_exact(
                grant.gateway_usage_seal,
                expected_model_runtime,
                self._provider,
            )
            is not True
        ):
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind="model_runtime_telemetry_unavailable",
            )
        event_order = tuple(dispatch.native_event for dispatch in dispatches)
        event_names = tuple(dict.fromkeys(event_order))
        event_counts = tuple((event, event_order.count(event)) for event in event_names)
        payload_key_sets: list[tuple[str, tuple[str, ...]]] = []
        for event in event_names:
            observed_key_sets = {
                dispatch.provider_payload_key_set
                for dispatch in dispatches
                if dispatch.native_event == event
            }
            if len(observed_key_sets) != 1:
                raise ProviderHookLiveGateFailed(
                    provider=self._provider,
                    strategy=strategy,
                    kind="payload_key_set_invalid",
                )
            payload_key_sets.append((event, observed_key_sets.pop()))
        context_effects = tuple(
            (
                event,
                any(
                    dict(observation.context_effect_observed_by_event)[event]
                    for observation in turn_observations
                ),
            )
            for event in CONTEXT_EFFECT_EVENTS
        )
        runtime_isolation_proven = self._prove_runtime_isolation()
        model_policy_evidence = grant.gateway_policy_evidence.model
        model_denial_category_counts = tuple(
            sorted(
                (
                    category.value,
                    sum(
                        denial.count
                        for denial in model_policy_evidence.denials
                        if denial.category is category
                    ),
                )
                for category in GatewayDenialCategory
                if any(denial.category is category for denial in model_policy_evidence.denials)
            )
        )
        evidence = ProviderHookStrategyEvidence(
            provider=self._provider,
            implementation_strategy=strategy,
            resolved_image_content_id=self._agent_image_content_id or "",
            cli_version=request.expected_cli_version,
            configuration_sha256=request.expected_configuration_sha256,
            handler_sha256=request.expected_handler_sha256,
            probe_configuration_sha256=request.expected_probe_configuration_sha256,
            probe_handler_sha256=request.expected_probe_handler_sha256,
            coding_task_identity_sha256=(audit.coding_task_identity_sha256),
            provider_session_continuity=True,
            session_end_native_hook_status=(
                SessionEndNativeHookStatus.DELIVERY_OBSERVED
                if self._provider is HookLiveProvider.CLAUDE
                else SessionEndNativeHookStatus.NATIVE_EVENT_UNAVAILABLE
            ),
            event_order=event_order,
            event_counts=event_counts,
            payload_key_sets=tuple(payload_key_sets),
            context_nonce_sha256=request.context_nonce_sha256,
            context_marker_sha256_by_event=(request.context_marker_sha256_by_event),
            context_effect_observed_by_event=context_effects,
            stop_block_observed=True,
            provider_deliveries_observed=len(dispatches),
            unique_hook_dispatch_ids_observed=len(
                {dispatch.hook_dispatch_id for dispatch in dispatches}
            ),
            same_dispatch_transport_retry_replayed=(audit.same_dispatch_transport_retry_replayed),
            identical_payload_dispatches_not_merged=(audit.identical_payload_dispatches_not_merged),
            dispatch_audit_evidence=audit,
            dispatch_audit_evidence_sha256=(audit.canonical_dispatch_audit_sha256),
            codex_project_trust_preseeded=(
                True if self._provider is HookLiveProvider.CODEX else None
            ),
            codex_exact_hook_hash_trust_preseeded=(
                True if self._provider is HookLiveProvider.CODEX else None
            ),
            requested_model_id=grant.model_runtime.requested_model_id,
            resolved_model_id=grant.model_runtime.resolved_model_id,
            model_request_parameters=grant.model_runtime.model_request_parameters,
            model_runtime_observation=grant.model_runtime_observation,
            model_runtime_observation_sha256=(grant.model_runtime_observation.canonical_sha256),
            model_received_request_count=(model_policy_evidence.received_request_count),
            model_provider_request_count=(model_policy_evidence.provider_request_count),
            model_denied_request_count=(model_policy_evidence.denied_request_count),
            model_denial_category_counts=model_denial_category_counts,
            model_runtime_observed_at_gateway=True,
            inference_parameter_capture_complete=True,
            model_turn_count=sum(observation.model_turn_count for observation in turn_observations),
            declared_gateway_only=(
                self._declared_routes_proven and grant.gateway_policy_evidence.policy_compliant
            ),
            isolated_credential_bootstrap=(self._isolated_oauth_bootstrap_proven),
            ambient_provider_credential_source_read=(
                source.ambient_provider_credential_source_read
            ),
            project_credential_source_read=(source.project_credential_source_read),
            host_credential_source_mounted=(source.host_credential_source_mounted),
            project_credential_source_persisted=(source.project_credential_source_persisted),
            raw_credential_values_persisted_in_run_artifacts=(
                source.raw_credential_values_persisted_in_run_artifacts
            ),
            raw_provider_output_persisted=False,
            handler_network_access_denied=runtime_isolation_proven,
            handler_model_access_denied=runtime_isolation_proven,
            private_context_nonce_file_proven=True,
            private_context_nonce_file_destroyed=True,
            private_stop_state_reset_proven=True,
            private_stop_state_destroyed=True,
            provider_lifecycle_end_observed=True,
            hard_timeout_seconds=request.hard_timeout_seconds,
        )
        sanitized = {
            "schema_version": SANITIZED_CAPTURE_SCHEMA_VERSION,
            **evidence.sanitized(),
        }
        serialized = (
            json.dumps(
                sanitized,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        try:
            parse_provider_hook_sanitized_capture(
                serialized,
                expected_provider=self._provider,
                expected_strategy=strategy,
                expected_context_nonce_sha256=request.context_nonce_sha256,
                expected_context_marker_sha256_by_event=(request.context_marker_sha256_by_event),
            )
        except ValueError as error:
            raise ProviderHookLiveGateFailed(
                provider=self._provider,
                strategy=strategy,
                kind=sanitized_capture_failure_kind(error),
            ) from None
        self._sanitized_capture_by_strategy[strategy] = serialized
        return serialized

    def seal_and_revoke(self, strategy: HookImplementationStrategy) -> bool:
        del strategy
        return False

    def validate_model_gateway_capture(
        self,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool:
        request = self._request
        if (
            type(strategy) is not HookImplementationStrategy
            or type(capture) is not bytes
            or request is None
            or self._sanitized_capture_by_strategy.get(strategy) != capture
        ):
            return False
        try:
            parsed = parse_provider_hook_sanitized_capture(
                capture,
                expected_provider=self._provider,
                expected_strategy=strategy,
                expected_context_nonce_sha256=request.context_nonce_sha256,
                expected_context_marker_sha256_by_event=(request.context_marker_sha256_by_event),
            )
        except ValueError:
            return False
        close = self._close_evidence.get(strategy)
        return (
            close is not None
            and parsed.requested_model_id == close.grant_evidence.model_runtime.requested_model_id
            and parsed.resolved_model_id == close.grant_evidence.model_runtime.resolved_model_id
            and parsed.model_request_parameters
            == close.grant_evidence.model_runtime.model_request_parameters
            and parsed.model_runtime_observation == close.grant_evidence.model_runtime_observation
            and parsed.model_runtime_observation_sha256
            == close.grant_evidence.model_runtime_observation.canonical_sha256
            and _gateway_model_runtime_observation_is_exact(
                close.grant_evidence.gateway_usage_seal,
                close.grant_evidence.model_runtime,
                self._provider,
            )
            is True
        )

    def _prove_runtime_isolation(self) -> bool:
        if self._sidecar_container_id is None or self._agent_container_id is None:
            return False
        try:
            completed = self._docker.run(
                "container",
                "inspect",
                self._sidecar_container_name,
                self._agent_container_name,
                check=False,
                timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
            )
            if (
                completed.returncode != 0
                or completed.stderr
                or len(completed.stdout.encode("utf-8")) > _MAXIMUM_INSPECTION_BYTES
            ):
                return False
            return _private_state_topology_is_exact(
                json.loads(
                    completed.stdout,
                    object_pairs_hook=_unique_object,
                    parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
                ),
                agent_provider=self._provider,
                agent_container_name=self._agent_container_name,
                hook_sidecar_container_name=self._sidecar_container_name,
            )
        except BaseException:
            return False

    def close_resources(self) -> bool:
        if self._closed:
            return False
        self._closed = True
        clean = True
        for is_agent, creation_attempted, container_id, name in (
            (
                True,
                self._agent_creation_attempted,
                self._agent_container_id,
                self._agent_container_name,
            ),
            (
                False,
                self._sidecar_creation_attempted,
                self._sidecar_container_id,
                self._sidecar_container_name,
            ),
        ):
            if not creation_attempted:
                continue
            try:
                removed = self._docker.force_remove_container(
                    container_id,
                    fallback_identity=ExpectedContainerIdentity(
                        name=name,
                        image_content_id=self._agent_image_content_id or "sha256:" + "0" * 64,
                        ownership_label_key=_OWNERSHIP_LABEL,
                        ownership_label_value=self._scope,
                    ),
                )
            except BaseException:
                removed = False
            if is_agent:
                source = self._oauth_bootstrap
                if (
                    type(source) is ProductionProjectOAuthSourceBootstrap
                    and type(source.record) is ProductionProjectOAuthSourceRecord
                ):
                    try:
                        if self._active_strategy is not None or self._active_attempt_id is not None:
                            source.abandon()
                            released = False
                        else:
                            released = source.release_after_container_destruction(
                                destruction_proven=removed,
                            )
                    except BaseException:
                        source.abandon()
                        released = False
                    clean = released and clean
            clean = removed and clean
        gateway = self._gateway_runtime
        if gateway is not None and not gateway.deployment_closed:
            try:
                gateway.close_deployment(
                    operation_timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS
                )
            except BaseException:
                clean = False
            else:
                clean = gateway.deployment_closed and clean
        for volume in reversed(self._volumes):
            clean = self._remove_volume(volume) and clean
        self._volumes.clear()
        try:
            self._temporary_directory.cleanup()
        except OSError:
            clean = False
        return clean

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        source = self._oauth_bootstrap
        if self._closed is not True or type(source) is not ProductionProjectOAuthSourceBootstrap:
            raise RuntimeError("project OAuth source lifecycle evidence is unavailable")
        return source.lifecycle_evidence()

    def _run_gateway_command(
        self,
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        if not arguments or arguments[0] != "docker":
            raise ValueError("gateway command must use the isolated Docker client")
        return self._docker.run(
            *arguments[1:],
            check=False,
            timeout_seconds=(_TOPOLOGY_OPERATION_TIMEOUT_SECONDS if timeout is None else timeout),
        )

    def _run_gateway_command_at_deadline(
        self,
        arguments: tuple[str, ...],
        absolute_deadline_monotonic: float,
    ) -> subprocess.CompletedProcess[str]:
        if not arguments or arguments[0] != "docker":
            raise ValueError("gateway command must use the isolated Docker client")
        return self._docker.run(
            *arguments[1:],
            check=False,
            timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
            absolute_deadline_monotonic=absolute_deadline_monotonic,
        )

    def _create_volume(self, role: str) -> str:
        name = f"aml-h2-{self._provider.value}-{role}-{self._scope}"
        created = self._docker.run(
            "volume",
            "create",
            "--label",
            f"{_OWNERSHIP_LABEL}={self._scope}",
            name,
        )
        if created.stdout.strip() != name or created.stderr:
            raise RuntimeError("hook topology volume identity changed")
        self._volumes.append(name)
        return name

    def _populate_hook_source(self, *, source_volume: str, content: bytes) -> None:
        if (
            type(content) is not bytes
            or hashlib.sha256(content).hexdigest() != EXPECTED_HOOK_PROBE_HANDLER_SHA256
        ):
            raise ValueError("hook source differs from its H2 pin")
        name = f"aml-h2-{self._provider.value}-source-init-{self._scope}"
        container_id: str | None = None
        try:
            container_id = self._docker.create_container(
                "create",
                "--name",
                name,
                "--label",
                f"{_OWNERSHIP_LABEL}={self._scope}",
                "--pull",
                "never",
                "--read-only",
                "--network",
                "none",
                "--user",
                "0:0",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=8m",
                "--mount",
                f"type=volume,source={source_volume},destination=/source",
                "--log-driver",
                "none",
                self._agent_image_content_id or "",
                "python3",
                "-c",
                _WRITE_VOLUME_ASSET_SOURCE,
                base64.b64encode(content).decode("ascii"),
            )
            completed = self._docker.run(
                "start",
                "--attach",
                container_id,
                check=False,
            )
            if completed.returncode != 0 or completed.stdout or completed.stderr:
                raise RuntimeError("hook source volume initialization failed")
        finally:
            try:
                removed = self._docker.force_remove_container(
                    container_id,
                    fallback_identity=ExpectedContainerIdentity(
                        name=name,
                        image_content_id=self._agent_image_content_id or "sha256:" + "0" * 64,
                        ownership_label_key=_OWNERSHIP_LABEL,
                        ownership_label_value=self._scope,
                    ),
                )
            except BaseException:
                removed = False
            if not removed:
                raise RuntimeError("hook source initializer cleanup is unproven")

    def _wait_for_hook_socket(self) -> None:
        deadline = time.monotonic() + _HOOK_SOCKET_WAIT_SECONDS
        probe = (
            "from pathlib import Path;"
            "raise SystemExit(not Path('/run/agent-memory-lab/hook-dispatch.sock').is_socket())"
        )
        while True:
            observed = self._docker.run(
                "exec",
                "--user",
                "0:0",
                self._sidecar_container_name,
                "python3",
                "-c",
                probe,
                check=False,
                timeout_seconds=5.0,
            )
            if observed.returncode == 0 and not observed.stdout and not observed.stderr:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("production hook sidecar socket is unavailable")
            time.sleep(0.05)

    def _write_agent_configuration(
        self,
        probe_assets: ProviderHookProbeAssets,
    ) -> None:
        completed = self._docker.run(
            "exec",
            "--user",
            "10001:10001",
            self._agent_container_name,
            "python3",
            "-c",
            _WRITE_AGENT_CONFIGURATION_SOURCE,
            str(probe_assets.config_path),
            base64.b64encode(probe_assets.configuration).decode("ascii"),
            check=False,
        )
        if completed.returncode != 0 or completed.stdout or completed.stderr:
            raise RuntimeError("provider hook configuration materialization failed")

    def _prepare_codex_project(self) -> None:
        completed = self._docker.run(
            "exec",
            "--user",
            "10001:10001",
            self._agent_container_name,
            "python3",
            "-c",
            _PREPARE_CODEX_PROJECT_SOURCE,
            str(_TOPOLOGY_OPERATION_TIMEOUT_SECONDS),
            check=False,
            timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
        )
        if (
            completed.returncode != 0
            or completed.stdout != "codex-project-proven\n"
            or completed.stderr
        ):
            raise RuntimeError("Codex project root preparation failed")

    def _preseed_codex_hook_trust(self) -> bool:
        request = self._request
        if request is None or self._provider is not HookLiveProvider.CODEX:
            return False
        completed = self._docker.run(
            "exec",
            "--user",
            "10001:10001",
            self._agent_container_name,
            "python3",
            "-c",
            _PRESEED_CODEX_HOOK_TRUST_SOURCE,
            str(_TOPOLOGY_OPERATION_TIMEOUT_SECONDS),
            request.expected_probe_configuration_sha256,
            check=False,
            timeout_seconds=_TOPOLOGY_OPERATION_TIMEOUT_SECONDS,
        )
        return (
            completed.returncode == 0
            and completed.stdout == "codex-hook-trust-proven\n"
            and not completed.stderr
        )

    def _remove_volume(self, name: str) -> bool:
        try:
            inspection = self._docker.run(
                "volume",
                "inspect",
                name,
                check=False,
            )
            if (
                inspection.returncode != 0
                or len(inspection.stdout.encode("utf-8")) > _MAXIMUM_INSPECTION_BYTES
            ):
                return False
            value = json.loads(inspection.stdout)
            if (
                type(value) is not list
                or len(value) != 1
                or type(value[0]) is not dict
                or value[0].get("Name") != name
                or type(value[0].get("Labels")) is not dict
                or value[0]["Labels"].get(_OWNERSHIP_LABEL) != self._scope
            ):
                return False
            self._docker.run("volume", "rm", "--force", name, check=False)
            absent = self._docker.run("volume", "inspect", name, check=False)
            return (
                absent.returncode != 0
                and absent.stdout.strip() in {"", "[]"}
                and "no such volume" in absent.stderr.casefold()
            )
        except BaseException:
            return False


def build_default_production_hook_dependencies(
    provider: HookLiveProvider,
    *,
    oauth_bootstrap: ProductionHookOAuthBootstrapPort | None = None,
    project_store: ProjectOAuthKeychainStore | None = None,
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration | None = None,
) -> tuple[ProductionHookProviderRuntime, PrivateHookProbeStateFactory]:
    """Build Docker-lazy dependencies; project source must be explicitly supplied."""

    if oauth_bootstrap is not None and (
        project_store is not None or project_oauth_source is not None
    ):
        raise ValueError("oauth_bootstrap and project OAuth source are mutually exclusive")
    if project_store is not None and type(project_store) is not ProjectOAuthKeychainStore:
        raise TypeError("project_store must be a ProjectOAuthKeychainStore or None")
    if project_oauth_source is not None and (
        type(project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration
    ):
        raise TypeError(
            "project_oauth_source must be a ProjectOAuthSourceRuntimeConfiguration or None"
        )
    if project_store is not None and project_oauth_source is None:
        raise ValueError("an injected project_store requires its exact source runtime")
    selected_store = project_store
    if selected_store is None and project_oauth_source is not None:
        selected_store = ProjectOAuthKeychainStore(
            backend=MacOSProjectOAuthKeychainBackend(
                helper_executable=project_oauth_source.helper_executable,
                helper_content_sha256=(project_oauth_source.helper_content_sha256),
                lock_root=project_oauth_source.lock_root,
                platform=project_oauth_source.platform,
            )
        )
    selected_bootstrap = (
        ProductionProjectOAuthSourceBootstrap(
            project_store=selected_store,
            source_runtime_configuration=project_oauth_source,
        )
        if selected_store is not None and project_oauth_source is not None
        else oauth_bootstrap
    )
    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=provider,
        oauth_bootstrap=selected_bootstrap,
    )
    return runtime, runtime.build_private_state


def _build_default_oauth_executor(
    contract: OfficialOAuthMaterializationContract,
    docker: IsolatedDockerClient,
    interaction: OfficialOAuthUserInteraction,
) -> ProductionOAuthBootstrapExecutor:
    executable = docker.executable
    resolved = executable if Path(executable).is_absolute() else which(executable)
    if type(resolved) is not str or not Path(resolved).is_absolute():
        raise RuntimeError("isolated Docker executable is unavailable")
    return DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        transport=SubprocessDockerOfficialOAuthTransport(
            docker_executable=PurePosixPath(resolved),
        ),
        interaction=interaction,
    )


def _build_reusable_oauth_transport(
    docker: IsolatedDockerClient,
) -> SubprocessDockerReusableOAuthTransport:
    return SubprocessDockerReusableOAuthTransport(
        docker_executable=_resolved_docker_executable(docker),
    )


def _resolved_docker_executable(docker: IsolatedDockerClient) -> PurePosixPath:
    executable = docker.executable
    resolved = executable if Path(executable).is_absolute() else which(executable)
    if type(resolved) is not str or not Path(resolved).is_absolute():
        raise RuntimeError("isolated Docker executable is unavailable")
    return PurePosixPath(resolved)


def _build_default_process_transport(
    provider: HookLiveProvider,
    docker: IsolatedDockerClient,
    agent_container_name: str,
    monotonic_clock: Callable[[], float],
) -> ProductionHookProviderProcessTransport:
    return ProductionHookProviderProcessTransport(
        provider=provider,
        command_port=DockerProductionHookProviderProcessCommandPort(
            docker=docker,
            agent_container_name=agent_container_name,
        ),
        monotonic_clock=monotonic_clock,
    )


def _gateway_model_runtime_observation_is_exact(
    usage_seal: GatewayUsageSealEvidence,
    expected_model_runtime: ModelRuntimeDeclaration,
    provider: HookLiveProvider,
) -> bool:
    if (
        type(usage_seal) is not GatewayUsageSealEvidence
        or type(expected_model_runtime) is not ModelRuntimeDeclaration
        or type(provider) is not HookLiveProvider
    ):
        return False
    expected_provider = (
        AgentProvider.CLAUDE_CODE if provider is HookLiveProvider.CLAUDE else AgentProvider.CODEX
    )
    observation = usage_seal.model_runtime_observation
    return (
        usage_seal.model_runtime == expected_model_runtime
        and observation.provider is expected_provider
        and observation.model_runtime == expected_model_runtime
        and observation.inference_request_count == usage_seal.model_provider_request_count
        and observation.inference_request_count > 0
        and observation.request_envelope_observed_count == observation.inference_request_count
        and observation.requested_model_observed_at_gateway is True
        and observation.resolved_model_observed_at_gateway is True
        and observation.inference_parameter_capture_complete is True
        and observation.raw_request_bodies_persisted is False
    )


def _h2_model_runtime(provider: HookLiveProvider) -> ModelRuntimeDeclaration:
    if provider is HookLiveProvider.CLAUDE:
        return ModelRuntimeDeclaration(
            requested_model_id="claude-sonnet-4-5",
            resolved_model_id="claude-sonnet-4-5-20250929",
            model_request_parameters=(
                ModelRequestParameter("max_tokens", 32000),
                ModelRequestParameter("thinking_budget_tokens", 31999),
            ),
        )
    return ModelRuntimeDeclaration(
        requested_model_id=CODEX_DECLARED_GATEWAY_MODEL_ID,
        resolved_model_id=CODEX_DECLARED_GATEWAY_MODEL_ID,
        model_request_parameters=(
            ModelRequestParameter("parallel_tool_calls", False),
            ModelRequestParameter("reasoning_effort", "high"),
            ModelRequestParameter("verbosity", "low"),
        ),
    )


def _credential_evidence_matches_plan(
    evidence: CredentialBootstrapEvidence,
    plan: CredentialMaterializationPlan,
) -> bool:
    return (
        type(evidence) is CredentialBootstrapEvidence
        and evidence.coding_task_id == plan.coding_task_id
        and evidence.gateway_identity_id == plan.gateway_identity.identity_id
        and evidence.agent_container_id == plan.target.agent_container_id
        and evidence.profile_contract_id == plan.profile_contract_id
        and evidence.profile_content_sha256 == plan.profile_content_sha256
        and evidence.requested_scopes == plan.requested_scopes
        and evidence.bootstrap_method is plan.bootstrap_method
        and evidence.container_credential_root == plan.container_credential_root
        and evidence.registration_context_sha256 == credential_registration_context_sha256(plan)
        and evidence.credential_materialized_in_isolated_store is True
        and evidence.raw_process_output_persisted is False
        and evidence.bounded_secret_buffers_cleared is True
        and evidence.ambient_provider_credential_source_read
        is plan.ambient_provider_credential_source_read
        and evidence.project_credential_source_read is plan.project_credential_source_read
        and evidence.host_credential_source_mounted is plan.host_credential_source_mounted
        and evidence.project_credential_source_persisted is plan.project_credential_source_persisted
        and evidence.raw_credential_values_persisted_in_run_artifacts
        is plan.raw_credential_values_persisted_in_run_artifacts
    )


def _parse_strategy_dispatch_evidence(
    serialized: bytes,
    *,
    expected_coding_task_id: str,
    expected_provider: HookLiveProvider,
    expected_strategy: HookImplementationStrategy,
) -> tuple[SanitizedHookDispatchEvidence, ProductionHookDispatchAuditEvidence]:
    try:
        value = json.loads(
            serialized,
            object_pairs_hook=_unique_object,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
        )
        if (
            type(value) is not dict
            or set(value)
            != {
                "schema_version",
                "provider_dispatch_evidence",
                "dispatch_audit",
            }
            or value["schema_version"] != STRATEGY_DISPATCH_EVIDENCE_SCHEMA_VERSION
            or type(value["provider_dispatch_evidence"]) is not dict
            or type(value["dispatch_audit"]) is not dict
        ):
            raise ValueError
        provider_dispatch = parse_sanitized_hook_dispatch_evidence(
            json.dumps(
                value["provider_dispatch_evidence"],
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
            expected_coding_task_id=expected_coding_task_id,
        )
        audit = parse_provider_hook_dispatch_audit_evidence(
            value["dispatch_audit"],
            expected_provider=expected_provider.value,
            expected_strategy=expected_strategy.value,
            expected_coding_task_identity_sha256=(provider_dispatch.coding_task_identity_sha256),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("strategy hook dispatch evidence is invalid") from None
    return provider_dispatch, audit


def _require_remaining_seconds(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError("close barrier remaining time must be positive")
    return float(value)


def _invalid_sha256(value: object) -> bool:
    return (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    )


def _require_monotonic_deadline(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("provider execution deadline must be positive")
    return float(value)


def _load_production_image_lock() -> ProductionImageLock:
    try:
        return load_production_image_lock()
    except RuntimeError:
        raise RuntimeError("production image lock is unavailable") from None


def _agent_provider(provider: HookLiveProvider) -> AgentProvider:
    return AgentProvider.CLAUDE_CODE if provider is HookLiveProvider.CLAUDE else AgentProvider.CODEX


def _official_oauth_gateway_network_alias() -> str:
    parsed = urlsplit(OAUTH_GATEWAY_URL)
    if (
        parsed.scheme != "http"
        or parsed.hostname is None
        or parsed.port != 8082
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise RuntimeError("official OAuth gateway URL cannot bind the production topology")
    return parsed.hostname


def _agent_environment(
    provider: HookLiveProvider,
) -> tuple[tuple[str, str], ...]:
    common = (("HOME", "/home/agent"),)
    if provider is HookLiveProvider.CLAUDE:
        return (
            *common,
            ("CLAUDE_CONFIG_DIR", "/credential-store/.claude"),
            (
                "CLAUDE_SECURESTORAGE_CONFIG_DIR",
                "/credential-store/.claude",
            ),
        )
    return (*common, ("CODEX_HOME", "/credential-store/.codex"))


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError("duplicate or invalid JSON key")
        result[key] = value
    return result
