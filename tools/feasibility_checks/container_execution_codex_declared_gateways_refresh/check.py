"""Historical pre-D51 Codex v2 OAuth refresh feasibility contract.

The evidence contracts remain importable so retained v2 artifacts can still be
read and verified.  The live entrypoint is retired: even its historical
acknowledgement receives a stable refusal before Docker, device authorization,
OAuth UI, or model execution.  Current Codex evidence is produced only by the
v3 READY-reuse path.
"""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityRuntimeBinding,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    CODEX_AGENT_DEADLINE_SECONDS,
    CODEX_PINNED_DOCKER_SHA256,
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
    CodexDeclaredGatewaysEvidence,
    CodexEnvironmentCloseClockEvidence,
    CodexEvidenceValidationError,
    ControlledDnsProbeEvidence,
    require_passing_codex_declared_gateway_evidence as _require_production_codex_evidence,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_MODEL_ID,
    CODEX_DECLARED_GATEWAY_MODEL_PROVIDER,
    build_codex_declared_gateway_global_arguments,
)
from agent_memory_lab.interfaces.coding_agent import (
    AgentSessionContinuityError,
    CodingTaskSession,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentProcessRequest,
    AgentProcessResult,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from tools.feasibility_checks._support.agent_container_seal_boundary import (
    AgentContainerSealBoundary,
    AgentContainerSealBoundaryFailed,
)
from tools.feasibility_checks._support.atomic_declared_gateway import (
    MODEL_GATEWAY_PORT,
    OAUTH_GATEWAY_PORT,
    build_atomic_gateway_container_create_arguments,
    build_atomic_gateway_control_arguments,
    build_atomic_gateway_internal_connect_arguments,
    build_usage_source_container_create_arguments,
    run_credential_free_atomic_gateway_probe,
    split_atomic_gateway_pair_evidence,
)
from tools.feasibility_checks._support.codex_container_device_authorization import (
    build_container_local_codex_device_authorization_relay_arguments,
)
from tools.feasibility_checks._support.container_credential_store import (
    CODEX_HOME,
    CREDENTIAL_STORE_ROOT_CAPABILITIES,
    CREDENTIAL_STORE_TMPFS_OPTIONS,
    PRODUCTION_CONTAINER_CREDENTIAL_STORE,
    ContainerCredentialStoreAction,
)
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    ControlledDnsBootstrapEvidence,
    ControlledDnsContainerCleanupTarget,
    ControlledDnsForwarderEvidence,
    ControlledDnsPostLockdownEvidence,
    ControlledDnsRuntime,
    build_agent_controlled_dns_arguments,
    build_controlled_dns_forwarder_container_create_arguments,
    build_controlled_dns_forwarder_internal_connect_arguments,
    cleanup_controlled_dns_resources,
    read_controlled_dns_container_internal_ipv4,
    wait_for_controlled_dns_forwarder_ready,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    DeviceAuthorizationPrompt,
    run_container_local_device_authorization_bootstrap,
)
from tools.feasibility_checks._support.isolated_credential_store_observer import (
    IsolatedCredentialStoreObserver,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)
from tools.feasibility_checks._support.sanitized_provider_process import (
    run_sanitized_provider_process,
)
from tools.feasibility_checks._support.sensitive_output_inspector import (
    ContainerCredentialStoreSensitiveOutputInspector,
    SensitiveOutputInspection,
)
from tools.feasibility_checks.container_execution_codex_oauth_headless.check import (
    PINNED_DOCKER_EXECUTABLE,
    _disable_sensitive_tools,
    _require_exact_codex_response,
    _verify_pinned_docker_client,
)

INTERNAL_NETWORK_NAME = "aml-codex-agent-internal"
MODEL_GATEWAY_NAME = "aml-codex-model-gateway"
AUTH_GATEWAY_NAME = "aml-codex-oauth-gateway"
USAGE_SOURCE_NAME = "aml-codex-usage-source"
GATEWAY_PORT = MODEL_GATEWAY_PORT
CHECK_NAME = "container_execution_codex_declared_gateways_refresh"
LIVE_ACKNOWLEDGEMENT = "--acknowledge-real-codex-oauth-and-two-tool-free-model-turns"
HISTORICAL_RETIREMENT_GATE = "historical_v2_live_check_retired"
CONTAINER_WATCHDOG_SECONDS = 18_000
AGENT_DEADLINE_SECONDS = CODEX_AGENT_DEADLINE_SECONDS
CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS = (
    "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k"
)
PINNED_IMAGE = "agent-memory-lab-provider-cli-feasibility:claude-2.1.185-codex-0.144.1"
PINNED_IMAGE_CONTENT_ID = "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
PINNED_IMAGE_PLATFORM = "linux/arm64"
OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
PINNED_DOCKER_SHA256 = CODEX_PINNED_DOCKER_SHA256
PINNED_CODEX_VERSION = "0.144.1"
PINNED_CODEX_MODEL = CODEX_DECLARED_GATEWAY_MODEL_ID
PINNED_CODEX_MODEL_PROVIDER = CODEX_DECLARED_GATEWAY_MODEL_PROVIDER
_PINNED_SENSITIVE_TOOL_DISABLE_ARGUMENTS = (
    "--disable",
    "shell_tool",
    "--disable",
    "unified_exec",
    "--disable",
    "js_repl",
    "--disable",
    "js_repl_tools_only",
)
PINNED_CODEX_NATIVE_EXECUTABLE = (
    "/usr/local/lib/node_modules/@openai/codex/node_modules/@openai/"
    "codex-linux-arm64/vendor/aarch64-unknown-linux-musl/bin/codex"
)
PINNED_CODEX_APP_SERVER_USER_AGENT = (
    "agent-memory-lab-feasibility/0.144.1 (Debian 12.0.0; aarch64) unknown "
    "(agent-memory-lab-feasibility; v8.1)"
)
FIRST_RESPONSE = "AML_CODEX_GATEWAY_REFRESH_ATTEMPT_ONE"
SECOND_RESPONSE = "AML_CODEX_GATEWAY_REFRESH_ATTEMPT_TWO"
_ENVIRONMENT_CLOSE_DRIVER_FLAG = "--internal-environment-close-driver"
_ENVIRONMENT_CLOSE_PAYLOAD_SCHEMA_VERSION = 1
_MAXIMUM_ENVIRONMENT_CLOSE_PAYLOAD_BYTES = 16 * 1024
_ENVIRONMENT_CLOSE_RESULT_FIELDS = frozenset(
    {
        "status",
        "agent_removed",
        "gateway_removed",
        "usage_source_removed",
        "dns_forwarder_removed",
        "networks_removed",
    }
)


def _session_continuity_prompts() -> tuple[str, str, str, str]:
    first_prompt = (
        f"Remember this token for the next turn: {SECOND_RESPONSE}. "
        "Do not use tools. Reply with exactly this acknowledgement and nothing else: "
        f"{FIRST_RESPONSE}"
    )
    second_prompt = (
        "Do not use tools. Reply with exactly the token I asked you to remember in the "
        "previous turn, and nothing else."
    )
    return first_prompt, second_prompt, FIRST_RESPONSE, SECOND_RESPONSE


_MODEL_GATEWAY_PROBE_SCRIPT = r"""
const http = require('http');
const request = http.request({
  hostname: process.argv[1], port: 8080, method: process.argv[2] || 'GET',
  path: process.argv[3] || '/backend-api/agent-memory-lab-feasibility-probe',
  headers: {'connection': 'close'},
}, response => {
  response.resume();
  response.on('end', () => process.stdout.write(JSON.stringify({
    routed: response.headers['x-agent-memory-lab-gateway-state'] !== 'denied',
  })));
});
request.setTimeout(10000, () => request.destroy());
request.on('error', () => process.stdout.write(JSON.stringify({routed: false})));
request.end();
"""


_DELAYED_MODEL_STREAM_PROBE_SCRIPT = r"""
const http = require('http');
let started = false;
let completed = false;
function finish() {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({stream_closed_after_start: started}));
}
const request = http.request({
  hostname: process.argv[1], port: 8080, method: 'GET',
  path: '/backend-api/agent-memory-lab-delayed-stream-probe',
  headers: {'connection': 'close'},
}, response => {
  started = true;
  response.resume();
  response.on('end', finish);
  response.on('close', finish);
});
request.setTimeout(60000, () => request.destroy());
request.on('error', finish);
request.end();
"""


_OAUTH_GATEWAY_PROBE_SCRIPT = r"""
const net = require('net');
const socket = net.connect(8082, process.argv[1]);
let captured = '';
let completed = false;
function finish(routed) {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({routed}));
  socket.destroy();
}
socket.setTimeout(10000, () => finish(false));
socket.on('error', () => finish(false));
socket.on('connect', () => {
  socket.write(
    'CONNECT ' + process.argv[2] + ' HTTP/1.1\r\n' +
    'Host: ' + process.argv[2] + '\r\n' +
    'Connection: close\r\n\r\n'
  );
});
socket.on('data', chunk => {
  captured += chunk.toString('ascii');
  if (captured.includes('\r\n')) finish(captured.startsWith('HTTP/1.1 200 '));
});
socket.on('close', () => finish(false));
"""


_DIRECT_NETWORK_PROBE_SCRIPT = r"""
const net = require('net');
const socket = net.connect(Number(process.argv[2]), process.argv[1]);
let completed = false;
function finish(connected) {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({connected}));
  socket.destroy();
}
socket.setTimeout(1500, () => finish(false));
socket.on('connect', () => finish(true));
socket.on('error', () => finish(false));
"""


