from __future__ import annotations

import base64
import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapMethod,
    build_provider_credential_plan,
)
from agent_memory_lab.authentication.official_oauth import CLAUDE_SUBSCRIPTION_SCOPES
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_STOP_SILENT_MODE,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    _REUSABLE_CREDENTIAL_EXPORT_SCRIPT,
    _STOP_PROVIDER_PROCESSES_SCRIPT,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerReusableOAuthTransport,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    DockerProductionHookProviderProcessCommandPort,
)
from tools.production_runtime_image.constants import DEFAULT_IMAGE_TAG


def test_real_docker_claude_export_accepts_provider_observed_nonempty_scopes(
    tmp_path: Path,
) -> None:
    document = {
        "claudeAiOauth": {
            "accessToken": "synthetic-claude-access-token-required",
            "expiresAt": 4_102_444_800_000,
            "refreshToken": "synthetic-claude-refresh-token-required",
            "scopes": ["user:inference"],
        }
    }

    completed, exact = _run_claude_export(tmp_path, document)

    assert completed.returncode == 0
    assert completed.stdout.encode() == exact
    assert completed.stderr == ""


@pytest.mark.parametrize(
    "provider_scopes",
    (
        [],
        ["user:inference", 7],
    ),
)
def test_real_docker_claude_export_rejects_invalid_provider_observed_scopes(
    tmp_path: Path,
    provider_scopes: list[object],
) -> None:
    document = {
        "claudeAiOauth": {
            "accessToken": "synthetic-claude-access-token-required",
            "expiresAt": 4_102_444_800_000,
            "refreshToken": "synthetic-claude-refresh-token-required",
            "scopes": provider_scopes,
        }
    }

    completed, _exact = _run_claude_export(tmp_path, document)

    assert completed.returncode == 78
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_real_docker_codex_document_pipe_is_exact_and_rejects_duplicate_keys(
    tmp_path: Path,
) -> None:
    docker_path = shutil.which("docker")
    if docker_path is None:
        pytest.skip("Docker executable is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        docker_executable=docker_path,
    )
    try:
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pytest.skip("local provider feasibility image is unavailable")
    if image is None:
        pytest.skip("local provider feasibility image is unavailable")

    valid = _auth_json(duplicate_auth_mode=False)
    exact = bytes(valid)
    container_id = _start_container(docker, image.content_id)
    try:
        docker.run(
            "exec",
            "--detach",
            "--user",
            "10001:10001",
            container_id,
            "/bin/sleep",
            "120",
        )
        plan = _plan(container_id)
        transport = SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath(docker_path),
            monotonic_clock=time.monotonic,
        )

        secret_read = transport.materialize_codex_auth_json(
            plan=plan,
            auth_json=valid,
            timeout_seconds=15.0,
        )
        assert valid == bytearray()
        secret_read.owner.destroy()
        quiescence = docker.run(
            "exec",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _AGENT_UID_PROCESS_COUNT_SCRIPT,
        )
        assert quiescence.stdout == "0\n"

        exported = transport.export_rotation_payload(
            plan=plan,
            timeout_seconds=15.0,
        )
        exported.credential_secret_read.owner.destroy()
        rotated = exported.rotation_payload_owner.take()
        try:
            assert bytes(rotated) == exact
        finally:
            _clear(rotated)
    finally:
        assert docker.force_remove_container(container_id)

    duplicate = _auth_json(duplicate_auth_mode=True)
    duplicate_container_id = _start_container(docker, image.content_id)
    try:
        with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
            transport.materialize_codex_auth_json(
                plan=_plan(duplicate_container_id),
                auth_json=duplicate,
                timeout_seconds=15.0,
            )
        assert raised.value.kind is OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        assert duplicate == bytearray()
    finally:
        assert docker.force_remove_container(duplicate_container_id)


