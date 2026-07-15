"""Exercise a credential-free only-gateway topology with real Docker sockets."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "agent-memory-lab.gateway-only-topology/v1"
IMAGE_TAG = "python:3.11-alpine"
LABEL = "agent-memory-lab.feasibility=gateway-only-topology"
COMMAND_TIMEOUT_SECONDS = 8.0
CHECK_NAMES = (
    "docker_cli_available",
    "docker_daemon_available",
    "image_available",
    "image_os_linux",
    "agent_network_internal",
    "upstream_network_internal",
    "host_credentials_not_forwarded",
    "coding_task_identity_stable",
    "attempt_grants_independent",
    "direct_upstream_name_denied",
    "direct_upstream_ip_denied",
    "general_network_denied",
    "auth_route_gateway_only",
    "model_route_gateway_only",
    "refresh_after_attempt_boundary_succeeds",
    "revoking_rejects_new_requests",
    "inflight_stream_cancelled",
    "streams_drained",
    "active_counts_zero_before_seal",
    "late_usage_attributed_to_old_attempt",
    "grant_transitions_exact",
    "containers_removed",
    "networks_removed",
)
PROVIDER_ENVIRONMENT_NAMES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_ACCESS_TOKEN",
    "CODEX_API_KEY",
)


UPSTREAM_SERVER = r"""
import json
import socketserver
import threading
import time

events = []
refresh_count = 0
lock = threading.Lock()

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        global refresh_count
        request = json.loads(self.rfile.readline())
        kind = request.get("kind")
        if kind == "evidence":
            with lock:
                payload = {"events": list(events), "refresh_count": refresh_count}
            self.wfile.write(json.dumps(payload, sort_keys=True).encode() + b"\n")
            return
        with lock:
            events.append({"kind": kind, "peer": self.client_address[0]})
        if kind == "auth_refresh":
            if request.get("refresh_material") != "synthetic-refresh-material":
                self.wfile.write(b'{"status":"denied"}\n')
                return
            with lock:
                refresh_count += 1
                ordinal = refresh_count
            response = {"status": "ok", "access": "synthetic-access-%d" % ordinal}
            self.wfile.write(json.dumps(response, sort_keys=True).encode() + b"\n")
        elif kind == "model_stream":
            self.wfile.write(b'{"kind":"chunk","text":"synthetic"}\n')
            self.wfile.flush()
            # Keep REVOKING observable across the Docker exec control-plane hop.
            # The usage line deliberately arrives after downstream cancellation.
            time.sleep(3.0)
            self.wfile.write(b'{"kind":"usage","tokens":17}\n')
        elif kind == "model_complete":
            self.wfile.write(b'{"kind":"usage","tokens":5}\n')
        else:
            self.wfile.write(b'{"status":"unknown"}\n')

Server(("0.0.0.0", 8081), Handler).serve_forever()
"""


GATEWAY_SERVER = r"""
import json
import socket
import socketserver
import threading
import time
import uuid

lock = threading.RLock()
condition = threading.Condition(lock)
state = "NONE"
current_grant = None
coding_task_identity = None
identities_seen = []
grants = []
grant_records = {}
active = {}
usage_by_grant = {}
rejected_during_revoking = False
cancelled_grants = []
late_usage_grants = []
routes_by_grant = {}
events = []

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

def send_line(stream, payload):
    stream.write(json.dumps(payload, sort_keys=True).encode() + b"\n")
    stream.flush()

def upstream(request):
    connection = socket.create_connection(("fake-upstream", 8081), timeout=3)
    connection.settimeout(6)
    stream = connection.makefile("rwb")
    send_line(stream, request)
    return connection, stream

def register_request(handler, grant, kind):
    request_id = uuid.uuid4().hex
    with condition:
        active[request_id] = {
            "connection": handler.request,
            "grant": grant,
            "kind": kind,
            "cancelled": False,
        }
        events.append("request_open:%s:%s" % (grant, kind))
    return request_id

def finish_request(request_id):
    with condition:
        context = active.pop(request_id, None)
        if context is not None:
            events.append("request_drained:%s:%s" % (context["grant"], context["kind"]))
        condition.notify_all()

