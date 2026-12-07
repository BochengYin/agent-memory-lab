from __future__ import annotations

import http.client
import http.server
import gzip
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseCloseFailureReason,
    AgentPhaseCloseOperationFailed,
    ModelRuntimeDeclaration,
)
from agent_memory_lab.model_gateway.bootstrap import OAuthBootstrapGatewayPolicy
from agent_memory_lab.model_gateway.policy import (
    FixedWindowRatePolicy,
    RateWindowOrigin,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE,
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.model_gateway.runtime import (
    GATEWAY_CONTROL_SCHEMA_VERSION,
    GatewayAttemptActivationPoisoned,
    GatewayContainerIdentity,
    GatewayDeploymentHandle,
    GatewayNetworkIdentity,
    GatewayProgressKind,
    ProductionDeclaredGatewayRuntime,
)
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.experiment import ModelRequestParameter
from tools.feasibility_checks.claude_oauth_authority_compatibility.check import (
    SYNTHETIC_REQUEST_BODY,
    build_transport_probe_docker_arguments,
    parse_transport_evidence,
)


def _canonical_json(value: object) -> str:
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)


def _bundle(provider: AgentProvider = AgentProvider.CODEX):
    return build_declared_gateway_bundle(
        identity=CodingTaskGatewayIdentity(
            identity_id="gateway-sidecar-contract",
            coding_task_id="task-sidecar-contract",
            provider=provider,
        ),
        image_ref="localhost/agent-memory-lab-gateway@sha256:" + "b" * 64,
        agent_network_name="aml-agent-sidecar-contract",
        egress_network_name="aml-egress-sidecar-contract",
        deployment_container_name="aml-gateway-sidecar-contract",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )


def _routes(routes) -> str:
    return _canonical_json(
        [{"method": route.method.value, "target": route.target} for route in routes]
    )


@contextmanager
def _running_sidecar(
    *,
    upstream_port: int | None = None,
    provider: AgentProvider = AgentProvider.CODEX,
) -> Iterator[subprocess.Popen[bytes]]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the production sidecar contract")
    bundle = _bundle(provider)
    environment = {
        **os.environ,
        "AML_CODING_TASK_ID": bundle.identity.coding_task_id,
        "AML_GATEWAY_IDENTITY_ID": bundle.identity.identity_id,
        "AML_MODEL_PORT": "8080",
        "AML_OAUTH_PORT": "8082",
        "AML_CONTROL_PORT": "8090",
        "AML_CONTROL_BIND_HOST": "127.0.0.1",
        "AML_MODEL_ROUTES": _routes(bundle.model.allowed_routes),
        "AML_OAUTH_ROUTES": _routes(bundle.oauth.allowed_routes),
        "AML_MODEL_UPSTREAM_AUTHORITIES": _canonical_json(list(bundle.model.upstream_authorities)),
        "AML_OAUTH_UPSTREAM_AUTHORITIES": _canonical_json(list(bundle.oauth.upstream_authorities)),
        "AML_RAW_PERSISTENCE_DISABLED": "1",
        "AML_SIDECAR_SOURCE_SHA256": PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
    }
    node_arguments = [node]
    if upstream_port is not None:
        preload = Path(__file__).parents[1] / "support" / "production_gateway_loopback_upstream.js"
        environment.update(
            {
                "AML_TEST_LOOPBACK_UPSTREAM_PORT": str(upstream_port),
                "NODE_TLS_REJECT_UNAUTHORIZED": "0",
            }
        )
        node_arguments.extend(("--require", str(preload)))
    node_arguments.extend(("-e", PRODUCTION_GATEWAY_SIDECAR_SOURCE))
    process = subprocess.Popen(
        tuple(node_arguments),
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 5.0
        while True:
            if process.poll() is not None:
                stdout, stderr = process.communicate(timeout=1.0)
                raise AssertionError(
                    f"sidecar exited early: {process.returncode}; {stdout!r}; {stderr!r}"
                )
            try:
                response = _control(
                    {
                        "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                        "command": "ready",
                        "coding_task_id": bundle.identity.coding_task_id,
                        "gateway_identity_id": bundle.identity.identity_id,
                    }
                )
                assert response["command"] == "ready"
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        yield process
    finally:
        unexpected_returncode = process.poll()
        if unexpected_returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3.0)
        else:
            stdout, stderr = process.communicate(timeout=1.0)
            raise AssertionError(
                "production sidecar exited unexpectedly: "
                f"{unexpected_returncode}; {stdout!r}; {stderr!r}"
            )


class _SyntheticProviderState:
    def __init__(self, *, certificate_path: Path) -> None:
        self.certificate_path = certificate_path
        self.requests: list[dict[str, object]] = []
        self.model_accept_encodings: list[str | None] = []
        self.lock = threading.Lock()
        self.delayed_request_started = threading.Event()
        self.release_delayed_request = threading.Event()
        self.partial_response_started = threading.Event()
        self.release_partial_response = threading.Event()
        self.response_headers_started = threading.Event()
        self.release_response_body = threading.Event()
        self.claude_response_model = "claude-sonnet-4-5-20250929"
        self.claude_response_body_override: bytes | None = None
        self.codex_response_model = "gpt-5"
        self.codex_response_padding_bytes = 0
        self.codex_response_trailing_bytes = b""
        self.codex_response_data_override: bytes | None = None
        self.codex_response_event_type = "response.completed"
        self.claude_abort_after_terminal_event = False
        self.codex_abort_after_terminal_event = False
        self.compress_model_response_when_accepted = False


class _SyntheticTlsProviderHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length)
        state: _SyntheticProviderState = self.server.state  # type: ignore[attr-defined]
        with state.lock:
            if self.path.startswith(("/v1/messages", "/backend-api/codex/responses")):
                state.model_accept_encodings.append(self.headers.get("accept-encoding"))
            state.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "body": body,
                    "content_length": length,
                    "authorization": self.headers.get("authorization"),
                    "host": self.headers.get("host"),
                }
            )
        if self.headers.get("x-aml-synthetic-delay") == "1":
            state.delayed_request_started.set()
            if not state.release_delayed_request.wait(timeout=3.0):
                self.send_error(500)
                return
        if self.headers.get("x-aml-synthetic-status") == "429":
            error_body = (
                b"data: temporarily overloaded\n\n"
                if self.headers.get("x-aml-synthetic-error-body") == "malformed-sse"
                else b""
            )
            self.send_response(429)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(error_body)))
            self.send_header("x-synthetic-provider", "rate-limited")
            self.end_headers()
            if error_body:
                self.wfile.write(error_body)
            return
        if self.path == "/v1/oauth/token":
            valid_credential_free_probe = (
                body == SYNTHETIC_REQUEST_BODY.encode()
                and self.headers.get("authorization") is None
                and self.headers.get("host") == "platform.claude.com"
            )
            self.send_response(400 if valid_credential_free_probe else 500)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        if self.path.startswith("/v1/messages"):
            synthetic_stream_error = self.headers.get("x-aml-synthetic-stream-error")
            if synthetic_stream_error in {
                "overloaded",
                "overloaded-then-message-start",
                "malformed-error-envelope",
                "successful-without-message-start",
            }:
                if synthetic_stream_error == "successful-without-message-start":
                    delta = _canonical_json(
                        {"type": "message_delta", "usage": {"output_tokens": 4}}
                    ).encode("utf-8")
                    body = b"event: message_delta\n" + b"data: " + delta + b"\n\n"
                else:
                    error = _canonical_json(
                        {
                            "type": "error",
                            "error": (
                                None
                                if synthetic_stream_error
                                == "malformed-error-envelope"
                                else {"type": "overloaded_error"}
                            ),
                        }
                    ).encode("utf-8")
                    body = b"event: error\n" + b"data: " + error + b"\n\n"
                    if synthetic_stream_error == "overloaded-then-message-start":
                        conflicting_start = _canonical_json(
                            {
                                "type": "message_start",
                                "message": {
                                    "model": state.claude_response_model,
                                    "usage": {"input_tokens": 1, "output_tokens": 0},
                                },
                            }
                        ).encode("utf-8")
                        body += (
                            b"event: message_start\n"
                            + b"data: "
                            + conflicting_start
                            + b"\n\n"
                        )
            else:
                start = _canonical_json(
                    {
                        "type": "message_start",
                        "message": {
                            "model": state.claude_response_model,
                            "usage": {
                                "input_tokens": 7,
                                "output_tokens": 0,
                                "cache_read_input_tokens": 2,
                                "cache_creation_input_tokens": 1,
                            },
                        },
                    }
                ).encode("utf-8")
                delta = _canonical_json(
                    {"type": "message_delta", "usage": {"output_tokens": 4}}
                ).encode("utf-8")
                stop = _canonical_json({"type": "message_stop"}).encode("utf-8")
                body = (
                    b"event: message_start\n"
                    + b"data: "
                    + start
                    + b"\n\n"
                    + b"event: message_delta\n"
                    + b"data: "
                    + delta
                    + b"\n\n"
                    + b"event: message_stop\n"
                    + b"data: "
                    + stop
                    + b"\n\n"
                )
            if state.claude_response_body_override is not None:
                body = state.claude_response_body_override
        else:
            response: dict[str, object] = {
                "model": state.codex_response_model,
                "status": "completed",
                "usage": {
                    "input_tokens": 11,
                    "output_tokens": 3,
                    "input_tokens_details": {"cached_tokens": 2},
                },
            }
            if state.codex_response_padding_bytes:
                response["output"] = "x" * state.codex_response_padding_bytes
            data = state.codex_response_data_override
            if data is None:
                data = _canonical_json(
                    {"type": "response.completed", "response": response}
                ).encode("utf-8") + state.codex_response_trailing_bytes
            body = (
                b"event: " + state.codex_response_event_type.encode("ascii")
                + b"\n" + b"data: " + data + b"\n\n"
            )
        response_is_gzip_encoded = (
            state.compress_model_response_when_accepted
            and "gzip" in self.headers.get("accept-encoding", "").lower()
        )
        if response_is_gzip_encoded:
            body = gzip.compress(body)
        if (
            self.path.startswith("/v1/messages")
            and state.claude_abort_after_terminal_event
        ) or (
            self.path.startswith("/backend-api/codex/responses")
            and state.codex_abort_after_terminal_event
        ):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("transfer-encoding", "chunked")
            self.send_header("connection", "close")
            self.send_header("x-synthetic-provider", "aborted-after-terminal")
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError):
                self.wfile.write(f"{len(body):x}\r\n".encode("ascii"))
                self.wfile.write(body)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
            self.close_connection = True
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        if response_is_gzip_encoded:
            self.send_header("content-encoding", "gzip")
        self.send_header("content-length", str(len(body)))
        self.send_header("x-synthetic-provider", "ok")
        self.end_headers()
        if (
            self.path.startswith("/v1/messages")
            and self.headers.get("x-aml-synthetic-pause-before-body") == "1"
        ):
            self.wfile.flush()
            state.response_headers_started.set()
            state.release_response_body.wait(timeout=3.0)
            with suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError):
                self.wfile.write(body)
            return
        if (
            self.path.startswith("/v1/messages")
            and self.headers.get("x-aml-synthetic-pause-after-message-start") == "1"
        ):
            message_start_end = body.index(b"\n\n") + 2
            with suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError):
                self.wfile.write(body[:message_start_end])
                self.wfile.flush()
            state.partial_response_started.set()
            state.release_partial_response.wait(timeout=3.0)
            with suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError):
                self.wfile.write(body[message_start_end:])
            return
        with suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError):
            self.wfile.write(body)

    def log_message(self, _format: str, *_arguments: object) -> None:
        return


