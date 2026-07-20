from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_readonly_finalization import check

IMAGE_CONTENT_ID = "sha256:" + ("b" * 64)
CONTAINER_ID = "c" * 64
CONTAINER_NAME = "agent-memory-lab-readonly-finalization-create-timeout"
VALID_FINALIZATION_PROBE = {
    "candidate_read_only": True,
    "candidate_unchanged": True,
    "memory_flushed": True,
    "model_gateway_denied": True,
    "network_denied": True,
}


def test_finalization_run_command_forbids_image_pull(tmp_path: Path) -> None:
    name = "finalization-check"
    arguments = check.build_finalization_create_arguments(
        name=name,
        image_content_id=IMAGE_CONTENT_ID,
        model_gateway_port=43210,
        candidate=tmp_path / "candidate",
        memory=tmp_path / "memory",
    )

    pull_index = arguments.index("--pull")
    assert arguments[pull_index + 1] == "never"
    assert pull_index < arguments.index(IMAGE_CONTENT_ID)
    assert check.IMAGE not in arguments
    assert f"{check.OWNERSHIP_LABEL_KEY}={name}" in arguments


def test_finalization_timeout_force_removes_container_and_proves_absence(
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
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[:2] == ("start", "--attach"):
            raise subprocess.TimeoutExpired(command, timeout=15)
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        runner=boundary_runner,
    )

    with pytest.raises(subprocess.TimeoutExpired):
        check.run_finalization_probe_container(
            docker=docker,
            name="finalization-check",
            image_content_id=IMAGE_CONTENT_ID,
            model_gateway_port=43210,
            candidate=tmp_path / "candidate",
            memory=tmp_path / "memory",
        )

    assert ("rm", "--force", CONTAINER_ID) in observed
    assert (
        "ps",
        "--all",
        "--quiet",
        "--no-trunc",
        "--filter",
        f"id={CONTAINER_ID}",
    ) in observed


def test_finalization_create_timeout_reconciles_absence_without_deleting_by_name(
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
        check.run_finalization_probe_container(
            docker=docker,
            name=CONTAINER_NAME,
            image_content_id=IMAGE_CONTENT_ID,
            model_gateway_port=43210,
            candidate=tmp_path / "candidate",
            memory=tmp_path / "memory",
        )

    assert observed.count(("container", "inspect", CONTAINER_NAME)) == 2
    assert not any(arguments[:2] == ("rm", "--force") for arguments in observed)


@pytest.mark.parametrize(
    "probe",
    (
        {key: value for key, value in VALID_FINALIZATION_PROBE.items() if key != "memory_flushed"},
        {**VALID_FINALIZATION_PROBE, "model_usage_zero": True},
        {**VALID_FINALIZATION_PROBE, "memory_flushed": 1},
    ),
)
def test_finalization_probe_rejects_missing_extra_or_non_boolean_fields(
    probe: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        check.validate_finalization_probe(probe)
