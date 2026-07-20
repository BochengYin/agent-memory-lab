from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tools.feasibility_checks.container_execution_hook_init_only import check

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CHECK = REPOSITORY_ROOT / "tools/feasibility_checks/container_execution_hook_init_only/check.py"

EXPECTED_CHECKS = {
    "docker_cli_available": True,
    "docker_daemon_available": True,
    "image_available": True,
    "image_os_linux": True,
    "image_content_id_recorded": True,
    "network_mode_none_configured": True,
    "host_mounts_absent_configured": True,
    "read_only_root_configured": True,
    "docker_log_driver_none_configured": True,
    "model_turn_command_absent": True,
    "provider_credentials_absent": True,
    "provider_process_unprivileged": True,
    "claude_version_matches": True,
    "codex_version_matches": True,
    "codex_hooks_stable": True,
    "claude_activation_init_exit_zero": True,
    "claude_session_start_hook_observed": True,
    "claude_payload_contract_matches": True,
    "claude_native_registration_matches": True,
    "claude_config_write_denied": True,
    "claude_handler_write_denied": True,
    "claude_handler_hash_matches_before_after": True,
    "claude_all_assets_write_denied": True,
    "claude_all_asset_hashes_match_before_after": True,
    "claude_timeout_enforced": True,
    "claude_timeout_init_exit_zero": True,
    "claude_exit_two_handler_observed": True,
    "claude_exit_two_init_exit_zero": True,
    "container_removed": True,
}