@contextmanager
def _running_tls_provider(tmp_path: Path) -> Iterator[tuple[int, _SyntheticProviderState]]:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("OpenSSL is required for the local TLS provider contract")
    certificate = tmp_path / "synthetic-provider.crt"
    key = tmp_path / "synthetic-provider.key"
    generated = subprocess.run(
        (
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=chatgpt.com",
            "-addext",
            ("subjectAltName=DNS:chatgpt.com,DNS:api.anthropic.com," "DNS:platform.claude.com"),
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=10.0,
        check=False,
    )
    if generated.returncode != 0:
        pytest.skip("OpenSSL could not create the ephemeral TLS test certificate")
    state = _SyntheticProviderState(certificate_path=certificate)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SyntheticTlsProviderHandler)
    server.daemon_threads = True
    server.state = state  # type: ignore[attr-defined]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, state
    finally:
        state.release_delayed_request.set()
        state.release_partial_response.set()
        state.release_response_body.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)
        certificate.unlink(missing_ok=True)
        key.unlink(missing_ok=True)


def _control(payload: dict[str, object]) -> dict[str, object]:
    status, raw = _raw_control(_canonical_json(payload).encode("utf-8"))
    if status != 200:
        raise RuntimeError(f"control status {status}")
    return json.loads(raw)


def _raw_control(body: bytes) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", 8090, timeout=3.0)
    try:
        connection.request(
            "POST",
            "/",
            body=body,
            headers={"content-type": "application/json", "connection": "close"},
        )
        response = connection.getresponse()
        raw = response.read()
    finally:
        connection.close()
    return response.status, raw


def _runner(arguments: tuple[str, ...], timeout: float | None) -> subprocess.CompletedProcess[str]:
    del timeout
    request = json.loads(arguments[-1])
    try:
        response = _control(request)
    except (OSError, RuntimeError) as error:
        return subprocess.CompletedProcess(arguments, 1, "", type(error).__name__)
    return subprocess.CompletedProcess(arguments, 0, _canonical_json(response), "")


def _runtime(
    provider: AgentProvider = AgentProvider.CODEX,
) -> ProductionDeclaredGatewayRuntime:
    bundle = _bundle(provider)
    owner = {
        "coding_task_id": bundle.identity.coding_task_id,
        "gateway_identity_id": bundle.identity.identity_id,
        "cleanup_identity_id": "cleanup-sidecar-contract",
        "production_run_id": "production-run-sidecar-contract",
    }
    deployment = GatewayDeploymentHandle(
        container=GatewayContainerIdentity(
            container_id="a" * 64,
            container_name=bundle.deployment.container_name,
            **owner,
        ),
        agent_network=GatewayNetworkIdentity(
            network_id="1" * 64,
            network_name=bundle.deployment.agent_network_name,
            resource_role="declared-gateway-agent-network",
            **owner,
        ),
        egress_network=GatewayNetworkIdentity(
            network_id="2" * 64,
            network_name=bundle.deployment.egress_network_name,
            resource_role="declared-gateway-egress-network",
            **owner,
        ),
        sidecar_source_sha256=PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
        control_node_executable=PurePosixPath("/usr/local/bin/node"),
    )
    bootstrap_policy = OAuthBootstrapGatewayPolicy(
        policy_id="bootstrap-sidecar-contract",
        allowed_oauth_routes=bundle.oauth.allowed_routes,
        max_provider_requests=2,
        max_concurrent_provider_requests=1,
        rate=FixedWindowRatePolicy(
            max_provider_requests=2,
            window_seconds=60,
            window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
        ),
        work_timeout_seconds=60,
        close_timeout_seconds=5,
    )
    return ProductionDeclaredGatewayRuntime(
        gateway_bundle=bundle,
        deployment=deployment,
        oauth_bootstrap_policy=bootstrap_policy,
        command_runner=_runner,
        monotonic_clock=time.monotonic,
    )


def _attempt_policy():
    return _attempt_policy_with_limits(policy_id="attempt-sidecar-contract")


def _attempt_policy_with_limits(
    *,
    policy_id: str,
    model_requests: int = 2,
    model_concurrency: int = 1,
    model_rate: int = 2,
    provider: AgentProvider = AgentProvider.CODEX,
):
    return build_subscription_attempt_gateway_policy(
        policy_id=policy_id,
        gateway_bundle=_bundle(provider),
        model_max_provider_requests_per_attempt=model_requests,
        model_max_concurrent_provider_requests=model_concurrency,
        model_max_provider_requests_per_window=model_rate,
        model_rate_window_seconds=60,
        oauth_max_provider_requests_per_attempt=2,
        oauth_max_concurrent_provider_requests=1,
        oauth_max_provider_requests_per_window=2,
        oauth_rate_window_seconds=60,
    )


def _activate(
    runtime: ProductionDeclaredGatewayRuntime,
    *,
    attempt_id: str,
    grant_id: str,
    policy,
    provider: AgentProvider = AgentProvider.CODEX,
    model_runtime: ModelRuntimeDeclaration | None = None,
    agent_phase_timeout_seconds: int = 30,
) -> None:
    if model_runtime is not None:
        if type(model_runtime) is not ModelRuntimeDeclaration:
            raise TypeError("model_runtime must be exact")
    elif provider is AgentProvider.CLAUDE_CODE:
        model_runtime = ModelRuntimeDeclaration(
            requested_model_id="claude-sonnet-4-5",
            resolved_model_id="claude-sonnet-4-5-20250929",
            model_request_parameters=(
                ModelRequestParameter("max_tokens", 4096),
                ModelRequestParameter("temperature", 0.0),
            ),
        )
    else:
        model_runtime = ModelRuntimeDeclaration(
            requested_model_id="gpt-5",
            resolved_model_id="gpt-5",
            model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
        )
    runtime.activate_attempt(
        attempt_id=attempt_id,
        grant_id=grant_id,
        model_runtime=model_runtime,
        attempt_gateway_policy=policy,
        agent_phase_timeout_seconds=agent_phase_timeout_seconds,
        control_timeout_seconds=5.0,
    )


def _codex_request_body(**values: object) -> bytes:
    return _canonical_json(
        {
            "model": "gpt-5",
            "reasoning": {"effort": "high"},
            **values,
        }
    ).encode()


def _claude_request_body(**values: object) -> bytes:
    return _canonical_json(
        {
            "model": "claude-sonnet-4-5",
            "max_tokens": 4096,
            "temperature": 0.0,
            "messages": [],
            **values,
        }
    ).encode()


def _send_revoking_model_request() -> int:
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=3.0)
    try:
        connection.request(
            "POST",
            "/backend-api/codex/responses",
            body=b"{}",
            headers={"content-type": "application/json", "connection": "close"},
        )
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def _send_model_request(
    body: bytes,
    *,
    extra_headers: dict[str, str] | None = None,
    path: str = "/backend-api/codex/responses",
) -> tuple[int, bytes, dict[str, str]]:
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5.0)
    headers = {
        "authorization": "Bearer synthetic-contract-token-not-a-credential",
        "content-type": "application/json",
        "connection": "close",
        **({} if extra_headers is None else extra_headers),
    }
    try:
        connection.request(
            "POST",
            path,
            body=body,
            headers=headers,
        )
        response = connection.getresponse()
        response_body = response.read()
        return (
            response.status,
            response_body,
            {key.lower(): value for key, value in response.getheaders()},
        )
    finally:
        connection.close()


def _reset_model_response_after_first_byte(
    body: bytes,
    *,
    path: str,
    extra_headers: dict[str, str],
) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5.0)
    try:
        connection.request(
            "POST",
            path,
            body=body,
            headers={
                "authorization": "Bearer synthetic-contract-token-not-a-credential",
                "content-type": "application/json",
                "connection": "keep-alive",
                **extra_headers,
            },
        )
        response = connection.getresponse()
        assert response.status == 200
        assert response.read(1)
        assert connection.sock is not None
        connection.sock.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_LINGER,
            struct.pack("ii", 1, 0),
        )
    finally:
        connection.close()


def _send_catalog_request(
    *,
    path: str = "/backend-api/codex/models?client_version=0.144.1",
    method: str = "GET",
    body: bytes | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    connection = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5.0)
    try:
        connection.request(
            method,
            path,
            body=body,
            headers={"connection": "close"},
        )
        response = connection.getresponse()
        response_body = response.read()
        return (
            response.status,
            response_body,
            {key.lower(): value for key, value in response.getheaders()},
        )
    finally:
        connection.close()