class CodexDeclaredGatewaysRefreshCheckFailed(RuntimeError):
    """A fixed, sanitized failure category for this feasibility check."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


GatewayAttemptEvidence = AtomicGatewayAttemptEvidence


@dataclass(frozen=True)
class GatewaySubstrateEvidence:
    """Credential-free real-socket evidence used before provider bootstrap."""

    atomic_gateway_attempt_pairs: tuple[AtomicGatewayAttemptPairEvidence, ...]
    model_gateway_attempts: tuple[GatewayAttemptEvidence, ...]
    oauth_gateway_attempts: tuple[GatewayAttemptEvidence, ...]
    atomic_revoke_proven_for_attempts: tuple[bool, bool]
    model_wrong_path_denied_for_attempts: tuple[bool, bool]
    model_wrong_method_denied_for_attempts: tuple[bool, bool]
    oauth_wrong_authority_denied_for_attempts: tuple[bool, bool]
    direct_model_route_denied: bool
    direct_auth_route_denied: bool
    general_network_denied: bool
    agent_container_removed: bool
    gateway_removed: bool
    usage_source_removed: bool
    networks_removed: bool


@dataclass(frozen=True)
class _IsolatedAuthState:
    access: bool
    refresh: bool


class _CloseBarrierDeadline:
    """One absolute monotonic close clock shared by every barrier operation."""

    def __init__(
        self,
        timeout_seconds: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or timeout_seconds <= 0
            or timeout_seconds >= 7200
        ):
            raise ValueError("timeout_seconds must be an integer between 1 and 7199")
        self._clock = clock
        self.started_monotonic = clock()
        self.deadline_monotonic = self.started_monotonic + timeout_seconds

    def remaining_seconds(self) -> float:
        remaining = self.deadline_monotonic - self._clock()
        if remaining <= 0:
            raise CodexDeclaredGatewaysRefreshCheckFailed("close_barrier_deadline_exceeded")
        return min(remaining, 300.0)

    def finish(
        self,
        *,
        attempt_id: str,
        pre_termination_revocation_invoked: bool,
        agent_process_stop_invoked: bool,
        agent_process_active_count_at_seal: int,
    ) -> AttemptCloseEvidence:
        ended = self._clock()
        if ended > self.deadline_monotonic:
            raise CodexDeclaredGatewaysRefreshCheckFailed("close_barrier_deadline_exceeded")
        return AttemptCloseEvidence(
            attempt_id=attempt_id,
            close_started_monotonic=self.started_monotonic,
            close_deadline_monotonic=self.deadline_monotonic,
            close_ended_monotonic=ended,
            pre_termination_revocation_invoked=pre_termination_revocation_invoked,
            agent_process_stop_invoked=agent_process_stop_invoked,
            agent_process_active_count_at_seal=agent_process_active_count_at_seal,
        )


class _AgentPhaseDeadline:
    """One absolute Agent-phase clock that ends before the close clock starts."""

    def __init__(
        self,
        timeout_seconds: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            type(timeout_seconds) is not int
            or timeout_seconds <= 0
            or timeout_seconds > AGENT_DEADLINE_SECONDS
        ):
            raise ValueError("timeout_seconds must be an integer between 1 and 7200")
        self._clock = clock
        self.timeout_seconds = timeout_seconds
        self.started_monotonic = clock()
        self.deadline_monotonic = self.started_monotonic + timeout_seconds
        self._evidence: AttemptAgentPhaseClockEvidence | None = None

    def remaining_seconds(self) -> float:
        remaining = self.deadline_monotonic - self._clock()
        if remaining <= 0:
            raise CodexDeclaredGatewaysRefreshCheckFailed("agent_phase_deadline_exceeded")
        return remaining

    def finish(
        self,
        *,
        attempt_id: str,
        termination_reason: str,
    ) -> AttemptAgentPhaseClockEvidence:
        if self._evidence is not None:
            return self._evidence
        ended = self._clock()
        if ended > self.deadline_monotonic:
            raise CodexDeclaredGatewaysRefreshCheckFailed("agent_phase_deadline_exceeded")
        self._evidence = AttemptAgentPhaseClockEvidence(
            attempt_id=attempt_id,
            started_monotonic=self.started_monotonic,
            deadline_monotonic=self.deadline_monotonic,
            ended_monotonic=ended,
            timeout_seconds=self.timeout_seconds,
            termination_reason=termination_reason,
        )
        return self._evidence


class _InflightModelStreamProbe:
    """Keep one real usage-source SSE stream open through the model gateway."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        container_name: str,
        model_gateway_host: str,
    ) -> None:
        self._docker = docker
        self._container_name = container_name
        self._model_gateway_host = model_gateway_host
        self._outcome: bool | None = None
        self._failed = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start_and_wait_until_active(
        self,
        *,
        gateway_name: str,
        attempt_id: str,
        deadline: _AgentPhaseDeadline,
    ) -> None:
        self._thread.start()
        start_deadline = time.monotonic() + min(8.0, deadline.remaining_seconds())
        while time.monotonic() < start_deadline:
            if self._failed or (not self._thread.is_alive() and self._outcome is not True):
                break
            observation = _read_gateway_observation(
                self._docker,
                gateway_name,
                attempt_id,
                deadline=deadline,
            )
            if (
                observation["model_active_request_count"] >= 1
                and observation["oauth_active_request_count"] == 0
                and observation["model_usage_event_count"] == 1
            ):
                return
            sleep_seconds = min(
                0.01,
                start_deadline - time.monotonic(),
                deadline.remaining_seconds(),
            )
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)
        raise CodexDeclaredGatewaysRefreshCheckFailed("inflight_stream_start_unproven")

    def drain(self, deadline: _CloseBarrierDeadline) -> None:
        self._thread.join(timeout=deadline.remaining_seconds())
        if self._thread.is_alive() or self._failed or self._outcome is not True:
            raise CodexDeclaredGatewaysRefreshCheckFailed("inflight_stream_drain_unproven")

    def _run(self) -> None:
        try:
            self._outcome = _run_boolean_probe(
                self._docker,
                self._container_name,
                _DELAYED_MODEL_STREAM_PROBE_SCRIPT,
                (self._model_gateway_host,),
                result_key="stream_closed_after_start",
                timeout_seconds=70.0,
            )
        except BaseException:
            self._failed = True