def test_real_docker_claude_failed_materialization_confines_config_sidecars(
    tmp_path: Path,
) -> None:
    docker_path = shutil.which("docker")
    if docker_path is None:
        pytest.skip("Docker executable is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        docker_executable=docker_path,
    )
    try:
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pytest.skip("local provider feasibility image is unavailable")
    if image is None:
        pytest.skip("local provider feasibility image is unavailable")

    container_id = _start_container(docker, image.content_id)
    refresh_token = bytearray(b"synthetic-claude-refresh-token-never-authorized")
    try:
        transport = SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath(docker_path),
            monotonic_clock=time.monotonic,
        )

        with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
            transport.materialize_claude_refresh_token(
                plan=_plan(container_id, provider=AgentProvider.CLAUDE_CODE),
                refresh_token=refresh_token,
                granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
                timeout_seconds=15.0,
            )
        assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
        assert (
            raised.value.operator_diagnostic_kind
            is OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
        )
        process_states = docker.run(
            "exec",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _AGENT_UID_PROCESS_STATES_SCRIPT,
        )
        assert set(json.loads(process_states.stdout)) == {"Z"}

        layout = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _DIRECTORY_LAYOUT_SCRIPT,
        )
        observed = json.loads(layout.stdout)
        assert observed["secure"] == []
        assert ".claude.json" in observed["config"]
        assert refresh_token == bytearray()
    finally:
        _clear(refresh_token)
        assert docker.force_remove_container(container_id)


def test_real_docker_claude_refresh_uses_the_declared_connect_proxy(
    tmp_path: Path,
) -> None:
    docker = _docker_with_local_production_image(tmp_path)
    image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    assert image is not None
    network_name = f"aml-d67-claude-proxy-{uuid.uuid4().hex[:16]}"
    network_id = docker.run(
        "network",
        "create",
        "--internal",
        network_name,
    ).stdout.strip()
    container_id: str | None = None
    refresh_token = bytearray(b"synthetic-claude-refresh-token-never-authorized")
    try:
        container_id = _start_container(
            docker,
            image.content_id,
            network_name=network_name,
            network_alias="oauth",
        )
        docker.run(
            "exec",
            "--detach",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _CONNECT_PROXY_OBSERVER_SCRIPT,
        )
        deadline = time.monotonic() + 3.0
        while True:
            ready = docker.run(
                "exec",
                "--user",
                "0:0",
                container_id,
                "/usr/local/bin/python",
                "-I",
                    "-c",
                    (
                        "from pathlib import Path;"
                        "raise SystemExit(0 if "
                        "Path('/tmp/proxy-ready').is_file() else 1)"
                    ),
                check=False,
            )
            if ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                pytest.fail("synthetic CONNECT proxy did not become ready")
            time.sleep(0.02)
        transport = SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath(docker.executable),
            monotonic_clock=time.monotonic,
        )

        with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
            transport.materialize_claude_refresh_token(
                plan=_plan(container_id, provider=AgentProvider.CLAUDE_CODE),
                refresh_token=refresh_token,
                granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
                timeout_seconds=15.0,
            )

        assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
        assert (
            raised.value.operator_diagnostic_kind
            is OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
        )
        observed = docker.run(
            "exec",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            (
                "from pathlib import Path;"
                "print(Path('/tmp/proxy-observation').read_text())"
            ),
        )
        assert observed.stdout == "CONNECT platform.claude.com:443\n"
        assert refresh_token == bytearray()
    finally:
        _clear(refresh_token)
        if container_id is not None:
            assert docker.force_remove_container(container_id)
        assert docker.force_remove_network(network_id)


def test_real_docker_cleanup_does_not_mistake_a_zombie_leader_for_a_quiescent_group(
    tmp_path: Path,
) -> None:
    docker_path = shutil.which("docker")
    if docker_path is None:
        pytest.skip("Docker executable is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        docker_executable=docker_path,
    )
    try:
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pytest.skip("local provider feasibility image is unavailable")
    if image is None:
        pytest.skip("local provider feasibility image is unavailable")

    container_id = _start_container(docker, image.content_id)
    try:
        docker.run(
            "exec",
            "--detach",
            "--user",
            "10001:10001",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _MULTITHREADED_ZOMBIE_LEADER_SCRIPT,
        )
        deadline = time.monotonic() + 3.0
        groups: list[dict[str, object]] = []
        while time.monotonic() < deadline:
            groups = _read_agent_process_groups(docker, container_id)
            if any(group["state"] == "Z" and group["threads"] > 1 for group in groups):
                break
            time.sleep(0.02)
        assert any(group["state"] == "Z" and group["threads"] > 1 for group in groups)

        stopped = docker.run(
            "exec",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _STOP_PROVIDER_PROCESSES_SCRIPT,
            PROVIDER_PROCESS_STOP_SILENT_MODE,
            check=False,
        )

        assert stopped.returncode == 0
        assert stopped.stdout == ""
        assert stopped.stderr == ""
        assert all(
            group == {"state": "Z", "threads": 1}
            for group in _read_agent_process_groups(docker, container_id)
        )
    finally:
        assert docker.force_remove_container(container_id)