def _send_oauth_tunnel_request(authority: str) -> int:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection(
        "127.0.0.1",
        8082,
        timeout=5.0,
        context=context,
    )
    connection.set_tunnel(authority, 443)
    try:
        connection.request(
            "POST",
            "/synthetic-oauth-contract",
            body=b"grant_type=synthetic",
            headers={
                "authorization": "Bearer synthetic-oauth-contract-not-a-credential",
                "content-type": "application/x-www-form-urlencoded",
                "connection": "close",
            },
        )
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def _abruptly_reset_oauth_tunnel(authority: str) -> None:
    client = socket.create_connection(("127.0.0.1", 8082), timeout=3.0)
    try:
        client.sendall(
            (
                f"CONNECT {authority}:443 HTTP/1.1\r\n"
                f"host: {authority}:443\r\n"
                "connection: keep-alive\r\n\r\n"
            ).encode("ascii")
        )
        response = bytearray()
        while b"\r\n\r\n" not in response:
            chunk = client.recv(4096)
            if not chunk:
                raise AssertionError("OAuth tunnel closed before CONNECT response")
            response.extend(chunk)
        assert response.startswith(b"HTTP/1.1 200 Connection Established\r\n")
        client.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_LINGER,
            struct.pack("ii", 1, 0),
        )
    finally:
        client.close()


def _abruptly_reset_denied_oauth_tunnel(authority: str) -> None:
    client = socket.create_connection(("127.0.0.1", 8082), timeout=3.0)
    try:
        client.sendall(
            (
                f"CONNECT {authority}:443 HTTP/1.1\r\n"
                f"host: {authority}:443\r\n"
                "connection: keep-alive\r\n\r\n"
            ).encode("ascii")
        )
        client.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_LINGER,
            struct.pack("ii", 1, 0),
        )
    finally:
        client.close()


def _close(runtime: ProductionDeclaredGatewayRuntime, grant_id: str, *, late: bool):
    def stop(_remaining: float) -> int:
        if late:
            assert _send_revoking_model_request() == 403
        return 0

    return runtime.close_attempt(
        grant_id=grant_id,
        close_timeout_seconds=5,
        stop_agent_processes=stop,
        drain_agent_process_streams=lambda _remaining: True,
        observe_agent_process_count=lambda _remaining: 0,
        before_usage_seal=lambda _remaining: True,
    )


def _assert_exact_model_runtime_mismatch_denial(
    runtime: ProductionDeclaredGatewayRuntime,
    grant_id: str,
    *,
    expected_status: int,
) -> None:
    closed = _close(runtime, grant_id, late=False)
    evidence = closed.grant_evidence
    seal = evidence.gateway_usage_seal
    model_policy = seal.attempt_gateway_policy_evidence.model

    assert runtime.poisoned is False
    assert evidence.model_request_count == 0
    assert seal.model_provider_request_count == 0
    assert model_policy.received_request_count == 1
    assert model_policy.provider_request_count == 0
    assert model_policy.denied_request_count == 1
    assert {
        (item.category.value, item.response_status_code): item.count
        for item in model_policy.denials
    } == {("model_runtime_mismatch", expected_status): 1}
    assert seal.attempt_gateway_policy_evidence.policy_compliant is True
    assert seal.model_runtime_observation.inference_request_count == 0
    assert seal.model_runtime_observation.request_envelope_observed_count == 0
    assert seal.model_usage_event_count == 0


def test_real_sidecar_revoke_denies_late_request_and_keeps_two_attempts_isolated() -> None:
    with _running_sidecar():
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        bootstrap = runtime.close_oauth_bootstrap()
        assert bootstrap.oauth_provider_request_count == 0
        assert bootstrap.model_provider_request_count == 0

        runtime.activate_attempt(
            attempt_id="attempt-sidecar-one",
            grant_id="grant-sidecar-one",
            model_runtime=ModelRuntimeDeclaration(
                requested_model_id="gpt-5",
                resolved_model_id="gpt-5",
                model_request_parameters=(),
            ),
            attempt_gateway_policy=_attempt_policy(),
            agent_phase_timeout_seconds=30,
            control_timeout_seconds=5.0,
        )
        first = _close(runtime, "grant-sidecar-one", late=True)
        first_seal = first.grant_evidence.gateway_usage_seal
        assert first_seal.model_provider_request_count == 0
        assert first_seal.model_denied_request_count == 1
        assert first_seal.model_active_request_count_at_seal == 0
        assert first_seal.unknown_late_usage_event_count == 0

        runtime.activate_attempt(
            attempt_id="attempt-sidecar-two",
            grant_id="grant-sidecar-two",
            model_runtime=ModelRuntimeDeclaration(
                requested_model_id="gpt-5",
                resolved_model_id="gpt-5",
                model_request_parameters=(),
            ),
            attempt_gateway_policy=_attempt_policy(),
            agent_phase_timeout_seconds=30,
            control_timeout_seconds=5.0,
        )
        second = _close(runtime, "grant-sidecar-two", late=False)
        second_seal = second.grant_evidence.gateway_usage_seal
        assert second_seal.model_provider_request_count == 0
        assert second_seal.model_denied_request_count == 0
        assert second_seal.model_active_request_count_at_seal == 0
        assert second_seal.unknown_late_usage_event_count == 0


def test_claude_oauth_authority_supports_credential_free_tls_token_post(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the production sidecar contract")
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(
            upstream_port=upstream_port,
            provider=AgentProvider.CLAUDE_CODE,
        ),
    ):
        runtime = _runtime(AgentProvider.CLAUDE_CODE)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        probe_arguments = build_transport_probe_docker_arguments("a" * 64)
        completed = subprocess.run(
            (node, "-e", probe_arguments[-2], "127.0.0.1"),
            check=False,
            capture_output=True,
            text=True,
            timeout=30.0,
            env={
                **os.environ,
                "NODE_EXTRA_CA_CERTS": str(upstream.certificate_path),
            },
        )

        assert completed.returncode == 0
        assert completed.stderr == ""
        evidence = parse_transport_evidence(completed.stdout)
        bootstrap = runtime.close_oauth_bootstrap()

        assert evidence.tls_peer_verified is True
        assert evidence.token_post_status_class == "4xx"
        assert bootstrap.oauth_received_request_count == 1
        assert bootstrap.oauth_provider_request_count == 1
        assert bootstrap.oauth_denied_request_count == 0
        assert bootstrap.model_provider_request_count == 0
        assert upstream.requests == [
            {
                "method": "POST",
                "path": "/v1/oauth/token",
                "body": SYNTHETIC_REQUEST_BODY.encode(),
                "content_length": len(SYNTHETIC_REQUEST_BODY.encode()),
                "authorization": None,
                "host": "platform.claude.com",
            }
        ]


def test_real_control_plane_rejects_non_objects_duplicate_keys_and_noncanonical_json() -> None:
    with _running_sidecar():
        assert _raw_control(b"null")[0] == 400
        assert (
            _raw_control(
                b'{"coding_task_id":"task-sidecar-contract",'
                b'"command":"ready","command":"ready",'
                b'"gateway_identity_id":"gateway-sidecar-contract",'
                b'"schema_version":"agent-memory-lab.declared-gateway-control/v2"}'
            )[0]
            == 400
        )
        assert (
            _raw_control(
                b'{ "coding_task_id":"task-sidecar-contract",'
                b'"command":"ready",'
                b'"gateway_identity_id":"gateway-sidecar-contract",'
                b'"schema_version":"agent-memory-lab.declared-gateway-control/v2"}'
            )[0]
            == 400
        )

        ready = _control(
            {
                "schema_version": GATEWAY_CONTROL_SCHEMA_VERSION,
                "command": "ready",
                "coding_task_id": "task-sidecar-contract",
                "gateway_identity_id": "gateway-sidecar-contract",
            }
        )
        assert ready["raw_request_or_response_bodies_persisted"] is False


def test_codex_catalog_fallback_is_local_accounted_and_non_inference(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-codex-catalog-fallback",
            grant_id="grant-codex-catalog-fallback",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-codex-catalog-fallback",
                model_requests=1,
                model_concurrency=1,
                model_rate=1,
            ),
        )

        for _ in range(2):
            status, body, headers = _send_catalog_request()
            assert status == 404
            assert body == b""
            assert headers["content-length"] == "0"

        inference_status, _body, _headers = _send_model_request(
            _codex_request_body(input="after-local-catalog-fallback")
        )

        assert inference_status == 200
        assert len(upstream.requests) == 1
        assert upstream.requests[0]["method"] == "POST"
        assert upstream.requests[0]["path"] == "/backend-api/codex/responses"

        closed = _close(
            runtime,
            "grant-codex-catalog-fallback",
            late=False,
        )
        evidence = closed.grant_evidence
        seal = evidence.gateway_usage_seal
        model_policy = seal.attempt_gateway_policy_evidence.model
        route_counts = {
            (item.route.method.value, item.route.target): (
                item.received_request_count,
                item.provider_request_count,
                item.denied_request_count,
            )
            for item in model_policy.declared_routes
        }

        assert evidence.model_request_count == 1
        assert seal.model_provider_request_count == 1
        assert model_policy.received_request_count == 3
        assert model_policy.provider_request_count == 1
        assert model_policy.denied_request_count == 2
        assert route_counts[
            (
                "GET",
                "/backend-api/codex/models?client_version=0.144.1",
            )
        ] == (2, 0, 2)
        assert route_counts[("POST", "/backend-api/codex/responses")] == (1, 1, 0)
        assert {
            (
                item.category.value,
                None if item.declared_route is None else item.declared_route.target,
                item.response_status_code,
            ): item.count
            for item in model_policy.denials
        } == {
            (
                "local_catalog_fallback",
                "/backend-api/codex/models?client_version=0.144.1",
                404,
            ): 2
        }
        assert {item.status_code: item.count for item in model_policy.status_counts} == {
            200: 1,
            404: 2,
        }
        assert model_policy.latency.observed_request_count == 3
        assert seal.model_runtime_observation.inference_request_count == 1
        assert seal.model_runtime_observation.request_envelope_observed_count == 1
        assert seal.model_runtime_observation.local_catalog_fallback_request_count == 2
        assert (
            seal.model_runtime_observation.local_catalog_fallback_request_counts_before_inference_request
            == (2,)
        )
        assert seal.model_usage.input_tokens == 11
        assert seal.model_usage.output_tokens == 3
        assert seal.model_usage_event_count == 1


