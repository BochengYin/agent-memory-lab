"""Credential-free preflight for the pinned provider CLI feasibility image."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "agent-memory-lab.provider-cli-preflight/v1"
EXPECTED_IMAGE_OS = "linux"
SUPPORTED_IMAGE_PLATFORMS = {"linux/amd64", "linux/arm64"}
EXPECTED_CLAUDE_VERSION = "2.1.185"
EXPECTED_CODEX_VERSION = "0.144.1"
IMAGE = (
    "agent-memory-lab-provider-cli-feasibility:"
    f"claude-{EXPECTED_CLAUDE_VERSION}-codex-{EXPECTED_CODEX_VERSION}"
)
EXPECTED_CLAUDE_VERSION_OUTPUT = f"{EXPECTED_CLAUDE_VERSION} (Claude Code)"
EXPECTED_CODEX_VERSION_OUTPUT = f"codex-cli {EXPECTED_CODEX_VERSION}"
CONTAINER_MEMORY_LIMIT = "512m"
CONTAINER_CPU_LIMIT = "1"
CONTAINER_HARD_TIMEOUT_SECONDS = 25
DOCKER_CLIENT_TIMEOUT_SECONDS = 30

PROBE_KEYS = {
    "claude_version_matches",
    "codex_version_matches",
    "codex_hooks_stable",
    "claude_init_only_hook_observed",
    "provider_credentials_absent",
}

CHECK_KEYS = (
    "docker_cli_available",
    "docker_daemon_available",
    "image_available",
    "image_os_linux",
    "image_content_id_recorded",
    "network_mode_none_configured",
    "host_mounts_absent_configured",
    "read_only_root_configured",
    "docker_log_driver_none_configured",
    "model_turn_command_absent",
    "claude_version_matches",
    "codex_version_matches",
    "codex_hooks_stable",
    "claude_init_only_hook_observed",
    "provider_credentials_absent",
    "container_removed",
)

PROBE_SCRIPT_TEMPLATE = r"""
claude_version_matches=false
codex_version_matches=false
codex_hooks_stable=false
claude_init_only_hook_observed=false
provider_credentials_absent=false

mkdir -p "$CODEX_HOME" "$CLAUDE_CONFIG_DIR"

if [ "$(claude --version 2>/dev/null)" = "__EXPECTED_CLAUDE_VERSION_OUTPUT__" ]; then
    claude_version_matches=true
fi
if [ "$(codex --version 2>/dev/null)" = "__EXPECTED_CODEX_VERSION_OUTPUT__" ]; then
    codex_version_matches=true
fi
if codex features list 2>/dev/null \
    | grep -Eq '^hooks[[:space:]]+stable[[:space:]]+true$'; then
    codex_hooks_stable=true
fi

printf '#!/bin/sh\nprintf observed > /tmp/session-start-marker\n' \
    > /tmp/session-start-hook.sh
chmod 700 /tmp/session-start-hook.sh
printf '%s%s' \
    '{"hooks":{"SessionStart":[{"matcher":"startup","hooks":[' \
    '{"type":"command","command":"/tmp/session-start-hook.sh"}]}]}}' \
    > /tmp/claude-settings.json
if claude --init-only \
    --settings /tmp/claude-settings.json \
    --setting-sources "" \
    --output-format stream-json \
    --include-hook-events \
    >/dev/null 2>/dev/null \
    && [ "$(cat /tmp/session-start-marker 2>/dev/null)" = "observed" ]; then
    claude_init_only_hook_observed=true
fi

if [ ! -e "$HOME/.claude/.credentials.json" ] \
    && [ ! -e "$CODEX_HOME/auth.json" ] \
    && [ "${ANTHROPIC_API_KEY+x}" != x ] \
    && [ "${ANTHROPIC_AUTH_TOKEN+x}" != x ] \
    && [ "${CLAUDE_CODE_OAUTH_TOKEN+x}" != x ] \
    && [ "${OPENAI_API_KEY+x}" != x ] \
    && [ "${OPENAI_ACCESS_TOKEN+x}" != x ] \
    && [ "${CODEX_API_KEY+x}" != x ]; then
    provider_credentials_absent=true
