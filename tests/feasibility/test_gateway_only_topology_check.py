from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CHECK = (
    REPOSITORY_ROOT
    / "tools"
    / "feasibility_checks"
    / "container_execution_gateway_only_topology"
    / "check.py"
)

EXPECTED_CHECKS = {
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
}


def _credential_free_subprocess_environment() -> dict[str, str]:
    environment = {name: os.environ[name] for name in ("PATH", "TMPDIR") if name in os.environ}
    local_docker_host = os.environ.get("DOCKER_HOST")
    if local_docker_host is not None and local_docker_host.startswith("unix://"):
        environment["DOCKER_HOST"] = local_docker_host
    return environment


def _load_check_module() -> ModuleType:
    module_name = "test_gateway_only_topology_check_module"
    spec = importlib.util.spec_from_file_location(module_name, CHECK)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class _FakeDockerCleanup:
    def __init__(
        self,
        *,
        remove_returncode: int,
        inspect_returncode: int,
        inspect_stderr: str = "",
    ) -> None:
        self.remove_returncode = remove_returncode
        self.inspect_returncode = inspect_returncode
        self.inspect_stderr = inspect_stderr
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self,
        arguments: Sequence[str],
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(arguments)
        self.calls.append(command)
        is_remove = "rm" in command
        return subprocess.CompletedProcess(
            command,
            self.remove_returncode if is_remove else self.inspect_returncode,
            "",
            "" if is_remove else self.inspect_stderr,
        )


@pytest.mark.parametrize(
    ("remove_function", "inspect_kind", "inspect_error"),
    (
        (
            "_remove_containers",
            "container",
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
        ),
        (
            "_remove_networks",
            "network",
            "unauthorized: authentication required",
        ),
        (
            "_remove_containers",
            "container",
            "error during connect: Docker context endpoint is unavailable",
        ),
    ),
)
def test_cleanup_does_not_treat_generic_docker_inspect_failure_as_removal(
    monkeypatch: pytest.MonkeyPatch,
    remove_function: str,
    inspect_kind: str,
    inspect_error: str,
) -> None:
    check_module = _load_check_module()
    fake_docker = _FakeDockerCleanup(
        remove_returncode=1,
        inspect_returncode=1,
        inspect_stderr=inspect_error,
    )
    monkeypatch.setattr(check_module, "_run", fake_docker)

    removed = getattr(check_module, remove_function)(check_module._DockerNames.create())

    assert removed is False
    assert any(call[1:3] == (inspect_kind, "inspect") for call in fake_docker.calls)


@pytest.mark.parametrize("remove_function", ("_remove_containers", "_remove_networks"))
def test_cleanup_accepts_successful_remove_without_requiring_inspect(
    monkeypatch: pytest.MonkeyPatch,
    remove_function: str,
) -> None:
    check_module = _load_check_module()
    fake_docker = _FakeDockerCleanup(remove_returncode=0, inspect_returncode=0)
    monkeypatch.setattr(check_module, "_run", fake_docker)

    removed = getattr(check_module, remove_function)(check_module._DockerNames.create())

    assert removed is True
    assert all("rm" in call for call in fake_docker.calls)