def test_model_progress_control_exposes_payload_free_lifecycle(tmp_path: Path) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-progress-contract",
            grant_id="grant-progress-contract",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-progress-contract",
                model_requests=1,
                model_concurrency=1,
                model_rate=1,
            ),
        )

        status, _body, _headers = _send_model_request(
            _codex_request_body(input="progress-contract")
        )
        assert status == 200
        progress = runtime.observe_attempt_progress(
            grant_id="grant-progress-contract",
            after_sequence_number=0,
            control_timeout_seconds=2.0,
        )

        assert tuple(item.kind for item in progress.events) == (
            GatewayProgressKind.MODEL_REQUEST_ADMITTED,
            GatewayProgressKind.MODEL_RESPONSE_STARTED,
            GatewayProgressKind.MODEL_RESPONSE_ACTIVITY,
            GatewayProgressKind.MODEL_RESPONSE_COMPLETED,
        )
        assert tuple(item.request_sequence_number for item in progress.events) == (
            1,
            1,
            1,
            1,
        )
        assert progress.model_active_request_count == 0


@pytest.mark.parametrize("event_type", ["response.failed", "response.incomplete", "error"])
def test_codex_failed_sse_is_not_completed_when_http_200_ends_normally(
    tmp_path: Path, event_type: str,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        if event_type == "error":
            upstream.codex_response_event_type = "response.created"
            upstream.codex_response_data_override = (
                _canonical_json({"type": "response.created", "response": {"model": "gpt-5"}}).encode()
                + b"\n\nevent: error\ndata: "
                + _canonical_json({"type": "error", "code": "synthetic_unknown_code",
                                   "message": "synthetic private detail"}).encode()
            )
        else:
            upstream.codex_response_event_type = event_type
            upstream.codex_response_data_override = _canonical_json({
                "type": event_type,
                "response": {"model": "gpt-5", "status": event_type.split(".")[1], "error": {
                    "code": "synthetic_unknown_code", "message": "synthetic private detail",
                }},
            }).encode()
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-codex-failed-sse",
            grant_id="grant-codex-failed-sse",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-codex-failed-sse",
                model_requests=1, model_concurrency=1, model_rate=1,
            ),
        )
        assert _send_model_request(_codex_request_body())[0] == 200
        progress = runtime.observe_attempt_progress(
            grant_id="grant-codex-failed-sse", after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        kinds = tuple(event.kind for event in progress.events)
        assert kinds[-1] is GatewayProgressKind.MODEL_RESPONSE_FAILED_PROVIDER_STREAM
        assert GatewayProgressKind.MODEL_RESPONSE_COMPLETED not in kinds
        assert tuple(event.request_sequence_number for event in progress.events) == (1, 1, 1, 1)
        assert progress.model_active_request_count == 0
        assert "synthetic_unknown_code" not in repr(progress)
        assert "synthetic private detail" not in repr(progress)


def test_codex_model_identity_then_eof_needs_a_completed_terminal_event(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_event_type = "response.created"
        upstream.codex_response_data_override = _canonical_json({
            "type": "response.created", "response": {"model": "gpt-5"},
        }).encode()
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-codex-missing-terminal",
            grant_id="grant-codex-missing-terminal",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-codex-missing-terminal",
                model_requests=1, model_concurrency=1, model_rate=1,
            ),
        )
        assert _send_model_request(_codex_request_body())[0] == 200
        progress = runtime.observe_attempt_progress(
            grant_id="grant-codex-missing-terminal", after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        kinds = tuple(event.kind for event in progress.events)
        assert kinds[-1] is GatewayProgressKind.MODEL_RESPONSE_FAILED_CONTRACT_INCOMPLETE
        assert GatewayProgressKind.MODEL_RESPONSE_COMPLETED not in kinds
        assert tuple(event.request_sequence_number for event in progress.events) == (1, 1, 1, 1)


def test_model_progress_cursor_reclaims_acknowledged_events(tmp_path: Path) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-progress-cursor-contract",
            grant_id="grant-progress-cursor-contract",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-progress-cursor-contract",
                model_requests=70,
                model_concurrency=1,
                model_rate=70,
            ),
        )

        cursor = 0
        observed = 0
        for index in range(70):
            assert _send_model_request(
                _codex_request_body(input=f"progress-cursor-{index}")
            )[0] == 200
            progress = runtime.observe_attempt_progress(
                grant_id="grant-progress-cursor-contract",
                after_sequence_number=cursor,
                control_timeout_seconds=2.0,
            )
            observed += len(progress.events)
            cursor = progress.latest_sequence_number

        assert observed == 280
        assert cursor == 280


def test_model_progress_retains_a_policy_valid_burst_until_cursor_pagination(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-progress-burst-contract",
            grant_id="grant-progress-burst-contract",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-progress-burst-contract",
                model_requests=100,
                model_concurrency=1,
                model_rate=100,
            ),
        )

        for index in range(100):
            assert _send_model_request(
                _codex_request_body(input=f"progress-burst-{index}")
            )[0] == 200

        cursor = 0
        observed = 0
        page_sizes: list[int] = []
        while True:
            progress = runtime.observe_attempt_progress(
                grant_id="grant-progress-burst-contract",
                after_sequence_number=cursor,
                control_timeout_seconds=2.0,
            )
            observed += len(progress.events)
            page_sizes.append(len(progress.events))
            if progress.events:
                cursor = progress.events[-1].sequence_number
            if cursor >= progress.latest_sequence_number:
                break

        assert observed == 400
        assert cursor == 400
        assert page_sizes == [256, 144]


def test_attempt_activation_rejects_policy_that_can_overflow_progress_history(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()

        with pytest.raises(GatewayAttemptActivationPoisoned):
            _activate(
                runtime,
                attempt_id="attempt-progress-capacity-contract",
                grant_id="grant-progress-capacity-contract",
                policy=_attempt_policy_with_limits(
                    policy_id="attempt-progress-capacity-contract",
                    model_requests=1000,
                    model_concurrency=100,
                    model_rate=1000,
                ),
            )


def test_attempt_activation_accepts_exact_formal_progress_capacity(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()

        _activate(
            runtime,
            attempt_id="attempt-progress-formal-capacity-contract",
            grant_id="grant-progress-formal-capacity-contract",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-progress-formal-capacity-contract",
                model_requests=100,
                model_concurrency=4,
                model_rate=100,
            ),
            agent_phase_timeout_seconds=7200,
        )

        progress = runtime.observe_attempt_progress(
            grant_id="grant-progress-formal-capacity-contract",
            after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        assert progress.history_complete is True
        assert progress.latest_sequence_number == 0


def test_codex_catalog_fallback_observation_binds_request_arrival_order(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-codex-catalog-order",
            grant_id="grant-codex-catalog-order",
            policy=_attempt_policy(),
        )

        assert _send_catalog_request()[0] == 404
        assert _send_model_request(_codex_request_body())[0] == 200
        assert _send_catalog_request()[0] == 404

        observation = _close(
            runtime,
            "grant-codex-catalog-order",
            late=False,
        ).grant_evidence.model_runtime_observation
        assert observation.local_catalog_fallback_request_count == 2
        assert observation.local_catalog_fallback_request_counts_before_inference_request == (1,)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    (
        pytest.param(
            "GET",
            "/backend-api/codex/models",
            None,
            id="missing-query",
        ),
        pytest.param(
            "GET",
            "/backend-api/codex/models?client_version=0.144.1&extra=1",
            None,
            id="extra-query",
        ),
        pytest.param(
            "GET",
            ("/backend-api/codex/models?client_version=0.144.1" "&client_version=0.144.1"),
            None,
            id="duplicate-query",
        ),
        pytest.param(
            "GET",
            "/backend-api/codex/models?client_version=0.144.0",
            None,
            id="wrong-query-value",
        ),
        pytest.param(
            "GET",
            "/backend-api/codex/model?client_version=0.144.1",
            None,
            id="wrong-path",
        ),
        pytest.param(
            "POST",
            "/backend-api/codex/models?client_version=0.144.1",
            None,
            id="wrong-method",
        ),
        pytest.param(
            "GET",
            "/backend-api/codex/models?client_version=0.144.1",
            b"not-empty",
            id="request-body",
        ),
    ),
)
def test_codex_catalog_fallback_rejects_every_nonexact_request_without_forwarding(
    tmp_path: Path,
    method: str,
    path: str,
    body: bytes | None,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-codex-catalog-nonexact",
            grant_id="grant-codex-catalog-nonexact",
            policy=_attempt_policy(),
        )

        status, response_body, _headers = _send_catalog_request(
            method=method,
            path=path,
            body=body,
        )

        assert status == 404
        assert response_body == b""
        assert upstream.requests == []
        closed = _close(
            runtime,
            "grant-codex-catalog-nonexact",
            late=False,
        )
        evidence = closed.grant_evidence
        seal = evidence.gateway_usage_seal
        model_policy = seal.attempt_gateway_policy_evidence.model
        assert evidence.model_request_count == 0
        assert seal.model_provider_request_count == 0
        assert model_policy.received_request_count == 1
        assert model_policy.provider_request_count == 0
        assert model_policy.denied_request_count == 1
        assert seal.model_runtime_observation.inference_request_count == 0
        assert seal.model_runtime_observation.request_envelope_observed_count == 0
        assert seal.model_usage_event_count == 0


def test_codex_catalog_fallback_is_rejected_after_revoke_begins() -> None:
    with _running_sidecar():
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-codex-catalog-revoking",
            grant_id="grant-codex-catalog-revoking",
            policy=_attempt_policy(),
        )

        def stop_after_revoke(_remaining: float) -> int:
            status, body, _headers = _send_catalog_request()
            assert status == 403
            assert body == b""
            return 0

        closed = runtime.close_attempt(
            grant_id="grant-codex-catalog-revoking",
            close_timeout_seconds=5,
            stop_agent_processes=stop_after_revoke,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )

        evidence = closed.grant_evidence
        seal = evidence.gateway_usage_seal
        model_policy = seal.attempt_gateway_policy_evidence.model
        assert evidence.gateway_revocation_started.model_active_request_count_at_revoke == 0
        assert evidence.model_request_count == 0
        assert seal.model_provider_request_count == 0
        assert model_policy.received_request_count == 1
        assert model_policy.provider_request_count == 0
        assert model_policy.denied_request_count == 1
        assert seal.model_runtime_observation.inference_request_count == 0