class ExternalHandler(socketserver.StreamRequestHandler):
    def handle(self):
        global rejected_during_revoking
        request = json.loads(self.rfile.readline())
        identity = request.get("coding_task_identity")
        grant = request.get("grant_id")
        kind = request.get("kind")
        with condition:
            if identity not in identities_seen:
                identities_seen.append(identity)
            accepted = (
                state == "ACTIVE"
                and grant == current_grant
                and identity == coding_task_identity
            )
            if not accepted:
                if state == "REVOKING":
                    rejected_during_revoking = True
                    events.append("reject_new_requests:%s" % grant)
                send_line(self.wfile, {"status": "rejected", "state": state})
                return
        request_id = register_request(self, grant, kind)
        connection = None
        stream = None
        try:
            routes_by_grant.setdefault(grant, []).append(kind)
            upstream_kind = {
                "auth_refresh": "auth_refresh",
                "model_stream": "model_stream",
                "model_complete": "model_complete",
            }.get(kind)
            if upstream_kind is None:
                send_line(self.wfile, {"status": "unknown"})
                return
            payload = {"kind": upstream_kind}
            if kind == "auth_refresh":
                payload["refresh_material"] = request.get("refresh_material")
            connection, stream = upstream(payload)
            while True:
                raw = stream.readline()
                if not raw:
                    break
                response = json.loads(raw)
                if response.get("kind") == "usage":
                    tokens = int(response["tokens"])
                    with condition:
                        usage_by_grant[grant] = usage_by_grant.get(grant, 0) + tokens
                        was_cancelled = active.get(request_id, {}).get("cancelled", False)
                        if was_cancelled:
                            if grant not in late_usage_grants:
                                late_usage_grants.append(grant)
                            events.append("late_usage:%s:%d" % (grant, tokens))
                with condition:
                    cancelled = active.get(request_id, {}).get("cancelled", True)
                if not cancelled:
                    try:
                        send_line(self.wfile, response)
                        if response.get("kind") == "chunk":
                            with condition:
                                events.append("downstream_chunk_forwarded:%s" % grant)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
        finally:
            if stream is not None:
                stream.close()
            if connection is not None:
                connection.close()
            finish_request(request_id)

def evidence():
    with condition:
        return {
            "state": state,
            "current_grant": current_grant,
            "coding_task_identity": coding_task_identity,
            "identities_seen": list(identities_seen),
            "grants": list(grants),
            "grant_records": {key: dict(value) for key, value in grant_records.items()},
            "active_request_count": len(active),
            "usage_by_grant": dict(usage_by_grant),
            "rejected_during_revoking": rejected_during_revoking,
            "cancelled_grants": list(cancelled_grants),
            "late_usage_grants": list(late_usage_grants),
            "routes_by_grant": {key: list(value) for key, value in routes_by_grant.items()},
            "events": list(events),
        }

class ControlHandler(socketserver.StreamRequestHandler):
    def handle(self):
        global state, current_grant, coding_task_identity
        request = json.loads(self.rfile.readline())
        command = request.get("command")
        if command == "status" or command == "evidence":
            send_line(self.wfile, evidence())
            return
        if command == "activate":
            grant = request["grant_id"]
            identity = request["coding_task_identity"]
            with condition:
                if state not in ("NONE", "REVOKED"):
                    send_line(self.wfile, {"status": "invalid_state"})
                    return
                if coding_task_identity is None:
                    coding_task_identity = identity
                if coding_task_identity != identity or grant in grant_records:
                    send_line(self.wfile, {"status": "invalid_identity_or_grant"})
                    return
                current_grant = grant
                state = "ACTIVE"
                grants.append(grant)
                grant_records[grant] = {
                    "attempt_id": request["attempt_id"],
                    "coding_task_identity": identity,
                    "transitions": ["ACTIVE"],
                    "active_at_seal": None,
                    "streams_drained": False,
                }
                events.append("ACTIVE:%s" % grant)
            send_line(self.wfile, {"status": "active"})
            return
        if command == "revoke":
            grant = request["grant_id"]
            with condition:
                if state != "ACTIVE" or grant != current_grant:
                    send_line(self.wfile, {"status": "invalid_state"})
                    return
                state = "REVOKING"
                grant_records[grant]["transitions"].append("REVOKING")
                events.extend(["REVOKING:%s" % grant, "reject_new_requests_enabled:%s" % grant])
                contexts = list(active.values())
                for context in contexts:
                    context["cancelled"] = True
                    try:
                        context["connection"].shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    events.append("cancel_inflight_stream:%s" % context["grant"])
                    if context["grant"] not in cancelled_grants:
                        cancelled_grants.append(context["grant"])
                deadline = time.monotonic() + 5
                while active and time.monotonic() < deadline:
                    condition.wait(timeout=max(0.01, deadline - time.monotonic()))
                if active:
                    send_line(self.wfile, {"status": "drain_timeout"})
                    return
                grant_records[grant]["active_at_seal"] = len(active)
                grant_records[grant]["streams_drained"] = True
                events.extend([
                    "active_counts_zero:%s" % grant,
                    "seal_usage:%s" % grant,
                ])
                grant_records[grant]["transitions"].append("REVOKED")
                state = "REVOKED"
                events.append("REVOKED:%s" % grant)
            send_line(self.wfile, {"status": "revoked"})
            return
        send_line(self.wfile, {"status": "unknown_command"})

