from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import (
    AMBIGUOUS_CREATE_RECONCILIATION_SECONDS,
    DOCKER_COMMAND_TIMEOUT_SECONDS,
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)

PROVIDER_CREDENTIAL_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_ACCESS_TOKEN",
    "CODEX_API_KEY",
)
IMAGE_CONTENT_ID = "sha256:" + ("d" * 64)
CONTAINER_ID = "e" * 64
CONTAINER_NAME = "agent-memory-lab-ambiguous-create"
OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
CHECK_SCRIPTS = (
    "tools/feasibility_checks/container_execution_safety_skeleton/check.py",
    "tools/feasibility_checks/container_execution_readonly_finalization/check.py",
)


def test_ambiguous_create_reconciliation_window_covers_the_command_timeout() -> None:
    assert AMBIGUOUS_CREATE_RECONCILIATION_SECONDS >= DOCKER_COMMAND_TIMEOUT_SECONDS


@pytest.mark.parametrize("relative_script", CHECK_SCRIPTS)
def test_check_module_loads_outside_the_repository_working_directory(
    tmp_path: Path,
    relative_script: str,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    script = repository_root / relative_script
    loader = """
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("feasibility_check_under_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)
"""

    completed = subprocess.run(
        [sys.executable, "-c", loader, str(script)],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_docker_client_uses_an_isolated_minimal_environment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", "/host/home-must-not-be-used")
    monkeypatch.setenv("DOCKER_CONFIG", "/host/docker-config-must-not-be-used")
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote-daemon-must-not-be-used:2376")
    for name in PROVIDER_CREDENTIAL_VARIABLES:
        monkeypatch.setenv(name, "synthetic-secret-must-not-be-forwarded")

    observed: dict[str, object] = {}

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        observed["command"] = command
        observed["environment"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 0, "[]\n", "")

    client_root = tmp_path / "docker-client"
    docker = IsolatedDockerClient(client_root, runner=boundary_runner)
    docker.run("image", "inspect", "local-image", check=False)

    assert observed["command"] == ["docker", "image", "inspect", "local-image"]
    assert observed["environment"] == {
        "PATH": os.environ["PATH"],
        "HOME": str(client_root / "home"),
        "DOCKER_CONFIG": str(client_root / "docker-config"),
    }
    assert stat.S_IMODE((client_root / "home").stat().st_mode) == 0o700
    assert stat.S_IMODE((client_root / "docker-config").stat().st_mode) == 0o700


def test_local_image_resolution_returns_immutable_id_and_platform(tmp_path: Path) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            0,
            f"{IMAGE_CONTENT_ID}\tlinux\tarm64\n",
            "",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    image = docker.resolve_local_image("mutable:tag")

    assert image is not None
    assert image.content_id == IMAGE_CONTENT_ID
    assert image.platform == "linux/arm64"


def test_local_image_resolution_distinguishes_missing_image_from_daemon_failure(
    tmp_path: Path,
) -> None:
    responses = iter(
        (
            subprocess.CompletedProcess([], 1, "", "Error: No such image: mutable:tag"),
            subprocess.CompletedProcess([], 1, "", "Cannot connect to the Docker daemon"),
        )
    )

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        response = next(responses)
        return subprocess.CompletedProcess(
            command,
            response.returncode,
            response.stdout,
            response.stderr,
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.resolve_local_image("mutable:tag") is None
    with pytest.raises(RuntimeError, match="image inspection failed"):
        docker.resolve_local_image("mutable:tag")


def test_container_absence_proof_fails_closed_when_docker_ps_fails(tmp_path: Path) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if command[1:3] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 1, "", "remove failed")
        if kwargs["check"]:
            raise subprocess.CalledProcessError(125, command, stderr="daemon unavailable")
        raise AssertionError(command)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(subprocess.CalledProcessError):
        docker.force_remove_container(CONTAINER_ID)


def test_container_removal_timeout_retries_and_proves_absence(tmp_path: Path) -> None:
    observed: list[tuple[str, ...]] = []
    removal_attempts = 0
    absence_checks = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal absence_checks, removal_attempts
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[:2] == ("rm", "--force"):
            removal_attempts += 1
            if removal_attempts == 1:
                raise subprocess.TimeoutExpired(command, timeout=15)
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            absence_checks += 1
            stdout = CONTAINER_ID + "\n" if absence_checks == 1 else ""
            return subprocess.CompletedProcess(command, 0, stdout, "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.force_remove_container(CONTAINER_ID)
    assert removal_attempts == 2
    assert absence_checks == 2


def test_container_absence_check_timeout_uses_the_remaining_removal_attempt(
    tmp_path: Path,
) -> None:
    removal_attempts = 0
    absence_checks = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal absence_checks, removal_attempts
        arguments = tuple(command[1:])
        if arguments[:2] == ("rm", "--force"):
            removal_attempts += 1
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            absence_checks += 1
            if absence_checks == 1:
                raise subprocess.TimeoutExpired(command, timeout=15)
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.force_remove_container(CONTAINER_ID)
    assert removal_attempts == 2
    assert absence_checks == 2


def test_container_creation_rejects_an_image_style_sha256_identifier(tmp_path: Path) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "sha256:" + CONTAINER_ID + "\n", "")

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="container id"):
        docker.create_container("create", IMAGE_CONTENT_ID)


def test_ambiguous_create_reconciliation_removes_a_late_owned_container_by_id(
    tmp_path: Path,
) -> None:
    observed: list[tuple[str, ...]] = []
    now = [0.0]

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[:2] == ("container", "inspect"):
            if now[0] < 3.0:
                return subprocess.CompletedProcess(command, 1, "", "No such container")
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": CONTAINER_ID,
                            "Name": f"/{CONTAINER_NAME}",
                            "Image": IMAGE_CONTENT_ID,
                            "Config": {"Labels": {OWNERSHIP_LABEL_KEY: CONTAINER_NAME}},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
    )

    assert docker.force_remove_container(
        None,
        fallback_identity=_expected_container_identity(),
    )
    assert ("rm", "--force", CONTAINER_ID) in observed
    assert ("rm", "--force", CONTAINER_NAME) not in observed