@pytest.mark.parametrize(
    ("request_body", "expected_status"),
    (
        pytest.param(b'{"model":', 400, id="malformed-json"),
        pytest.param(
            _canonical_json(
                {
                    "model": "wrong-model",
                    "reasoning": {"effort": "high"},
                }
            ).encode(),
            400,
            id="wrong-model",
        ),
        pytest.param(
            _canonical_json(
                {
                    "model": "gpt-5",
                    "reasoning": {"effort": "low"},
                }
            ).encode(),
            400,
            id="wrong-declared-parameter",
        ),
        pytest.param(
            b" " * (1024 * 1024 + 1),
            413,
            id="observation-bound-exceeded",
        ),
    ),
)
def test_model_envelope_mismatch_is_denied_before_provider_write_and_seals_exact_usage(
    tmp_path: Path,
    request_body: bytes,
    expected_status: int,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-envelope-mismatch",
            grant_id="grant-envelope-mismatch",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(request_body)

        assert status == expected_status
        assert upstream.requests == []
        _assert_exact_model_runtime_mismatch_denial(
            runtime,
            "grant-envelope-mismatch",
            expected_status=expected_status,
        )


@pytest.mark.parametrize(
    ("provider", "request_body"),
    (
        *(
            pytest.param(
                AgentProvider.CLAUDE_CODE,
                _claude_request_body(**values),
                id=f"claude-{case_id}",
            )
            for case_id, values in (
                ("max-output-tokens", {"max_output_tokens": 1024}),
                ("wrong-max-tokens", {"max_tokens": 2048}),
                ("parallel-tool-calls", {"parallel_tool_calls": False}),
                ("reasoning-effort", {"reasoning_effort": "high"}),
                ("reasoning-summary", {"reasoning_summary": "concise"}),
                ("seed", {"seed": 7}),
                ("service-tier", {"service_tier": "auto"}),
                ("wrong-temperature", {"temperature": 0.5}),
                (
                    "thinking-budget",
                    {"thinking": {"type": "enabled", "budget_tokens": 1024}},
                ),
                ("top-k", {"top_k": 4}),
                ("top-p", {"top_p": 0.9}),
                ("verbosity", {"verbosity": "low"}),
            )
        ),
        *(
            pytest.param(
                AgentProvider.CODEX,
                _codex_request_body(**values),
                id=f"codex-{case_id}",
            )
            for case_id, values in (
                ("max-output-tokens", {"max_output_tokens": 1024}),
                ("max-tokens", {"max_tokens": 1024}),
                ("parallel-tool-calls", {"parallel_tool_calls": True}),
                (
                    "reasoning-summary",
                    {"reasoning": {"effort": "high", "summary": "concise"}},
                ),
                ("seed", {"seed": 7}),
                ("service-tier", {"service_tier": "priority"}),
                ("temperature", {"temperature": 0.0}),
                (
                    "thinking-budget",
                    {"thinking": {"budget_tokens": 1024}},
                ),
                ("top-k", {"top_k": 4}),
                ("top-p", {"top_p": 0.9}),
                ("text-verbosity", {"text": {"verbosity": "high"}}),
            )
        ),
    ),
)
def test_undeclared_known_inference_knobs_fail_before_provider_forward(
    tmp_path: Path,
    provider: AgentProvider,
    request_body: bytes,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-undeclared-runtime-knob",
            grant_id="grant-undeclared-runtime-knob",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-undeclared-runtime-knob",
                provider=provider,
            ),
            provider=provider,
        )

        status, _body, _headers = _send_model_request(
            request_body,
            path=(
                "/v1/messages"
                if provider is AgentProvider.CLAUDE_CODE
                else "/backend-api/codex/responses"
            ),
        )

        assert status == 400
        assert upstream.requests == []
        _assert_exact_model_runtime_mismatch_denial(
            runtime,
            "grant-undeclared-runtime-knob",
            expected_status=400,
        )


@pytest.mark.parametrize(
    ("provider", "model_runtime", "request_body"),
    (
        pytest.param(
            AgentProvider.CLAUDE_CODE,
            ModelRuntimeDeclaration(
                requested_model_id="claude-sonnet-4-5",
                resolved_model_id="claude-sonnet-4-5-20250929",
                model_request_parameters=(
                    ModelRequestParameter("max_tokens", 32000),
                    ModelRequestParameter("thinking_budget_tokens", 31999),
                ),
            ),
            _canonical_json(
                {
                    "model": "claude-sonnet-4-5",
                    "max_tokens": 32000,
                    "thinking": {
                        "type": "enabled",
                        "budget_tokens": 31999,
                    },
                    "messages": [{"role": "user", "content": "safe input"}],
                    "tools": [],
                }
            ).encode(),
            id="claude-frozen-runtime",
        ),
        pytest.param(
            AgentProvider.CODEX,
            ModelRuntimeDeclaration(
                requested_model_id="gpt-5.6-sol",
                resolved_model_id="gpt-5.6-sol",
                model_request_parameters=(
                    ModelRequestParameter("parallel_tool_calls", False),
                    ModelRequestParameter("reasoning_effort", "high"),
                    ModelRequestParameter("verbosity", "low"),
                ),
            ),
            _canonical_json(
                {
                    "model": "gpt-5.6-sol",
                    "parallel_tool_calls": False,
                    "reasoning": {"effort": "high"},
                    "text": {"verbosity": "low"},
                    "input": "safe input",
                    "tools": [],
                }
            ).encode(),
            id="codex-frozen-runtime",
        ),
    ),
)
def test_frozen_runtime_knobs_match_without_rejecting_prompt_or_tool_fields(
    tmp_path: Path,
    provider: AgentProvider,
    model_runtime: ModelRuntimeDeclaration,
    request_body: bytes,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        if provider is AgentProvider.CODEX:
            upstream.codex_response_model = model_runtime.resolved_model_id
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-frozen-runtime",
            grant_id="grant-frozen-runtime",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-frozen-runtime",
                provider=provider,
            ),
            provider=provider,
            model_runtime=model_runtime,
        )

        status, _body, _headers = _send_model_request(
            request_body,
            path=(
                "/v1/messages"
                if provider is AgentProvider.CLAUDE_CODE
                else "/backend-api/codex/responses"
            ),
        )

        assert status == 200
        assert len(upstream.requests) == 1
        closed = _close(runtime, "grant-frozen-runtime", late=False)
        observation = closed.grant_evidence.model_runtime_observation
        assert observation.model_runtime == model_runtime
        assert observation.inference_parameter_capture_complete is True


def test_validated_model_request_is_semantically_normalized_before_forwarding(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CODEX
    model_runtime = ModelRuntimeDeclaration(
        requested_model_id="gpt-5",
        resolved_model_id="gpt-5",
        model_request_parameters=(ModelRequestParameter("reasoning_effort", "high"),),
    )
    original_body = (
        b'{  "model": "not-the-declared-model", '
        b'"model": "gpt-5", "reasoning": { "effort": "high" }, '
        b'"input": "safe input" }\n'
    )
    normalized_body = json.dumps(
        json.loads(original_body),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert len(original_body) != len(normalized_body)
    assert original_body.count(b'"model"') == 2
    assert normalized_body.count('"model"') == 1

    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-normalized-forwarding",
            grant_id="grant-normalized-forwarding",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-normalized-forwarding",
                provider=provider,
            ),
            provider=provider,
            model_runtime=model_runtime,
        )

        status, _body, _headers = _send_model_request(original_body)

        assert status == 200
        assert len(upstream.requests) == 1
        forwarded_body = upstream.requests[0]["body"]
        assert forwarded_body == normalized_body.encode()
        assert upstream.requests[0]["content_length"] == len(forwarded_body)
        assert json.loads(forwarded_body) == json.loads(original_body)
        assert forwarded_body.count(b'"model"') == 1
        closed = _close(runtime, "grant-normalized-forwarding", late=False)
        observation = closed.grant_evidence.model_runtime_observation
        assert observation.model_runtime == model_runtime
        assert observation.inference_request_count == 1
        assert observation.inference_parameter_capture_complete is True
        assert not hasattr(observation, "raw_request_body")


@pytest.mark.parametrize(
    "thinking",
    (
        {"budget_tokens": 31999},
        {"type": "disabled", "budget_tokens": 31999},
        {"type": "enabled", "budget_tokens": 31999, "extra": "forbidden"},
    ),
    ids=("missing-type", "wrong-type", "extra-key"),
)
def test_claude_thinking_budget_requires_the_enabled_companion(
    tmp_path: Path,
    thinking: dict[str, object],
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    model_runtime = ModelRuntimeDeclaration(
        requested_model_id="claude-sonnet-4-5",
        resolved_model_id="claude-sonnet-4-5-20250929",
        model_request_parameters=(
            ModelRequestParameter("max_tokens", 32000),
            ModelRequestParameter("thinking_budget_tokens", 31999),
        ),
    )
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-thinking-type",
            grant_id="grant-thinking-type",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-thinking-type",
                provider=provider,
            ),
            provider=provider,
            model_runtime=model_runtime,
        )

        status, _body, _headers = _send_model_request(
            _canonical_json(
                {
                    "model": "claude-sonnet-4-5",
                    "max_tokens": 32000,
                    "thinking": thinking,
                    "messages": [],
                }
            ).encode(),
            path="/v1/messages",
        )

        assert status == 400
        assert upstream.requests == []
        _assert_exact_model_runtime_mismatch_denial(
            runtime,
            "grant-thinking-type",
            expected_status=400,
        )


@pytest.mark.parametrize(
    "provider",
    (AgentProvider.CODEX, AgentProvider.CLAUDE_CODE),
)
def test_wrong_provider_response_model_poisons_the_terminal_usage_seal(
    tmp_path: Path,
    provider: AgentProvider,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        if provider is AgentProvider.CLAUDE_CODE:
            upstream.claude_response_model = "claude-response-model-drift"
            request_body = _claude_request_body()
            path = "/v1/messages"
        else:
            upstream.codex_response_model = "codex-response-model-drift"
            request_body = _codex_request_body()
            path = "/backend-api/codex/responses"
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-response-model-drift",
            grant_id="grant-response-model-drift",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-response-model-drift",
                provider=provider,
            ),
            provider=provider,
        )

        status, _body, _headers = _send_model_request(
            request_body,
            path=path,
        )

        assert status == 200
        assert len(upstream.requests) == 1
        with pytest.raises(
            AgentPhaseCloseOperationFailed,
            match="usage_sealed",
        ) as raised:
            _close(runtime, "grant-response-model-drift", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_MODEL_IDENTITY_INEXACT
        )
        assert runtime.poisoned is True


