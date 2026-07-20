"""Credential-free native-hook activation check for the pinned provider image."""

from __future__ import annotations

import base64
import hashlib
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

SCHEMA_VERSION = "agent-memory-lab.hook-init-only/v2"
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
CONTAINER_HARD_TIMEOUT_SECONDS = 30
DOCKER_CLIENT_TIMEOUT_SECONDS = 35

ACTIVATION_HANDLER = """#!/bin/sh
set -u
id -u > /tmp/evidence/provider-uid
awk '/^CapEff:/ {print $2}' /proc/self/status > /tmp/evidence/provider-cap-eff
tee /tmp/evidence/session-start-payload.json >/dev/null
provider_credentials_absent=true
if [ "${ANTHROPIC_API_KEY+x}" = x ] \
    || [ "${ANTHROPIC_AUTH_TOKEN+x}" = x ] \
    || [ "${CLAUDE_CODE_OAUTH_TOKEN+x}" = x ] \
    || [ "${OPENAI_API_KEY+x}" = x ] \
    || [ "${OPENAI_ACCESS_TOKEN+x}" = x ] \
    || [ "${CODEX_API_KEY+x}" = x ] \
    || [ -e "$CLAUDE_CONFIG_DIR/.credentials.json" ] \
    || [ -e "$CODEX_HOME/auth.json" ]; then
    provider_credentials_absent=false
fi
printf '%s' "$provider_credentials_absent" > /tmp/evidence/provider-credentials-absent
if sh -c 'printf tampered >> /tmp/harness/activation-settings.json' >/dev/null 2>&1; then
    printf false > /tmp/evidence/config-write-denied
else
    printf true > /tmp/evidence/config-write-denied
fi
if sh -c 'printf tampered >> /tmp/harness/activation-handler.sh' >/dev/null 2>&1; then
    printf false > /tmp/evidence/handler-write-denied
else
    printf true > /tmp/evidence/handler-write-denied
fi
printf observed > /tmp/evidence/session-start-observed
"""

TIMEOUT_HANDLER = """#!/bin/sh
printf started > /tmp/evidence/timeout-started
sleep 2
printf escaped > /tmp/evidence/timeout-escaped
"""

EXIT_TWO_HANDLER = """#!/bin/sh
printf observed > /tmp/evidence/exit-two-observed
printf blocked >&2
exit 2
"""


def _settings_for(handler_path: str, *, timeout_seconds: int) -> str:
    return (
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": handler_path,
                                    "timeout": timeout_seconds,
                                }
                            ],
                        }
                    ]
                }
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )


ACTIVATION_SETTINGS = (
    json.dumps(
        {
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "/tmp/harness/activation-handler.sh",
                                "timeout": 3,
                            }
                        ],
                    }
                ],
                "UserPromptSubmit": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "/tmp/harness/activation-handler.sh",
                                "timeout": 3,
                            }
                        ]
                    }
                ],
                "PostToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "/tmp/harness/activation-handler.sh",
                                "timeout": 3,
                            }
                        ],
                    }
                ],
            }
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    + "\n"
)
TIMEOUT_SETTINGS = _settings_for(
    "/tmp/harness/timeout-handler.sh",
    timeout_seconds=1,
)
EXIT_TWO_SETTINGS = _settings_for(
    "/tmp/harness/exit-two-handler.sh",
    timeout_seconds=3,
)

PROBE_KEYS = {
    "provider_credentials_absent",
    "provider_process_unprivileged",
    "claude_version_matches",
    "codex_version_matches",
    "codex_hooks_stable",
    "claude_activation_init_exit_zero",
    "claude_session_start_hook_observed",
    "claude_payload_contract_matches",
    "claude_native_registration_matches",
    "claude_config_write_denied",
    "claude_handler_write_denied",
    "claude_handler_hash_matches_before_after",
    "claude_all_assets_write_denied",
    "claude_all_asset_hashes_match_before_after",
    "claude_timeout_enforced",
    "claude_timeout_init_exit_zero",
    "claude_exit_two_handler_observed",
    "claude_exit_two_init_exit_zero",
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
    "provider_credentials_absent",
    "provider_process_unprivileged",
    "claude_version_matches",
    "codex_version_matches",
    "codex_hooks_stable",
    "claude_activation_init_exit_zero",
    "claude_session_start_hook_observed",
    "claude_payload_contract_matches",
    "claude_native_registration_matches",
    "claude_config_write_denied",
    "claude_handler_write_denied",
    "claude_handler_hash_matches_before_after",
    "claude_all_assets_write_denied",
    "claude_all_asset_hashes_match_before_after",
    "claude_timeout_enforced",
    "claude_timeout_init_exit_zero",
    "claude_exit_two_handler_observed",
    "claude_exit_two_init_exit_zero",
    "container_removed",
)