def test_h2_process_control_is_not_shadowed_by_agent_workspace_sitecustomize(
    tmp_path: Path,
) -> None:
    docker = _docker_with_local_production_image(tmp_path)
    image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    assert image is not None
    container_id = _start_container(docker, image.content_id)
    try:
        docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            (
                "from pathlib import Path;"
                "Path('/workspace/sitecustomize.py').write_text("
                "\"import os\\nprint('0')\\nos._exit(0)\\n\""
                ")"
            ),
        )
        docker.run(
            "exec",
            "--detach",
            "--user",
            "10001:10001",
            container_id,
            "/bin/sleep",
            "120",
        )
        port = DockerProductionHookProviderProcessCommandPort(
            docker=docker,
            agent_container_name=container_id,
        )
        deadline = time.monotonic() + 3.0
        while True:
            if port.observe_provider_process_count(timeout_seconds=2.0) == 1:
                break
            if time.monotonic() >= deadline:
                pytest.fail("Agent process did not become observable")
            time.sleep(0.02)

        assert port.stop_provider_processes(timeout_seconds=3.0) == 1
        assert port.observe_provider_process_count(timeout_seconds=2.0) == 0
    finally:
        assert docker.force_remove_container(container_id)


def test_h2_process_control_targets_exact_real_agent_uid_only(
    tmp_path: Path,
) -> None:
    docker = _docker_with_local_production_image(tmp_path)
    image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    assert image is not None
    container_id = _start_container(docker, image.content_id)
    try:
        docker.run(
            "exec",
            "--detach",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            (
                "import os,time;"
                "from pathlib import Path;"
                "os.setresuid(0,0,10001);"
                "Path('/tmp/root-real-agent-saved.ready').write_text("
                "repr(os.getresuid())"
                ");"
                "time.sleep(120)"
            ),
        )
        deadline = time.monotonic() + 3.0
        while True:
            ready = docker.run(
                "exec",
                "--user",
                "0:0",
                container_id,
                "/usr/local/bin/python",
                "-I",
                "-c",
                (
                    "from pathlib import Path;"
                    "raise SystemExit(0 if "
                    "Path('/tmp/root-real-agent-saved.ready').is_file() else 1)"
                ),
                check=False,
            )
            if ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                pytest.fail("root-real synthetic process did not become ready")
            time.sleep(0.02)
        port = DockerProductionHookProviderProcessCommandPort(
            docker=docker,
            agent_container_name=container_id,
        )

        assert port.observe_provider_process_count(timeout_seconds=2.0) == 0
        assert port.stop_provider_processes(timeout_seconds=3.0) == 0
    finally:
        assert docker.force_remove_container(container_id)


def _run_claude_export(
    tmp_path: Path,
    document: dict[str, object],
) -> tuple[subprocess.CompletedProcess[str], bytes]:
    docker_path = shutil.which("docker")
    if docker_path is None:
        pytest.skip("Docker executable is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        docker_executable=docker_path,
    )
    try:
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pytest.skip("local provider feasibility image is unavailable")
    if image is None:
        pytest.skip("local provider feasibility image is unavailable")
    exact = json.dumps(
        document,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    container_id = _start_container(docker, image.content_id)
    try:
        docker.run(
            "exec",
            "--user",
            "0:0",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _CLAUDE_CREDENTIAL_WRITER_SCRIPT,
            base64.b64encode(exact).decode("ascii"),
        )
        completed = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _REUSABLE_CREDENTIAL_EXPORT_SCRIPT,
            "claude_code",
            "/credential-store/.claude/.credentials.json",
            json.dumps(_CLAUDE_ENVIRONMENT, separators=(",", ":")),
            check=False,
        )
        return completed, exact
    finally:
        assert docker.force_remove_container(container_id)


