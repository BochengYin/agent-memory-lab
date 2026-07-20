"""Credential-free probe for Codex workspace-write inside the H2 outer boundary."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
    CodexWorkspaceWriteSeccompError,
    staged_codex_workspace_write_seccomp_security_opt,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.production_runtime_image.constants import DEFAULT_IMAGE_TAG

SCHEMA_VERSION = "agent-memory-lab.codex-workspace-write-sandbox/v2"
_MAXIMUM_PROBE_OUTPUT_BYTES = 4096
_BWRAP_FAILURE_FRAGMENTS = (
    "bwrap: No permissions to create a new namespace",
    "non-privileged user namespaces",
)
_COMMON_RUN_ARGUMENTS = (
    "run",
    "--rm",
    "--read-only",
    "--network",
    "none",
    "--user",
    "10001:10001",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--pids-limit",
    "512",
    "--memory",
    "2g",
    "--cpus",
    "2",
    "--tmpfs",
    "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=64m",
    "--tmpfs",
    "/workspace:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700,size=256m",
    "--tmpfs",
    "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777,size=64m",
    "--workdir",
    "/workspace",
    "--env",
    "HOME=/home/agent",
    "--env",
    "CODEX_HOME=/home/agent",
)


def run_check() -> tuple[dict[str, object], int]:
    """Run three local-only commands without a credential, network, or model."""

    docker_executable = shutil.which("docker")
    if docker_executable is None or not Path(docker_executable).is_absolute():
        return _failed("docker_cli_missing"), 1
    with tempfile.TemporaryDirectory(prefix="aml-codex-sandbox-client-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=docker_executable,
        )
        try:
            image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
        except (RuntimeError, subprocess.SubprocessError):
            return _failed("local_image_inspection_failed"), 1
        if image is None:
            return _failed("local_image_missing"), 1
        return run_bound_check(
            docker=docker,
            image_content_id=image.content_id,
        )


def run_bound_check(
    *,
    docker: IsolatedDockerClient,
    image_content_id: str,
) -> tuple[dict[str, object], int]:
    """Classify the exact sandbox boundary without retaining process output."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    _require_image_content_id(image_content_id)
    docker_default_arguments = (
        *_COMMON_RUN_ARGUMENTS,
        "--entrypoint",
        "codex",
        image_content_id,
        "sandbox",
        "/usr/bin/true",
    )
    outer_arguments = (
        *_COMMON_RUN_ARGUMENTS,
        "--entrypoint",
        "/usr/bin/true",
        image_content_id,
    )
    try:
        docker_default = docker.run(
            *docker_default_arguments,
            check=False,
            timeout_seconds=30,
        )
        with staged_codex_workspace_write_seccomp_security_opt() as security_opt:
            exact_profile = docker.run(
                *_COMMON_RUN_ARGUMENTS,
                "--security-opt",
                security_opt,
                "--entrypoint",
                "codex",
                image_content_id,
                "sandbox",
                "/usr/bin/true",
                check=False,
                timeout_seconds=30,
            )
        outer = docker.run(*outer_arguments, check=False, timeout_seconds=30)
    except CodexWorkspaceWriteSeccompError:
        return _failed("approved_seccomp_profile_unavailable"), 1
    except (RuntimeError, subprocess.SubprocessError):
        return _failed("codex_workspace_write_probe_unavailable"), 1

    docker_default_available = _clean_success(docker_default)
    exact_profile_available = _clean_success(exact_profile)
    outer_available = _clean_success(outer)
    docker_default_blocker_classified = (
        not docker_default_available
        and docker_default.returncode != 0
        and docker_default.stdout == ""
        and _bounded(docker_default.stderr)
        and all(fragment in docker_default.stderr for fragment in _BWRAP_FAILURE_FRAGMENTS)
    )
    docker_default_diagnostic = (
        "available"
        if docker_default_available
        else (
            "blocked_by_docker_default_seccomp"
            if docker_default_blocker_classified
            else "failed_unclassified"
        )
    )
    checks = {
        "credential_or_host_path_supplied": False,
        "docker_default_inner_sandbox_available": docker_default_available,
        "docker_default_seccomp_blocker_classified": (docker_default_blocker_classified),
        "exact_profile_inner_sandbox_available": exact_profile_available,
        "outer_container_command_available": outer_available,
        "raw_process_output_persisted": False,
    }
    if exact_profile_available and outer_available:
        return (
            _result(
                image_content_id=image_content_id,
                status="passed",
                gate="none",
                checks=checks,
                docker_default_diagnostic=docker_default_diagnostic,
            ),
            0,
        )
    if not exact_profile_available and outer_available:
        return (
            _result(
                image_content_id=image_content_id,
                status="failed",
                gate="codex_workspace_write_approved_seccomp_unavailable",
                checks=checks,
                docker_default_diagnostic=docker_default_diagnostic,
            ),
            1,
        )
    if exact_profile_available and not outer_available:
        return (
            _result(
                image_content_id=image_content_id,
                status="failed",
                gate="codex_workspace_write_outer_control_unavailable",
                checks=checks,
                docker_default_diagnostic=docker_default_diagnostic,
            ),
            1,
        )
    return (
        _result(
            image_content_id=image_content_id,
            status="failed",
            gate="codex_workspace_write_probe_invalid",
            checks=checks,
            docker_default_diagnostic=docker_default_diagnostic,
        ),
        1,
    )


def _clean_success(result: subprocess.CompletedProcess[str]) -> bool:
    return (
        type(result) is subprocess.CompletedProcess
        and result.returncode == 0
        and result.stdout == ""
        and result.stderr == ""
    )


def _bounded(value: object) -> bool:
    return type(value) is str and len(value.encode("utf-8")) <= _MAXIMUM_PROBE_OUTPUT_BYTES


def _result(
    *,
    image_content_id: str,
    status: str,
    gate: str,
    checks: dict[str, bool],
    docker_default_diagnostic: str,
) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "gate": gate,
        "resolved_image_content_id": image_content_id,
        "approved_seccomp_profile": _approved_seccomp_profile(),
        "docker_default_diagnostic": docker_default_diagnostic,
        "checks": checks,
    }


def _failed(gate: str) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "gate": gate,
        "approved_seccomp_profile": _approved_seccomp_profile(),
    }


def _approved_seccomp_profile() -> dict[str, str]:
    return {
        "contract_id": CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
        "content_sha256": CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
    }


def _require_image_content_id(value: str) -> None:
    digest = value.removeprefix("sha256:") if type(value) is str else ""
    if (
        not value.startswith("sha256:")
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        raise ValueError("image_content_id must be one sha256 content id")


def main() -> int:
    payload, exit_code = run_check()
    print(
        json.dumps(
            payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