EXPECTED = {
    "schema_version": "agent-memory-lab.hook-init-only/v2",
    "status": "passed",
    "gate": "none",
    "expected": {
        "image": "agent-memory-lab-provider-cli-feasibility:claude-2.1.185-codex-0.144.1",
        "image_os": "linux",
        "claude_cli": "2.1.185",
        "codex_cli": "0.144.1",
        "scope": "credential_free_init_only",
    },
    "resolved": {
        "image_platform": "linux/arm64",
        "image_id": "sha256:" + "a" * 64,
        "claude_session_start_event": "SessionStart",
        "claude_session_start_matcher": None,
        "claude_session_start_payload_source": "startup",
        "claude_shell_matcher": "Bash",
        "claude_payload_fields": [
            "cwd",
            "hook_event_name",
            "session_id",
            "source",
            "transcript_path",
        ],
    },
    "checks": EXPECTED_CHECKS,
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


def _write_fake_docker(tmp_path: Path, *, mode: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "docker-calls.jsonl"
    executable = tmp_path / "docker"
    probe = {
        key: value
        for key, value in EXPECTED_CHECKS.items()
        if key
        not in {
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
            "container_removed",
        }
    }
    if mode == "contract_mismatch":
        probe["claude_handler_hash_matches_before_after"] = False
    if mode == "init_exit_mismatch":
        probe["claude_activation_init_exit_zero"] = False
    executable.write_text(
        f"""#!{Path(sys.executable).resolve()}
import json
import os
import sys
arguments = sys.argv[1:]
provider_environment = [name for name in (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY", "OPENAI_ACCESS_TOKEN", "CODEX_API_KEY",
) if name in os.environ]
with open({str(log_path)!r}, "a", encoding="utf-8") as stream:
    stream.write(json.dumps({{"arguments": arguments,
        "provider_environment": provider_environment,
        "home": os.environ.get("HOME"),
        "docker_config": os.environ.get("DOCKER_CONFIG")}}) + "\\n")
if arguments[:2] == ["version", "--format"]:
    print("26.1.0"); raise SystemExit(0)
if arguments[:2] == ["image", "inspect"]:
    if {mode!r} == "image_missing": raise SystemExit(1)
    print("linux/arm64 sha256:" + "a" * 64); raise SystemExit(0)
if arguments[:1] == ["run"]:
    if {mode!r} == "malformed_probe":
        print("untrusted provider output must stay hidden"); raise SystemExit(0)
    print(json.dumps({probe!r}, sort_keys=True))
    print("provider raw output must stay hidden", file=sys.stderr); raise SystemExit(0)
if arguments[:2] == ["container", "rm"]: raise SystemExit(0)
if arguments[:2] == ["container", "inspect"]:
    print(f"Error response from daemon: No such container: {{arguments[2]}}", file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(90)
""",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    return log_path


def _run_check(tmp_path: Path, *, mode: str) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    log_path = _write_fake_docker(tmp_path, mode=mode)
    environment = {
        "PATH": str(tmp_path),
        "ANTHROPIC_API_KEY": "synthetic-secret-must-not-be-forwarded",
        "ANTHROPIC_AUTH_TOKEN": "synthetic-secret-must-not-be-forwarded",
        "CLAUDE_CODE_OAUTH_TOKEN": "synthetic-secret-must-not-be-forwarded",
        "OPENAI_API_KEY": "synthetic-secret-must-not-be-forwarded",
        "OPENAI_ACCESS_TOKEN": "synthetic-secret-must-not-be-forwarded",
        "CODEX_API_KEY": "synthetic-secret-must-not-be-forwarded",
    }
    completed = subprocess.run(
        [sys.executable, str(CHECK)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        env=environment,
    )
    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    return completed, calls


def test_hook_init_only_reports_sanitized_success_and_explicit_turn_boundaries(
    tmp_path: Path,
) -> None:
    completed, calls = _run_check(tmp_path, mode="success")

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert json.loads(completed.stdout) == EXPECTED
    assert "provider raw output" not in completed.stdout
    assert "synthetic-secret" not in completed.stdout
    assert all(call["provider_environment"] == [] for call in calls)
    assert all(call["home"] != os.environ.get("HOME") for call in calls)

    arguments = next(call["arguments"] for call in calls if call["arguments"][0] == "run")
    assert EXPECTED["resolved"]["image_id"] in arguments
    assert EXPECTED["expected"]["image"] not in arguments
    assert _option_value(arguments, "--network") == "none"
    assert _option_value(arguments, "--log-driver") == "none"
    assert _option_value(arguments, "--pull") == "never"
    assert _option_value(arguments, "--user") == "0:0"
    assert _option_value(arguments, "--cap-drop") == "ALL"
    assert [
        arguments[index + 1] for index, value in enumerate(arguments) if value == "--cap-add"
    ] == ["SETUID", "SETGID"]
    assert _option_value(arguments, "--security-opt") == "no-new-privileges"
    assert "--read-only" in arguments
    assert "--mount" not in arguments and "--volume" not in arguments and "-v" not in arguments

    probe_script = arguments[-1]
    assert probe_script.count("claude --init-only") == 3
    assert "activation_init_exit=$?" in probe_script
    assert "timeout_init_exit=$?" in probe_script
    assert "exit_two_init_exit=$?" in probe_script
    assert 'if [ "$activation_init_exit" -eq 0 ]; then' in probe_script
    assert 'if [ "$timeout_init_exit" -eq 0 ]; then' in probe_script
    assert 'if [ "$exit_two_init_exit" -eq 0 ]; then' in probe_script
    assert "setpriv --reuid=10001 --regid=10001 --clear-groups" in probe_script
    assert "claude --version" in probe_script
    assert "codex --version" in probe_script
    assert "codex features list" in probe_script
    activation_settings = json.loads(check.ACTIVATION_SETTINGS)
    assert "matcher" not in activation_settings["hooks"]["SessionStart"][0]
    assert activation_settings["hooks"]["PostToolUse"][0]["matcher"] == "Bash"
    assert "claude -p" not in probe_script
    assert "codex exec" not in probe_script
    assert "--dangerously-bypass-hook-trust" not in probe_script
    assert "login" not in probe_script


def test_hook_init_only_uses_owned_read_only_assets_and_a_hard_deadline(
    tmp_path: Path,
) -> None:
    _, calls = _run_check(tmp_path, mode="success")
    arguments = next(call["arguments"] for call in calls if call["arguments"][0] == "run")

    assert _option_value(arguments, "--pids-limit") == "128"
    assert _option_value(arguments, "--memory") == "512m"
    assert _option_value(arguments, "--cpus") == "1"
    image_position = arguments.index(EXPECTED["resolved"]["image_id"])
    assert arguments[image_position + 1 : image_position + 6] == [
        "timeout",
        "--signal=KILL",
        "30s",
        "sh",
        "-c",
    ]
    probe_script = arguments[-1]
    assert "chown 0:0" in probe_script
    assert "chmod 0444" in probe_script
    assert "chmod 0555" in probe_script
    timeout_settings = json.loads(check.TIMEOUT_SETTINGS)
    assert timeout_settings["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] == 1
    assert "sha256sum" in probe_script
    assert "expected_asset_hashes" in probe_script
    assert "asset_hashes_before" in probe_script
    assert "asset_hashes_after" in probe_script
    assert "for asset do" in probe_script


def test_hook_init_only_fails_closed_without_echoing_untrusted_output(tmp_path: Path) -> None:
    mismatch, _ = _run_check(tmp_path / "mismatch", mode="contract_mismatch")
    malformed, _ = _run_check(tmp_path / "malformed", mode="malformed_probe")

    mismatch_result = json.loads(mismatch.stdout)
    malformed_result = json.loads(malformed.stdout)
    assert mismatch.returncode == 1
    assert mismatch_result["gate"] == "contract_mismatch"
    assert mismatch_result["checks"]["claude_handler_hash_matches_before_after"] is False
    assert mismatch_result["requires_authorized_turn"] == EXPECTED["requires_authorized_turn"]
    assert malformed.returncode == 1
    assert malformed_result["gate"] == "probe_schema_invalid"
    assert "untrusted provider output" not in malformed.stdout


def test_hook_init_only_fails_closed_when_cli_exit_disagrees_with_side_effect(
    tmp_path: Path,
) -> None:
    completed, _ = _run_check(tmp_path, mode="init_exit_mismatch")

    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert result["gate"] == "contract_mismatch"
    assert result["checks"]["claude_activation_init_exit_zero"] is False


def test_hook_init_only_blocks_before_run_when_pinned_image_is_missing(tmp_path: Path) -> None:
    completed, calls = _run_check(tmp_path, mode="image_missing")

    result = json.loads(completed.stdout)
    assert completed.returncode == 2
    assert result["status"] == "blocked"
    assert result["gate"] == "pinned_image_missing"
    assert all(call["arguments"][0] != "run" for call in calls)


def test_hook_init_only_removes_container_after_client_timeout(monkeypatch, capsys) -> None:
    calls: list[list[str]] = []

    def run_at_docker_boundary(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        arguments = command[1:]
        calls.append(arguments)
        if arguments[:2] == ["version", "--format"]:
            return subprocess.CompletedProcess(command, 0, "26.1.0\n", "")
        if arguments[:2] == ["image", "inspect"]:
            image_id = "sha256:" + "b" * 64
            return subprocess.CompletedProcess(command, 0, f"linux/arm64 {image_id}\n", "")
        if arguments[:1] == ["run"]:
            raise subprocess.TimeoutExpired(command, 35)
        if arguments[:2] == ["container", "rm"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if arguments[:2] == ["container", "inspect"]:
            name = arguments[2]
            return subprocess.CompletedProcess(
                command, 1, "[]\n", f"Error response from daemon: No such container: {name}\n"
            )
        raise AssertionError(arguments)

    monkeypatch.setattr(check.shutil, "which", lambda _: "/synthetic/docker")
    monkeypatch.setattr(check.subprocess, "run", run_at_docker_boundary)

    exit_code = check.main()
    result = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert result["gate"] == "probe_timeout"
    assert result["checks"]["container_removed"] is True
    assert calls[-2][0:2] == ["container", "rm"]
    assert calls[-1][0:2] == ["container", "inspect"]


def _option_value(arguments: list[str], option: str) -> str:
    return arguments[arguments.index(option) + 1]