def test_claude_provider_error_without_response_model_still_seals_exact_usage(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-provider-error",
            grant_id="grant-claude-provider-error",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-provider-error",
                provider=provider,
            ),
            provider=provider,
        )

        status, body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={
                "x-aml-synthetic-status": "429",
                "x-aml-synthetic-error-body": "malformed-sse",
            },
        )

        assert status == 429
        assert body == b"data: temporarily overloaded\n\n"
        assert len(upstream.requests) == 1
        progress = runtime.observe_attempt_progress(
            grant_id="grant-claude-provider-error",
            after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        assert progress.events[-1].kind is GatewayProgressKind.MODEL_RESPONSE_FAILED_RATE_LIMITED
        closed = _close(runtime, "grant-claude-provider-error", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        observation = seal.model_runtime_observation
        assert seal.model_provider_request_count == 1
        assert observation.inference_request_count == 1
        assert observation.request_envelope_observed_count == 1
        assert observation.response_model_observed_count == 0
        assert observation.resolution_source.value == "not_observed"
        assert observation.requested_model_observed_at_gateway is True
        assert observation.resolved_model_observed_at_gateway is False
        assert observation.inference_parameter_capture_complete is True
        assert seal.attempt_gateway_policy_evidence.model.status_counts[0].status_code == 429


def test_claude_2xx_stream_error_without_message_start_still_seals_exact_usage(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-stream-error",
            grant_id="grant-claude-stream-error",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-stream-error",
                provider=provider,
            ),
            provider=provider,
        )

        status, body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={"x-aml-synthetic-stream-error": "overloaded"},
        )

        assert status == 200
        assert b'"type":"error"' in body
        assert len(upstream.requests) == 1
        progress = runtime.observe_attempt_progress(
            grant_id="grant-claude-stream-error",
            after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        assert (
            progress.events[-1].kind
            is GatewayProgressKind.MODEL_RESPONSE_FAILED_PROVIDER_STREAM
        )
        closed = _close(runtime, "grant-claude-stream-error", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        observation = seal.model_runtime_observation
        assert seal.model_provider_request_count == 1
        assert observation.inference_request_count == 1
        assert observation.request_envelope_observed_count == 1
        assert observation.response_model_observed_count == 0
        assert observation.resolution_source.value == "not_observed"
        assert observation.requested_model_observed_at_gateway is True
        assert observation.resolved_model_observed_at_gateway is False
        assert observation.inference_parameter_capture_complete is True
        assert seal.attempt_gateway_policy_evidence.model.status_counts[0].status_code == 200


def test_claude_2xx_stream_error_followed_by_message_start_poisons_usage_seal(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-conflicting-stream-error",
            grant_id="grant-claude-conflicting-stream-error",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-conflicting-stream-error",
                provider=provider,
            ),
            provider=provider,
        )

        status, body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={
                "x-aml-synthetic-stream-error": "overloaded-then-message-start"
            },
        )

        assert status == 200
        assert b'"type":"error"' in body
        assert b'"type":"message_start"' in body
        assert len(upstream.requests) == 1
        with pytest.raises(
            AgentPhaseCloseOperationFailed, match="usage_sealed"
        ) as raised:
            _close(runtime, "grant-claude-conflicting-stream-error", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_EVENT_AFTER_ERROR_INEXACT
        )
        assert runtime.poisoned is True


def test_claude_malformed_stream_error_reports_exact_safe_close_reason(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-malformed-stream-error",
            grant_id="grant-claude-malformed-stream-error",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-malformed-stream-error",
                provider=provider,
            ),
            provider=provider,
        )

        status, _body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={
                "x-aml-synthetic-stream-error": "malformed-error-envelope"
            },
        )

        assert status == 200
        assert len(upstream.requests) == 1
        with pytest.raises(
            AgentPhaseCloseOperationFailed, match="usage_sealed"
        ) as raised:
            _close(runtime, "grant-claude-malformed-stream-error", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_ERROR_ENVELOPE_INEXACT
        )
        assert runtime.poisoned is True


def test_claude_2xx_without_response_model_reports_existing_exact_safe_close_reason(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-response-count-inexact",
            grant_id="grant-claude-response-count-inexact",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-response-count-inexact",
                provider=provider,
            ),
            provider=provider,
        )

        status, _body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={
                "x-aml-synthetic-stream-error": "successful-without-message-start"
            },
        )

        assert status == 200
        assert len(upstream.requests) == 1
        progress = runtime.observe_attempt_progress(
            grant_id="grant-claude-response-count-inexact",
            after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        assert (
            GatewayProgressKind.MODEL_RESPONSE_CONTRACT_INCOMPLETE_UNRECOGNIZED
            in {event.kind for event in progress.events}
        )
        with pytest.raises(AgentPhaseCloseOperationFailed, match="usage_sealed") as raised:
            _close(runtime, "grant-claude-response-count-inexact", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_MODEL_MISSING
        )


def test_claude_empty_2xx_response_has_payload_free_contract_subtype(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        upstream.claude_response_body_override = b""
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-empty-response",
            grant_id="grant-claude-empty-response",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-empty-response",
                provider=provider,
            ),
            provider=provider,
        )

        status, body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
        )

        assert status == 200
        assert body == b""
        progress = runtime.observe_attempt_progress(
            grant_id="grant-claude-empty-response",
            after_sequence_number=0,
            control_timeout_seconds=2.0,
        )
        assert (
            GatewayProgressKind.MODEL_RESPONSE_CONTRACT_INCOMPLETE_EMPTY
            in {event.kind for event in progress.events}
        )
        with pytest.raises(AgentPhaseCloseOperationFailed) as raised:
            _close(runtime, "grant-claude-empty-response", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_MODEL_MISSING
        )


@pytest.mark.parametrize(
    ("mode", "expected_reason"),
    (
        (
            "duplicate",
            AgentPhaseCloseFailureReason.RESPONSE_MESSAGE_START_DUPLICATE,
        ),
        (
            "malformed-envelope",
            AgentPhaseCloseFailureReason.RESPONSE_MESSAGE_START_ENVELOPE_INEXACT,
        ),
    ),
)
def test_claude_message_start_failures_report_exact_safe_close_reason(
    tmp_path: Path,
    mode: str,
    expected_reason: AgentPhaseCloseFailureReason,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        message_start = _canonical_json(
            {
                "type": "message_start",
                "message": (
                    None
                    if mode == "malformed-envelope"
                    else {
                        "model": upstream.claude_response_model,
                        "usage": {"input_tokens": 1, "output_tokens": 0},
                    }
                ),
            }
        ).encode("utf-8")
        event = b"event: message_start\n" + b"data: " + message_start + b"\n\n"
        upstream.claude_response_body_override = (
            event + event if mode == "duplicate" else event
        )
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id=f"attempt-claude-message-start-{mode}",
            grant_id=f"grant-claude-message-start-{mode}",
            policy=_attempt_policy_with_limits(
                policy_id=f"attempt-claude-message-start-{mode}",
                provider=provider,
            ),
            provider=provider,
        )

        status, _body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
        )

        assert status == 200
        assert len(upstream.requests) == 1
        with pytest.raises(
            AgentPhaseCloseOperationFailed, match="usage_sealed"
        ) as raised:
            _close(runtime, f"grant-claude-message-start-{mode}", late=False)
        assert raised.value.partial_evidence.failure_reason is expected_reason
        assert runtime.poisoned is True


def test_response_model_observation_forces_identity_encoding_upstream(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        upstream.compress_model_response_when_accepted = True
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-response-identity-encoding",
            grant_id="grant-response-identity-encoding",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-response-identity-encoding",
                provider=provider,
            ),
            provider=provider,
        )

        status, _body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={"accept-encoding": "gzip, deflate, br"},
        )

        assert status == 200
        assert upstream.model_accept_encodings == ["identity"]
        closed = _close(
            runtime,
            "grant-response-identity-encoding",
            late=False,
        )
        assert (
            closed.grant_evidence.model_runtime_observation.response_model_observed_count
            == 1
        )


def test_claude_revocation_after_message_start_retains_provider_status_and_seals(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-cancel-after-identity",
            grant_id="grant-claude-cancel-after-identity",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-cancel-after-identity",
                provider=provider,
            ),
            provider=provider,
        )

        with ThreadPoolExecutor(max_workers=1) as executor:
            request = executor.submit(
                _send_model_request,
                _claude_request_body(),
                path="/v1/messages",
                extra_headers={"x-aml-synthetic-pause-after-message-start": "1"},
            )
            assert upstream.partial_response_started.wait(timeout=3.0)
            progress_deadline = time.monotonic() + 3.0
            while True:
                progress = runtime.observe_attempt_progress(
                    grant_id="grant-claude-cancel-after-identity",
                    after_sequence_number=0,
                    control_timeout_seconds=1.0,
                )
                if GatewayProgressKind.MODEL_RESPONSE_ACTIVITY in {
                    event.kind for event in progress.events
                }:
                    break
                if time.monotonic() >= progress_deadline:
                    raise AssertionError("sidecar did not observe the partial Claude response")

            def stop_after_revoke(_remaining: float) -> int:
                upstream.release_partial_response.set()
                return 0

            closed = runtime.close_attempt(
                grant_id="grant-claude-cancel-after-identity",
                close_timeout_seconds=5,
                stop_agent_processes=stop_after_revoke,
                drain_agent_process_streams=lambda _remaining: True,
                observe_agent_process_count=lambda _remaining: 0,
                before_usage_seal=lambda _remaining: True,
            )
            with suppress(OSError, http.client.HTTPException):
                request.result(timeout=3.0)

        seal = closed.grant_evidence.gateway_usage_seal
        assert closed.grant_evidence.gateway_cancellation.model_cancelled_inflight_request_count == 1
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert {
            item.status_code: item.count
            for item in seal.attempt_gateway_policy_evidence.model.status_counts
        } == {200: 1}


def test_claude_revocation_before_message_start_remains_fail_closed(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-cancel-before-identity",
            grant_id="grant-claude-cancel-before-identity",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-cancel-before-identity",
                provider=provider,
            ),
            provider=provider,
        )

        with ThreadPoolExecutor(max_workers=1) as executor:
            request = executor.submit(
                _send_model_request,
                _claude_request_body(),
                path="/v1/messages",
                extra_headers={"x-aml-synthetic-pause-before-body": "1"},
            )
            assert upstream.response_headers_started.wait(timeout=3.0)

            def stop_after_revoke(_remaining: float) -> int:
                upstream.release_response_body.set()
                return 0

            with pytest.raises(AgentPhaseCloseOperationFailed) as raised:
                runtime.close_attempt(
                    grant_id="grant-claude-cancel-before-identity",
                    close_timeout_seconds=5,
                    stop_agent_processes=stop_after_revoke,
                    drain_agent_process_streams=lambda _remaining: True,
                    observe_agent_process_count=lambda _remaining: 0,
                    before_usage_seal=lambda _remaining: True,
                )
            with suppress(OSError, http.client.HTTPException):
                request.result(timeout=3.0)

        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.MODEL_OBSERVATION_CLAUDE_RESPONSE_COUNT_INEXACT
        )