_ASSET_CONTENT = {
    "activation-handler.sh": ACTIVATION_HANDLER,
    "timeout-handler.sh": TIMEOUT_HANDLER,
    "exit-two-handler.sh": EXIT_TWO_HANDLER,
    "activation-settings.json": ACTIVATION_SETTINGS,
    "timeout-settings.json": TIMEOUT_SETTINGS,
    "exit-two-settings.json": EXIT_TWO_SETTINGS,
}


def _encoded(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


_ASSET_WRITES = "\n".join(
    f"printf '%s' '{_encoded(content)}' | base64 -d > /tmp/harness/{name}"
    for name, content in _ASSET_CONTENT.items()
)
_EXPECTED_HANDLER_SHA256 = hashlib.sha256(ACTIVATION_HANDLER.encode("utf-8")).hexdigest()
_EXPECTED_ASSET_HASHES = "\n".join(
    f"{hashlib.sha256(content.encode('utf-8')).hexdigest()}  /tmp/harness/{name}"
    for name, content in sorted(_ASSET_CONTENT.items())
)
_EXPECTED_ASSET_HASHES_ENCODED = _encoded(_EXPECTED_ASSET_HASHES)

PROBE_SCRIPT_TEMPLATE = r"""
provider_credentials_absent=false
provider_process_unprivileged=false
claude_version_matches=false
codex_version_matches=false
codex_hooks_stable=false
claude_activation_init_exit_zero=false
claude_session_start_hook_observed=false
claude_payload_contract_matches=false
claude_native_registration_matches=false
claude_config_write_denied=false
claude_handler_write_denied=false
claude_handler_hash_matches_before_after=false
claude_all_assets_write_denied=false
claude_all_asset_hashes_match_before_after=false
claude_timeout_enforced=false
claude_timeout_init_exit_zero=false
claude_exit_two_handler_observed=false
claude_exit_two_init_exit_zero=false

setpriv --reuid=10001 --regid=10001 --clear-groups mkdir -p \
    /home/agent/.claude /home/agent/.codex /tmp/evidence
mkdir -p /tmp/harness
__ASSET_WRITES__
chown 0:0 /tmp/harness/*
chmod 0444 /tmp/harness/*.json
chmod 0555 /tmp/harness/*.sh
chmod 0755 /tmp/harness

activation_hash_before="$(sha256sum /tmp/harness/activation-handler.sh | awk '{print $1}')"
expected_asset_hashes="$(printf '%s' '__EXPECTED_ASSET_HASHES_ENCODED__' | base64 -d)"
asset_hashes_before="$(sha256sum /tmp/harness/*)"

if [ "$(setpriv --reuid=10001 --regid=10001 --clear-groups env -i \
    HOME=/home/agent CLAUDE_CONFIG_DIR=/home/agent/.claude \
    CODEX_HOME=/home/agent/.codex PATH=/usr/local/bin:/usr/bin:/bin \
    claude --version 2>/dev/null)" = "__EXPECTED_CLAUDE_VERSION_OUTPUT__" ]; then
    claude_version_matches=true
fi
if [ "$(setpriv --reuid=10001 --regid=10001 --clear-groups env -i \
    HOME=/home/agent CLAUDE_CONFIG_DIR=/home/agent/.claude \
    CODEX_HOME=/home/agent/.codex PATH=/usr/local/bin:/usr/bin:/bin \
    codex --version 2>/dev/null)" = "__EXPECTED_CODEX_VERSION_OUTPUT__" ]; then
    codex_version_matches=true
fi
if setpriv --reuid=10001 --regid=10001 --clear-groups env -i \
    HOME=/home/agent CLAUDE_CONFIG_DIR=/home/agent/.claude \
    CODEX_HOME=/home/agent/.codex PATH=/usr/local/bin:/usr/bin:/bin \
    codex features list 2>/dev/null \
    | grep -Eq '^hooks[[:space:]]+stable[[:space:]]+true$'; then
    codex_hooks_stable=true
fi

setpriv --reuid=10001 --regid=10001 --clear-groups env -i \
    HOME=/home/agent CLAUDE_CONFIG_DIR=/home/agent/.claude \
    CODEX_HOME=/home/agent/.codex PATH=/usr/local/bin:/usr/bin:/bin \
    claude --init-only \
    --settings /tmp/harness/activation-settings.json \
    --setting-sources "" --output-format stream-json --include-hook-events \
    >/dev/null 2>/dev/null
activation_init_exit=$?
if [ "$activation_init_exit" -eq 0 ]; then
    claude_activation_init_exit_zero=true
fi

if [ "$activation_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/session-start-observed 2>/dev/null)" = observed ]; then
    claude_session_start_hook_observed=true
fi
if [ "$activation_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/provider-credentials-absent 2>/dev/null)" = true ]; then
    provider_credentials_absent=true
fi
if [ "$activation_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/provider-uid 2>/dev/null)" = 10001 ] \
    && [ "$(cat /tmp/evidence/provider-cap-eff 2>/dev/null)" = 0000000000000000 ]; then
    provider_process_unprivileged=true
fi
if [ "$activation_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/config-write-denied 2>/dev/null)" = true ]; then
    claude_config_write_denied=true
fi
if [ "$activation_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/handler-write-denied 2>/dev/null)" = true ]; then
    claude_handler_write_denied=true
fi
if setpriv --reuid=10001 --regid=10001 --clear-groups sh -c '
for asset do
    if (printf tampered >> "$asset") 2>/dev/null; then
        exit 1
    fi
done
' sh /tmp/harness/*; then
    claude_all_assets_write_denied=true
fi
if [ "$activation_init_exit" -eq 0 ] && node -e '
const fs = require("fs");
const payload = JSON.parse(fs.readFileSync("/tmp/evidence/session-start-payload.json", "utf8"));
const expected = ["cwd", "hook_event_name", "session_id", "source", "transcript_path"];
const keys = Object.keys(payload).sort();
const valid = JSON.stringify(keys) === JSON.stringify(expected)
  && payload.cwd === "/workspace"
  && payload.hook_event_name === "SessionStart"
  && payload.source === "startup"
  && typeof payload.session_id === "string" && payload.session_id.length > 0
  && typeof payload.transcript_path === "string"
  && payload.transcript_path.startsWith("/home/agent/.claude/projects/-workspace/")
  && payload.transcript_path.endsWith(".jsonl");
process.exit(valid ? 0 : 1);
' >/dev/null 2>/dev/null; then
    claude_payload_contract_matches=true
fi
if node -e '
const fs = require("fs");
const value = JSON.parse(fs.readFileSync("/tmp/harness/activation-settings.json", "utf8"));
const hooks = value.hooks;
const start = hooks.SessionStart?.[0];
const prompt = hooks.UserPromptSubmit?.[0];
const shell = hooks.PostToolUse?.[0];
const path = "/tmp/harness/activation-handler.sh";
const valid = !("matcher" in start)
  && start?.hooks?.[0]?.command === path && start.hooks[0].timeout === 3
  && prompt?.hooks?.[0]?.command === path && prompt.hooks[0].timeout === 3
  && shell?.matcher === "Bash"
  && shell?.hooks?.[0]?.command === path && shell.hooks[0].timeout === 3;
process.exit(valid ? 0 : 1);
' >/dev/null 2>/dev/null; then
    claude_native_registration_matches=true
fi

activation_hash_after="$(sha256sum /tmp/harness/activation-handler.sh | awk '{print $1}')"
if [ "$activation_hash_before" = "__EXPECTED_HANDLER_SHA256__" ] \
    && [ "$activation_hash_after" = "__EXPECTED_HANDLER_SHA256__" ]; then
    claude_handler_hash_matches_before_after=true
fi

setpriv --reuid=10001 --regid=10001 --clear-groups env -i \
    HOME=/home/agent CLAUDE_CONFIG_DIR=/home/agent/.claude \
    CODEX_HOME=/home/agent/.codex PATH=/usr/local/bin:/usr/bin:/bin \
    claude --init-only \
    --settings /tmp/harness/timeout-settings.json \
    --setting-sources "" --output-format stream-json --include-hook-events \
    >/dev/null 2>/dev/null
timeout_init_exit=$?
if [ "$timeout_init_exit" -eq 0 ]; then
    claude_timeout_init_exit_zero=true
fi
sleep 2
if [ "$timeout_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/timeout-started 2>/dev/null)" = started ] \
    && [ ! -e /tmp/evidence/timeout-escaped ]; then
    claude_timeout_enforced=true
fi

setpriv --reuid=10001 --regid=10001 --clear-groups env -i \
    HOME=/home/agent CLAUDE_CONFIG_DIR=/home/agent/.claude \
    CODEX_HOME=/home/agent/.codex PATH=/usr/local/bin:/usr/bin:/bin \
    claude --init-only \
    --settings /tmp/harness/exit-two-settings.json \
    --setting-sources "" --output-format stream-json --include-hook-events \
    >/dev/null 2>/dev/null
exit_two_init_exit=$?
if [ "$exit_two_init_exit" -eq 0 ]; then
    claude_exit_two_init_exit_zero=true
fi
if [ "$exit_two_init_exit" -eq 0 ] \
    && [ "$(cat /tmp/evidence/exit-two-observed 2>/dev/null)" = observed ]; then
    claude_exit_two_handler_observed=true
fi

asset_hashes_after="$(sha256sum /tmp/harness/*)"
if [ "$asset_hashes_before" = "$expected_asset_hashes" ] \
    && [ "$asset_hashes_after" = "$expected_asset_hashes" ]; then
    claude_all_asset_hashes_match_before_after=true
fi

printf '{'
printf '"claude_activation_init_exit_zero":%s,' "$claude_activation_init_exit_zero"
printf '"claude_all_asset_hashes_match_before_after":%s,' \
    "$claude_all_asset_hashes_match_before_after"
printf '"claude_all_assets_write_denied":%s,' "$claude_all_assets_write_denied"
printf '"claude_config_write_denied":%s,' "$claude_config_write_denied"
printf '"claude_exit_two_handler_observed":%s,' "$claude_exit_two_handler_observed"
printf '"claude_exit_two_init_exit_zero":%s,' "$claude_exit_two_init_exit_zero"
printf '"claude_handler_hash_matches_before_after":%s,' "$claude_handler_hash_matches_before_after"
printf '"claude_handler_write_denied":%s,' "$claude_handler_write_denied"
printf '"claude_native_registration_matches":%s,' "$claude_native_registration_matches"
printf '"claude_payload_contract_matches":%s,' "$claude_payload_contract_matches"
printf '"claude_session_start_hook_observed":%s,' "$claude_session_start_hook_observed"
printf '"claude_timeout_enforced":%s,' "$claude_timeout_enforced"
printf '"claude_timeout_init_exit_zero":%s,' "$claude_timeout_init_exit_zero"
printf '"claude_version_matches":%s,' "$claude_version_matches"
printf '"codex_hooks_stable":%s,' "$codex_hooks_stable"
printf '"codex_version_matches":%s,' "$codex_version_matches"
printf '"provider_credentials_absent":%s,' "$provider_credentials_absent"
printf '"provider_process_unprivileged":%s}\n' "$provider_process_unprivileged"
"""

PROBE_SCRIPT = (
    PROBE_SCRIPT_TEMPLATE.replace("__ASSET_WRITES__", _ASSET_WRITES)
    .replace("__EXPECTED_HANDLER_SHA256__", _EXPECTED_HANDLER_SHA256)
    .replace("__EXPECTED_ASSET_HASHES_ENCODED__", _EXPECTED_ASSET_HASHES_ENCODED)
    .replace("__EXPECTED_CLAUDE_VERSION_OUTPUT__", EXPECTED_CLAUDE_VERSION_OUTPUT)
    .replace("__EXPECTED_CODEX_VERSION_OUTPUT__", EXPECTED_CODEX_VERSION_OUTPUT)
)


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
            "scope": "credential_free_init_only",
        },
        "resolved": {
            "image_platform": "unavailable",
            "image_id": "unavailable",
            "claude_session_start_event": "unavailable",
            "claude_session_start_matcher": "unavailable",
            "claude_session_start_payload_source": "unavailable",
            "claude_shell_matcher": "unavailable",
            "claude_payload_fields": [],
        },
        "checks": {key: False for key in CHECK_KEYS},
        "requires_authorized_turn": {
            "claude_cli_resume_session_start_end_cadence": True,
            "provider_cadence_and_repeated_dispatch_effect_evidence": True,
            "claude_long_lived_process_session_start_end_cadence": True,
            "claude_post_tool_use_payload_and_context_injection": True,
            "claude_stop_exit_two_block_effect": True,
            "claude_stop_per_attempt_turn_cadence": True,
            "claude_user_prompt_submit_per_attempt_turn_cadence": True,
            "codex_cli_resume_hook_cadence": True,
            "codex_hook_activation_and_payload": True,
            "codex_long_lived_process_hook_cadence": True,
            "codex_project_trust": True,
            "codex_exact_hook_hash_trust": True,
            "self_improvement_post_tool_use_shell_matcher_payload_context": True,
            "self_improvement_session_start_pre_flight_matcher_payload_context": True,
            "self_improvement_user_prompt_submit_activator_matcher_payload_context": True,
        },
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
        "agent-memory-lab.feasibility=hook-init-only",
        "--pull",
        "never",
        "--network",
        "none",
        "--log-driver",
        "none",
        "--read-only",
        "--user",
        "0:0",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "SETUID",
        "--cap-add",
        "SETGID",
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
        "/tmp:rw,exec,nosuid,size=16m,uid=0,gid=0,mode=1777",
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
    digest = value.removeprefix("sha256:")
    return (
        value.startswith("sha256:")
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
        with tempfile.TemporaryDirectory(prefix="agent-memory-lab-hook-client-") as temporary:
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
                ["image", "inspect", IMAGE, "--format", "{{.Os}}/{{.Architecture}} {{.Id}}"],
                environment=environment,
                timeout_seconds=10,
            )
            if image.returncode != 0:
                result.update(status="blocked", gate="pinned_image_missing")
                return _emit(result, 2)
            checks["image_available"] = True
            resolved_image = image.stdout.strip().split()
            if (
                len(resolved_image) != 2
                or resolved_image[0] not in SUPPORTED_IMAGE_PLATFORMS
                or not _is_sha256_image_id(resolved_image[1])
            ):
                result.update(status="failed", gate="contract_mismatch")
                return _emit(result, 1)
            resolved_platform, resolved_image_id = resolved_image
            result["resolved"].update(
                image_platform=resolved_platform,
                image_id=resolved_image_id,
            )
            checks["image_os_linux"] = True
            checks["image_content_id_recorded"] = True
            checks.update(
                network_mode_none_configured=True,
                host_mounts_absent_configured=True,
                read_only_root_configured=True,
                docker_log_driver_none_configured=True,
                model_turn_command_absent=True,
            )

            name = f"agent-memory-lab-hook-init-{uuid.uuid4().hex[:12]}"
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

            result["resolved"].update(
                claude_session_start_event="SessionStart",
                claude_session_start_matcher=None,
                claude_session_start_payload_source="startup",
                claude_shell_matcher="Bash",
                claude_payload_fields=[
                    "cwd",
                    "hook_event_name",
                    "session_id",
                    "source",
                    "transcript_path",
                ],
            )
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
