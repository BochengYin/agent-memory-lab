from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_hook_init_only import (
    codex_workspace_write_sandbox_check as sandbox_check,
)

IMAGE_CONTENT_ID = "sha256:" + "1" * 64


def _staged_seccomp_path(arguments: list[str]) -> Path | None:
    values = tuple(
        arguments[index + 1]
        for index, value in enumerate(arguments[:-1])
        if value == "--security-opt" and arguments[index + 1].startswith("seccomp=")
    )
    if not values:
        return None
    assert len(values) == 1
    path = Path(values[0].removeprefix("seccomp="))
    assert path.is_file()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == (
        sandbox_check.CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256
    )
    return path


def _completed(
    arguments: list[str],
    *,
    returncode: int,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        arguments,
        returncode,
        stdout,
        stderr,
    )


def test_check_passes_with_the_exact_profile_when_docker_default_is_blocked(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []
    staged_paths: list[Path] = []

    def runner(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        staged_path = _staged_seccomp_path(arguments)
        if staged_path is not None:
            staged_paths.append(staged_path)
            return _completed(arguments, returncode=0)
        if arguments[-3:] == ["--entrypoint", "/usr/bin/true", IMAGE_CONTENT_ID]:
            return _completed(arguments, returncode=0)
        return _completed(
            arguments,
            returncode=1,
            stderr=(
                "bwrap: No permissions to create a new namespace, likely because "
                "the kernel does not allow non-privileged user namespaces.\n"
            ),
        )

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=runner)

    payload, exit_code = sandbox_check.run_bound_check(
        docker=docker,
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert exit_code == 0
    assert payload == {
        "schema_version": sandbox_check.SCHEMA_VERSION,
        "status": "passed",
        "gate": "none",
        "resolved_image_content_id": IMAGE_CONTENT_ID,
        "approved_seccomp_profile": {
            "contract_id": (sandbox_check.CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID),
            "content_sha256": (sandbox_check.CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256),
        },
        "docker_default_diagnostic": ("blocked_by_docker_default_seccomp"),
        "checks": {
            "credential_or_host_path_supplied": False,
            "docker_default_inner_sandbox_available": False,
            "docker_default_seccomp_blocker_classified": True,
            "exact_profile_inner_sandbox_available": True,
            "outer_container_command_available": True,
            "raw_process_output_persisted": False,
        },
    }
    assert "bwrap:" not in repr(payload)
    assert len(calls) == 3
    assert len(staged_paths) == 1
    assert not staged_paths[0].exists()
    assert sum(sum(value.startswith("seccomp=") for value in call) for call in calls) == 1
    assert all("seccomp=unconfined" not in call for call in calls)
    assert all(
        "--network" in call and call[call.index("--network") + 1] == "none" for call in calls
    )
    assert all(
        "--cap-drop" in call and call[call.index("--cap-drop") + 1] == "ALL" for call in calls
    )
    assert all(
        "--security-opt" in call
        and "no-new-privileges" in call
        and "--privileged" not in call
        and "--mount" not in call
        and "--volume" not in call
        and "-v" not in call
        and all("/credential-store" not in value for value in call)
        for call in calls
    )
    assert all("CODEX_HOME=/home/agent" in call for call in calls)
    assert all("CODEX_HOME=/home/agent/.codex" not in call for call in calls)


def test_check_passes_when_workspace_write_works_under_the_exact_outer_boundary(
    tmp_path: Path,
) -> None:
    def runner(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return _completed(arguments, returncode=0)

    payload, exit_code = sandbox_check.run_bound_check(
        docker=IsolatedDockerClient(tmp_path / "docker-client", runner=runner),
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert exit_code == 0
    assert payload["status"] == "passed"
    assert payload["gate"] == "none"
    assert payload["checks"] == {
        "credential_or_host_path_supplied": False,
        "docker_default_inner_sandbox_available": True,
        "docker_default_seccomp_blocker_classified": False,
        "exact_profile_inner_sandbox_available": True,
        "outer_container_command_available": True,
        "raw_process_output_persisted": False,
    }
    assert payload["docker_default_diagnostic"] == "available"


def test_unclassified_docker_default_failure_is_diagnostic_only(
    tmp_path: Path,
) -> None:
    def runner(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if _staged_seccomp_path(arguments) is not None:
            return _completed(arguments, returncode=0)
        if arguments[-3:] == ["--entrypoint", "/usr/bin/true", IMAGE_CONTENT_ID]:
            return _completed(arguments, returncode=0)
        return _completed(arguments, returncode=9, stderr="unclassified diagnostic")

    payload, exit_code = sandbox_check.run_bound_check(
        docker=IsolatedDockerClient(tmp_path / "docker-client", runner=runner),
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert exit_code == 0
    assert payload["status"] == "passed"
    assert payload["gate"] == "none"
    assert payload["docker_default_diagnostic"] == "failed_unclassified"
    assert payload["checks"]["docker_default_inner_sandbox_available"] is False
    assert payload["checks"]["docker_default_seccomp_blocker_classified"] is False
    assert "unclassified diagnostic" not in repr(payload)


@pytest.mark.parametrize(
    ("failed_control", "expected_gate"),
    (
        (
            "exact_profile",
            "codex_workspace_write_approved_seccomp_unavailable",
        ),
        (
            "outer",
            "codex_workspace_write_outer_control_unavailable",
        ),
    ),
)
def test_exact_profile_and_outer_control_are_both_required(
    tmp_path: Path,
    failed_control: str,
    expected_gate: str,
) -> None:
    def runner(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        is_exact_profile = _staged_seccomp_path(arguments) is not None
        is_outer = arguments[-3:] == [
            "--entrypoint",
            "/usr/bin/true",
            IMAGE_CONTENT_ID,
        ]
        if (failed_control == "exact_profile" and is_exact_profile) or (
            failed_control == "outer" and is_outer
        ):
            return _completed(arguments, returncode=7, stderr="control failed")
        return _completed(arguments, returncode=0)

    payload, exit_code = sandbox_check.run_bound_check(
        docker=IsolatedDockerClient(tmp_path / "docker-client", runner=runner),
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert exit_code == 1
    assert payload["status"] == "failed"
    assert payload["gate"] == expected_gate
    assert "control failed" not in repr(payload)


def test_check_fails_closed_on_unclassified_or_nonempty_success_output(
    tmp_path: Path,
) -> None:
    calls = 0

    def runner(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _completed(arguments, returncode=2, stderr="unexpected sensitive detail")
        return _completed(arguments, returncode=0, stdout="unexpected")

    payload, exit_code = sandbox_check.run_bound_check(
        docker=IsolatedDockerClient(tmp_path / "docker-client", runner=runner),
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert exit_code == 1
    assert payload["status"] == "failed"
    assert payload["gate"] == "codex_workspace_write_probe_invalid"
    assert "sensitive" not in repr(payload)
    assert "unexpected" not in repr(payload)
    assert payload["approved_seccomp_profile"] == {
        "contract_id": sandbox_check.CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
        "content_sha256": (sandbox_check.CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256),
    }