def test_codex_large_completed_event_still_seals_exact_usage(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_padding_bytes = 128 * 1024
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-large-completed-event",
            grant_id="grant-large-completed-event",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        closed = _close(runtime, "grant-large-completed-event", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert seal.model_usage.input_tokens == 11
        assert seal.model_usage.output_tokens == 3
        assert seal.model_usage.cache_read_input_tokens == 2


def test_codex_terminal_event_survives_incomplete_http_stream_close(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_abort_after_terminal_event = True
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-terminal-before-transport-close",
            grant_id="grant-terminal-before-transport-close",
            policy=_attempt_policy(),
        )

        status, body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        assert b'"type":"response.completed"' in body
        closed = _close(
            runtime,
            "grant-terminal-before-transport-close",
            late=False,
        )
        seal = closed.grant_evidence.gateway_usage_seal
        assert runtime.poisoned is False
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert seal.model_usage.input_tokens == 11
        assert seal.model_usage.output_tokens == 3
        assert seal.model_usage.cache_read_input_tokens == 2


def test_claude_terminal_event_survives_incomplete_http_stream_close(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        upstream.claude_abort_after_terminal_event = True
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-claude-terminal-before-transport-close",
            grant_id="grant-claude-terminal-before-transport-close",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-claude-terminal-before-transport-close",
                provider=provider,
            ),
            provider=provider,
        )

        status, body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
        )

        assert status == 200
        assert b'"type":"message_stop"' in body
        closed = _close(
            runtime,
            "grant-claude-terminal-before-transport-close",
            late=False,
        )
        seal = closed.grant_evidence.gateway_usage_seal
        assert runtime.poisoned is False
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert seal.model_usage.input_tokens == 7
        assert seal.model_usage.output_tokens == 4
        assert seal.model_usage.cache_read_input_tokens == 2
        assert seal.model_usage.cache_creation_input_tokens == 1


@pytest.mark.parametrize(
    "response_payload",
    (
        {
            "type": "response.in_progress",
            "response": {
                "model": "gpt-5",
                "status": "in_progress",
                "usage": {
                    "input_tokens": 11,
                    "output_tokens": 3,
                    "input_tokens_details": {"cached_tokens": 2},
                },
            },
        },
        {
            "type": "response.completed",
            "response": {"model": "gpt-5", "status": "completed"},
        },
    ),
)
def test_codex_incomplete_stream_without_exact_terminal_evidence_fails_closed(
    tmp_path: Path,
    response_payload: dict[str, object],
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_abort_after_terminal_event = True
        upstream.codex_response_data_override = _canonical_json(response_payload).encode(
            "utf-8"
        )
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-nonterminal-transport-close",
            grant_id="grant-nonterminal-transport-close",
            policy=_attempt_policy(),
        )

        with pytest.raises(http.client.IncompleteRead):
            _send_model_request(_codex_request_body())

        progress = runtime.observe_attempt_progress(
            grant_id="grant-nonterminal-transport-close",
            after_sequence_number=0,
            control_timeout_seconds=1.0,
        )
        assert (
            GatewayProgressKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET
            in {event.kind for event in progress.events}
        )
        assert progress.events[-1].kind.value == (
            "model_response_failed_stream_incomplete_provider_error"
        )

        with pytest.raises(AgentPhaseCloseOperationFailed) as raised:
            _close(runtime, "grant-nonterminal-transport-close", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_STREAM_INCOMPLETE
        )
        assert runtime.poisoned is True


