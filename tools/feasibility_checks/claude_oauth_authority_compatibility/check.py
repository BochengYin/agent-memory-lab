"""Credential-free proof of the exact Claude OAuth CONNECT/TLS/POST route."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway import (
    FixedWindowRatePolicy,
    GatewayBootstrapCloseEvidence,
    GatewayDeploymentOpenError,
    OAuthBootstrapGatewayPolicy,
    ProductionDeclaredGatewayRuntime,
    RateWindowOrigin,
    build_declared_gateway_bundle,
    build_production_gateway_sidecar_program,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)
from tools.production_runtime_image.constants import (
    DEFAULT_IMAGE_TAG,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.lock import load_production_image_lock

CLAUDE_OAUTH_AUTHORITY = "platform.claude.com:443"
CLAUDE_OAUTH_TOKEN_PATH = "/v1/oauth/token"
SYNTHETIC_REQUEST_BODY = "grant_type=agent_memory_lab_credential_free_probe"
TRANSPORT_EVIDENCE_SCHEMA_VERSION = "agent-memory-lab.claude-oauth-authority-transport/v1"
COMPATIBILITY_EVIDENCE_SCHEMA_VERSION = "agent-memory-lab.claude-oauth-authority-compatibility/v1"
RESULT_SCHEMA_VERSION = "agent-memory-lab.claude-oauth-authority-compatibility-result/v1"

_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
_OWNERSHIP_LABEL = "agent-memory-lab.feasibility-owner"
_OPERATION_TIMEOUT_SECONDS = 30.0
_TRANSPORT_TIMEOUT_SECONDS = 45.0
_TRANSPORT_EVIDENCE_KEYS = frozenset(
    {
        "authority",
        "connect_tunnel_established",
        "credentials_supplied",
        "response_body_read_or_persisted",
        "response_headers_persisted",
        "schema_version",
        "tls_peer_verified",
        "token_path",
        "token_post_status_class",
    }
)


class ClaudeOAuthAuthorityProbeFailureKind(str, Enum):
    """Fixed failure vocabulary; provider and Docker text never crosses the seam."""

    EXPLICIT_ACK_REQUIRED = "explicit_ack_required"
    PINNED_IMAGE_UNAVAILABLE = "pinned_image_unavailable"
    GATEWAY_OPEN_FAILED = "gateway_open_failed"
    AGENT_CONTAINER_OPEN_FAILED = "agent_container_open_failed"
    TRANSPORT_FAILED = "connect_tls_or_token_post_failed"
    GATEWAY_EVIDENCE_FAILED = "gateway_evidence_failed"
    CLEANUP_UNPROVEN = "cleanup_unproven"
    UNEXPECTED_INTERNAL_FAILURE = "unexpected_internal_failure"


class ClaudeOAuthAuthorityProbeFailed(RuntimeError):
    """Secret-free terminal failure from the explicitly acknowledged live probe."""

    def __init__(
        self,
        kind: ClaudeOAuthAuthorityProbeFailureKind,
        *,
        cleanup_proven: bool,
    ) -> None:
        if type(kind) is not ClaudeOAuthAuthorityProbeFailureKind:
            raise TypeError("kind must be a ClaudeOAuthAuthorityProbeFailureKind")
        if type(cleanup_proven) is not bool:
            raise TypeError("cleanup_proven must be an exact bool")
        self.kind = kind
        self.cleanup_proven = cleanup_proven
        super().__init__(kind.value)


_TRANSPORT_PROBE_SOURCE = r"""
'use strict';

const http = require('http');
const net = require('net');
const tls = require('tls');

const authority = 'platform.claude.com:443';
const host = 'platform.claude.com';
const path = '/v1/oauth/token';
const proxyHost = process.argv[1];
const requestBody = 'grant_type=agent_memory_lab_credential_free_probe';
const maximumConnectResponseBytes = 8192;
let finished = false;
let proxySocket = null;
let tlsSocket = null;
let request = null;