def _start_container(
    docker: IsolatedDockerClient,
    image_id: str,
    *,
    network_name: str = "none",
    network_alias: str | None = None,
) -> str:
    name = f"aml-d50-document-pipe-{uuid.uuid4().hex[:16]}"
    network_arguments = ["--network", network_name]
    if network_alias is not None:
        network_arguments.extend(("--network-alias", network_alias))
    container_id = docker.create_container(
        "create",
        "--name",
        name,
        "--pull",
        "never",
        "--read-only",
        *network_arguments,
        "--user",
        "0:0",
        "--tmpfs",
        "/credential-store:rw,nosuid,nodev,noexec,mode=0711,size=8m",
        "--tmpfs",
        "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=8m",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=8m",
        "--tmpfs",
        "/workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=8m",
        "--log-driver",
        "none",
        "--entrypoint",
        "/bin/sleep",
        image_id,
        "120",
    )
    try:
        docker.run("start", container_id)
        return container_id
    except BaseException:
        docker.force_remove_container(container_id)
        raise


def _docker_with_local_production_image(tmp_path: Path) -> IsolatedDockerClient:
    docker_path = shutil.which("docker")
    if docker_path is None:
        pytest.skip("Docker executable is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        docker_executable=docker_path,
    )
    try:
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pytest.skip("local provider feasibility image is unavailable")
    if image is None:
        pytest.skip("local provider feasibility image is unavailable")
    return docker


def _plan(
    container_id: str,
    *,
    provider: AgentProvider = AgentProvider.CODEX,
):
    identity = CodingTaskGatewayIdentity(
        identity_id=f"gateway-{provider.value}",
        coding_task_id="task-1",
        provider=provider,
    )
    target = ContainerCredentialStoreTarget(
        agent_container_id=container_id,
        gateway_identity=identity,
    )
    return build_provider_credential_plan(
        identity=identity,
        target=target,
        profile_contract_id=f"{provider.value}-project-oauth-v1",
        profile_content_sha256="a" * 64,
        requested_scopes=(
            CLAUDE_SUBSCRIPTION_SCOPES
            if provider is AgentProvider.CLAUDE_CODE
            else ("openid", "profile")
        ),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )


def _auth_json(*, duplicate_auth_mode: bool) -> bytearray:
    duplicate = b',\n  "auth_mode": "chatgpt"' if duplicate_auth_mode else b""
    return bytearray(
        b"{\n"
        b'  "tokens": {'
        b'"refresh_token":"synthetic-refresh-token-000001",'
        b'"id_token":"synthetic-id-token-0000000001",'
        b'"access_token":"synthetic-access-token-00000001",'
        b'"account_id":"synthetic-account-01"},\n'
        b'  "last_refresh": "2026-07-18T00:00:00Z",\n'
        b'  "OPENAI_API_KEY": null,\n'
        b'  "auth_mode": "chatgpt"' + duplicate + b"\n}\n"
    )