def test_ambiguous_create_reconciliation_refuses_a_name_collision(tmp_path: Path) -> None:
    observed: list[tuple[str, ...]] = []

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                [
                    {
                        "Id": CONTAINER_ID,
                        "Name": f"/{CONTAINER_NAME}",
                        "Image": IMAGE_CONTENT_ID,
                        "Config": {"Labels": {OWNERSHIP_LABEL_KEY: "someone-else"}},
                    }
                ]
            ),
            "",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="label"):
        docker.force_remove_container(
            None,
            fallback_identity=_expected_container_identity(),
        )

    assert not any(arguments[:2] == ("rm", "--force") for arguments in observed)


def test_ambiguous_create_inspect_timeout_retries_within_the_deadline(
    tmp_path: Path,
) -> None:
    now = [0.0]
    inspections = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal inspections
        arguments = tuple(command[1:])
        if arguments[:2] == ("container", "inspect"):
            inspections += 1
            if inspections == 1:
                raise subprocess.TimeoutExpired(command, timeout=15)
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": CONTAINER_ID,
                            "Name": f"/{CONTAINER_NAME}",
                            "Image": IMAGE_CONTENT_ID,
                            "Config": {"Labels": {OWNERSHIP_LABEL_KEY: CONTAINER_NAME}},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
    )

    assert docker.force_remove_container(
        None,
        fallback_identity=_expected_container_identity(),
    )
    assert inspections == 2


def _expected_container_identity() -> ExpectedContainerIdentity:
    return ExpectedContainerIdentity(
        name=CONTAINER_NAME,
        image_content_id=IMAGE_CONTENT_ID,
        ownership_label_key=OWNERSHIP_LABEL_KEY,
        ownership_label_value=CONTAINER_NAME,
    )