function destroyTransports() {
  if (request !== null) request.destroy();
  if (tlsSocket !== null) tlsSocket.destroy();
  if (proxySocket !== null) proxySocket.destroy();
}

function fail(exitCode) {
  if (finished) return;
  finished = true;
  destroyTransports();
  process.exitCode = exitCode;
}

function succeed() {
  if (finished) return;
  finished = true;
  process.stdout.write(JSON.stringify({
    authority: 'platform.claude.com:443',
    connect_tunnel_established: true,
    credentials_supplied: false,
    response_body_read_or_persisted: false,
    response_headers_persisted: false,
    schema_version: 'agent-memory-lab.claude-oauth-authority-transport/v1',
    tls_peer_verified: true,
    token_path: '/v1/oauth/token',
    token_post_status_class: '4xx',
  }));
  destroyTransports();
}

function postSyntheticRequest() {
  request = http.request({
    createConnection: () => tlsSocket,
    headers: {
      'connection': 'close',
      'content-length': Buffer.byteLength(requestBody),
      'content-type': 'application/x-www-form-urlencoded',
      'host': host,
    },
    hostname: host,
    method: 'POST',
    path,
    port: 443,
  }, response => {
    const statusCode = response.statusCode;
    response.destroy();
    if (
      !Number.isSafeInteger(statusCode) ||
      statusCode < 400 ||
      statusCode > 499
    ) {
      fail(24);
      return;
    }
    succeed();
  });
  request.setTimeout(20000, () => fail(23));
  request.once('error', () => fail(23));
  request.end(requestBody);
}

function startTlsTunnel(remaining) {
  proxySocket.pause();
  proxySocket.removeAllListeners('data');
  if (remaining.length > 0) proxySocket.unshift(remaining);
  tlsSocket = tls.connect({
    minVersion: 'TLSv1.2',
    rejectUnauthorized: true,
    servername: host,
    socket: proxySocket,
  });
  tlsSocket.setTimeout(20000, () => fail(22));
  tlsSocket.once('error', () => fail(22));
  tlsSocket.once('secureConnect', () => {
    if (tlsSocket.authorized !== true) {
      fail(22);
      return;
    }
    postSyntheticRequest();
  });
  proxySocket.resume();
}