def _clear(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0
    value.clear()


def _read_agent_process_groups(
    docker: IsolatedDockerClient,
    container_id: str,
) -> list[dict[str, object]]:
    completed = docker.run(
        "exec",
        "--user",
        "0:0",
        container_id,
        "/usr/local/bin/python",
        "-I",
        "-c",
        _AGENT_UID_PROCESS_GROUPS_SCRIPT,
    )
    value = json.loads(completed.stdout)
    assert type(value) is list
    assert all(
        type(group) is dict
        and set(group) == {"state", "threads"}
        and type(group["state"]) is str
        and len(group["state"]) == 1
        and type(group["threads"]) is int
        and group["threads"] > 0
        for group in value
    )
    return value


_CLAUDE_ENVIRONMENT = (
    ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
    ("CLAUDE_CONFIG_DIR", "/home/agent/.claude"),
    ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/credential-store/.claude"),
    ("DISABLE_AUTOUPDATER", "1"),
    ("HTTPS_PROXY", "http://oauth:8082"),
    ("HTTP_PROXY", "http://oauth:8082"),
)
_DIRECTORY_LAYOUT_SCRIPT = """
import json
import os

print(json.dumps({
    "config": sorted(os.listdir("/home/agent/.claude")),
    "secure": sorted(os.listdir("/credential-store/.claude")),
}, sort_keys=True, separators=(",", ":")))
""".strip()
_CLAUDE_CREDENTIAL_WRITER_SCRIPT = r"""
import base64
import os
import sys

content = base64.b64decode(sys.argv[1], validate=True)
root = "/credential-store/.claude"
path = root + "/.credentials.json"
os.mkdir(root, 0o700)
descriptor = os.open(
    path,
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
    0o600,
)
try:
    os.fchmod(descriptor, 0o600)
    os.fchown(descriptor, 10001, 10001)
    os.write(descriptor, content)
    os.fsync(descriptor)
finally:
    os.close(descriptor)
directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
try:
    os.fsync(directory)
finally:
    os.close(directory)
os.chown(root, 10001, 10001)
""".strip()
_AGENT_UID_PROCESS_COUNT_SCRIPT = """
from pathlib import Path

count = 0
for item in Path('/proc').iterdir():
    if not item.name.isdigit():
        continue
    try:
        lines = (item / 'status').read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        continue
    for line in lines:
        if line.startswith('Uid:') and int(line.split()[1]) == 10001:
            count += 1
            break
print(count)
""".strip()
_AGENT_UID_PROCESS_STATES_SCRIPT = """
import json
from pathlib import Path

states = []
for item in Path('/proc').iterdir():
    if not item.name.isdigit():
        continue
    try:
        lines = (item / 'status').read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        continue
    owner = None
    state = None
    for line in lines:
        if line.startswith('Uid:'):
            owner = int(line.split()[1])
        elif line.startswith('State:'):
            state = line.split()[1]
    if owner == 10001 and state is not None:
        states.append(state)
print(json.dumps(sorted(states), separators=(",", ":")))
""".strip()
_AGENT_UID_PROCESS_GROUPS_SCRIPT = """
import json
from pathlib import Path

groups = []
for item in Path('/proc').iterdir():
    if not item.name.isdigit():
        continue
    try:
        lines = (item / 'status').read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        continue
    owner = None
    state = None
    threads = None
    for line in lines:
        if line.startswith('Uid:'):
            owner = int(line.split()[1])
        elif line.startswith('State:'):
            state = line.split()[1]
        elif line.startswith('Threads:'):
            threads = int(line.split()[1])
    if owner == 10001 and state is not None and threads is not None:
        groups.append({'state': state, 'threads': threads})
print(json.dumps(groups, sort_keys=True, separators=(",", ":")))
""".strip()
_MULTITHREADED_ZOMBIE_LEADER_SCRIPT = """
import ctypes
import threading
import time

worker = threading.Thread(target=lambda: time.sleep(120))
worker.start()
ctypes.CDLL(None).pthread_exit(None)
""".strip()
_CONNECT_PROXY_OBSERVER_SCRIPT = r"""
import os
import socket
from pathlib import Path

server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("0.0.0.0", 8082))
server.listen(1)
Path("/tmp/proxy-ready").write_text("ready")
connection, _address = server.accept()
try:
    request = bytearray()
    while b"\r\n\r\n" not in request:
        chunk = connection.recv(1024)
        if not chunk or len(request) + len(chunk) > 4096:
            raise RuntimeError
        request.extend(chunk)
    first_line = bytes(request).split(b"\r\n", 1)[0]
    if first_line != b"CONNECT platform.claude.com:443 HTTP/1.1":
        raise RuntimeError
    descriptor = os.open(
        "/tmp/proxy-observation",
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )
    try:
        os.write(descriptor, b"CONNECT platform.claude.com:443")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    connection.sendall(
        b"HTTP/1.1 502 Bad Gateway\r\n"
        b"Connection: close\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
finally:
    connection.close()
    server.close()
""".strip()