fi

printf '{"claude_init_only_hook_observed":%s,' "$claude_init_only_hook_observed"
printf '"claude_version_matches":%s,' "$claude_version_matches"
printf '"codex_hooks_stable":%s,' "$codex_hooks_stable"
printf '"codex_version_matches":%s,' "$codex_version_matches"
printf '"provider_credentials_absent":%s}\n' "$provider_credentials_absent"
"""
PROBE_SCRIPT = PROBE_SCRIPT_TEMPLATE.replace(
    "__EXPECTED_CLAUDE_VERSION_OUTPUT__", EXPECTED_CLAUDE_VERSION_OUTPUT
).replace("__EXPECTED_CODEX_VERSION_OUTPUT__", EXPECTED_CODEX_VERSION_OUTPUT)


def _new_result() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "gate": "unexpected_error",
        "expected": {
            "image": IMAGE,
            "image_os": EXPECTED_IMAGE_OS,
            "claude_cli": EXPECTED_CLAUDE_VERSION,
            "codex_cli": EXPECTED_CODEX_VERSION,
        },
        "resolved": {
            "image_platform": "unavailable",
            "image_id": "unavailable",
        },
        "checks": {key: False for key in CHECK_KEYS},
    }


def _run_docker(
    executable: str,
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str],
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [executable, *arguments],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        env=dict(environment),
    )


def _container_arguments(name: str, image_content_id: str) -> list[str]:
    return [
        "run",
        "--rm",
        "--name",
        name,
        "--label",
        "agent-memory-lab.feasibility=provider-cli-preflight",
        "--pull",
        "never",
        "--network",
        "none",
        "--log-driver",
        "none",
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "128",
        "--memory",
        CONTAINER_MEMORY_LIMIT,
        "--cpus",
        CONTAINER_CPU_LIMIT,
        "--tmpfs",
        "/home/agent:rw,noexec,nosuid,size=16m,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/tmp:rw,exec,nosuid,size=16m,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/workspace:rw,noexec,nosuid,size=16m,uid=10001,gid=10001,mode=0700",
        "--env",
        "HOME=/home/agent",
        "--env",
        "CLAUDE_CONFIG_DIR=/home/agent/.claude",
        "--env",
        "CODEX_HOME=/home/agent/.codex",
        "--workdir",
        "/workspace",
        image_content_id,
        "timeout",
        "--signal=KILL",
        f"{CONTAINER_HARD_TIMEOUT_SECONDS}s",
        "sh",
        "-c",
        PROBE_SCRIPT,
    ]


def _parse_probe(stdout: str) -> dict[str, bool] | None:
    try:
        parsed = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict) or set(parsed) != PROBE_KEYS:
        return None
    if any(type(value) is not bool for value in parsed.values()):
        return None
    return parsed


def _is_sha256_image_id(value: str) -> bool:
    prefix = "sha256:"
    digest = value.removeprefix(prefix)
    return (
        value.startswith(prefix)
        and len(digest) == 64
        and all(character in "0123456789abcdef" for character in digest)
    )


def _container_absence_is_proven(inspection: subprocess.CompletedProcess[str], name: str) -> bool:
    return inspection.returncode != 0 and f"No such container: {name}" in inspection.stderr


def _emit(result: Mapping[str, Any], exit_code: int) -> int:
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return exit_code


def main() -> int:
    result = _new_result()
    checks: dict[str, bool] = result["checks"]
    docker = shutil.which("docker")
    if docker is None:
        result.update(status="blocked", gate="docker_cli_missing")
        return _emit(result, 2)
    checks["docker_cli_available"] = True

    try:
        with tempfile.TemporaryDirectory(
            prefix="agent-memory-lab-provider-preflight-client-"
        ) as temporary:
            client_root = Path(temporary)
            client_home = client_root / "home"
            docker_config = client_root / "docker-config"
            client_home.mkdir(mode=0o700)
            docker_config.mkdir(mode=0o700)
            environment = {
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "HOME": str(client_home),
                "DOCKER_CONFIG": str(docker_config),
            }

            daemon = _run_docker(
                docker,
                ["version", "--format", "{{.Server.Version}}"],
                environment=environment,
                timeout_seconds=10,
            )
            if daemon.returncode != 0:
                result.update(status="blocked", gate="docker_daemon_unavailable")
                return _emit(result, 2)
            checks["docker_daemon_available"] = True

            image = _run_docker(
                docker,
                [
                    "image",
                    "inspect",
                    IMAGE,
                    "--format",
                    "{{.Os}}/{{.Architecture}} {{.Id}}",
                ],
                environment=environment,
                timeout_seconds=10,
            )
            if image.returncode != 0:
                result.update(status="blocked", gate="pinned_image_missing")
                return _emit(result, 2)
            checks["image_available"] = True
            resolved_image = image.stdout.strip().split()
            if (
                len(resolved_image) == 2
                and resolved_image[0] in SUPPORTED_IMAGE_PLATFORMS
                and _is_sha256_image_id(resolved_image[1])
            ):
                resolved_platform, resolved_image_id = resolved_image
                result["resolved"]["image_platform"] = resolved_platform
                result["resolved"]["image_id"] = resolved_image_id
                checks["image_os_linux"] = True
                checks["image_content_id_recorded"] = True
            else:
                result["resolved"]["image_platform"] = "unsupported"
                result["resolved"]["image_id"] = "unsupported"
                result.update(status="failed", gate="contract_mismatch")
                return _emit(result, 1)

            checks.update(
                network_mode_none_configured=True,
                host_mounts_absent_configured=True,
                read_only_root_configured=True,
                docker_log_driver_none_configured=True,
                model_turn_command_absent=True,
            )
            name = f"agent-memory-lab-provider-preflight-{uuid.uuid4().hex[:12]}"
            probe: subprocess.CompletedProcess[str] | None = None
            timed_out = False
            try:
                probe = _run_docker(
                    docker,
                    _container_arguments(name, resolved_image_id),
                    environment=environment,
                    timeout_seconds=DOCKER_CLIENT_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                _run_docker(
                    docker,
                    ["container", "rm", "--force", name],
                    environment=environment,
                    timeout_seconds=10,
                )
                inspection = _run_docker(
                    docker,
                    ["container", "inspect", name],
                    environment=environment,
                    timeout_seconds=10,
                )
                checks["container_removed"] = _container_absence_is_proven(inspection, name)

            if not checks["container_removed"]:
                result.update(status="failed", gate="container_cleanup_failed")
                return _emit(result, 1)
            if timed_out:
                result.update(status="failed", gate="probe_timeout")
                return _emit(result, 1)
            if probe is None or probe.returncode != 0:
                result.update(status="failed", gate="probe_failed")
                return _emit(result, 1)

            parsed_probe = _parse_probe(probe.stdout)
            if parsed_probe is None:
                result.update(status="failed", gate="probe_schema_invalid")
                return _emit(result, 1)
            checks.update(parsed_probe)
            if not all(checks.values()):
                result.update(status="failed", gate="contract_mismatch")
                return _emit(result, 1)

            result.update(status="passed", gate="none")
            return _emit(result, 0)
    except (OSError, subprocess.TimeoutExpired):
        result.update(status="blocked", gate="docker_control_unavailable")
        return _emit(result, 2)
    except Exception:
        result.update(status="failed", gate="unexpected_error")
        return _emit(result, 1)


if __name__ == "__main__":
    sys.exit(main())