let connectResponse = Buffer.alloc(0);
proxySocket = net.connect({host: proxyHost, port: 8082});
proxySocket.setTimeout(20000, () => fail(20));
proxySocket.once('error', () => fail(20));
proxySocket.once('connect', () => {
  proxySocket.write(
    'CONNECT ' + authority + ' HTTP/1.1\r\n' +
    'Host: ' + authority + '\r\n' +
    'Connection: close\r\n\r\n'
  );
});
proxySocket.on('data', chunk => {
  connectResponse = Buffer.concat([connectResponse, chunk]);
  if (connectResponse.length > maximumConnectResponseBytes) {
    fail(21);
    return;
  }
  const headerEnd = connectResponse.indexOf('\r\n\r\n');
  if (headerEnd < 0) return;
  const firstLineEnd = connectResponse.indexOf('\r\n');
  if (
    firstLineEnd < 0 ||
    connectResponse.subarray(0, firstLineEnd).toString('ascii') !==
      'HTTP/1.1 200 Connection Established'
  ) {
    fail(21);
    return;
  }
  const remaining = connectResponse.subarray(headerEnd + 4);
  connectResponse.fill(0);
  connectResponse = Buffer.alloc(0);
  startTlsTunnel(remaining);
});
"""


@dataclass(frozen=True)
class ClaudeOAuthAuthorityTransportEvidence:
    """Secret-free observation made by the disposable TLS client."""

    schema_version: str
    authority: str
    token_path: str
    connect_tunnel_established: bool
    tls_peer_verified: bool
    token_post_status_class: str
    credentials_supplied: bool
    response_body_read_or_persisted: bool
    response_headers_persisted: bool

    def __post_init__(self) -> None:
        if self.schema_version != TRANSPORT_EVIDENCE_SCHEMA_VERSION:
            raise ValueError("transport evidence schema changed")
        if self.authority != CLAUDE_OAUTH_AUTHORITY:
            raise ValueError("Claude OAuth authority changed")
        if self.token_path != CLAUDE_OAUTH_TOKEN_PATH:
            raise ValueError("Claude OAuth token path changed")
        if self.connect_tunnel_established is not True:
            raise ValueError("CONNECT tunnel was not established")
        if self.tls_peer_verified is not True:
            raise ValueError("TLS peer verification was not proven")
        if self.token_post_status_class != "4xx":
            raise ValueError("synthetic token POST did not receive an HTTP 4xx")
        if self.credentials_supplied is not False:
            raise ValueError("credential-bearing authority evidence is forbidden")
        if self.response_body_read_or_persisted is not False:
            raise ValueError("authority probe must not read or persist the response body")
        if self.response_headers_persisted is not False:
            raise ValueError("authority probe must not persist response headers")


@dataclass(frozen=True)
class ClaudeOAuthAuthorityCompatibilityEvidence:
    """Terminal compatibility proof across Agent, gateway, provider, and cleanup."""

    schema_version: str
    transport: ClaudeOAuthAuthorityTransportEvidence
    oauth_received_request_count: int
    oauth_provider_request_count: int
    oauth_denied_request_count: int
    model_provider_request_count: int
    gateway_raw_headers_or_bodies_persisted: bool
    gateway_raw_authorization_material_persisted: bool
    model_requests_started: bool
    cleanup_proven: bool

    def __post_init__(self) -> None:
        if self.schema_version != COMPATIBILITY_EVIDENCE_SCHEMA_VERSION:
            raise ValueError("compatibility evidence schema changed")
        if type(self.transport) is not ClaudeOAuthAuthorityTransportEvidence:
            raise ValueError("transport evidence is not exact")
        route_counts = (
            self.oauth_received_request_count,
            self.oauth_provider_request_count,
            self.oauth_denied_request_count,
            self.model_provider_request_count,
        )
        if route_counts != (1, 1, 0, 0):
            raise ValueError("compatibility route counts must be exactly 1/1/0/0")
        if self.gateway_raw_headers_or_bodies_persisted is not False:
            raise ValueError("gateway cannot persist raw OAuth headers or bodies")
        if self.gateway_raw_authorization_material_persisted is not False:
            raise ValueError("gateway cannot persist OAuth authorization material")
        if self.model_requests_started is not False:
            raise ValueError("authority proof cannot start a model request")
        if self.cleanup_proven is not True:
            raise ValueError("authority proof requires terminal cleanup")


def build_transport_probe_docker_arguments(container_id: str) -> tuple[str, ...]:
    """Build one fixed Docker exec; no request material is accepted from a caller."""

    if type(container_id) is not str or _CONTAINER_ID.fullmatch(container_id) is None:
        raise ValueError("transport probe requires one exact container id")
    return (
        "exec",
        "--user",
        "10001:10001",
        container_id,
        "/usr/local/bin/node",
        "-e",
        _TRANSPORT_PROBE_SOURCE,
        "oauth",
    )


def compatibility_evidence_payload(
    evidence: ClaudeOAuthAuthorityCompatibilityEvidence,
) -> dict[str, object]:
    """Return the only public, secret-free terminal success shape."""

    if type(evidence) is not ClaudeOAuthAuthorityCompatibilityEvidence:
        raise TypeError("evidence must be exact compatibility evidence")
    transport = evidence.transport
    return {
        "authority": transport.authority,
        "cleanup_proven": evidence.cleanup_proven,
        "credentials_supplied": transport.credentials_supplied,
        "gateway_raw_authorization_material_persisted": (
            evidence.gateway_raw_authorization_material_persisted
        ),
        "gateway_raw_headers_or_bodies_persisted": (
            evidence.gateway_raw_headers_or_bodies_persisted
        ),
        "model_provider_request_count": evidence.model_provider_request_count,
        "model_requests_started": evidence.model_requests_started,
        "oauth_denied_request_count": evidence.oauth_denied_request_count,
        "oauth_provider_request_count": evidence.oauth_provider_request_count,
        "oauth_received_request_count": evidence.oauth_received_request_count,
        "response_body_read_or_persisted": (transport.response_body_read_or_persisted),
        "response_headers_persisted": transport.response_headers_persisted,
        "schema_version": evidence.schema_version,
        "tls_peer_verified": transport.tls_peer_verified,
        "token_path": transport.token_path,
        "token_post_status_class": transport.token_post_status_class,
    }


def run_credential_free_claude_oauth_authority_probe(
    *,
    acknowledge_external_credential_free_request: bool,
) -> ClaudeOAuthAuthorityCompatibilityEvidence:
    """Run one synthetic token-endpoint request from the exact Agent-side alias."""

    if acknowledge_external_credential_free_request is not True:
        raise ClaudeOAuthAuthorityProbeFailed(
            ClaudeOAuthAuthorityProbeFailureKind.EXPLICIT_ACK_REQUIRED,
            cleanup_proven=True,
        )

    temporary_directory: tempfile.TemporaryDirectory[str] | None = None
    docker: IsolatedDockerClient | None = None
    runtime: ProductionDeclaredGatewayRuntime | None = None
    transport: ClaudeOAuthAuthorityTransportEvidence | None = None
    close_evidence: GatewayBootstrapCloseEvidence | None = None
    agent_container_id: str | None = None
    agent_creation_attempted = False
    agent_identity_proven = False
    bootstrap_opened = False
    deployment_open_attempted = False
    gateway_open_cleanup_proven = True
    resource_cleanup_proven = True
    failure_kind: ClaudeOAuthAuthorityProbeFailureKind | None = None
    phase = "pinned_image"
    scope = uuid.uuid4().hex[:16]
    agent_container_name = f"aml-claude-authority-agent-{scope}"
    try:
        temporary_directory = tempfile.TemporaryDirectory(
            prefix="aml-claude-authority-docker-client-"
        )
        docker = IsolatedDockerClient(Path(temporary_directory.name))
        image_lock = load_production_image_lock()
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
        if (
            image is None
            or image.content_id != image_lock.image_content_id
            or image.platform != TARGET_PLATFORM
        ):
            raise ClaudeOAuthAuthorityProbeFailed(
                ClaudeOAuthAuthorityProbeFailureKind.PINNED_IMAGE_UNAVAILABLE,
                cleanup_proven=True,
            )

        phase = "gateway"
        identity = CodingTaskGatewayIdentity(
            identity_id=f"claude-authority-gateway-{scope}",
            coding_task_id=f"claude-authority-task-{scope}",
            provider=AgentProvider.CLAUDE_CODE,
        )
        bundle = build_declared_gateway_bundle(
            identity=identity,
            image_ref=f"agent-memory-lab-runtime@{image.content_id}",
            agent_network_name=f"aml-claude-authority-internal-{scope}",
            egress_network_name=f"aml-claude-authority-egress-{scope}",
            deployment_container_name=f"aml-claude-authority-gateway-{scope}",
            model_network_alias="model",
            oauth_network_alias="oauth",
        )
        bootstrap_policy = OAuthBootstrapGatewayPolicy(
            policy_id=f"claude-authority-bootstrap-{scope}",
            allowed_oauth_routes=bundle.oauth.allowed_routes,
            max_provider_requests=1,
            max_concurrent_provider_requests=1,
            rate=FixedWindowRatePolicy(
                max_provider_requests=1,
                window_seconds=60,
                window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
            ),
            work_timeout_seconds=60,
            close_timeout_seconds=10,
        )
        deployment_open_attempted = True
        runtime = ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=bundle,
            sidecar_program=build_production_gateway_sidecar_program(),
            oauth_bootstrap_policy=bootstrap_policy,
            cleanup_identity_id=f"claude-authority-cleanup-{scope}",
            production_run_id=f"claude-authority-run-{scope}",
            command_runner=lambda arguments, timeout: _run_gateway_command(
                docker,
                arguments,
                timeout,
            ),
            monotonic_clock=time.monotonic,
            operation_timeout_seconds=_OPERATION_TIMEOUT_SECONDS,
            cleanup_timeout_seconds=_OPERATION_TIMEOUT_SECONDS,
        )

        phase = "agent"
        agent_creation_attempted = True
        agent_container_id = docker.create_container(
            "create",
            "--name",
            agent_container_name,
            "--label",
            f"{_OWNERSHIP_LABEL}={scope}",
            "--pull",
            "never",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777,size=8m",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "32",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--log-driver",
            "none",
            "--user",
            "10001:10001",
            "--network",
            runtime.agent_network_name,
            image.content_id,
            "/usr/local/bin/node",
            "-e",
            "setInterval(() => {}, 10000)",
        )
        started = docker.run(
            "start",
            agent_container_id,
            check=False,
            timeout_seconds=_OPERATION_TIMEOUT_SECONDS,
        )
        if started.returncode != 0 or started.stderr:
            raise RuntimeError
        agent_identity_proven = _agent_container_identity_is_exact(
            docker=docker,
            container_id=agent_container_id,
            container_name=agent_container_name,
            image_content_id=image.content_id,
            ownership_scope=scope,
            internal_network_name=runtime.agent_network_name,
            internal_network_id=runtime.deployment.agent_network.network_id,
        )
        if agent_identity_proven is not True:
            raise RuntimeError

        phase = "transport"
        runtime.open_oauth_bootstrap(bootstrap_id=f"claude-authority-bootstrap-{scope}")
        bootstrap_opened = True
        completed = docker.run(
            *build_transport_probe_docker_arguments(agent_container_id),
            check=False,
            timeout_seconds=_TRANSPORT_TIMEOUT_SECONDS,
        )
        if (
            completed.returncode != 0
            or completed.stderr
            or not 1 <= len(completed.stdout.encode("utf-8")) <= 4096
        ):
            raise RuntimeError
        transport = parse_transport_evidence(completed.stdout)

        phase = "gateway_evidence"
        close_evidence = runtime.close_oauth_bootstrap()
        bootstrap_opened = False
        close_evidence.validate_against(bootstrap_policy)
    except ClaudeOAuthAuthorityProbeFailed as error:
        failure_kind = error.kind
    except BaseException as error:
        failure_kind = _failure_kind_for_phase(phase)
        if deployment_open_attempted and runtime is None:
            cleanup = (
                error.cleanup_evidence if isinstance(error, GatewayDeploymentOpenError) else None
            )
            gateway_open_cleanup_proven = (
                cleanup is not None and cleanup.cleanup_completed_within_deadline
            )
    finally:
        if runtime is not None and bootstrap_opened:
            try:
                runtime.close_oauth_bootstrap()
            except BaseException:
                if failure_kind is None:
                    failure_kind = ClaudeOAuthAuthorityProbeFailureKind.GATEWAY_EVIDENCE_FAILED
        if docker is not None and agent_creation_attempted:
            try:
                expected_image = (
                    runtime.gateway_bundle.deployment.image_ref.rsplit("@", 1)[1]
                    if runtime is not None
                    else "sha256:" + "0" * 64
                )
                if agent_container_id is None:
                    agent_removed = docker.force_remove_container(
                        None,
                        fallback_identity=ExpectedContainerIdentity(
                            name=agent_container_name,
                            image_content_id=expected_image,
                            ownership_label_key=_OWNERSHIP_LABEL,
                            ownership_label_value=scope,
                        ),
                    )
                else:
                    if runtime is not None and not agent_identity_proven:
                        agent_identity_proven = _agent_container_identity_is_exact(
                            docker=docker,
                            container_id=agent_container_id,
                            container_name=agent_container_name,
                            image_content_id=expected_image,
                            ownership_scope=scope,
                            internal_network_name=runtime.agent_network_name,
                            internal_network_id=(runtime.deployment.agent_network.network_id),
                        )
                    agent_removed = agent_identity_proven and docker.force_remove_container(
                        agent_container_id
                    )
            except BaseException:
                agent_removed = False
            resource_cleanup_proven = agent_removed and resource_cleanup_proven
        if runtime is not None and not runtime.deployment_closed:
            try:
                runtime.close_deployment(operation_timeout_seconds=_OPERATION_TIMEOUT_SECONDS)
            except BaseException:
                gateway_removed = False
            else:
                gateway_removed = runtime.deployment_closed
            resource_cleanup_proven = gateway_removed and resource_cleanup_proven
        elif deployment_open_attempted and runtime is None:
            resource_cleanup_proven = gateway_open_cleanup_proven and resource_cleanup_proven
        if temporary_directory is not None:
            try:
                temporary_directory.cleanup()
            except OSError:
                resource_cleanup_proven = False

    if resource_cleanup_proven is not True:
        raise ClaudeOAuthAuthorityProbeFailed(
            ClaudeOAuthAuthorityProbeFailureKind.CLEANUP_UNPROVEN,
            cleanup_proven=False,
        )
    if failure_kind is not None:
        raise ClaudeOAuthAuthorityProbeFailed(
            failure_kind,
            cleanup_proven=True,
        )
    if (
        type(transport) is not ClaudeOAuthAuthorityTransportEvidence
        or type(close_evidence) is not GatewayBootstrapCloseEvidence
    ):
        raise ClaudeOAuthAuthorityProbeFailed(
            ClaudeOAuthAuthorityProbeFailureKind.UNEXPECTED_INTERNAL_FAILURE,
            cleanup_proven=True,
        )
    try:
        return ClaudeOAuthAuthorityCompatibilityEvidence(
            schema_version=COMPATIBILITY_EVIDENCE_SCHEMA_VERSION,
            transport=transport,
            oauth_received_request_count=(close_evidence.oauth_received_request_count),
            oauth_provider_request_count=(close_evidence.oauth_provider_request_count),
            oauth_denied_request_count=close_evidence.oauth_denied_request_count,
            model_provider_request_count=(close_evidence.model_provider_request_count),
            gateway_raw_headers_or_bodies_persisted=(
                close_evidence.raw_headers_or_bodies_persisted
            ),
            gateway_raw_authorization_material_persisted=(
                close_evidence.raw_authorization_material_persisted
            ),
            model_requests_started=False,
            cleanup_proven=True,
        )
    except (TypeError, ValueError):
        raise ClaudeOAuthAuthorityProbeFailed(
            ClaudeOAuthAuthorityProbeFailureKind.GATEWAY_EVIDENCE_FAILED,
            cleanup_proven=True,
        ) from None


def parse_transport_evidence(serialized: str) -> ClaudeOAuthAuthorityTransportEvidence:
    """Parse the exact canonical, credential-free transport envelope."""

    if type(serialized) is not str or not serialized:
        raise ValueError("transport evidence must be non-empty text")
    try:
        payload = json.loads(
            serialized,
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_raise_invalid_json(value)),
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        raise ValueError("transport evidence is invalid") from None
    if (
        type(payload) is not dict
        or frozenset(payload) != _TRANSPORT_EVIDENCE_KEYS
        or serialized != _canonical_json(payload)
    ):
        raise ValueError("transport evidence is not one exact canonical envelope")
    return ClaudeOAuthAuthorityTransportEvidence(
        schema_version=_exact_str(payload["schema_version"]),
        authority=_exact_str(payload["authority"]),
        token_path=_exact_str(payload["token_path"]),
        connect_tunnel_established=_exact_bool(payload["connect_tunnel_established"]),
        tls_peer_verified=_exact_bool(payload["tls_peer_verified"]),
        token_post_status_class=_exact_str(payload["token_post_status_class"]),
        credentials_supplied=_exact_bool(payload["credentials_supplied"]),
        response_body_read_or_persisted=_exact_bool(payload["response_body_read_or_persisted"]),
        response_headers_persisted=_exact_bool(payload["response_headers_persisted"]),
    )


def _run_gateway_command(
    docker: IsolatedDockerClient,
    arguments: tuple[str, ...],
    timeout: float | None,
) -> subprocess.CompletedProcess[str]:
    if not isinstance(docker, IsolatedDockerClient) or not arguments or arguments[0] != "docker":
        raise ValueError("gateway commands require the isolated Docker client")
    return docker.run(
        *arguments[1:],
        check=False,
        timeout_seconds=(_OPERATION_TIMEOUT_SECONDS if timeout is None else timeout),
    )


def _failure_kind_for_phase(
    phase: str,
) -> ClaudeOAuthAuthorityProbeFailureKind:
    return {
        "pinned_image": (ClaudeOAuthAuthorityProbeFailureKind.PINNED_IMAGE_UNAVAILABLE),
        "gateway": ClaudeOAuthAuthorityProbeFailureKind.GATEWAY_OPEN_FAILED,
        "agent": (ClaudeOAuthAuthorityProbeFailureKind.AGENT_CONTAINER_OPEN_FAILED),
        "transport": ClaudeOAuthAuthorityProbeFailureKind.TRANSPORT_FAILED,
        "gateway_evidence": (ClaudeOAuthAuthorityProbeFailureKind.GATEWAY_EVIDENCE_FAILED),
    }.get(
        phase,
        ClaudeOAuthAuthorityProbeFailureKind.UNEXPECTED_INTERNAL_FAILURE,
    )


def _agent_container_identity_is_exact(
    *,
    docker: IsolatedDockerClient,
    container_id: str,
    container_name: str,
    image_content_id: str,
    ownership_scope: str,
    internal_network_name: str,
    internal_network_id: str,
) -> bool:
    try:
        inspection = docker.run(
            "container",
            "inspect",
            container_id,
            check=False,
            timeout_seconds=_OPERATION_TIMEOUT_SECONDS,
        )
        if (
            inspection.returncode != 0
            or inspection.stderr
            or not 1 <= len(inspection.stdout.encode("utf-8")) <= 256 * 1024
        ):
            return False
        return agent_container_inspection_is_exact(
            serialized=inspection.stdout,
            container_id=container_id,
            container_name=container_name,
            image_content_id=image_content_id,
            ownership_scope=ownership_scope,
            internal_network_name=internal_network_name,
            internal_network_id=internal_network_id,
        )
    except BaseException:
        return False


def agent_container_inspection_is_exact(
    *,
    serialized: str,
    container_id: str,
    container_name: str,
    image_content_id: str,
    ownership_scope: str,
    internal_network_name: str,
    internal_network_id: str,
) -> bool:
    """Validate the complete non-secret Agent isolation and cleanup identity."""

    try:
        payload = json.loads(
            serialized,
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_raise_invalid_json(value)),
        )
        if type(payload) is not list or len(payload) != 1 or type(payload[0]) is not dict:
            return False
        observed = payload[0]
        config = observed.get("Config")
        host = observed.get("HostConfig")
        state = observed.get("State")
        network_settings = observed.get("NetworkSettings")
        if any(type(value) is not dict for value in (config, host, state, network_settings)):
            return False
        assert isinstance(config, dict)
        assert isinstance(host, dict)
        assert isinstance(state, dict)
        assert isinstance(network_settings, dict)
        labels = config.get("Labels")
        environment = config.get("Env")
        networks = network_settings.get("Networks")
        mounts = observed.get("Mounts")
        forbidden_environment_names = {
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "CODEX_API_KEY",
            "OPENAI_API_KEY",
        }
        observed_environment_names = (
            {value.split("=", 1)[0] for value in environment if type(value) is str and "=" in value}
            if type(environment) is list
            else forbidden_environment_names
        )
        invalid = (
            observed.get("Id") != container_id
            or observed.get("Name")
            not in {
                container_name,
                f"/{container_name}",
            }
            or observed.get("Image") != image_content_id
            or type(labels) is not dict
            or labels.get(_OWNERSHIP_LABEL) != ownership_scope
            or config.get("Image") != image_content_id
            or config.get("User") != "10001:10001"
            or config.get("Cmd")
            != [
                "/usr/local/bin/node",
                "-e",
                "setInterval(() => {}, 10000)",
            ]
            or state.get("Running") is not True
            or host.get("ReadonlyRootfs") is not True
            or host.get("Privileged") is not False
            or host.get("CapAdd") not in (None, [])
            or host.get("CapDrop") != ["ALL"]
            or host.get("SecurityOpt") != ["no-new-privileges"]
            or host.get("NetworkMode") != internal_network_name
            or host.get("Binds") not in (None, [])
            or host.get("PublishAllPorts") is not False
            or host.get("PortBindings") not in (None, {})
            or host.get("PidsLimit") != 32
            or host.get("Memory") != 128 * 1024 * 1024
            or host.get("NanoCpus") != 500_000_000
            or type(mounts) is not list
            or any(type(mount) is not dict or mount.get("Type") == "bind" for mount in mounts)
            or type(networks) is not dict
            or set(networks) != {internal_network_name}
            or type(networks[internal_network_name]) is not dict
            or networks[internal_network_name].get("NetworkID") != internal_network_id
            or forbidden_environment_names.intersection(observed_environment_names)
        )
        return not invalid
    except BaseException:
        return False


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _raise_invalid_json(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _exact_str(value: object) -> str:
    if type(value) is not str:
        raise ValueError("transport evidence string field is invalid")
    return value


def _exact_bool(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("transport evidence boolean field is invalid")
    return value


def main(argv: tuple[str, ...] | None = None) -> int:
    """Run the explicit live check while emitting only one fixed JSON envelope."""

    parser = argparse.ArgumentParser(
        prog="claude-oauth-authority-compatibility",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--acknowledge-credential-free-claude-oauth-token-post",
        action="store_true",
    )
    arguments = parser.parse_args(argv)
    try:
        evidence = run_credential_free_claude_oauth_authority_probe(
            acknowledge_external_credential_free_request=(
                arguments.acknowledge_credential_free_claude_oauth_token_post
            )
        )
    except ClaudeOAuthAuthorityProbeFailed as error:
        blocked = error.kind is ClaudeOAuthAuthorityProbeFailureKind.EXPLICIT_ACK_REQUIRED
        print(
            _canonical_json(
                {
                    "check": "claude_oauth_authority_compatibility",
                    "cleanup_proven": error.cleanup_proven,
                    "failure_kind": error.kind.value,
                    "schema_version": RESULT_SCHEMA_VERSION,
                    "status": "blocked" if blocked else "failed",
                }
            )
        )
        return 2 if blocked else 1
    print(
        _canonical_json(
            {
                "check": "claude_oauth_authority_compatibility",
                "evidence": compatibility_evidence_payload(evidence),
                "schema_version": RESULT_SCHEMA_VERSION,
                "status": "passed",
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