external = Server(("0.0.0.0", 8080), ExternalHandler)
control = Server(("127.0.0.1", 8090), ControlHandler)
threading.Thread(target=control.serve_forever, daemon=True).start()
external.serve_forever()
"""


SOCKET_CLIENT = r"""
import json
import socket
import sys

host = sys.argv[1]
port = int(sys.argv[2])
request = json.loads(sys.argv[3])
connection = socket.create_connection((host, port), timeout=4)
connection.settimeout(6)
stream = connection.makefile("rwb")
stream.write(json.dumps(request, sort_keys=True).encode() + b"\n")
stream.flush()
responses = []
try:
    while True:
        line = stream.readline()
        if not line:
            break
        responses.append(json.loads(line))
except (ConnectionResetError, OSError):
    pass
finally:
    stream.close()
    connection.close()
print(json.dumps({"responses": responses}, sort_keys=True))
"""


NETWORK_PROBE = r"""
import json
import os
import socket
import sys

upstream_ip = sys.argv[1]
provider_names = json.loads(sys.argv[2])

def denied(host, port):
    try:
        connection = socket.create_connection((host, port), timeout=0.4)
    except (OSError, socket.timeout):
        return True
    connection.close()
    return False

print(json.dumps({
    "direct_upstream_name_denied": denied("fake-upstream", 8081),
    "direct_upstream_ip_denied": denied(upstream_ip, 8081),
    "general_network_denied": denied("1.1.1.1", 443),
    "provider_environment_absent": not any(name in os.environ for name in provider_names),
}, sort_keys=True))
"""


ENVIRONMENT_PROBE = r"""
import json
import os
import sys
names = json.loads(sys.argv[1])
print(json.dumps({"absent": not any(name in os.environ for name in names)}, sort_keys=True))
"""


@dataclass(frozen=True)
class _DockerNames:
    prefix: str
    agent_network: str
    upstream_network: str
    upstream: str
    gateway: str
    agent: str

    @classmethod
    def create(cls) -> _DockerNames:
        prefix = f"aml-gateway-{uuid.uuid4().hex[:12]}"
        return cls(
            prefix=prefix,
            agent_network=f"{prefix}-agent",
            upstream_network=f"{prefix}-upstream",
            upstream=f"{prefix}-upstream",
            gateway=f"{prefix}-gateway",
            agent=f"{prefix}-agent",
        )


class TopologyCheckFailed(RuntimeError):
    """Fixed-message failure that never retains Docker or synthetic provider output."""


@contextmanager
def _isolated_docker_client_environment() -> Iterator[dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="aml-gateway-docker-client-") as directory:
        root = Path(directory)
        home = root / "home"
        docker_config = root / "docker-config"
        home.mkdir()
        docker_config.mkdir()
        isolated_environment = {
            name: os.environ[name] for name in ("PATH", "TMPDIR") if name in os.environ
        }
        isolated_environment.update(
            {
                "DOCKER_CONFIG": str(docker_config),
                "HOME": str(home),
            }
        )
        local_docker_host = os.environ.get("DOCKER_HOST")
        if local_docker_host is not None and local_docker_host.startswith("unix://"):
            isolated_environment["DOCKER_HOST"] = local_docker_host
        yield isolated_environment


def _docker_environment(environment: Mapping[str, str] | None = None) -> dict[str, str]:
    if environment is not None:
        return dict(environment)
    allowed = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "TMPDIR")
    return {name: os.environ[name] for name in allowed if name in os.environ}


def _run(
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str] | None = None,
    timeout_seconds: float = COMMAND_TIMEOUT_SECONDS,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            tuple(arguments),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=_docker_environment(environment),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise TopologyCheckFailed("topology command failed") from error
    if check and completed.returncode != 0:
        raise TopologyCheckFailed("topology command failed")
    return completed


def _popen(
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str] | None = None,
) -> subprocess.Popen[str]:
    try:
        return subprocess.Popen(
            tuple(arguments),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_docker_environment(environment),
        )
    except OSError as error:
        raise TopologyCheckFailed("topology command failed") from error


def _json_output(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    try:
        parsed = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError) as error:
        raise TopologyCheckFailed("topology evidence was invalid") from error
    if not isinstance(parsed, dict):
        raise TopologyCheckFailed("topology evidence was invalid")
    return parsed


def _validate_gateway_evidence(value: object) -> dict[str, Any]:
    expected_keys = {
        "state",
        "current_grant",
        "coding_task_identity",
        "identities_seen",
        "grants",
        "grant_records",
        "active_request_count",
        "usage_by_grant",
        "rejected_during_revoking",
        "cancelled_grants",
        "late_usage_grants",
        "routes_by_grant",
        "events",
    }
    if not isinstance(value, dict) or set(value) != expected_keys:
        raise TopologyCheckFailed("gateway evidence was invalid")
    if value["state"] not in {"NONE", "ACTIVE", "REVOKING", "REVOKED"}:
        raise TopologyCheckFailed("gateway evidence was invalid")
    for optional_string in ("current_grant", "coding_task_identity"):
        if value[optional_string] is not None and not isinstance(value[optional_string], str):
            raise TopologyCheckFailed("gateway evidence was invalid")
    for string_list in (
        "identities_seen",
        "grants",
        "cancelled_grants",
        "late_usage_grants",
        "events",
    ):
        if not _is_string_list(value[string_list]):
            raise TopologyCheckFailed("gateway evidence was invalid")
    if type(value["active_request_count"]) is not int or value["active_request_count"] < 0:
        raise TopologyCheckFailed("gateway evidence was invalid")
    if type(value["rejected_during_revoking"]) is not bool:
        raise TopologyCheckFailed("gateway evidence was invalid")
    usage_by_grant = value["usage_by_grant"]
    if not isinstance(usage_by_grant, dict) or any(
        not isinstance(grant, str) or type(tokens) is not int or tokens < 0
        for grant, tokens in usage_by_grant.items()
    ):
        raise TopologyCheckFailed("gateway evidence was invalid")
    routes_by_grant = value["routes_by_grant"]
    if not isinstance(routes_by_grant, dict) or any(
        not isinstance(grant, str) or not _is_string_list(routes)
        for grant, routes in routes_by_grant.items()
    ):
        raise TopologyCheckFailed("gateway evidence was invalid")
    records = value["grant_records"]
    if not isinstance(records, dict) or any(
        not isinstance(grant, str) or not _is_valid_grant_record(record)
        for grant, record in records.items()
    ):
        raise TopologyCheckFailed("gateway evidence was invalid")
    return value


def _is_valid_grant_record(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {
        "attempt_id",
        "coding_task_identity",
        "transitions",
        "active_at_seal",
        "streams_drained",
    }:
        return False
    active_at_seal = value["active_at_seal"]
    return (
        isinstance(value["attempt_id"], str)
        and isinstance(value["coding_task_identity"], str)
        and _is_string_list(value["transitions"])
        and (active_at_seal is None or (type(active_at_seal) is int and active_at_seal >= 0))
        and type(value["streams_drained"]) is bool
    )


def _validate_upstream_evidence(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"events", "refresh_count"}:
        raise TopologyCheckFailed("upstream evidence was invalid")
    events = value["events"]
    if not isinstance(events, list) or any(
        not isinstance(event, dict)
        or set(event) != {"kind", "peer"}
        or not isinstance(event["kind"], str)
        or not isinstance(event["peer"], str)
        for event in events
    ):
        raise TopologyCheckFailed("upstream evidence was invalid")
    if type(value["refresh_count"]) is not int or value["refresh_count"] < 0:
        raise TopologyCheckFailed("upstream evidence was invalid")
    return value


def _validate_boolean_probe(
    value: object,
    *,
    expected_keys: frozenset[str],
) -> dict[str, bool]:
    if (
        not isinstance(value, dict)
        or set(value) != expected_keys
        or any(type(item) is not bool for item in value.values())
    ):
        raise TopologyCheckFailed("topology probe evidence was invalid")
    return value


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _image_contract(
    environment: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    completed = _run(
        (
            "docker",
            "image",
            "inspect",
            IMAGE_TAG,
            "--format",
            "{{.Id}} {{.Os}}/{{.Architecture}}",
        ),
        environment=environment,
    )
    fields = completed.stdout.strip().split()
    if len(fields) != 2 or not fields[0].startswith("sha256:"):
        raise TopologyCheckFailed("pinned local image contract was invalid")
    return fields[0], fields[1]


def _container_arguments(
    *,
    name: str,
    network: str,
    alias: str,
    image_id: str,
    command: Sequence[str],
) -> tuple[str, ...]:
    return (
        "docker",
        "run",
        "--detach",
        "--name",
        name,
        "--network",
        network,
        "--network-alias",
        alias,
        "--pull",
        "never",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--user",
        "65534:65534",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--memory",
        "128m",
        "--cpus",
        "0.5",
        "--log-driver",
        "none",
        "--label",
        LABEL,
        "--env",
        "HOME=/tmp",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        image_id,
        *command,
    )


def _docker_exec(
    container: str,
    script: str,
    *arguments: str,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    completed = _run(
        ("docker", "exec", container, "python3", "-B", "-c", script, *arguments),
        environment=environment,
        timeout_seconds=10,
    )
    return _json_output(completed)


def _socket_call(
    container: str,
    host: str,
    port: int,
    request: Mapping[str, object],
    *,
    environment: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    output = _docker_exec(
        container,
        SOCKET_CLIENT,
        host,
        str(port),
        json.dumps(request),
        environment=environment,
    )
    responses = output.get("responses")
    if not isinstance(responses, list) or not all(isinstance(item, dict) for item in responses):
        raise TopologyCheckFailed("topology response was invalid")
    return responses


def _control(
    container: str,
    request: Mapping[str, object],
    *,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    responses = _socket_call(
        container,
        "127.0.0.1",
        8090,
        request,
        environment=environment,
    )
    if len(responses) != 1:
        raise TopologyCheckFailed("gateway control response was invalid")
    return responses[0]


def _wait_for(
    container: str,
    predicate: Any,
    *,
    environment: Mapping[str, str] | None = None,
    timeout_seconds: float = 6.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            status = _control(
                container,
                {"command": "status"},
                environment=environment,
            )
        except TopologyCheckFailed:
            time.sleep(0.05)
            continue
        if predicate(status):
            return status
        time.sleep(0.05)
    raise TopologyCheckFailed("gateway state deadline exceeded")


def _network_ip(
    container: str,
    network: str,
    *,
    environment: Mapping[str, str] | None = None,
) -> str:
    template = "{{(index .NetworkSettings.Networks " + json.dumps(network) + ").IPAddress}}"
    completed = _run(
        ("docker", "container", "inspect", container, "--format", template),
        environment=environment,
    )
    address = completed.stdout.strip()
    if not address:
        raise TopologyCheckFailed("container network address was unavailable")
    return address


def _internal_network(
    network: str,
    *,
    environment: Mapping[str, str] | None = None,
) -> bool:
    completed = _run(
        ("docker", "network", "inspect", network, "--format", "{{.Internal}}"),
        environment=environment,
    )
    return completed.stdout.strip() == "true"


def _inspect_proves_resource_absent(
    completed: subprocess.CompletedProcess[str],
    *,
    resource_kind: str,
    resource_name: str,
) -> bool:
    if completed.returncode == 0:
        return False
    normalized_error = " ".join(completed.stderr.split()).casefold()
    normalized_name = resource_name.casefold()
    if resource_kind == "container":
        typed_not_found_errors = {
            f"error: no such container: {normalized_name}",
            f"error response from daemon: no such container: {normalized_name}",
        }
    elif resource_kind == "network":
        typed_not_found_errors = {
            f"error: no such network: {normalized_name}",
            f"error response from daemon: no such network: {normalized_name}",
            f"error response from daemon: network {normalized_name} not found",
        }
    else:
        raise ValueError(f"unsupported Docker resource kind: {resource_kind}")
    return normalized_error in typed_not_found_errors


def _remove_docker_resource(
    *,
    resource_kind: str,
    resource_name: str,
    force: bool,
    environment: Mapping[str, str] | None = None,
) -> bool:
    removal_arguments = ["docker", resource_kind, "rm"]
    if force:
        removal_arguments.append("--force")
    removal_arguments.append(resource_name)
    try:
        removed = _run(
            tuple(removal_arguments),
            environment=environment,
            check=False,
        )
        if removed.returncode == 0:
            return True
        inspected = _run(
            ("docker", resource_kind, "inspect", resource_name),
            environment=environment,
            check=False,
        )
    except TopologyCheckFailed:
        return False
    return _inspect_proves_resource_absent(
        inspected,
        resource_kind=resource_kind,
        resource_name=resource_name,
    )


def _remove_containers(
    names: _DockerNames,
    environment: Mapping[str, str] | None = None,
) -> bool:
    removal_results = tuple(
        _remove_docker_resource(
            resource_kind="container",
            resource_name=name,
            force=True,
            environment=environment,
        )
        for name in (names.agent, names.gateway, names.upstream)
    )
    return all(removal_results)


def _remove_networks(
    names: _DockerNames,
    environment: Mapping[str, str] | None = None,
) -> bool:
    removal_results = tuple(
        _remove_docker_resource(
            resource_kind="network",
            resource_name=name,
            force=False,
            environment=environment,
        )
        for name in (names.agent_network, names.upstream_network)
    )
    return all(removal_results)


def _base_result() -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "gate": "topology_contract_failed",
        "checks": {name: False for name in CHECK_NAMES},
    }


def _run_check_with_isolated_docker_client(
    environment: Mapping[str, str],
) -> tuple[dict[str, object], int]:
    result = _base_result()
    checks = result["checks"]
    assert isinstance(checks, dict)
    names = _DockerNames.create()
    stream_process: subprocess.Popen[str] | None = None
    revoke_process: subprocess.Popen[str] | None = None
    try:
        version = _run(
            ("docker", "version", "--format", "{{.Server.Version}}"),
            environment=environment,
        )
        checks["docker_cli_available"] = True
        checks["docker_daemon_available"] = bool(version.stdout.strip())
        image_id, platform = _image_contract(environment)
        checks["image_available"] = True
        checks["image_os_linux"] = platform.startswith("linux/")
        if not checks["image_os_linux"]:
            raise TopologyCheckFailed("local image is not Linux")

        _run(
            (
                "docker",
                "network",
                "create",
                "--driver",
                "bridge",
                "--internal",
                names.agent_network,
            ),
            environment=environment,
        )
        _run(
            (
                "docker",
                "network",
                "create",
                "--driver",
                "bridge",
                "--internal",
                names.upstream_network,
            ),
            environment=environment,
        )
        checks["agent_network_internal"] = _internal_network(
            names.agent_network,
            environment=environment,
        )
        checks["upstream_network_internal"] = _internal_network(
            names.upstream_network,
            environment=environment,
        )

        _run(
            _container_arguments(
                name=names.upstream,
                network=names.upstream_network,
                alias="fake-upstream",
                image_id=image_id,
                command=("python3", "-B", "-u", "-c", UPSTREAM_SERVER),
            ),
            environment=environment,
        )
        _run(
            _container_arguments(
                name=names.gateway,
                network=names.agent_network,
                alias="model-gateway",
                image_id=image_id,
                command=("python3", "-B", "-u", "-c", GATEWAY_SERVER),
            ),
            environment=environment,
        )
        _run(
            (
                "docker",
                "network",
                "connect",
                "--alias",
                "gateway-upstream",
                names.upstream_network,
                names.gateway,
            ),
            environment=environment,
        )
        _run(
            _container_arguments(
                name=names.agent,
                network=names.agent_network,
                alias="coding-agent",
                image_id=image_id,
                command=("python3", "-B", "-c", "import time; time.sleep(35)"),
            ),
            environment=environment,
        )
        _wait_for(
            names.gateway,
            lambda status: status.get("state") == "NONE",
            environment=environment,
        )

        upstream_ip = _network_ip(
            names.upstream,
            names.upstream_network,
            environment=environment,
        )
        network_probe = _validate_boolean_probe(
            _docker_exec(
                names.agent,
                NETWORK_PROBE,
                upstream_ip,
                json.dumps(PROVIDER_ENVIRONMENT_NAMES),
                environment=environment,
            ),
            expected_keys=frozenset(
                {
                    "direct_upstream_name_denied",
                    "direct_upstream_ip_denied",
                    "general_network_denied",
                    "provider_environment_absent",
                }
            ),
        )
        checks["direct_upstream_name_denied"] = (
            network_probe.get("direct_upstream_name_denied") is True
        )
        checks["direct_upstream_ip_denied"] = network_probe.get("direct_upstream_ip_denied") is True
        checks["general_network_denied"] = network_probe.get("general_network_denied") is True
        environment_probes = [network_probe.get("provider_environment_absent") is True]
        for container in (names.gateway, names.upstream):
            probe = _validate_boolean_probe(
                _docker_exec(
                    container,
                    ENVIRONMENT_PROBE,
                    json.dumps(PROVIDER_ENVIRONMENT_NAMES),
                    environment=environment,
                ),
                expected_keys=frozenset({"absent"}),
            )
            environment_probes.append(probe.get("absent") is True)
        checks["host_credentials_not_forwarded"] = all(environment_probes)

        identity = "coding-task-gateway-identity"
        grant_one = "attempt-1-grant"
        grant_two = "attempt-2-grant"
        activated = _control(
            names.gateway,
            {
                "command": "activate",
                "attempt_id": "attempt-1",
                "grant_id": grant_one,
                "coding_task_identity": identity,
            },
            environment=environment,
        )
        if activated.get("status") != "active":
            raise TopologyCheckFailed("first grant activation failed")
        auth_one = _socket_call(
            names.agent,
            "model-gateway",
            8080,
            {
                "kind": "auth_refresh",
                "grant_id": grant_one,
                "coding_task_identity": identity,
                "refresh_material": "synthetic-refresh-material",
            },
            environment=environment,
        )

        stream_request = json.dumps(
            {
                "kind": "model_stream",
                "grant_id": grant_one,
                "coding_task_identity": identity,
            }
        )
        stream_process = _popen(
            (
                "docker",
                "exec",
                names.agent,
                "python3",
                "-B",
                "-c",
                SOCKET_CLIENT,
                "model-gateway",
                "8080",
                stream_request,
            ),
            environment=environment,
        )
        _wait_for(
            names.gateway,
            lambda status: (
                status.get("active_request_count") == 1
                and f"downstream_chunk_forwarded:{grant_one}" in status.get("events", [])
            ),
            environment=environment,
        )
        revoke_request = json.dumps({"command": "revoke", "grant_id": grant_one})
        revoke_process = _popen(
            (
                "docker",
                "exec",
                names.gateway,
                "python3",
                "-B",
                "-c",
                SOCKET_CLIENT,
                "127.0.0.1",
                "8090",
                revoke_request,
            ),
            environment=environment,
        )
        _wait_for(
            names.gateway,
            lambda status: status.get("state") == "REVOKING",
            environment=environment,
        )
        rejected = _socket_call(
            names.agent,
            "model-gateway",
            8080,
            {
                "kind": "model_complete",
                "grant_id": grant_one,
                "coding_task_identity": identity,
            },
            environment=environment,
        )
        # Downstream cancellation must stop the Agent-side stream observer while
        # the gateway is still draining the deliberately delayed upstream usage.
        stream_stdout, _ = stream_process.communicate(timeout=2)
        if stream_process.returncode != 0:
            raise TopologyCheckFailed("cancelled stream process failed")
        stream_result = _json_output(
            subprocess.CompletedProcess((), stream_process.returncode, stream_stdout, "")
        )
        revoke_stdout, _ = revoke_process.communicate(timeout=8)
        if revoke_process.returncode != 0:
            raise TopologyCheckFailed("first grant revoke failed")
        revoke_result = _json_output(
            subprocess.CompletedProcess((), revoke_process.returncode, revoke_stdout, "")
        )
        revoke_responses = revoke_result.get("responses")
        if revoke_responses != [{"status": "revoked"}]:
            raise TopologyCheckFailed("first grant did not revoke")

        activated = _control(
            names.gateway,
            {
                "command": "activate",
                "attempt_id": "attempt-2",
                "grant_id": grant_two,
                "coding_task_identity": identity,
            },
            environment=environment,
        )
        if activated.get("status") != "active":
            raise TopologyCheckFailed("second grant activation failed")
        auth_two = _socket_call(
            names.agent,
            "model-gateway",
            8080,
            {
                "kind": "auth_refresh",
                "grant_id": grant_two,
                "coding_task_identity": identity,
                "refresh_material": "synthetic-refresh-material",
            },
            environment=environment,
        )
        model_two = _socket_call(
            names.agent,
            "model-gateway",
            8080,
            {
                "kind": "model_complete",
                "grant_id": grant_two,
                "coding_task_identity": identity,
            },
            environment=environment,
        )
        revoked_two = _control(
            names.gateway,
            {"command": "revoke", "grant_id": grant_two},
            environment=environment,
        )
        if revoked_two.get("status") != "revoked":
            raise TopologyCheckFailed("second grant did not revoke")

        gateway_evidence = _validate_gateway_evidence(
            _control(
                names.gateway,
                {"command": "evidence"},
                environment=environment,
            )
        )
        upstream_responses = _socket_call(
            names.gateway,
            "fake-upstream",
            8081,
            {"kind": "evidence"},
            environment=environment,
        )
        if len(upstream_responses) != 1:
            raise TopologyCheckFailed("upstream evidence was invalid")
        upstream_evidence = _validate_upstream_evidence(upstream_responses[0])
        gateway_upstream_ip = _network_ip(
            names.gateway,
            names.upstream_network,
            environment=environment,
        )
        upstream_events = upstream_evidence.get("events", [])
        auth_events = [event for event in upstream_events if event.get("kind") == "auth_refresh"]
        model_events = [
            event for event in upstream_events if str(event.get("kind", "")).startswith("model_")
        ]

        records = gateway_evidence.get("grant_records", {})
        checks["coding_task_identity_stable"] = (
            gateway_evidence.get("coding_task_identity") == identity
            and gateway_evidence.get("identities_seen") == [identity]
            and all(record.get("coding_task_identity") == identity for record in records.values())
        )
        checks["attempt_grants_independent"] = (
            gateway_evidence.get("grants") == [grant_one, grant_two]
            and records.get(grant_one, {}).get("attempt_id") == "attempt-1"
            and records.get(grant_two, {}).get("attempt_id") == "attempt-2"
        )
        checks["auth_route_gateway_only"] = len(auth_events) == 2 and all(
            event.get("peer") == gateway_upstream_ip for event in auth_events
        )
        checks["model_route_gateway_only"] = len(model_events) == 2 and all(
            event.get("peer") == gateway_upstream_ip for event in model_events
        )
        first_access = auth_one[0].get("access") if len(auth_one) == 1 else None
        second_access = auth_two[0].get("access") if len(auth_two) == 1 else None
        checks["refresh_after_attempt_boundary_succeeds"] = (
            first_access == "synthetic-access-1"
            and second_access == "synthetic-access-2"
            and upstream_evidence.get("refresh_count") == 2
            and model_two == [{"kind": "usage", "tokens": 5}]
        )
        checks["revoking_rejects_new_requests"] = (
            rejected == [{"state": "REVOKING", "status": "rejected"}]
            and gateway_evidence.get("rejected_during_revoking") is True
        )
        checks["inflight_stream_cancelled"] = grant_one in gateway_evidence.get(
            "cancelled_grants", []
        ) and stream_result.get("responses") == [{"kind": "chunk", "text": "synthetic"}]
        checks["streams_drained"] = all(
            records.get(grant, {}).get("streams_drained") is True
            for grant in (grant_one, grant_two)
        )
        checks["active_counts_zero_before_seal"] = gateway_evidence.get(
            "active_request_count"
        ) == 0 and all(
            records.get(grant, {}).get("active_at_seal") == 0 for grant in (grant_one, grant_two)
        )
        checks["late_usage_attributed_to_old_attempt"] = gateway_evidence.get("usage_by_grant") == {
            grant_one: 17,
            grant_two: 5,
        } and gateway_evidence.get("late_usage_grants") == [grant_one]
        gateway_events = gateway_evidence.get("events", [])
        required_close_order = [
            f"REVOKING:{grant_one}",
            f"reject_new_requests_enabled:{grant_one}",
            f"cancel_inflight_stream:{grant_one}",
            f"late_usage:{grant_one}:17",
            f"request_drained:{grant_one}:model_stream",
            f"active_counts_zero:{grant_one}",
            f"seal_usage:{grant_one}",
            f"REVOKED:{grant_one}",
        ]
        checks["grant_transitions_exact"] = (
            all(
                records.get(grant, {}).get("transitions") == ["ACTIVE", "REVOKING", "REVOKED"]
                for grant in (grant_one, grant_two)
            )
            and all(event in gateway_events for event in required_close_order)
            and [gateway_events.index(event) for event in required_close_order]
            == sorted(gateway_events.index(event) for event in required_close_order)
        )
    except (TopologyCheckFailed, subprocess.TimeoutExpired):
        result["status"] = "failed"
        result["gate"] = "topology_contract_failed"
    finally:
        for process in (revoke_process, stream_process):
            _terminate_process(process)
        checks["containers_removed"] = _remove_containers(names, environment)
        checks["networks_removed"] = _remove_networks(names, environment)

    if all(checks.values()):
        result["status"] = "passed"
        result["gate"] = "none"
        return result, 0
    return result, 1


def run_check() -> tuple[dict[str, object], int]:
    try:
        with _isolated_docker_client_environment() as environment:
            return _run_check_with_isolated_docker_client(environment)
    except Exception:
        return _base_result(), 1


def _terminate_process(process: subprocess.Popen[str] | None) -> None:
    if process is None:
        return
    try:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        with suppress(OSError):
            process.kill()


def main() -> int:
    result, exit_code = run_check()
    print(json.dumps(result, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