def test_agent_response_close_drains_provider_to_exact_terminal_evidence(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port, provider=provider),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-agent-response-close",
            grant_id="grant-agent-response-close",
            policy=_attempt_policy_with_limits(
                policy_id="attempt-agent-response-close",
                provider=provider,
            ),
            provider=provider,
        )

        _reset_model_response_after_first_byte(
            _claude_request_body(),
            path="/v1/messages",
            extra_headers={"x-aml-synthetic-pause-after-message-start": "1"},
        )
        assert upstream.partial_response_started.wait(timeout=3.0)
        upstream.release_partial_response.set()

        progress_deadline = time.monotonic() + 3.0
        while True:
            progress = runtime.observe_attempt_progress(
                grant_id="grant-agent-response-close",
                after_sequence_number=0,
                control_timeout_seconds=1.0,
            )
            terminal = [
                event
                for event in progress.events
                if event.kind
                in {
                    GatewayProgressKind.MODEL_RESPONSE_COMPLETED,
                    GatewayProgressKind.MODEL_RESPONSE_FAILED_STREAM_INCOMPLETE_AGENT_CLOSED,
                }
            ]
            if terminal:
                break
            if time.monotonic() >= progress_deadline:
                raise AssertionError("sidecar did not publish terminal stream evidence")
            time.sleep(0.01)

        assert terminal[-1].kind is GatewayProgressKind.MODEL_RESPONSE_COMPLETED
        closed = _close(runtime, "grant-agent-response-close", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        assert runtime.poisoned is False
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert seal.model_usage.input_tokens == 7
        assert seal.model_usage.output_tokens == 4


def test_codex_completed_event_over_one_mib_still_seals_exact_usage(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_padding_bytes = 1024 * 1024
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-completed-event-over-bound",
            grant_id="grant-completed-event-over-bound",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        closed = _close(runtime, "grant-completed-event-over-bound", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert seal.model_usage.input_tokens == 11
        assert seal.model_usage.output_tokens == 3
        assert seal.model_usage.cache_read_input_tokens == 2


def test_codex_completed_event_over_four_mib_still_seals_exact_usage(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_padding_bytes = 8 * 1024 * 1024
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-completed-event-over-four-mib",
            grant_id="grant-completed-event-over-four-mib",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        closed = _close(runtime, "grant-completed-event-over-four-mib", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        assert seal.model_runtime_observation.response_model_observed_count == 1
        assert seal.model_usage.input_tokens == 11
        assert seal.model_usage.output_tokens == 3
        assert seal.model_usage.cache_read_input_tokens == 2


def test_codex_streaming_observer_rejects_malformed_completed_event(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_padding_bytes = 8 * 1024 * 1024
        upstream.codex_response_trailing_bytes = b"{}"
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-malformed-streamed-completed-event",
            grant_id="grant-malformed-streamed-completed-event",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        with pytest.raises(AgentPhaseCloseOperationFailed) as raised:
            _close(runtime, "grant-malformed-streamed-completed-event", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is AgentPhaseCloseFailureReason.RESPONSE_EVENT_JSON_MALFORMED
        )


def test_codex_streaming_observer_does_not_collapse_nul_delimited_json_paths(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_data_override = _canonical_json(
            {
                "type": "response.completed",
                "response": {},
                "response\x00model": "gpt-5",
                "response\x00usage": {},
                "response\x00usage\x00input_tokens": 999,
            }
        ).encode("utf-8")
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-nul-path-collision",
            grant_id="grant-nul-path-collision",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        closed = _close(runtime, "grant-nul-path-collision", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        assert seal.model_runtime_observation.response_model_observed_count == 0
        assert seal.model_usage.input_tokens == 0


@pytest.mark.parametrize(
    ("invalid_data", "expected_reason"),
    [
        (
            (
                b'{"response":{"model":"gpt-5","status":"completed",'
                b'"usage":{"input_tokens":11,"output_tokens":3}},'
                b'"type":\xc2\xa0"response.completed"}'
            ),
            AgentPhaseCloseFailureReason.RESPONSE_EVENT_JSON_MALFORMED,
        ),
        (
            (
                b'{"response":{"model":"gpt-5","output":"\xff",'
                b'"status":"completed","usage":{"input_tokens":11,'
                b'"output_tokens":3}},"type":"response.completed"}'
            ),
            AgentPhaseCloseFailureReason.RESPONSE_UTF8_MALFORMED,
        ),
    ],
    ids=["non-json-whitespace", "invalid-utf8"],
)
def test_codex_streaming_observer_rejects_non_json_bytes(
    tmp_path: Path,
    invalid_data: bytes,
    expected_reason: AgentPhaseCloseFailureReason,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        upstream.codex_response_data_override = invalid_data
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-non-json-response-bytes",
            grant_id="grant-non-json-response-bytes",
            policy=_attempt_policy(),
        )

        status, _body, _headers = _send_model_request(_codex_request_body())

        assert status == 200
        with pytest.raises(AgentPhaseCloseOperationFailed) as raised:
            _close(runtime, "grant-non-json-response-bytes", late=False)
        assert (
            raised.value.partial_evidence.failure_reason
            is expected_reason
        )


def test_revoking_cancels_a_request_still_buffering_before_provider_forward(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        _activate(
            runtime,
            attempt_id="attempt-pre-forward-revoke",
            grant_id="grant-pre-forward-revoke",
            policy=_attempt_policy(),
        )
        client = socket.create_connection(("127.0.0.1", 8080), timeout=3.0)
        try:
            client.sendall(
                b"POST /backend-api/codex/responses HTTP/1.1\r\n"
                b"host: model-gateway\r\n"
                b"content-type: application/json\r\n"
                b"content-length: 4096\r\n"
                b"connection: close\r\n\r\n"
                b'{"model":"gpt-5",'
            )
            time.sleep(0.05)

            closed = _close(runtime, "grant-pre-forward-revoke", late=False)
        finally:
            client.close()

        evidence = closed.grant_evidence
        observation = evidence.model_runtime_observation
        assert upstream.requests == []
        assert evidence.gateway_revocation_started.model_active_request_count_at_revoke == 1
        assert evidence.gateway_cancellation.model_cancelled_inflight_request_count == 1
        assert evidence.model_request_count == 0
        assert evidence.gateway_usage_seal.model_provider_request_count == 0
        assert evidence.model_gateway_active_request_count_at_seal == 0
        assert evidence.stream_drain.model_gateway_streams_drained is True
        assert observation.inference_request_count == 0
        assert observation.request_envelope_observed_count == 0
        assert observation.resolution_source.value == "not_observed"


def test_oauth_client_reset_cannot_kill_sidecar_before_bootstrap_revoke(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, _upstream),
        _running_sidecar(upstream_port=upstream_port) as sidecar,
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")

        _abruptly_reset_oauth_tunnel("auth.openai.com")
        deadline = time.monotonic() + 1.0
        while sidecar.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)

        assert sidecar.poll() is None
        close = runtime.close_oauth_bootstrap()
        assert close.oauth_provider_request_count == 1
        assert close.model_provider_request_count == 0


def test_denied_oauth_client_reset_cannot_kill_sidecar_before_bootstrap_revoke() -> None:
    with _running_sidecar() as sidecar:
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")

        _abruptly_reset_denied_oauth_tunnel("undeclared.invalid")
        deadline = time.monotonic() + 1.0
        while sidecar.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)

        assert sidecar.poll() is None
        close = runtime.close_oauth_bootstrap()
        assert close.oauth_provider_request_count == 0
        assert close.oauth_denied_request_count == 1
        assert close.model_provider_request_count == 0


def test_real_tls_forwarding_usage_and_all_attempt_limits_are_evidenced(
    tmp_path: Path,
) -> None:
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(upstream_port=upstream_port),
    ):
        runtime = _runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        assert _send_oauth_tunnel_request("auth.openai.com") == 200
        bootstrap_close = runtime.close_oauth_bootstrap()
        assert bootstrap_close.oauth_provider_request_count == 1
        assert bootstrap_close.model_provider_request_count == 0
        assert len(upstream.requests) == 1
        assert upstream.requests[0]["path"] == "/synthetic-oauth-contract"
        assert (
            upstream.requests[0]["authorization"]
            == "Bearer synthetic-oauth-contract-not-a-credential"
        )
        with upstream.lock:
            upstream.requests.clear()

        request_policy = _attempt_policy_with_limits(
            policy_id="attempt-request-limit",
            model_requests=2,
            model_concurrency=2,
            model_rate=2,
        )
        _activate(
            runtime,
            attempt_id="attempt-request-limit",
            grant_id="grant-request-limit",
            policy=request_policy,
        )
        synthetic_body = _codex_request_body(input="synthetic-forwarding-contract")
        first_status, first_body, first_headers = _send_model_request(synthetic_body)
        assert first_status == 200
        assert len(upstream.requests) == 1
        provider_429, _, _ = _send_model_request(
            _codex_request_body(),
            extra_headers={"x-aml-synthetic-status": "429"},
        )
        gateway_limit, _, _ = _send_model_request(_codex_request_body())
        assert (first_status, provider_429, gateway_limit) == (200, 429, 429)
        assert b"response.completed" in first_body
        assert first_headers["x-synthetic-provider"] == "ok"
        assert "host" not in first_headers
        assert len(upstream.requests) == 2
        assert upstream.requests[0] == {
            "method": "POST",
            "path": "/backend-api/codex/responses",
            "body": synthetic_body,
            "content_length": len(synthetic_body),
            "authorization": "Bearer synthetic-contract-token-not-a-credential",
            "host": "chatgpt.com",
        }
        request_close = _close(runtime, "grant-request-limit", late=False)
        request_seal = request_close.grant_evidence.gateway_usage_seal
        request_model = request_seal.attempt_gateway_policy_evidence.model
        request_observation = request_seal.model_runtime_observation
        assert request_observation.provider is AgentProvider.CODEX
        assert request_observation.inference_request_count == 2
        assert request_observation.request_envelope_observed_count == 2
        assert request_observation.response_model_observed_count == 1
        assert request_observation.resolution_source.value == "request_model_identity"
        assert request_observation.requested_model_observed_at_gateway is True
        assert request_observation.resolved_model_observed_at_gateway is True
        assert request_observation.inference_parameter_capture_complete is True
        assert request_observation.raw_request_bodies_persisted is False
        assert request_seal.model_usage.input_tokens == 11
        assert request_seal.model_usage.output_tokens == 3
        assert request_seal.model_usage.cache_read_input_tokens == 2
        assert request_seal.model_usage_event_count == 1
        assert request_model.provider_request_count == 2
        assert request_model.denied_request_count == 1
        assert request_model.provider_429_response_count == 1
        assert request_model.request_limit_verdict.value == "limit_enforced"
        assert request_model.latency.observed_request_count == 3
        assert {item.status_code: item.count for item in request_model.status_counts} == {
            200: 1,
            429: 2,
        }

        concurrency_policy = _attempt_policy_with_limits(
            policy_id="attempt-concurrency-limit",
            model_requests=3,
            model_concurrency=1,
            model_rate=3,
        )
        _activate(
            runtime,
            attempt_id="attempt-concurrency-limit",
            grant_id="grant-concurrency-limit",
            policy=concurrency_policy,
        )
        upstream.delayed_request_started.clear()
        upstream.release_delayed_request.clear()
        with ThreadPoolExecutor(max_workers=1) as executor:
            delayed = executor.submit(
                _send_model_request,
                _codex_request_body(input="synthetic-delay"),
                extra_headers={"x-aml-synthetic-delay": "1"},
            )
            assert upstream.delayed_request_started.wait(timeout=3.0)
            concurrent_status, _, _ = _send_model_request(_codex_request_body())
            assert concurrent_status == 429
            upstream.release_delayed_request.set()
            assert delayed.result(timeout=3.0)[0] == 200
        concurrency_close = _close(runtime, "grant-concurrency-limit", late=False)
        concurrency_model = (
            concurrency_close.grant_evidence.gateway_usage_seal.attempt_gateway_policy_evidence.model
        )
        assert concurrency_model.provider_request_count == 1
        assert concurrency_model.denied_request_count == 1
        assert concurrency_model.maximum_observed_concurrent_provider_requests == 1
        assert concurrency_model.concurrency_limit_verdict.value == "limit_enforced"

        rate_policy = _attempt_policy_with_limits(
            policy_id="attempt-rate-limit",
            model_requests=3,
            model_concurrency=2,
            model_rate=1,
        )
        _activate(
            runtime,
            attempt_id="attempt-rate-limit",
            grant_id="grant-rate-limit",
            policy=rate_policy,
        )
        assert _send_model_request(_codex_request_body())[0] == 200
        assert _send_model_request(_codex_request_body())[0] == 429
        rate_close = _close(runtime, "grant-rate-limit", late=False)
        rate_model = (
            rate_close.grant_evidence.gateway_usage_seal.attempt_gateway_policy_evidence.model
        )
        assert rate_model.provider_request_count == 1
        assert rate_model.denied_request_count == 1
        assert rate_model.maximum_observed_provider_requests_in_rate_window == 1
        assert rate_model.rate_limit_verdict.value == "limit_enforced"

        cancellation_policy = _attempt_policy_with_limits(
            policy_id="attempt-inflight-cancellation",
            model_requests=2,
            model_concurrency=1,
            model_rate=2,
        )
        _activate(
            runtime,
            attempt_id="attempt-inflight-cancellation",
            grant_id="grant-inflight-cancellation",
            policy=cancellation_policy,
        )
        upstream.delayed_request_started.clear()
        upstream.release_delayed_request.clear()
        with ThreadPoolExecutor(max_workers=1) as executor:
            delayed = executor.submit(
                _send_model_request,
                _codex_request_body(input="synthetic-cancel"),
                extra_headers={"x-aml-synthetic-delay": "1"},
            )
            assert upstream.delayed_request_started.wait(timeout=3.0)

            def stop_after_revoke(_remaining: float) -> int:
                upstream.release_delayed_request.set()
                return 0

            cancellation_close = runtime.close_attempt(
                grant_id="grant-inflight-cancellation",
                close_timeout_seconds=5,
                stop_agent_processes=stop_after_revoke,
                drain_agent_process_streams=lambda _remaining: True,
                observe_agent_process_count=lambda _remaining: 0,
                before_usage_seal=lambda _remaining: True,
            )
            with suppress(OSError, http.client.HTTPException):
                delayed.result(timeout=3.0)
        cancellation_evidence = cancellation_close.grant_evidence
        assert (
            cancellation_evidence.gateway_revocation_started.model_active_request_count_at_revoke
            == 1
        )
        assert (
            cancellation_evidence.gateway_cancellation.model_cancelled_inflight_request_count == 1
        )
        assert cancellation_evidence.stream_drain.model_gateway_streams_drained is True
        assert cancellation_evidence.gateway_usage_seal.model_active_request_count_at_seal == 0


def test_real_tls_claude_sse_message_start_and_delta_usage_are_aggregated(
    tmp_path: Path,
) -> None:
    provider = AgentProvider.CLAUDE_CODE
    with (
        _running_tls_provider(tmp_path) as (upstream_port, upstream),
        _running_sidecar(
            upstream_port=upstream_port,
            provider=provider,
        ),
    ):
        runtime = _runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-sidecar-contract")
        runtime.close_oauth_bootstrap()
        policy = _attempt_policy_with_limits(
            policy_id="attempt-claude-sse",
            provider=provider,
        )
        _activate(
            runtime,
            attempt_id="attempt-claude-sse",
            grant_id="grant-claude-sse",
            policy=policy,
            provider=provider,
        )

        status, body, _headers = _send_model_request(
            _claude_request_body(),
            path="/v1/messages",
        )
        assert status == 200
        assert b"message_start" in body and b"message_delta" in body
        assert len(upstream.requests) == 1
        assert upstream.requests[0]["host"] == "api.anthropic.com"

        closed = _close(runtime, "grant-claude-sse", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        observation = seal.model_runtime_observation
        assert seal.model_provider_request_count == 1
        assert observation.provider is AgentProvider.CLAUDE_CODE
        assert observation.inference_request_count == 1
        assert observation.request_envelope_observed_count == 1
        assert observation.response_model_observed_count == 1
        assert observation.resolution_source.value == "response_envelope"
        assert observation.raw_request_bodies_persisted is False
        assert seal.model_usage.input_tokens == 7
        assert seal.model_usage.output_tokens == 4
        assert seal.model_usage.cache_read_input_tokens == 2
        assert seal.model_usage.cache_creation_input_tokens == 1
        assert seal.model_usage_event_count == 2