@pytest.mark.parametrize(
    ("remove_function", "typed_not_found"),
    (
        ("_remove_containers", "Error response from daemon: No such container: {name}"),
        ("_remove_networks", "Error response from daemon: network {name} not found"),
    ),
)
def test_cleanup_accepts_typed_docker_not_found_as_removal_evidence(
    monkeypatch: pytest.MonkeyPatch,
    remove_function: str,
    typed_not_found: str,
) -> None:
    check_module = _load_check_module()
    names = check_module._DockerNames.create()

    class TypedNotFoundDocker(_FakeDockerCleanup):
        def __call__(
            self,
            arguments: Sequence[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            completed = super().__call__(arguments, **kwargs)
            if "inspect" not in arguments:
                return completed
            return subprocess.CompletedProcess(
                completed.args,
                completed.returncode,
                completed.stdout,
                typed_not_found.format(name=arguments[3]),
            )

    fake_docker = TypedNotFoundDocker(remove_returncode=1, inspect_returncode=1)
    monkeypatch.setattr(check_module, "_run", fake_docker)

    removed = getattr(check_module, remove_function)(names)

    assert removed is True


@pytest.mark.parametrize(
    "malformed_evidence",
    (
        {"grant_records": []},
        {
            "state": "REVOKED",
            "current_grant": "grant-1",
            "coding_task_identity": "task-1",
            "identities_seen": ["task-1"],
            "grants": ["grant-1"],
            "grant_records": {"grant-1": {"transitions": "REVOKED"}},
            "active_request_count": 0,
            "usage_by_grant": {},
            "rejected_during_revoking": True,
            "cancelled_grants": [],
            "late_usage_grants": [],
            "routes_by_grant": {},
            "events": [],
        },
    ),
)
def test_gateway_nested_evidence_schema_fails_closed(malformed_evidence: object) -> None:
    check_module = _load_check_module()

    with pytest.raises(check_module.TopologyCheckFailed, match="evidence was invalid"):
        check_module._validate_gateway_evidence(malformed_evidence)


def test_unexpected_check_error_is_sanitized_to_fixed_failure_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_module = _load_check_module()

    def expose_sensitive_error(
        environment: object,
    ) -> tuple[dict[str, object], int]:
        del environment
        raise RuntimeError("sensitive synthetic provider output")

    monkeypatch.setattr(
        check_module,
        "_run_check_with_isolated_docker_client",
        expose_sensitive_error,
    )

    result, exit_code = check_module.run_check()

    assert exit_code == 1
    assert result == check_module._base_result()
    assert "sensitive" not in json.dumps(result)


def test_isolated_docker_environment_does_not_copy_or_mutate_host_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check_module = _load_check_module()
    credential_sentinel = "synthetic-host-provider-credential"
    monkeypatch.setenv("OPENAI_API_KEY", credential_sentinel)
    before = dict(os.environ)

    with check_module._isolated_docker_client_environment() as isolated:
        assert set(isolated) <= {
            "DOCKER_CONFIG",
            "DOCKER_HOST",
            "HOME",
            "PATH",
            "TMPDIR",
        }
        assert credential_sentinel not in isolated.values()
        assert dict(os.environ) == before

    assert dict(os.environ) == before


def test_gateway_only_topology_isolates_docker_client_home_from_host_credentials(
    tmp_path: Path,
) -> None:
    host_home = tmp_path / "host-home"
    host_docker_config = tmp_path / "host-docker-config"
    host_home_config = host_home / ".docker" / "config.json"
    host_home_config.parent.mkdir(parents=True)
    host_docker_config.mkdir()
    credential_sentinel = "synthetic-host-docker-credential"
    host_home_config.write_text(credential_sentinel, encoding="utf-8")
    (host_docker_config / "config.json").write_text(
        credential_sentinel,
        encoding="utf-8",
    )

    invocation_log = tmp_path / "docker-invocations.jsonl"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        """#!/usr/bin/env python3
import json
import os
from pathlib import Path

candidates = (
    Path(os.environ["DOCKER_CONFIG"]) / "config.json",
    Path(os.environ["HOME"]) / ".docker" / "config.json",
)
credential_read = any(
    candidate.is_file()
    and "synthetic-host-docker-credential" in candidate.read_text(encoding="utf-8")
    for candidate in candidates
)
with Path(__INVOCATION_LOG__).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({
        "credential_read": credential_read,
        "docker_config": os.environ.get("DOCKER_CONFIG"),
        "home": os.environ.get("HOME"),
    }, sort_keys=True) + "\\n")
raise SystemExit(1)
""".replace("__INVOCATION_LOG__", repr(str(invocation_log))),
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)

    environment = _credential_free_subprocess_environment()
    environment.update(
        {
            "DOCKER_CONFIG": str(host_docker_config),
            "HOME": str(host_home),
            "PATH": f"{fake_bin}{os.pathsep}{environment['PATH']}",
        }
    )
    completed = subprocess.run(
        [sys.executable, str(CHECK)],
        cwd=REPOSITORY_ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )

    assert completed.stderr == ""
    assert credential_sentinel not in completed.stdout
    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert result["status"] == "failed"
    invocations = [
        json.loads(line) for line in invocation_log.read_text(encoding="utf-8").splitlines()
    ]
    assert invocations
    assert not any(invocation["credential_read"] for invocation in invocations)
    assert all(invocation["home"] != str(host_home) for invocation in invocations)
    assert all(invocation["docker_config"] != str(host_docker_config) for invocation in invocations)


def _docker_fixture_available() -> bool:
    with tempfile.TemporaryDirectory(prefix="aml-gateway-test-docker-client-") as directory:
        root = Path(directory)
        home = root / "home"
        docker_config = root / "docker-config"
        home.mkdir()
        docker_config.mkdir()
        environment = {name: os.environ[name] for name in ("PATH", "TMPDIR") if name in os.environ}
        environment.update(
            {
                "DOCKER_CONFIG": str(docker_config),
                "HOME": str(home),
            }
        )
        local_docker_host = os.environ.get("DOCKER_HOST")
        if local_docker_host is not None and local_docker_host.startswith("unix://"):
            environment["DOCKER_HOST"] = local_docker_host
        try:
            daemon = subprocess.run(
                ["docker", "version", "--format", "{{.Server.Version}}"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
                env=environment,
            )
            image = subprocess.run(
                [
                    "docker",
                    "image",
                    "inspect",
                    "python:3.11-alpine",
                    "--format",
                    "{{.Id}} {{.Os}}/{{.Architecture}}",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
                env=environment,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return False
        return daemon.returncode == 0 and image.returncode == 0


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and cached python:3.11-alpine image",
)
def test_gateway_only_topology_proves_attempt_revocation_and_network_isolation() -> None:
    environment = _credential_free_subprocess_environment()
    environment.update(
        {
            "ANTHROPIC_API_KEY": "synthetic-host-secret-must-not-be-forwarded",
            "CLAUDE_CODE_OAUTH_TOKEN": "synthetic-host-secret-must-not-be-forwarded",
            "OPENAI_API_KEY": "synthetic-host-secret-must-not-be-forwarded",
        }
    )

    completed = subprocess.run(
        [sys.executable, str(CHECK)],
        cwd=REPOSITORY_ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=45,
        env=environment,
    )

    assert completed.stderr == ""
    assert "synthetic-host-secret" not in completed.stdout
    result = json.loads(completed.stdout)
    failed_checks = [name for name, passed in result["checks"].items() if not passed]
    assert completed.returncode == 0, failed_checks
    assert result["schema_version"] == "agent-memory-lab.gateway-only-topology/v1"
    assert result["status"] == "passed"
    assert result["gate"] == "none"
    assert set(result["checks"]) == EXPECTED_CHECKS
    assert all(result["checks"].values())
