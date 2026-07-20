from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_safety_skeleton import check

IMAGE_CONTENT_ID = "sha256:" + ("a" * 64)
CONTAINER_NAME = "agent-memory-lab-feasibility-create-timeout"
VALID_SAFETY_PROBE = {
    "home": "/home/agent",
    "home_is_tmpfs": True,
    "home_writable": True,
    "host_credentials_absent": True,
    "network_denied": True,
    "run_recorder_absent": True,
}


def test_container_create_command_forbids_image_pull() -> None:
    name = "safety-check"
    arguments = check.build_container_create_arguments(
        name,
        image_content_id=IMAGE_CONTENT_ID,
    )

    pull_index = arguments.index("--pull")
    assert arguments[pull_index + 1] == "never"
    assert pull_index < arguments.index(IMAGE_CONTENT_ID)
    assert check.IMAGE not in arguments
    assert f"{check.OWNERSHIP_LABEL_KEY}={name}" in arguments
    assert "--mount" not in arguments
    assert "--volume" not in arguments
    assert "-v" not in arguments


def test_safety_probe_rejects_a_nonzero_container_exit_and_still_cleans_up(
    tmp_path: Path,
) -> None:
    observed: list[tuple[str, ...]] = []
    container_id = "f" * 64

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, container_id + "\n", "")
        if arguments[0] == "start":
            return subprocess.CompletedProcess(command, 0, "", "")
        if arguments[0] == "wait":
            return subprocess.CompletedProcess(command, 0, "137\n", "")
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, container_id + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=boundary_runner)

    with pytest.raises(RuntimeError, match="exit status"):
        check.run_safety_probe_container(
            docker=docker,
            name="safety-nonzero-exit",
            image_content_id=IMAGE_CONTENT_ID,
        )

    assert ("rm", "--force", container_id) in observed


@pytest.mark.parametrize("mount_location", ("host_config", "runtime"))
def test_safety_assertions_detect_every_docker_bind_mount_surface(
    mount_location: str,
) -> None:
    bind_mount = {"Type": "bind", "Source": "/host/credentials", "Target": "/leak"}
    host_config_mounts = [bind_mount] if mount_location == "host_config" else []
    runtime_mounts = [bind_mount] if mount_location == "runtime" else []
    inspection = {
        "HostConfig": {
            "Binds": None,
            "Mounts": host_config_mounts,
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Tmpfs": {"/home/agent": "", "/tmp": ""},
        },
        "Mounts": runtime_mounts,
    }

    assertions = check.build_safety_assertions(inspection, VALID_SAFETY_PROBE)

    assert assertions["no_bind_mounts"] is False


def test_safety_create_timeout_reconciles_absence_without_deleting_by_name(
    tmp_path: Path,
) -> None:
    observed: list[tuple[str, ...]] = []

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[0] == "create":
            raise subprocess.TimeoutExpired(command, timeout=15)
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(
                command,
                1,
                "",
                f"Error: No such container: {arguments[-1]}",
            )
        if arguments[:2] == ("container", "inspect"):
            return subprocess.CompletedProcess(
                command,
                1,
                "",
                f"Error: No such container: {arguments[-1]}",
            )
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        runner=boundary_runner,
        sleeper=lambda _: None,
        ambiguous_create_reconciliation_seconds=0,
    )

    with pytest.raises(subprocess.TimeoutExpired):
        check.run_safety_probe_container(
            docker=docker,
            name=CONTAINER_NAME,
            image_content_id=IMAGE_CONTENT_ID,
        )

    assert observed.count(("container", "inspect", CONTAINER_NAME)) == 2
    assert not any(arguments[:2] == ("rm", "--force") for arguments in observed)


@pytest.mark.parametrize(
    "probe",
    (
        {key: value for key, value in VALID_SAFETY_PROBE.items() if key != "network_denied"},
        {**VALID_SAFETY_PROBE, "network_mode_none": True},
        {**VALID_SAFETY_PROBE, "network_denied": 1},
    ),
)
def test_safety_probe_rejects_missing_extra_or_non_boolean_fields(
    probe: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        check.validate_safety_probe(probe)