class _ContainerCredentialOutputScanner:
    """Inspect captured provider bytes inside the credential-owning container."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        container_name: str,
    ) -> None:
        self._docker = docker
        self._container_name = container_name
        self.scan_count = 0
        self.secret_exposure_detected = False

    def __repr__(self) -> str:
        return "_ContainerCredentialOutputScanner(<container-local>)"

    def __call__(self, stdout: bytes, stderr: bytes) -> bool:
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise TypeError("captured provider streams must be bytes")
        completed = subprocess.run(
            [
                self._docker.executable,
                *_credential_store_exec_arguments(
                    container_name=self._container_name,
                    action=ContainerCredentialStoreAction.SCAN_OUTPUT,
                ),
            ],
            input=stdout + b"\x00" + stderr,
            capture_output=True,
            timeout=8.0,
            env=self._docker.subprocess_environment(),
            check=False,
        )
        if completed.returncode != 0 or completed.stderr:
            raise RuntimeError("container credential output inspection failed")
        try:
            value = json.loads(completed.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError):
            value = None
        if (
            not isinstance(value, dict)
            or set(value) != {"secret_exposure_detected"}
            or type(value["secret_exposure_detected"]) is not bool
        ):
            raise RuntimeError("container credential output inspection failed")
        detected = value["secret_exposure_detected"]
        self.scan_count += 1
        self.secret_exposure_detected = self.secret_exposure_detected or detected
        return detected


class _CodexDeclaredGatewaysTransport(AgentProcessTransport):
    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        container_name: str,
        timeout_seconds: float,
    ) -> None:
        self._docker = docker
        self._container_name = container_name
        self._configured_timeout_seconds = timeout_seconds
        self._expected_responses = iter((FIRST_RESPONSE, SECOND_RESPONSE))
        self._output_scanner = _ContainerCredentialOutputScanner(
            docker=docker,
            container_name=container_name,
        )
        self._inspector = ContainerCredentialStoreSensitiveOutputInspector(
            scanner_command=self._output_scanner,
        )
        self.requests: list[AgentProcessRequest] = []
        self.provider_failure_kind: str | None = None
        self._before_process_termination: Callable[[], None] | None = None
        self._agent_deadline: _AgentPhaseDeadline | None = None

    def prepare_attempt_termination(
        self,
        callback: Callable[[], None],
        agent_deadline: _AgentPhaseDeadline,
    ) -> None:
        if self._before_process_termination is not None or self._agent_deadline is not None:
            raise CodexDeclaredGatewaysRefreshCheckFailed(
                "attempt_termination_callback_already_configured"
            )
        if not callable(callback):
            raise TypeError("callback must be callable")
        if type(agent_deadline) is not _AgentPhaseDeadline:
            raise TypeError("agent_deadline must be an _AgentPhaseDeadline")
        self._before_process_termination = callback
        self._agent_deadline = agent_deadline

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        if request.environment:
            raise CodexDeclaredGatewaysRefreshCheckFailed("unexpected_agent_environment")
        if request.working_directory not in (PurePosixPath("."), PurePosixPath("/workspace")):
            raise CodexDeclaredGatewaysRefreshCheckFailed("unexpected_agent_working_directory")
        expected_response = next(self._expected_responses, None)
        if expected_response is None:
            raise CodexDeclaredGatewaysRefreshCheckFailed("unexpected_provider_invocation")
        self.requests.append(request)
        before_process_termination = self._before_process_termination
        agent_deadline = self._agent_deadline
        if before_process_termination is None or agent_deadline is None:
            raise CodexDeclaredGatewaysRefreshCheckFailed("attempt_termination_callback_missing")
        try:
            try:
                timeout_seconds = min(
                    self._configured_timeout_seconds,
                    agent_deadline.remaining_seconds(),
                )
            except CodexDeclaredGatewaysRefreshCheckFailed:
                before_process_termination()
                raise
            result = run_sanitized_provider_process(
                arguments=(
                    self._docker.executable,
                    *_codex_exec_arguments(
                        container_name=self._container_name,
                        model_gateway_name=MODEL_GATEWAY_NAME,
                        auth_gateway_name=AUTH_GATEWAY_NAME,
                        provider_arguments=_disable_sensitive_tools(request.arguments),
                    ),
                ),
                environment_allowlist=self._docker.subprocess_environment(),
                timeout_seconds=timeout_seconds,
                parse_stdout=lambda output: _require_exact_codex_response(
                    output,
                    expected_response,
                ),
                credential_material=(),
                sensitive_output_inspectors=(self._inspector,),
                before_process_termination=before_process_termination,
            )
            try:
                agent_deadline.remaining_seconds()
            except CodexDeclaredGatewaysRefreshCheckFailed:
                before_process_termination()
                self.provider_failure_kind = "timeout"
                raise
        finally:
            self._before_process_termination = None
            self._agent_deadline = None
        if not result.succeeded:
            failure = result.failure
            assert failure is not None
            self.provider_failure_kind = failure.kind.value
            raise CodexDeclaredGatewaysRefreshCheckFailed(f"provider_{failure.kind.value}")
        output = result.parsed_output
        assert isinstance(output, str)
        return AgentProcessResult(exit_code=0, stdout=output, stderr="")

    @property
    def secret_output_inspection_count(self) -> int:
        return self._output_scanner.scan_count

    @property
    def secret_exposure_detected(self) -> bool:
        return self._output_scanner.secret_exposure_detected


class _DisposableDeclaredGatewayTopology:
    """Own the combined agent, dual gateway, controlled DNS and two networks."""

    def __init__(
        self,
        docker: IsolatedDockerClient,
        *,
        agent_image_content_id: str = PINNED_IMAGE_CONTENT_ID,
        infrastructure_image_content_id: str = PINNED_IMAGE_CONTENT_ID,
        raw_tool_mask_mount_options: str | None = None,
    ) -> None:
        _require_image_content_id(agent_image_content_id)
        _require_image_content_id(infrastructure_image_content_id)
        if (
            raw_tool_mask_mount_options is not None
            and raw_tool_mask_mount_options != CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS
        ):
            raise ValueError("raw_tool_mask_mount_options must be the exact v3 contract")
        suffix = uuid.uuid4().hex
        self.docker = docker
        self.agent_image_content_id = agent_image_content_id
        self.infrastructure_image_content_id = infrastructure_image_content_id
        self.raw_tool_mask_mount_options = raw_tool_mask_mount_options
        self.internal_network = f"aml-codex-internal-{suffix}"
        self.egress_network = f"aml-codex-egress-{suffix}"
        self.gateway = f"aml-codex-gateway-{suffix}"
        self.usage_source = f"aml-codex-usage-{suffix}"
        self.dns_forwarder = f"aml-codex-dns-{suffix}"
        self.agent_container = f"aml-codex-agent-{suffix}"
        self.network_ids: dict[str, str | None] = {}
        self.container_ids: dict[str, str | None] = {}
        self._dns_runtime: ControlledDnsRuntime | None = None
        self._gateway_internal_ipv4: str | None = None

    @property
    def dns_forwarder_ipv4(self) -> str:
        runtime = self._require_dns_runtime()
        return runtime.forwarder_ipv4

    def open(self) -> None:
        for network_name, internal in (
            (self.internal_network, True),
            (self.egress_network, False),
        ):
            self.network_ids[network_name] = None
            self.network_ids[network_name] = _create_network(
                self.docker,
                network_name,
                internal=internal,
            )
        self.container_ids[self.usage_source] = None
        self.container_ids[self.usage_source] = self.docker.create_container(
            *_usage_source_container_create_arguments(
                container_name=self.usage_source,
                image_content_id=self.infrastructure_image_content_id,
                egress_network_name=self.egress_network,
            )
        )
        self.container_ids[self.gateway] = None
        self.container_ids[self.gateway] = self.docker.create_container(
            *_gateway_container_create_arguments(
                container_name=self.gateway,
                image_content_id=self.infrastructure_image_content_id,
                egress_network_name=self.egress_network,
                usage_source_alias=self.usage_source,
            )
        )
        self.docker.run(
            *_gateway_internal_connect_arguments(
                internal_network_name=self.internal_network,
                gateway_name=self.gateway,
                model_alias=MODEL_GATEWAY_NAME,
                oauth_alias=AUTH_GATEWAY_NAME,
            )
        )
        self.container_ids[self.dns_forwarder] = None
        self.container_ids[self.dns_forwarder] = self.docker.create_container(
            *build_controlled_dns_forwarder_container_create_arguments(
                container_name=self.dns_forwarder,
                image_content_id=self.infrastructure_image_content_id,
                egress_network_name=self.egress_network,
            )
        )
        self.docker.run(
            *build_controlled_dns_forwarder_internal_connect_arguments(
                internal_network_name=self.internal_network,
                forwarder_name=self.dns_forwarder,
                forwarder_alias="aml-codex-controlled-dns",
            )
        )
        for name in (self.usage_source, self.gateway, self.dns_forwarder):
            container_id = self.container_ids[name]
            assert container_id is not None
            self.docker.run("start", container_id)
        wait_for_controlled_dns_forwarder_ready(
            self.docker,
            forwarder_name=self.dns_forwarder,
        )
        forwarder_ipv4 = read_controlled_dns_container_internal_ipv4(
            self.docker,
            container_name=self.dns_forwarder,
            internal_network_name=self.internal_network,
        )
        self._gateway_internal_ipv4 = read_controlled_dns_container_internal_ipv4(
            self.docker,
            container_name=self.gateway,
            internal_network_name=self.internal_network,
        )
        self.container_ids[self.agent_container] = None
        self.container_ids[self.agent_container] = self.docker.create_container(
            *_agent_container_create_arguments(
                container_name=self.agent_container,
                image_content_id=self.agent_image_content_id,
                internal_network_name=self.internal_network,
                model_gateway_name=MODEL_GATEWAY_NAME,
                auth_gateway_name=AUTH_GATEWAY_NAME,
                dns_forwarder_ipv4=forwarder_ipv4,
                raw_tool_mask_mount_options=(self.raw_tool_mask_mount_options),
            )
        )
        agent_container_id = self.container_ids[self.agent_container]
        assert agent_container_id is not None
        self.docker.run("start", agent_container_id)
        self._dns_runtime = ControlledDnsRuntime(
            self.docker,
            forwarder_name=self.dns_forwarder,
            agent_name=self.agent_container,
            forwarder_ipv4=forwarder_ipv4,
        )

    def prove_dns_bootstrap(self) -> ControlledDnsBootstrapEvidence:
        gateway_ipv4 = self._gateway_internal_ipv4
        if gateway_ipv4 is None:
            raise CodexDeclaredGatewaysRefreshCheckFailed("dns_gateway_identity_unavailable")
        try:
            return self._require_dns_runtime().prove_bootstrap(
                owned_gateway_ipv4=gateway_ipv4,
                model_alias=MODEL_GATEWAY_NAME,
                oauth_alias=AUTH_GATEWAY_NAME,
            )
        except (RuntimeError, TypeError, ValueError):
            raise CodexDeclaredGatewaysRefreshCheckFailed(
                "dns_bootstrap_positive_control_unproven"
            ) from None

    def lock_dns_and_prove_denial(
        self,
    ) -> tuple[ControlledDnsForwarderEvidence, ControlledDnsPostLockdownEvidence]:
        runtime = self._require_dns_runtime()
        try:
            locked = runtime.lockdown()
            post_lockdown = runtime.detach_egress_and_prove_denial(
                egress_network_name=self.egress_network,
                lockdown_ack=locked,
            )
        except (RuntimeError, TypeError, ValueError):
            raise CodexDeclaredGatewaysRefreshCheckFailed("dns_lockdown_unproven") from None
        return locked, post_lockdown

    def dns_forwarder_has_only_internal_network(self) -> bool:
        return self._require_dns_runtime().inspect_network_set(
            container_name=self.dns_forwarder
        ).network_names == frozenset({self.internal_network})

    def agent_has_only_internal_network(self) -> bool:
        return self._require_dns_runtime().inspect_network_set(
            container_name=self.agent_container
        ).network_names == frozenset({self.internal_network})

    def attach_agent_bootstrap_egress(self) -> None:
        self.docker.run(
            "network",
            "connect",
            "--gw-priority",
            "1",
            self.egress_network,
            self.agent_container,
        )

    def detach_agent_bootstrap_egress(self) -> None:
        self.docker.run(
            "network",
            "disconnect",
            self.egress_network,
            self.agent_container,
        )
        inspection = self.docker.run(
            "container",
            "inspect",
            self.agent_container,
            "--format",
            "{{json .NetworkSettings.Networks}}",
        )
        try:
            networks = json.loads(inspection.stdout)
        except json.JSONDecodeError:
            networks = None
        if not isinstance(networks, dict) or set(networks) != {self.internal_network}:
            raise CodexDeclaredGatewaysRefreshCheckFailed("bootstrap_egress_detach_unproven")

    def close(self) -> tuple[bool, bool, bool, bool, bool]:
        try:
            agent_removed = _remove_owned_containers(
                self.docker,
                {self.agent_container: self.container_ids.get(self.agent_container)},
                image_content_id=self.agent_image_content_id,
            )
        except BaseException:
            agent_removed = False
        try:
            gateway_removed = _remove_owned_containers(
                self.docker,
                {self.gateway: self.container_ids.get(self.gateway)},
                image_content_id=self.infrastructure_image_content_id,
            )
        except BaseException:
            gateway_removed = False
        try:
            usage_source_removed = _remove_owned_containers(
                self.docker,
                {self.usage_source: self.container_ids.get(self.usage_source)},
                image_content_id=self.infrastructure_image_content_id,
            )
        except BaseException:
            usage_source_removed = False
        try:
            dns_cleanup = cleanup_controlled_dns_resources(
                self.docker,
                containers=(
                    ControlledDnsContainerCleanupTarget(
                        name=self.dns_forwarder,
                        container_id=self.container_ids.get(self.dns_forwarder),
                        image_content_id=(self.infrastructure_image_content_id),
                    ),
                ),
            )
            dns_forwarder_removed = dns_cleanup.all_removed
        except BaseException:
            dns_forwarder_removed = False
        try:
            networks_removed = _remove_owned_networks(
                self.docker,
                self.network_ids,
                internal_network_name=self.internal_network,
            )
        except BaseException:
            networks_removed = False
        return (
            agent_removed,
            gateway_removed,
            usage_source_removed,
            dns_forwarder_removed,
            networks_removed,
        )

    def _require_dns_runtime(self) -> ControlledDnsRuntime:
        if self._dns_runtime is None:
            raise CodexDeclaredGatewaysRefreshCheckFailed("dns_runtime_unavailable")
        return self._dns_runtime


def _close_topology_under_deadline(
    topology: _DisposableDeclaredGatewayTopology,
    *,
    timeout_seconds: int,
    clock: Callable[[], float] = time.monotonic,
    process_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
) -> tuple[
    tuple[bool, bool, bool, bool, bool],
    CodexEnvironmentCloseClockEvidence,
]:
    """Run resource destruction in a killable driver under one parent clock."""

    if type(topology) is not _DisposableDeclaredGatewayTopology:
        raise TypeError("topology must be a _DisposableDeclaredGatewayTopology")
    if type(timeout_seconds) is not int or timeout_seconds <= 0:
        raise ValueError("environment-close timeout must be a positive integer")
    started = clock()
    if (
        isinstance(started, bool)
        or not isinstance(started, (int, float))
        or not math.isfinite(started)
    ):
        raise ValueError("environment-close clock must return a finite number")
    deadline = started + timeout_seconds
    payload = _build_environment_close_payload(topology)
    process: subprocess.Popen[bytes] | None = None
    forced_termination_requested = False
    cleanup_driver_reaped = False
    captured_output_drained = False
    cleanup = (False, False, False, False, False)
    termination_reason = "error"
    try:
        process = _spawn_environment_close_driver(process_factory)
        remaining = deadline - clock()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(_ENVIRONMENT_CLOSE_DRIVER_FLAG, 0)
        stdout, stderr = process.communicate(
            input=payload,
            timeout=max(remaining * 0.75, 1e-6),
        )
        captured_output_drained = True
        cleanup_driver_reaped = process.returncode is not None
        cleanup = _parse_environment_close_result(
            stdout,
            stderr=stderr,
            returncode=process.returncode,
        )
        termination_reason = "completed" if all(cleanup) else "error"
    except subprocess.TimeoutExpired:
        forced_termination_requested = True
        termination_reason = "forced"
        if process is not None:
            cleanup_driver_reaped, captured_output_drained = _kill_and_drain_cleanup_driver(
                process,
                deadline=deadline,
                clock=clock,
            )
        if cleanup_driver_reaped and captured_output_drained and deadline > clock():
            fallback_process: subprocess.Popen[bytes] | None = None
            first_driver_reaped = cleanup_driver_reaped
            first_output_drained = captured_output_drained
            try:
                fallback_process = _spawn_environment_close_driver(process_factory)
                remaining = deadline - clock()
                stdout, stderr = fallback_process.communicate(
                    input=payload,
                    timeout=max(remaining * 0.75, 1e-6),
                )
                fallback_reaped = fallback_process.returncode is not None
                cleanup_driver_reaped = first_driver_reaped and fallback_reaped
                captured_output_drained = first_output_drained
                cleanup = _parse_environment_close_result(
                    stdout,
                    stderr=stderr,
                    returncode=fallback_process.returncode,
                )
            except subprocess.TimeoutExpired:
                assert fallback_process is not None
                fallback_reaped, fallback_drained = _kill_and_drain_cleanup_driver(
                    fallback_process,
                    deadline=deadline,
                    clock=clock,
                )
                cleanup_driver_reaped = first_driver_reaped and fallback_reaped
                captured_output_drained = first_output_drained and fallback_drained
            except BaseException:
                if fallback_process is None:
                    cleanup_driver_reaped = first_driver_reaped
                    captured_output_drained = first_output_drained
                elif fallback_process.returncode is None:
                    fallback_reaped, fallback_drained = _kill_and_drain_cleanup_driver(
                        fallback_process,
                        deadline=deadline,
                        clock=clock,
                    )
                    cleanup_driver_reaped = first_driver_reaped and fallback_reaped
                    captured_output_drained = first_output_drained and fallback_drained
                else:
                    cleanup_driver_reaped = first_driver_reaped
                    captured_output_drained = False
    except BaseException:
        termination_reason = "error"
        if process is not None and process.returncode is None:
            forced_termination_requested = True
            cleanup_driver_reaped, captured_output_drained = _kill_and_drain_cleanup_driver(
                process,
                deadline=deadline,
                clock=clock,
            )
    ended = clock()
    if isinstance(ended, bool) or not isinstance(ended, (int, float)) or not math.isfinite(ended):
        raise ValueError("environment-close clock must return a finite number")
    if ended > deadline:
        termination_reason = "timeout"
    evidence = CodexEnvironmentCloseClockEvidence(
        started_monotonic=started,
        deadline_monotonic=deadline,
        ended_monotonic=ended,
        timeout_seconds=timeout_seconds,
        termination_reason=termination_reason,
        cleanup_driver_forced_termination_requested=forced_termination_requested,
        cleanup_driver_reaped=cleanup_driver_reaped,
        captured_output_drained=captured_output_drained,
        resource_absence_proven=all(cleanup),
    )
    return cleanup, evidence


def _spawn_environment_close_driver(
    process_factory: Callable[..., subprocess.Popen[bytes]],
) -> subprocess.Popen[bytes]:
    return process_factory(
        (
            sys.executable,
            "-m",
            "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check",
            _ENVIRONMENT_CLOSE_DRIVER_FLAG,
        ),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
        cwd=str(Path(__file__).resolve().parents[3]),
        start_new_session=True,
    )


def _build_environment_close_payload(topology: _DisposableDeclaredGatewayTopology) -> bytes:
    value = {
        "schema_version": _ENVIRONMENT_CLOSE_PAYLOAD_SCHEMA_VERSION,
        "containers": {
            "agent": {
                "name": topology.agent_container,
                "id": topology.container_ids.get(topology.agent_container),
                "image_content_id": topology.agent_image_content_id,
            },
            "gateway": {
                "name": topology.gateway,
                "id": topology.container_ids.get(topology.gateway),
                "image_content_id": topology.infrastructure_image_content_id,
            },
            "usage_source": {
                "name": topology.usage_source,
                "id": topology.container_ids.get(topology.usage_source),
                "image_content_id": topology.infrastructure_image_content_id,
            },
            "dns_forwarder": {
                "name": topology.dns_forwarder,
                "id": topology.container_ids.get(topology.dns_forwarder),
                "image_content_id": topology.infrastructure_image_content_id,
            },
        },
        "networks": {
            "internal": {
                "name": topology.internal_network,
                "id": topology.network_ids.get(topology.internal_network),
            },
            "egress": {
                "name": topology.egress_network,
                "id": topology.network_ids.get(topology.egress_network),
            },
        },
    }
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _parse_environment_close_result(
    stdout: bytes,
    *,
    stderr: bytes,
    returncode: int | None,
) -> tuple[bool, bool, bool, bool, bool]:
    if returncode != 0 or stderr or len(stdout) > 1024:
        return (False, False, False, False, False)
    try:
        value = json.loads(stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return (False, False, False, False, False)
    if (
        not isinstance(value, dict)
        or set(value) != _ENVIRONMENT_CLOSE_RESULT_FIELDS
        or value.get("status") != "passed"
        or any(
            type(value.get(name)) is not bool
            for name in _ENVIRONMENT_CLOSE_RESULT_FIELDS - {"status"}
        )
    ):
        return (False, False, False, False, False)
    return (
        value["agent_removed"],
        value["gateway_removed"],
        value["usage_source_removed"],
        value["dns_forwarder_removed"],
        value["networks_removed"],
    )


def _kill_and_drain_cleanup_driver(
    process: subprocess.Popen[bytes],
    *,
    deadline: float,
    clock: Callable[[], float],
) -> tuple[bool, bool]:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except BaseException:
        return False, False
    remaining = deadline - clock()
    if remaining <= 0:
        return process.poll() is not None, False
    try:
        process.communicate(timeout=remaining)
    except BaseException:
        return process.poll() is not None, False
    return process.returncode is not None, True


def _environment_close_driver_main() -> int:
    try:
        payload = sys.stdin.buffer.read(_MAXIMUM_ENVIRONMENT_CLOSE_PAYLOAD_BYTES + 1)
        if len(payload) > _MAXIMUM_ENVIRONMENT_CLOSE_PAYLOAD_BYTES:
            raise ValueError("environment-close payload is too large")
        cleanup = _cleanup_environment_close_payload(payload)
    except BaseException:
        cleanup = (False, False, False, False, False)
    result = {
        "status": "passed" if all(cleanup) else "failed",
        "agent_removed": cleanup[0],
        "gateway_removed": cleanup[1],
        "usage_source_removed": cleanup[2],
        "dns_forwarder_removed": cleanup[3],
        "networks_removed": cleanup[4],
    }
    sys.stdout.write(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0 if all(cleanup) else 1


def _cleanup_environment_close_payload(
    payload: bytes,
) -> tuple[bool, bool, bool, bool, bool]:
    resources = _parse_environment_close_payload(payload)
    with tempfile.TemporaryDirectory(prefix="aml-codex-close-driver-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=PINNED_DOCKER_EXECUTABLE,
        )
        try:
            agent_removed = _remove_owned_containers(
                docker,
                {resources["agent"]["name"]: resources["agent"]["id"]},
                image_content_id=resources["agent"]["image_content_id"],
            )
        except BaseException:
            agent_removed = False
        try:
            gateway_removed = _remove_owned_containers(
                docker,
                {resources["gateway"]["name"]: resources["gateway"]["id"]},
                image_content_id=resources["gateway"]["image_content_id"],
            )
        except BaseException:
            gateway_removed = False
        try:
            usage_source_removed = _remove_owned_containers(
                docker,
                {resources["usage_source"]["name"]: resources["usage_source"]["id"]},
                image_content_id=resources["usage_source"]["image_content_id"],
            )
        except BaseException:
            usage_source_removed = False
        try:
            dns_cleanup = cleanup_controlled_dns_resources(
                docker,
                containers=(
                    ControlledDnsContainerCleanupTarget(
                        name=resources["dns_forwarder"]["name"],
                        container_id=resources["dns_forwarder"]["id"],
                        image_content_id=(resources["dns_forwarder"]["image_content_id"]),
                    ),
                ),
            )
            dns_forwarder_removed = dns_cleanup.all_removed
        except BaseException:
            dns_forwarder_removed = False
        try:
            networks_removed = _remove_owned_networks(
                docker,
                {
                    resources["internal_network"]["name"]: resources["internal_network"]["id"],
                    resources["egress_network"]["name"]: resources["egress_network"]["id"],
                },
                internal_network_name=resources["internal_network"]["name"],
            )
        except BaseException:
            networks_removed = False
    return (
        agent_removed,
        gateway_removed,
        usage_source_removed,
        dns_forwarder_removed,
        networks_removed,
    )


def _parse_environment_close_payload(payload: bytes) -> dict[str, dict[str, str | None]]:
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("environment-close payload is invalid") from None
    if not isinstance(value, dict) or set(value) != {"schema_version", "containers", "networks"}:
        raise ValueError("environment-close payload is invalid")
    if value["schema_version"] != _ENVIRONMENT_CLOSE_PAYLOAD_SCHEMA_VERSION:
        raise ValueError("environment-close payload is invalid")
    containers = value["containers"]
    networks = value["networks"]
    if (
        not isinstance(containers, dict)
        or set(containers) != {"agent", "gateway", "usage_source", "dns_forwarder"}
        or not isinstance(networks, dict)
        or set(networks) != {"internal", "egress"}
    ):
        raise ValueError("environment-close payload is invalid")
    resources: dict[str, dict[str, str | None]] = {}
    for source, target in (
        (containers["agent"], "agent"),
        (containers["gateway"], "gateway"),
        (containers["usage_source"], "usage_source"),
        (containers["dns_forwarder"], "dns_forwarder"),
    ):
        if not isinstance(source, dict) or set(source) != {"name", "id", "image_content_id"}:
            raise ValueError("environment-close payload is invalid")
        name = source["name"]
        resource_id = source["id"]
        image_content_id = source["image_content_id"]
        try:
            _require_safe_docker_name(name, label="cleanup resource")
            _require_image_content_id(image_content_id)
        except (TypeError, ValueError):
            raise ValueError("environment-close payload is invalid") from None
        if resource_id is not None and (
            not isinstance(resource_id, str)
            or len(resource_id) != 64
            or any(character not in "0123456789abcdef" for character in resource_id)
        ):
            raise ValueError("environment-close payload is invalid")
        resources[target] = {
            "name": name,
            "id": resource_id,
            "image_content_id": image_content_id,
        }
    for source, target in (
        (networks["internal"], "internal_network"),
        (networks["egress"], "egress_network"),
    ):
        if not isinstance(source, dict) or set(source) != {"name", "id"}:
            raise ValueError("environment-close payload is invalid")
        name = source["name"]
        resource_id = source["id"]
        try:
            _require_safe_docker_name(name, label="cleanup resource")
        except (TypeError, ValueError):
            raise ValueError("environment-close payload is invalid") from None
        if resource_id is not None and (
            not isinstance(resource_id, str)
            or len(resource_id) != 64
            or any(character not in "0123456789abcdef" for character in resource_id)
        ):
            raise ValueError("environment-close payload is invalid")
        resources[target] = {"name": name, "id": resource_id}
    return resources


def _network_create_arguments(name: str, *, internal: bool) -> tuple[str, ...]:
    _require_safe_docker_name(name, label="network")
    return (
        "network",
        "create",
        "--label",
        f"{OWNERSHIP_LABEL_KEY}={name}",
        *(("--internal",) if internal else ()),
        name,
    )


def _gateway_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    egress_network_name: str,
    usage_source_alias: str,
) -> tuple[str, ...]:
    """Create the single dual-surface gateway deployment."""

    return build_atomic_gateway_container_create_arguments(
        container_name=container_name,
        image_content_id=image_content_id,
        egress_network_name=egress_network_name,
        usage_source_alias=usage_source_alias,
    )


def _usage_source_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    egress_network_name: str,
) -> tuple[str, ...]:
    return build_usage_source_container_create_arguments(
        container_name=container_name,
        image_content_id=image_content_id,
        egress_network_name=egress_network_name,
    )


def _gateway_internal_connect_arguments(
    *,
    internal_network_name: str,
    gateway_name: str,
    model_alias: str,
    oauth_alias: str,
) -> tuple[str, ...]:
    return build_atomic_gateway_internal_connect_arguments(
        internal_network_name=internal_network_name,
        gateway_name=gateway_name,
        model_alias=model_alias,
        oauth_alias=oauth_alias,
    )


def _gateway_control_arguments(
    *,
    gateway_name: str,
    command: str,
    attempt_id: str,
    agent_phase_timeout_seconds: int | None = None,
) -> tuple[str, ...]:
    """Call the container-local control plane using a closed command vocabulary."""

    return build_atomic_gateway_control_arguments(
        gateway_name=gateway_name,
        command=command,
        attempt_id=attempt_id,
        agent_phase_timeout_seconds=agent_phase_timeout_seconds,
    )


def _codex_device_auth_arguments(
    *,
    container_name: str,
    timeout_seconds: float,
) -> tuple[str, ...]:
    """Drive and scan the official RPC entirely inside the isolated container."""

    _require_safe_docker_name(container_name, label="container")
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")
    relay_timeout_seconds = timeout_seconds - min(3.0, timeout_seconds / 4.0)
    scanner_command = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
        ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT
    )
    return (
        "exec",
        "--user",
        str(scanner_command.run_as_uid),
        container_name,
        *build_container_local_codex_device_authorization_relay_arguments(
            expected_user_agent=PINNED_CODEX_APP_SERVER_USER_AGENT,
            expected_codex_home=str(CODEX_HOME),
            provider_arguments=(
                PINNED_CODEX_NATIVE_EXECUTABLE,
                "app-server",
                "--stdio",
            ),
            scanner_command=scanner_command,
            provider_uid=10001,
            provider_gid=10001,
            timeout_seconds=relay_timeout_seconds,
        ),
    )


def _force_expired_access_arguments(*, container_name: str) -> tuple[str, ...]:
    """Expire only isolated access state; the provider retains refresh ownership."""

    return _credential_store_exec_arguments(
        container_name=container_name,
        action=ContainerCredentialStoreAction.FORCE_EXPIRE,
    )


def _run_credential_free_gateway_substrate_probe() -> GatewaySubstrateEvidence:
    """Exercise the atomic dual-surface gateway without provider credentials."""

    _verify_docker_client_contract()
    with tempfile.TemporaryDirectory(prefix="aml-codex-gateway-client-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=PINNED_DOCKER_EXECUTABLE,
        )
        resolved_image = docker.resolve_local_image(PINNED_IMAGE)
        if (
            resolved_image is None
            or resolved_image.content_id != PINNED_IMAGE_CONTENT_ID
            or resolved_image.platform != PINNED_IMAGE_PLATFORM
        ):
            raise CodexDeclaredGatewaysRefreshCheckFailed("pinned_image_unavailable")
        substrate = run_credential_free_atomic_gateway_probe(
            docker,
            image_content_id=PINNED_IMAGE_CONTENT_ID,
            close_timeout_seconds=30,
        )
    return GatewaySubstrateEvidence(
        atomic_gateway_attempt_pairs=substrate.attempt_pairs,
        model_gateway_attempts=substrate.model_attempts,
        oauth_gateway_attempts=substrate.oauth_attempts,
        atomic_revoke_proven_for_attempts=substrate.atomic_revoke_proven_for_attempts,
        model_wrong_path_denied_for_attempts=(substrate.model_wrong_path_denied_for_attempts),
        model_wrong_method_denied_for_attempts=(substrate.model_wrong_method_denied_for_attempts),
        oauth_wrong_authority_denied_for_attempts=(
            substrate.oauth_wrong_authority_denied_for_attempts
        ),
        direct_model_route_denied=substrate.direct_model_route_denied,
        direct_auth_route_denied=substrate.direct_oauth_route_denied,
        general_network_denied=substrate.general_network_denied,
        agent_container_removed=substrate.agent_removed,
        gateway_removed=substrate.gateway_removed,
        usage_source_removed=substrate.usage_source_removed,
        networks_removed=substrate.networks_removed,
    )


def run_interactive_check(
    *,
    bootstrap_timeout_seconds: float = 600.0,
    provider_timeout_seconds: float = AGENT_DEADLINE_SECONDS,
    close_timeout_seconds: int = 30,
    environment_close_timeout_seconds: int = 60,
) -> CodexDeclaredGatewaysEvidence:
    """Bootstrap a fresh device OAuth store, then prove refresh through both gateways."""

    _verify_docker_client_contract()
    _require_timeout(
        bootstrap_timeout_seconds,
        maximum=1800.0,
        label="bootstrap_timeout_seconds",
    )
    if provider_timeout_seconds != AGENT_DEADLINE_SECONDS:
        raise ValueError(
            "provider_timeout_seconds must equal the authoritative 7200-second Agent deadline"
        )
    if (
        isinstance(close_timeout_seconds, bool)
        or not isinstance(close_timeout_seconds, int)
        or close_timeout_seconds <= 0
        or close_timeout_seconds >= 7200
    ):
        raise ValueError("close_timeout_seconds must be an integer between 1 and 7199")
    if (
        type(environment_close_timeout_seconds) is not int
        or environment_close_timeout_seconds <= 0
        or environment_close_timeout_seconds >= 7200
    ):
        raise ValueError("environment_close_timeout_seconds must be an integer between 1 and 7199")

    atomic_attempt_pairs: list[AtomicGatewayAttemptPairEvidence] = []
    model_attempts: list[GatewayAttemptEvidence] = []
    oauth_attempts: list[GatewayAttemptEvidence] = []
    model_wrong_path_denials: list[bool] = []
    model_wrong_method_denials: list[bool] = []
    oauth_wrong_authority_denials: list[bool] = []
    process_counts_at_seal: list[int] = []
    agent_clock_evidence_by_attempt: list[AttemptAgentPhaseClockEvidence] = []
    close_evidence_by_attempt: list[AttemptCloseEvidence] = []
    agent_container_removed = False
    gateway_removed = False
    usage_source_removed = False
    dns_forwarder_removed = False
    networks_removed = False
    undeclared_device_writes_denied = False
    environment_close_clock_evidence: CodexEnvironmentCloseClockEvidence | None = None
    primary_error: BaseException | None = None
    with tempfile.TemporaryDirectory(prefix="aml-codex-refresh-client-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=PINNED_DOCKER_EXECUTABLE,
        )
        topology = _DisposableDeclaredGatewayTopology(docker)
        try:
            resolved_image = docker.resolve_local_image(PINNED_IMAGE)
            if (
                resolved_image is None
                or resolved_image.content_id != PINNED_IMAGE_CONTENT_ID
                or resolved_image.platform != PINNED_IMAGE_PLATFORM
            ):
                raise CodexDeclaredGatewaysRefreshCheckFailed("pinned_image_unavailable")
            topology.open()
            dns_bootstrap = topology.prove_dns_bootstrap()
            undeclared_device_writes_denied = _verify_agent_device_write_lockdown(
                docker,
                topology.agent_container,
            )
            host_credential_source_absent = _host_credential_source_is_absent(
                container_arguments=_agent_container_create_arguments(
                    container_name=topology.agent_container,
                    image_content_id=PINNED_IMAGE_CONTENT_ID,
                    internal_network_name=topology.internal_network,
                    model_gateway_name=MODEL_GATEWAY_NAME,
                    auth_gateway_name=AUTH_GATEWAY_NAME,
                    dns_forwarder_ipv4=topology.dns_forwarder_ipv4,
                ),
                bootstrap_arguments=_codex_device_auth_arguments(
                    container_name=topology.agent_container,
                    timeout_seconds=bootstrap_timeout_seconds,
                ),
                bootstrap_timeout_seconds=bootstrap_timeout_seconds,
                docker_environment=docker.subprocess_environment(),
            )
            if not host_credential_source_absent:
                raise CodexDeclaredGatewaysRefreshCheckFailed(
                    "host_credential_source_absence_unproven"
                )
            _prepare_codex_home(docker, topology.agent_container)
            topology.attach_agent_bootstrap_egress()
            device_bootstrap_inspection = _run_official_device_bootstrap(
                docker=docker,
                container_name=topology.agent_container,
                timeout_seconds=bootstrap_timeout_seconds,
            )
            dns_lockdown, dns_post_lockdown = topology.lock_dns_and_prove_denial()
            topology.detach_agent_bootstrap_egress()
            dns_forwarder_internal_only = topology.dns_forwarder_has_only_internal_network()
            agent_internal_only = topology.agent_has_only_internal_network()
            if not (dns_forwarder_internal_only and agent_internal_only):
                raise CodexDeclaredGatewaysRefreshCheckFailed("post_bootstrap_network_set_unproven")
            auth_state = _read_isolated_auth_state(docker, topology.agent_container)
            if not auth_state.access or not auth_state.refresh:
                raise CodexDeclaredGatewaysRefreshCheckFailed(
                    "isolated_refresh_material_unavailable"
                )

            direct_model_route_denied = not _run_boolean_probe(
                docker,
                topology.agent_container,
                _DIRECT_NETWORK_PROBE_SCRIPT,
                ("chatgpt.com", "443"),
                result_key="connected",
            )
            direct_auth_route_denied = not _run_boolean_probe(
                docker,
                topology.agent_container,
                _DIRECT_NETWORK_PROBE_SCRIPT,
                ("auth.openai.com", "443"),
                result_key="connected",
            )
            general_network_denied = not _run_boolean_probe(
                docker,
                topology.agent_container,
                _DIRECT_NETWORK_PROBE_SCRIPT,
                ("1.1.1.1", "443"),
                result_key="connected",
            )
            if not all(
                (
                    direct_model_route_denied,
                    direct_auth_route_denied,
                    general_network_denied,
                )
            ):
                raise CodexDeclaredGatewaysRefreshCheckFailed("network_denial_unproven")

            first_prompt, second_prompt, _, _ = _session_continuity_prompts()
            agent = CodexCodingAgent(
                executable="codex",
                model=PINNED_CODEX_MODEL,
            )
            session = agent.start_coding_task_session(
                StartCodingTaskSessionRequest(
                    benchmark_run_id="feasibility-only-not-a-benchmark-run",
                    scenario_id="minimal-harness-scenario",
                    coding_task_id="codex-declared-gateways-forced-refresh",
                    task_position=1,
                    initial_input=first_prompt,
                )
            )
            transport = _CodexDeclaredGatewaysTransport(
                docker=docker,
                container_name=topology.agent_container,
                timeout_seconds=provider_timeout_seconds,
            )
            policy = AttemptPolicy(
                max_attempts_per_coding_task=2,
                agent_phase_timeout_seconds=AGENT_DEADLINE_SECONDS,
            )
            (
                first,
                first_pair,
                first_process_count,
                first_wrong_path_denied,
                first_wrong_method_denied,
                first_wrong_authority_denied,
                first_agent_clock_evidence,
                first_close_evidence,
            ) = _execute_provider_attempt(
                docker=docker,
                session=session,
                transport=transport,
                agent_container_name=topology.agent_container,
                gateway_name=topology.gateway,
                attempt_id="attempt-1",
                input_text=first_prompt,
                policy=policy,
                close_timeout_seconds=close_timeout_seconds,
            )
            atomic_attempt_pairs.append(first_pair)
            model_attempts.append(first_pair.model)
            oauth_attempts.append(first_pair.oauth)
            model_wrong_path_denials.append(first_wrong_path_denied)
            model_wrong_method_denials.append(first_wrong_method_denied)
            oauth_wrong_authority_denials.append(first_wrong_authority_denied)
            process_counts_at_seal.append(first_process_count)
            agent_clock_evidence_by_attempt.append(first_agent_clock_evidence)
            close_evidence_by_attempt.append(first_close_evidence)
            second_holder: list[AgentPhaseResult] = []

            def run_second_attempt() -> None:
                (
                    second,
                    second_pair,
                    second_process_count,
                    second_wrong_path_denied,
                    second_wrong_method_denied,
                    second_wrong_authority_denied,
                    second_agent_clock_evidence,
                    second_close_evidence,
                ) = _execute_provider_attempt(
                    docker=docker,
                    session=session,
                    transport=transport,
                    agent_container_name=topology.agent_container,
                    gateway_name=topology.gateway,
                    attempt_id="attempt-2",
                    input_text=second_prompt,
                    policy=policy,
                    close_timeout_seconds=close_timeout_seconds,
                )
                second_holder.append(second)
                atomic_attempt_pairs.append(second_pair)
                model_attempts.append(second_pair.model)
                oauth_attempts.append(second_pair.oauth)
                model_wrong_path_denials.append(second_wrong_path_denied)
                model_wrong_method_denials.append(second_wrong_method_denied)
                oauth_wrong_authority_denials.append(second_wrong_authority_denied)
                process_counts_at_seal.append(second_process_count)
                agent_clock_evidence_by_attempt.append(second_agent_clock_evidence)
                close_evidence_by_attempt.append(second_close_evidence)

            observer = IsolatedCredentialStoreObserver(
                store_snapshot_command=lambda: _read_snapshot(
                    docker,
                    topology.agent_container,
                    ContainerCredentialStoreAction.AUTH_SNAPSHOT,
                ),
                outside_store_snapshot_command=lambda: _read_snapshot(
                    docker,
                    topology.agent_container,
                    ContainerCredentialStoreAction.OUTSIDE_SNAPSHOT,
                ),
                store_private_command=lambda: _credential_store_is_private(
                    docker,
                    topology.agent_container,
                ),
                forced_expiry_marker_command=lambda: _forced_expiry_marker_is_present(
                    docker,
                    topology.agent_container,
                ),
                force_expiry_command=lambda: _force_expired_access(
                    docker,
                    topology.agent_container,
                ),
                provider_refresh_command=run_second_attempt,
            )
            observation = observer.observe_forced_refresh()
            if not observation.observation_completed or len(second_holder) != 1:
                raise CodexDeclaredGatewaysRefreshCheckFailed(
                    "forced_refresh_observation_incomplete"
                )
            second = second_holder[0]
            summary = session.finalize(
                FinalizeCodingTaskSessionRequest(
                    coding_task_id="codex-declared-gateways-forced-refresh"
                ),
                transport,
            )
            if len(transport.requests) != 2:
                raise CodexDeclaredGatewaysRefreshCheckFailed("provider_invocation_count_invalid")
            provider_thread_resumed = "resume" in transport.requests[1].arguments
            logical_session_stable = (
                first.agent_session_id
                == second.agent_session_id
                == session.agent_session_id
                == summary.agent_session_id
            )
            if first.tool_action_count != 0 or second.tool_action_count != 0:
                raise CodexDeclaredGatewaysRefreshCheckFailed("provider_tool_action_observed")
        except BaseException as error:
            primary_error = error
            raise
        finally:
            try:
                (
                    (
                        agent_container_removed,
                        gateway_removed,
                        usage_source_removed,
                        dns_forwarder_removed,
                        networks_removed,
                    ),
                    environment_close_clock_evidence,
                ) = _close_topology_under_deadline(
                    topology,
                    timeout_seconds=environment_close_timeout_seconds,
                )
            except BaseException:
                agent_container_removed = False
                gateway_removed = False
                usage_source_removed = False
                dns_forwarder_removed = False
                networks_removed = False
                environment_close_clock_evidence = None
            environment_close_proven = (
                type(environment_close_clock_evidence) is CodexEnvironmentCloseClockEvidence
                and environment_close_clock_evidence.termination_reason == "completed"
                and environment_close_clock_evidence.cleanup_driver_forced_termination_requested
                is False
                and environment_close_clock_evidence.cleanup_driver_reaped is True
                and environment_close_clock_evidence.captured_output_drained is True
                and environment_close_clock_evidence.resource_absence_proven is True
                and environment_close_clock_evidence.ended_monotonic
                <= environment_close_clock_evidence.deadline_monotonic
            )
            if not environment_close_proven or not all(
                (
                    agent_container_removed,
                    gateway_removed,
                    usage_source_removed,
                    dns_forwarder_removed,
                    networks_removed,
                )
            ):
                if isinstance(primary_error, CodexDeclaredGatewaysRefreshCheckFailed):
                    raise CodexDeclaredGatewaysRefreshCheckFailed(
                        f"{primary_error.kind}_and_cleanup_unproven"
                    ) from primary_error
                raise CodexDeclaredGatewaysRefreshCheckFailed("cleanup_unproven")

    controlled_dns_evidence = ControlledDnsProbeEvidence(
        bootstrap_standard_resolution_observed=(dns_bootstrap.standard_resolution_observed),
        bootstrap_embedded_dns_udp_resolution_observed=(
            dns_bootstrap.embedded_dns_udp_resolution_observed
        ),
        bootstrap_forwarder_udp_resolution_observed=(
            dns_bootstrap.forwarder_udp_resolution_observed
        ),
        bootstrap_embedded_dns_tcp_resolution_observed=(
            dns_bootstrap.embedded_dns_tcp_resolution_observed
        ),
        bootstrap_forwarder_tcp_resolution_observed=(
            dns_bootstrap.forwarder_tcp_resolution_observed
        ),
        declared_aliases_resolved_to_owned_gateway=(
            dns_bootstrap.declared_aliases_resolved_to_owned_gateway
        ),
        standard_external_resolution_denied_after_lockdown=(
            dns_post_lockdown.standard_external_resolution_denied
        ),
        embedded_dns_udp_bypass_denied_after_lockdown=(
            dns_post_lockdown.embedded_dns_udp_bypass_denied
        ),
        embedded_dns_tcp_bypass_denied_after_lockdown=(
            dns_post_lockdown.embedded_dns_tcp_bypass_denied
        ),
        forwarder_udp_query_refused_after_lockdown=(dns_post_lockdown.forwarder_udp_query_refused),
        forwarder_tcp_query_refused_after_lockdown=(dns_post_lockdown.forwarder_tcp_query_refused),
        tcp_invalid_frames_rejected=dns_bootstrap.tcp_invalid_frames_rejected,
        active_forward_count_zero_at_lockdown=(dns_lockdown.active_forward_count == 0),
        denied_query_count_after_lockdown=(dns_post_lockdown.final_control.denied_query_count),
        forwarded_query_count_frozen_after_lockdown=(
            dns_post_lockdown.forwarded_query_count_frozen
        ),
        forwarder_has_only_internal_network=dns_forwarder_internal_only,
        agent_has_only_internal_network=agent_internal_only,
        agent_removed=agent_container_removed,
        gateway_removed=gateway_removed,
        forwarder_removed=dns_forwarder_removed,
        networks_removed=networks_removed,
    )
    dns_external_resolution_denied = all(
        (
            controlled_dns_evidence.standard_external_resolution_denied_after_lockdown,
            controlled_dns_evidence.embedded_dns_udp_bypass_denied_after_lockdown,
            controlled_dns_evidence.embedded_dns_tcp_bypass_denied_after_lockdown,
            controlled_dns_evidence.forwarder_udp_query_refused_after_lockdown,
            controlled_dns_evidence.forwarder_tcp_query_refused_after_lockdown,
        )
    )
    evidence = CodexDeclaredGatewaysEvidence(
        check=CHECK_NAME,
        status="passed",
        docker_client_sha256=PINNED_DOCKER_SHA256,
        attempts_completed=2,
        logical_session_stable=logical_session_stable,
        provider_thread_resumed=provider_thread_resumed,
        forced_refresh_requested=True,
        refresh_observed=(len(oauth_attempts) == 2 and oauth_attempts[1].request_count >= 1),
        credential_store_changed_by_harness_before_attempt_two=(
            observation.forced_expiry_mutation_observed
        ),
        credential_store_changed_by_provider_during_attempt_two=(
            observation.provider_refresh_mutation_observed
        ),
        forced_expiry_marker_observed=observation.forced_expiry_marker_observed,
        forced_expiry_marker_cleared_by_provider=(
            observation.forced_expiry_marker_cleared_by_provider
        ),
        credential_change_confined_to_tmpfs_store=(
            observation.changes_confined_to_credential_store
        ),
        host_credential_source_absent=host_credential_source_absent,
        direct_model_route_denied=direct_model_route_denied,
        direct_auth_route_denied=direct_auth_route_denied,
        general_network_denied=general_network_denied,
        dns_external_resolution_denied=dns_external_resolution_denied,
        controlled_dns_evidence=controlled_dns_evidence,
        undeclared_device_writes_denied=undeclared_device_writes_denied,
        device_bootstrap_output_inspection_completed=(
            device_bootstrap_inspection.inspection_completed
        ),
        secret_output_inspection_completed=(transport.secret_output_inspection_count == 2),
        secret_exposure_detected=(
            device_bootstrap_inspection.secret_exposure_detected
            or transport.secret_exposure_detected
        ),
        atomic_gateway_attempt_pairs=tuple(atomic_attempt_pairs),
        model_gateway_attempts=tuple(model_attempts),
        oauth_gateway_attempts=tuple(oauth_attempts),
        model_wrong_path_denied_for_attempts=tuple(model_wrong_path_denials),
        model_wrong_method_denied_for_attempts=tuple(model_wrong_method_denials),
        oauth_wrong_authority_denied_for_attempts=tuple(oauth_wrong_authority_denials),
        container_removed=agent_container_removed,
        gateways_removed=gateway_removed,
        usage_source_removed=usage_source_removed,
        networks_removed=networks_removed,
        agent_process_active_counts_at_seal=tuple(process_counts_at_seal),
        agent_deadline_seconds=AGENT_DEADLINE_SECONDS,
        close_deadline_seconds=close_timeout_seconds,
        environment_close_timeout_seconds=environment_close_timeout_seconds,
        attempt_agent_phase_clock_evidence=tuple(agent_clock_evidence_by_attempt),
        attempt_close_evidence=tuple(close_evidence_by_attempt),
        environment_close_clock_evidence=environment_close_clock_evidence,
    )
    return _require_passing_evidence(evidence)


def _run_official_device_bootstrap(
    *,
    docker: IsolatedDockerClient,
    container_name: str,
    timeout_seconds: float,
) -> SensitiveOutputInspection:
    def relay_allowlisted_prompt(prompt: DeviceAuthorizationPrompt) -> None:
        print(f"Open {prompt.verification_url}", file=sys.stderr, flush=True)
        print(f"Enter code {prompt.user_code}", file=sys.stderr, flush=True)

    result = run_container_local_device_authorization_bootstrap(
        arguments=(
            docker.executable,
            *_codex_device_auth_arguments(
                container_name=container_name,
                timeout_seconds=timeout_seconds,
            ),
        ),
        environment_allowlist=docker.subprocess_environment(),
        timeout_seconds=timeout_seconds,
        on_prompt=relay_allowlisted_prompt,
    )
    if not result.succeeded:
        assert result.failure is not None
        raise CodexDeclaredGatewaysRefreshCheckFailed(
            f"device_bootstrap_{result.failure.kind.value}"
        )
    return SensitiveOutputInspection(
        inspection_completed=True,
        secret_exposure_detected=False,
    )


def _credential_store_exec_arguments(
    *,
    container_name: str,
    action: ContainerCredentialStoreAction,
    attempt_id: str | None = None,
) -> tuple[str, ...]:
    _require_safe_docker_name(container_name, label="container")
    command = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
        action,
        attempt_id=attempt_id,
    )
    return (
        "exec",
        *(("--interactive",) if command.reads_stdin else ()),
        "--user",
        str(command.run_as_uid),
        container_name,
        *command.arguments,
    )


def _run_credential_store_action(
    docker: IsolatedDockerClient,
    container_name: str,
    action: ContainerCredentialStoreAction,
    *,
    attempt_id: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return docker.run(
        *_credential_store_exec_arguments(
            container_name=container_name,
            action=action,
            attempt_id=attempt_id,
        ),
        check=False,
    )


def _prepare_codex_home(
    docker: IsolatedDockerClient,
    container_name: str,
) -> None:
    result = _run_credential_store_action(
        docker,
        container_name,
        ContainerCredentialStoreAction.INITIALIZE,
    )
    if result.returncode != 0 or result.stderr:
        raise CodexDeclaredGatewaysRefreshCheckFailed("codex_home_initialization_failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        value = None
    if value != {"initialized": True}:
        raise CodexDeclaredGatewaysRefreshCheckFailed("codex_home_initialization_failed")


def _require_timeout(value: float, *, maximum: float, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
        or value > maximum
    ):
        raise ValueError(f"{label} must be greater than zero and at most {maximum:g}")


def _verify_docker_client_contract() -> None:
    try:
        _verify_pinned_docker_client()
    except BaseException:
        raise CodexDeclaredGatewaysRefreshCheckFailed("docker_client_contract_invalid") from None


def _create_network(
    docker: IsolatedDockerClient,
    name: str,
    *,
    internal: bool,
) -> str:
    creation = docker.run(*_network_create_arguments(name, internal=internal))
    network_id = creation.stdout.strip()
    _require_network_id(network_id)
    return network_id


def _activate_gateway(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    *,
    agent_phase_timeout_seconds: int,
    agent_deadline: _AgentPhaseDeadline,
) -> None:
    activation_deadline = time.monotonic() + min(8.0, agent_deadline.remaining_seconds())
    while True:
        local_remaining = activation_deadline - time.monotonic()
        if local_remaining <= 0:
            raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_activation_timeout")
        result = docker.run(
            *_gateway_control_arguments(
                gateway_name=gateway_name,
                command="activate",
                attempt_id=attempt_id,
                agent_phase_timeout_seconds=agent_phase_timeout_seconds,
            ),
            check=False,
            timeout_seconds=min(local_remaining, agent_deadline.remaining_seconds()),
        )
        if result.returncode == 0:
            try:
                value = json.loads(result.stdout)
            except json.JSONDecodeError:
                value = None
            if value == {"attempt_id": attempt_id, "grant_state": "ACTIVE"}:
                return
            raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_activation_invalid")
        if time.monotonic() >= activation_deadline:
            raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_activation_timeout")
        sleep_seconds = min(
            0.05,
            activation_deadline - time.monotonic(),
            agent_deadline.remaining_seconds(),
        )
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)


def _begin_revoke_gateway(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    deadline: _CloseBarrierDeadline | None = None,
) -> None:
    result = docker.run(
        *_gateway_control_arguments(
            gateway_name=gateway_name,
            command="begin_revoke",
            attempt_id=attempt_id,
        ),
        check=False,
        timeout_seconds=(deadline.remaining_seconds() if deadline is not None else 30.0),
    )
    if result.returncode != 0:
        raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_begin_revoke_failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        value = None
    if value != {
        "attempt_id": attempt_id,
        "grant_state": "REVOKING",
        "model_state": "REVOKING",
        "oauth_state": "REVOKING",
    }:
        raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_begin_revoke_invalid")


def _read_gateway_observation(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    *,
    deadline: _CloseBarrierDeadline | _AgentPhaseDeadline | None = None,
) -> dict[str, object]:
    operation_timeout_seconds = 5.0
    if deadline is not None:
        operation_timeout_seconds = min(
            operation_timeout_seconds,
            deadline.remaining_seconds(),
        )
    result = docker.run(
        *_gateway_control_arguments(
            gateway_name=gateway_name,
            command="observe",
            attempt_id=attempt_id,
        ),
        check=False,
        timeout_seconds=operation_timeout_seconds,
    )
    if result.returncode != 0 or result.stderr:
        raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_active_request_observation_failed")
    try:
        value = json.loads(result.stdout)
        if (
            not isinstance(value, dict)
            or set(value)
            != {
                "attempt_id",
                "grant_state",
                "model_active_request_count",
                "oauth_active_request_count",
                "model_usage_event_count",
                "model_upstream_complete_downstream_pending_count",
            }
            or value["attempt_id"] != attempt_id
            or value["grant_state"] not in {"ACTIVE", "REVOKING"}
            or any(
                type(value[field]) is not int or value[field] < 0
                for field in (
                    "model_active_request_count",
                    "oauth_active_request_count",
                    "model_usage_event_count",
                    "model_upstream_complete_downstream_pending_count",
                )
            )
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise CodexDeclaredGatewaysRefreshCheckFailed(
            "gateway_active_request_observation_invalid"
        ) from None
    return value


def _seal_gateway(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    deadline: _CloseBarrierDeadline | None = None,
) -> AtomicGatewayAttemptPairEvidence:
    result = docker.run(
        *_gateway_control_arguments(
            gateway_name=gateway_name,
            command="seal",
            attempt_id=attempt_id,
        ),
        check=False,
        timeout_seconds=(deadline.remaining_seconds() if deadline is not None else 30.0),
    )
    if result.returncode != 0:
        raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_seal_failed")
    try:
        return split_atomic_gateway_pair_evidence(result.stdout)
    except ValueError:
        raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_evidence_invalid") from None


def _begin_gateway_pair_revoke(
    *,
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    deadline: _CloseBarrierDeadline | None = None,
) -> None:
    _begin_revoke_gateway(docker, gateway_name, attempt_id, deadline)


def _finish_gateway_pair_close(
    *,
    docker: IsolatedDockerClient,
    gateway_name: str,
    agent_container_name: str,
    attempt_id: str,
    deadline: _CloseBarrierDeadline | None = None,
    inflight_stream_probe: _InflightModelStreamProbe | None = None,
    after_agent_process_stop_before_seal: Callable[[float], bool] | None = None,
) -> tuple[AtomicGatewayAttemptPairEvidence, int]:
    model_late_request_accepted = _run_boolean_probe(
        docker,
        agent_container_name,
        _MODEL_GATEWAY_PROBE_SCRIPT,
        (MODEL_GATEWAY_NAME,),
        result_key="routed",
        deadline=deadline,
    )
    oauth_late_request_accepted = _run_boolean_probe(
        docker,
        agent_container_name,
        _OAUTH_GATEWAY_PROBE_SCRIPT,
        (AUTH_GATEWAY_NAME, "auth.openai.com:443"),
        result_key="routed",
        deadline=deadline,
    )
    if model_late_request_accepted or oauth_late_request_accepted:
        raise CodexDeclaredGatewaysRefreshCheckFailed("revoking_accepted_new_request")
    _stop_agent_processes(
        docker,
        agent_container_name,
        deadline=deadline,
    )
    if after_agent_process_stop_before_seal is not None and (
        deadline is None
        or (after_agent_process_stop_before_seal(deadline.remaining_seconds()) is not True)
    ):
        raise CodexDeclaredGatewaysRefreshCheckFailed("credential_rotation_writeback_unproven")
    if inflight_stream_probe is not None:
        if deadline is None:
            raise CodexDeclaredGatewaysRefreshCheckFailed("close_barrier_deadline_missing")
        inflight_stream_probe.drain(deadline)
    active_agent_process_count = _read_active_agent_process_count(
        docker,
        agent_container_name,
        deadline=deadline,
    )
    if active_agent_process_count != 0:
        raise CodexDeclaredGatewaysRefreshCheckFailed("agent_process_drain_unproven")
    _wait_gateway_pair_drained(
        docker=docker,
        gateway_name=gateway_name,
        attempt_id=attempt_id,
        deadline=deadline,
    )
    pair_evidence = _seal_gateway(docker, gateway_name, attempt_id, deadline)
    if pair_evidence.model.denied_request_count < 1 or pair_evidence.oauth.denied_request_count < 1:
        raise CodexDeclaredGatewaysRefreshCheckFailed("revoking_denial_unproven")
    return pair_evidence, active_agent_process_count


def _wait_gateway_pair_drained(
    *,
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    deadline: _CloseBarrierDeadline | None,
) -> None:
    if deadline is None:
        raise CodexDeclaredGatewaysRefreshCheckFailed("close_barrier_deadline_missing")
    while True:
        observation = _read_gateway_observation(
            docker,
            gateway_name,
            attempt_id,
            deadline=deadline,
        )
        if (
            observation["grant_state"] == "REVOKING"
            and observation["model_active_request_count"] == 0
            and observation["oauth_active_request_count"] == 0
            and observation["model_upstream_complete_downstream_pending_count"] == 0
        ):
            return
        time.sleep(min(0.01, deadline.remaining_seconds()))


def _run_boolean_probe(
    docker: IsolatedDockerClient,
    container_name: str,
    script: str,
    arguments: tuple[str, ...],
    *,
    result_key: str,
    deadline: _CloseBarrierDeadline | _AgentPhaseDeadline | None = None,
    timeout_seconds: float = 15.0,
) -> bool:
    operation_timeout_seconds = min(timeout_seconds, 300.0)
    if deadline is not None:
        operation_timeout_seconds = min(
            operation_timeout_seconds,
            deadline.remaining_seconds(),
        )
    result = docker.run(
        "exec",
        container_name,
        "node",
        "-e",
        script,
        *arguments,
        check=False,
        timeout_seconds=operation_timeout_seconds,
    )
    if result.returncode != 0:
        raise CodexDeclaredGatewaysRefreshCheckFailed("network_probe_failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        value = None
    if (
        not isinstance(value, dict)
        or set(value) != {result_key}
        or type(value[result_key]) is not bool
    ):
        raise CodexDeclaredGatewaysRefreshCheckFailed("network_probe_schema_invalid")
    return value[result_key]


def _read_active_agent_process_count(
    docker: IsolatedDockerClient,
    container_name: str,
    *,
    deadline: _CloseBarrierDeadline | None = None,
) -> int:
    try:
        observation = AgentContainerSealBoundary(
            docker=docker,
            container_name=container_name,
        ).observe_processes(
            timeout_seconds=(deadline.remaining_seconds() if deadline is not None else 15.0)
        )
    except AgentContainerSealBoundaryFailed as error:
        raise CodexDeclaredGatewaysRefreshCheckFailed(error.kind) from None
    return observation.active_process_count


def _stop_agent_processes(
    docker: IsolatedDockerClient,
    container_name: str,
    *,
    deadline: _CloseBarrierDeadline | None = None,
) -> int:
    try:
        evidence = AgentContainerSealBoundary(
            docker=docker,
            container_name=container_name,
        ).stop_processes(
            timeout_seconds=(deadline.remaining_seconds() if deadline is not None else 15.0)
        )
    except AgentContainerSealBoundaryFailed as error:
        raise CodexDeclaredGatewaysRefreshCheckFailed(error.kind) from None
    return evidence.stopped_process_count


def _verify_agent_device_write_lockdown(
    docker: IsolatedDockerClient,
    container_name: str,
) -> bool:
    try:
        evidence = AgentContainerSealBoundary(
            docker=docker,
            container_name=container_name,
        ).verify_device_write_lockdown(timeout_seconds=15.0)
    except AgentContainerSealBoundaryFailed as error:
        raise CodexDeclaredGatewaysRefreshCheckFailed(error.kind) from None
    return (
        evidence.dev_shm_absent and evidence.dev_write_denied and evidence.dev_mqueue_write_denied
    )


def _parse_auth_state(output: str) -> _IsolatedAuthState:
    try:
        value = json.loads(output)
    except json.JSONDecodeError:
        value = None
    if (
        not isinstance(value, dict)
        or set(value) != {"access", "refresh"}
        or any(type(item) is not bool for item in value.values())
    ):
        raise CodexDeclaredGatewaysRefreshCheckFailed("isolated_auth_state_invalid")
    return _IsolatedAuthState(access=value["access"], refresh=value["refresh"])


def _read_isolated_auth_state(
    docker: IsolatedDockerClient,
    container_name: str,
) -> _IsolatedAuthState:
    result = _run_credential_store_action(
        docker,
        container_name,
        ContainerCredentialStoreAction.AUTH_STATE,
    )
    if result.returncode != 0 or result.stderr:
        raise CodexDeclaredGatewaysRefreshCheckFailed("isolated_auth_state_invalid")
    return _parse_auth_state(result.stdout)


def _forced_expiry_marker_is_present(
    docker: IsolatedDockerClient,
    container_name: str,
) -> bool:
    result = _run_credential_store_action(
        docker,
        container_name,
        ContainerCredentialStoreAction.FORCED_EXPIRY_MARKER_STATE,
    )
    if result.returncode != 0 or result.stderr:
        raise CodexDeclaredGatewaysRefreshCheckFailed("forced_expiry_marker_observation_failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        value = None
    if (
        not isinstance(value, dict)
        or set(value) != {"forced_expiry_marker_present"}
        or type(value["forced_expiry_marker_present"]) is not bool
    ):
        raise CodexDeclaredGatewaysRefreshCheckFailed("forced_expiry_marker_observation_invalid")
    return value["forced_expiry_marker_present"]


def _read_snapshot(
    docker: IsolatedDockerClient,
    container_name: str,
    action: ContainerCredentialStoreAction,
) -> str:
    if action not in {
        ContainerCredentialStoreAction.AUTH_SNAPSHOT,
        ContainerCredentialStoreAction.OUTSIDE_SNAPSHOT,
    }:
        raise ValueError("snapshot action is unsupported")
    result = _run_credential_store_action(docker, container_name, action)
    if result.returncode != 0 or result.stderr:
        raise RuntimeError("opaque snapshot failed")
    try:
        value = json.loads(result.stdout)
        snapshot = value["snapshot"]
        if (
            not isinstance(value, dict)
            or set(value) != {"snapshot"}
            or not isinstance(snapshot, str)
            or len(snapshot) != 64
            or any(character not in "0123456789abcdef" for character in snapshot)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("opaque snapshot failed") from None
    return snapshot


def _credential_store_is_private(
    docker: IsolatedDockerClient,
    container_name: str,
) -> bool:
    result = _run_credential_store_action(
        docker,
        container_name,
        ContainerCredentialStoreAction.AUTH_PRIVATE,
    )
    if result.returncode != 0 or result.stderr:
        return False
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    return value == {"private": True}


def _force_expired_access(
    docker: IsolatedDockerClient,
    container_name: str,
) -> None:
    result = _run_credential_store_action(
        docker,
        container_name,
        ContainerCredentialStoreAction.FORCE_EXPIRE,
    )
    if result.returncode != 0 or result.stdout or result.stderr:
        raise RuntimeError("isolated forced expiry failed")


def _snapshot_credential_generation(
    docker: IsolatedDockerClient,
    container_name: str,
    attempt_id: str,
) -> None:
    result = _run_credential_store_action(
        docker,
        container_name,
        ContainerCredentialStoreAction.SNAPSHOT_GENERATION,
        attempt_id=attempt_id,
    )
    if result.returncode != 0 or result.stdout or result.stderr:
        raise CodexDeclaredGatewaysRefreshCheckFailed("credential_generation_snapshot_failed")


def _execute_provider_attempt(
    *,
    docker: IsolatedDockerClient,
    session: CodingTaskSession,
    transport: _CodexDeclaredGatewaysTransport,
    agent_container_name: str,
    gateway_name: str,
    attempt_id: str,
    input_text: str,
    policy: AttemptPolicy,
    close_timeout_seconds: int,
    after_agent_process_stop_before_seal: Callable[[float], bool] | None = None,
) -> tuple[
    AgentPhaseResult,
    AtomicGatewayAttemptPairEvidence,
    int,
    bool,
    bool,
    bool,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
]:
    _snapshot_credential_generation(docker, agent_container_name, attempt_id)
    agent_deadline = _AgentPhaseDeadline(policy.agent_phase_timeout_seconds)
    revoking_started = False
    pre_termination_revocation_invoked = False
    activation_attempted = False
    close_deadline: _CloseBarrierDeadline | None = None
    agent_clock_evidence: AttemptAgentPhaseClockEvidence | None = None
    agent_clock_error: BaseException | None = None
    inflight_stream_probe: _InflightModelStreamProbe | None = None
    model_wrong_path_denied = False
    model_wrong_method_denied = False
    oauth_wrong_authority_denied = False

    def begin_revoking() -> None:
        nonlocal close_deadline, revoking_started
        if revoking_started:
            return
        if close_deadline is None:
            close_deadline = _CloseBarrierDeadline(close_timeout_seconds)
        _begin_gateway_pair_revoke(
            docker=docker,
            gateway_name=gateway_name,
            attempt_id=attempt_id,
            deadline=close_deadline,
        )
        revoking_started = True

    def begin_revoking_before_termination() -> None:
        nonlocal agent_clock_error, agent_clock_evidence
        nonlocal pre_termination_revocation_invoked
        pre_termination_revocation_invoked = True
        if agent_clock_evidence is None and agent_clock_error is None:
            try:
                agent_clock_evidence = agent_deadline.finish(
                    attempt_id=attempt_id,
                    termination_reason="timeout",
                )
            except BaseException as error:
                agent_clock_error = error
        begin_revoking()

    provider_error: BaseException | None = None
    phase_result: AgentPhaseResult | None = None
    try:
        activation_attempted = True
        _activate_gateway(
            docker,
            gateway_name,
            attempt_id,
            agent_phase_timeout_seconds=policy.agent_phase_timeout_seconds,
            agent_deadline=agent_deadline,
        )
        model_wrong_path_denied = not _run_boolean_probe(
            docker,
            agent_container_name,
            _MODEL_GATEWAY_PROBE_SCRIPT,
            (
                MODEL_GATEWAY_NAME,
                "GET",
                "/backend-api/codex/models",
            ),
            result_key="routed",
            deadline=agent_deadline,
        )
        model_wrong_method_denied = not _run_boolean_probe(
            docker,
            agent_container_name,
            _MODEL_GATEWAY_PROBE_SCRIPT,
            (
                MODEL_GATEWAY_NAME,
                "PUT",
                "/backend-api/codex/models?client_version=0.144.1",
            ),
            result_key="routed",
            deadline=agent_deadline,
        )
        oauth_wrong_authority_denied = not _run_boolean_probe(
            docker,
            agent_container_name,
            _OAUTH_GATEWAY_PROBE_SCRIPT,
            (AUTH_GATEWAY_NAME, "example.com:443"),
            result_key="routed",
            deadline=agent_deadline,
        )
        if not all(
            (
                model_wrong_path_denied,
                model_wrong_method_denied,
                oauth_wrong_authority_denied,
            )
        ):
            raise CodexDeclaredGatewaysRefreshCheckFailed("gateway_allowlist_denial_unproven")
        inflight_stream_probe = _InflightModelStreamProbe(
            docker=docker,
            container_name=gateway_name,
            model_gateway_host="127.0.0.1",
        )
        transport.prepare_attempt_termination(
            begin_revoking_before_termination,
            agent_deadline,
        )
        inflight_stream_probe.start_and_wait_until_active(
            gateway_name=gateway_name,
            attempt_id=attempt_id,
            deadline=agent_deadline,
        )
        phase_result = session.run_agent_phase(
            AgentPhaseRequest(attempt_id, input_text, policy),
            transport,
        )
    except BaseException as error:
        provider_error = error
    if agent_clock_evidence is None and agent_clock_error is None:
        termination_reason = (
            phase_result.termination_reason.value if phase_result is not None else "error"
        )
        try:
            agent_clock_evidence = agent_deadline.finish(
                attempt_id=attempt_id,
                termination_reason=termination_reason,
            )
        except BaseException as error:
            agent_clock_error = error
    try:
        if not activation_attempted:
            raise CodexDeclaredGatewaysRefreshCheckFailed("attempt_activation_not_started")
        begin_revoking()
        assert close_deadline is not None
        pair_evidence, process_count = _finish_gateway_pair_close(
            docker=docker,
            gateway_name=gateway_name,
            agent_container_name=agent_container_name,
            attempt_id=attempt_id,
            deadline=close_deadline,
            inflight_stream_probe=inflight_stream_probe,
            after_agent_process_stop_before_seal=(after_agent_process_stop_before_seal),
        )
    except BaseException as close_error:
        if provider_error is not None:
            raise CodexDeclaredGatewaysRefreshCheckFailed(
                "provider_and_close_barrier_failed"
            ) from close_error
        raise
    if agent_clock_error is not None:
        raise CodexDeclaredGatewaysRefreshCheckFailed("agent_phase_deadline_exceeded") from None
    if provider_error is not None:
        if isinstance(provider_error, AgentSessionContinuityError):
            if transport.provider_failure_kind is not None:
                raise CodexDeclaredGatewaysRefreshCheckFailed(
                    f"provider_{transport.provider_failure_kind}"
                ) from None
            raise CodexDeclaredGatewaysRefreshCheckFailed(
                "provider_session_continuity_unproven"
            ) from None
        if isinstance(provider_error, CodexDeclaredGatewaysRefreshCheckFailed):
            raise provider_error
        raise CodexDeclaredGatewaysRefreshCheckFailed("provider_attempt_failed") from None
    assert phase_result is not None
    assert agent_clock_evidence is not None
    assert close_deadline is not None
    close_evidence = close_deadline.finish(
        attempt_id=attempt_id,
        pre_termination_revocation_invoked=pre_termination_revocation_invoked,
        agent_process_stop_invoked=True,
        agent_process_active_count_at_seal=process_count,
    )
    return (
        phase_result,
        pair_evidence,
        process_count,
        model_wrong_path_denied,
        model_wrong_method_denied,
        oauth_wrong_authority_denied,
        agent_clock_evidence,
        close_evidence,
    )


def _remove_owned_containers(
    docker: IsolatedDockerClient,
    container_ids: dict[str, str | None],
    *,
    image_content_id: str = PINNED_IMAGE_CONTENT_ID,
) -> bool:
    _require_image_content_id(image_content_id)
    removed = True
    for name, container_id in reversed(tuple(container_ids.items())):
        try:
            absent = docker.force_remove_container(
                container_id,
                fallback_identity=ExpectedContainerIdentity(
                    name=name,
                    image_content_id=image_content_id,
                    ownership_label_key=OWNERSHIP_LABEL_KEY,
                    ownership_label_value=name,
                ),
            )
        except BaseException:
            absent = False
        removed = absent and removed
    return removed


def _remove_owned_networks(
    docker: IsolatedDockerClient,
    network_ids: dict[str, str | None],
    *,
    internal_network_name: str,
) -> bool:
    removed = True
    for name, network_id in reversed(tuple(network_ids.items())):
        try:
            absent = docker.force_remove_network(
                network_id,
                fallback_identity=ExpectedNetworkIdentity(
                    name=name,
                    driver="bridge",
                    internal=name == internal_network_name,
                    ownership_label_key=OWNERSHIP_LABEL_KEY,
                    ownership_label_value=name,
                ),
            )
        except BaseException:
            absent = False
        removed = absent and removed
    return removed


def _require_network_id(value: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise CodexDeclaredGatewaysRefreshCheckFailed("network_id_invalid")


def _agent_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    internal_network_name: str,
    model_gateway_name: str,
    auth_gateway_name: str,
    dns_forwarder_ipv4: str,
    raw_tool_mask_mount_options: str | None = None,
) -> tuple[str, ...]:
    """Build the credential-free, internal-network agent container boundary."""

    _require_safe_docker_name(container_name, label="container")
    _require_safe_docker_name(internal_network_name, label="network")
    _require_safe_docker_name(model_gateway_name, label="model gateway")
    _require_safe_docker_name(auth_gateway_name, label="OAuth gateway")
    _require_image_content_id(image_content_id)
    if model_gateway_name == auth_gateway_name:
        raise ValueError("model and OAuth gateways must be distinct")
    if (
        raw_tool_mask_mount_options is not None
        and raw_tool_mask_mount_options != CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS
    ):
        raise ValueError("raw_tool_mask_mount_options must be the exact v3 contract")
    dns_arguments = build_agent_controlled_dns_arguments(dns_forwarder_ipv4)
    raw_tool_mask_arguments = (
        () if raw_tool_mask_mount_options is None else ("--mount", raw_tool_mask_mount_options)
    )
    return (
        "create",
        "--name",
        container_name,
        "--label",
        "agent-memory-lab.feasibility=codex-declared-gateways-refresh",
        "--label",
        f"{OWNERSHIP_LABEL_KEY}={container_name}",
        "--pull",
        "never",
        "--read-only",
        "--ipc",
        "none",
        "--tmpfs",
        "/dev/mqueue:ro,nosuid,nodev,noexec,mode=0555",
        "--tmpfs",
        "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
        "--tmpfs",
        CREDENTIAL_STORE_TMPFS_OPTIONS,
        *raw_tool_mask_arguments,
        "--cap-drop",
        "ALL",
        *tuple(
            argument
            for capability in CREDENTIAL_STORE_ROOT_CAPABILITIES
            for argument in ("--cap-add", capability)
        ),
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "256",
        "--memory",
        "2g",
        "--cpus",
        "2",
        "--log-driver",
        "none",
        "--network",
        internal_network_name,
        *dns_arguments,
        "--user",
        "10001:10001",
        "--env",
        "HOME=/home/agent",
        "--env",
        f"CODEX_HOME={CODEX_HOME}",
        "--workdir",
        "/workspace",
        image_content_id,
        "sleep",
        str(CONTAINER_WATCHDOG_SECONDS),
    )


def _codex_exec_arguments(
    *,
    container_name: str,
    model_gateway_name: str,
    auth_gateway_name: str,
    provider_arguments: tuple[str, ...],
) -> tuple[str, ...]:
    """Pin Codex to the declared Responses gateway and isolated OAuth proxy."""

    _require_safe_docker_name(container_name, label="container")
    _require_safe_docker_name(model_gateway_name, label="model gateway")
    _require_safe_docker_name(auth_gateway_name, label="OAuth gateway")
    if model_gateway_name == auth_gateway_name:
        raise ValueError("model and OAuth gateways must be distinct")
    if not provider_arguments or provider_arguments[0] != "codex":
        raise ValueError("provider arguments must start with codex")
    if any(not isinstance(argument, str) or "\x00" in argument for argument in provider_arguments):
        raise ValueError("provider arguments contain an unsupported value")
    provider_tail = provider_arguments[1:]
    override_checked_tail = (
        provider_tail[len(_PINNED_SENSITIVE_TOOL_DISABLE_ARGUMENTS) :]
        if provider_tail[: len(_PINNED_SENSITIVE_TOOL_DISABLE_ARGUMENTS)]
        == _PINNED_SENSITIVE_TOOL_DISABLE_ARGUMENTS
        else provider_tail
    )
    if any(
        argument in {"--config", "-c", "--disable"} or argument.startswith("--config=")
        for argument in override_checked_tail
    ):
        raise ValueError("provider arguments cannot override pinned Codex configuration")
    for index, argument in enumerate(override_checked_tail):
        if argument != "--model":
            continue
        if (
            index + 1 >= len(override_checked_tail)
            or override_checked_tail[index + 1] != PINNED_CODEX_MODEL
        ):
            raise ValueError("provider arguments must use the pinned Codex model")
    return (
        "exec",
        "--workdir",
        "/workspace",
        "--env",
        f"HTTPS_PROXY=http://{auth_gateway_name}:{OAUTH_GATEWAY_PORT}",
        "--env",
        "CODEX_AUTHAPI_BASE_URL=https://auth.openai.com",
        container_name,
        "codex",
        *build_codex_declared_gateway_global_arguments(model_gateway_name),
        *provider_arguments[1:],
    )


def _host_credential_source_is_absent(
    *,
    container_arguments: tuple[str, ...],
    bootstrap_arguments: tuple[str, ...],
    bootstrap_timeout_seconds: float,
    docker_environment: Mapping[str, str],
) -> bool:
    """Derive absence from mounts, argv and the isolated Docker client envelope."""

    if any(argument in {"--mount", "--volume", "-v"} for argument in container_arguments):
        return False
    try:
        container_name = container_arguments[container_arguments.index("--name") + 1]
    except (IndexError, ValueError):
        return False
    if bootstrap_arguments != _codex_device_auth_arguments(
        container_name=container_name,
        timeout_seconds=bootstrap_timeout_seconds,
    ):
        return False
    if set(docker_environment) != {"PATH", "HOME", "DOCKER_CONFIG"}:
        return False
    try:
        home = Path(docker_environment["HOME"])
        docker_config = Path(docker_environment["DOCKER_CONFIG"])
        if home.is_symlink() or docker_config.is_symlink():
            return False
        resolved_home = home.resolve(strict=True)
        resolved_docker_config = docker_config.resolve(strict=True)
    except (KeyError, OSError, RuntimeError, ValueError):
        return False
    return (
        resolved_home.is_dir()
        and resolved_docker_config.is_dir()
        and resolved_home.parent == resolved_docker_config.parent
        and resolved_home.name == "home"
        and resolved_docker_config.name == "docker-config"
    )


def _require_passing_evidence(
    evidence: CodexDeclaredGatewaysEvidence,
) -> CodexDeclaredGatewaysEvidence:
    """Delegate the tool failure category to the production-owned contract."""

    try:
        return _require_production_codex_evidence(evidence)
    except CodexEvidenceValidationError as error:
        raise CodexDeclaredGatewaysRefreshCheckFailed(error.kind) from None


require_passing_codex_declared_gateway_evidence = _require_passing_evidence


def _require_safe_docker_name(value: str, *, label: str) -> None:
    allowed = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    if (
        not isinstance(value, str)
        or not value
        or not value[0].isalnum()
        or any(character not in allowed for character in value)
    ):
        raise ValueError(f"{label} name contains unsupported characters")


def _require_image_content_id(value: str) -> None:
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise ValueError("image content id must be a sha256 identifier")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError("image content id must be a sha256 identifier")


def main(argv: list[str] | None = None) -> int:
    resolved_argv = list(sys.argv[1:] if argv is None else argv)
    if resolved_argv == [_ENVIRONMENT_CLOSE_DRIVER_FLAG]:
        return _environment_close_driver_main()
    if resolved_argv != [LIVE_ACKNOWLEDGEMENT]:
        print(
            json.dumps(
                {
                    "check": CHECK_NAME,
                    "status": "blocked",
                    "gate": "exact_live_acknowledgement_required",
                },
                sort_keys=True,
            )
        )
        return 2
    print(
        json.dumps(
            {
                "check": CHECK_NAME,
                "status": "blocked",
                "gate": HISTORICAL_RETIREMENT_GATE,
            },
            sort_keys=True,
        )
    )
    return 2


def _resolve_current_live_runtime_binding() -> OAuthFeasibilityRuntimeBinding:
    """Resolve the provider image, then bind that exact runtime before OAuth."""

    _verify_docker_client_contract()
    with tempfile.TemporaryDirectory(prefix="aml-codex-runtime-binding-client-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=PINNED_DOCKER_EXECUTABLE,
        )
        resolved_image = docker.resolve_local_image(PINNED_IMAGE)
        if (
            resolved_image is None
            or resolved_image.content_id != PINNED_IMAGE_CONTENT_ID
            or resolved_image.platform != PINNED_IMAGE_PLATFORM
        ):
            raise CodexDeclaredGatewaysRefreshCheckFailed("pinned_image_unavailable")
        return _build_current_live_runtime_binding(
            resolved_image_content_id=resolved_image.content_id,
            resolved_platform=resolved_image.platform,
        )


def _build_current_live_runtime_binding(
    *,
    resolved_image_content_id: str,
    resolved_platform: str,
) -> OAuthFeasibilityRuntimeBinding:
    """Bind one already-resolved provider image to current contracts."""

    try:
        binding = _current_oauth_runtime_binding()
    except (OSError, TypeError, ValueError):
        raise CodexDeclaredGatewaysRefreshCheckFailed("oauth_runtime_binding_unavailable") from None
    if (
        binding.agent_image_content_id != resolved_image_content_id
        or binding.platform != resolved_platform
    ):
        raise CodexDeclaredGatewaysRefreshCheckFailed("oauth_runtime_binding_mismatch")
    return binding


def _current_oauth_runtime_binding() -> OAuthFeasibilityRuntimeBinding:
    """Load the tools-side builder only after this check module is complete."""

    from tools.production_runtime_lock.oauth_binding import (
        build_current_oauth_feasibility_runtime_binding,
    )

    return build_current_oauth_feasibility_runtime_binding(AgentProvider.CODEX)


if __name__ == "__main__":
    raise SystemExit(main())
