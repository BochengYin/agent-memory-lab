from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tools.feasibility_checks.container_execution_provider_cli_preflight import check


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CHECK = (
    REPOSITORY_ROOT
    / "tools"
    / "feasibility_checks"
    / "container_execution_provider_cli_preflight"
    / "check.py"
)

EXPECTED = {
    "schema_version": "agent-memory-lab.provider-cli-preflight/v1",
    "status": "passed",
    "gate": "none",
    "expected": {
        "image": "agent-memory-lab-provider-cli-feasibility:claude-2.1.185-codex-0.144.1",
        "image_os": "linux",
        "claude_cli": "2.1.185",
        "codex_cli": "0.144.1",
    },
    "resolved": {
        "image_platform": "linux/arm64",
        "image_id": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    },
    "checks": {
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
        "claude_version_matches": True,
        "codex_version_matches": True,
        "codex_hooks_stable": True,
        "claude_init_only_hook_observed": True,
        "provider_credentials_absent": True,
        "container_removed": True,
    },
}


def _write_fake_docker(tmp_path: Path, *, mode: str) -> tuple[Path, Path]:
    log_path = tmp_path / "docker-calls.jsonl"
    executable = tmp_path / "docker"
    probe = {
        "claude_version_matches": mode != "contract_mismatch",
        "codex_version_matches": True,
        "codex_hooks_stable": True,
        "claude_init_only_hook_observed": True,
        "provider_credentials_absent": True,
    }
    executable.write_text(
        f"""#!{Path(sys.executable).resolve()}
import json
import os
import sys

arguments = sys.argv[1:]
provider_environment = [
    name
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_ACCESS_TOKEN",
        "CODEX_API_KEY",
    )
    if name in os.environ
]
with open({str(log_path)!r}, "a", encoding="utf-8") as stream:
    stream.write(json.dumps({{
        "arguments": arguments,
        "provider_environment": provider_environment,
        "home": os.environ.get("HOME"),
        "docker_config": os.environ.get("DOCKER_CONFIG"),
    }}) + "\\n")

if arguments[:2] == ["version", "--format"]:
    print("26.1.0")
    raise SystemExit(0)
if arguments[:2] == ["image", "inspect"]:
    if {mode!r} == "image_missing":
        raise SystemExit(1)
    print("linux/arm64 sha256:" + "a" * 64)
    raise SystemExit(0)
if arguments[:1] == ["run"]:
    if {mode!r} == "malformed_probe":
        print("untrusted provider output must stay hidden")
        raise SystemExit(0)
    print(json.dumps({probe!r}, sort_keys=True))
    print("provider raw output must stay hidden", file=sys.stderr)
    raise SystemExit(0)
if arguments[:2] == ["container", "rm"]:
    raise SystemExit(0)
if arguments[:2] == ["container", "inspect"]:
    if {mode!r} == "cleanup_unverifiable":
        print("daemon unavailable", file=sys.stderr)
        raise SystemExit(1)
    print(f"Error response from daemon: No such container: {{arguments[2]}}", file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(90)
""",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    return executable, log_path


def _run_check(tmp_path: Path, *, mode: str) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    _, log_path = _write_fake_docker(tmp_path, mode=mode)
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


def test_preflight_reports_only_fixed_non_sensitive_success_schema(tmp_path: Path) -> None:
    completed, calls = _run_check(tmp_path, mode="success")

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert json.loads(completed.stdout) == EXPECTED
    assert "provider raw output" not in completed.stdout
    assert "synthetic-secret" not in completed.stdout
    assert all(call["provider_environment"] == [] for call in calls)
    assert all(call["home"] != os.environ.get("HOME") for call in calls)

    run_arguments = next(call["arguments"] for call in calls if call["arguments"][0] == "run")
    assert EXPECTED["resolved"]["image_id"] in run_arguments
    assert EXPECTED["expected"]["image"] not in run_arguments
    assert _option_value(run_arguments, "--network") == "none"
    assert _option_value(run_arguments, "--log-driver") == "none"
    assert _option_value(run_arguments, "--pull") == "never"
    assert _option_value(run_arguments, "--user") == "10001:10001"
    assert _option_value(run_arguments, "--cap-drop") == "ALL"
    assert _option_value(run_arguments, "--security-opt") == "no-new-privileges"
    assert "--read-only" in run_arguments
    assert "--mount" not in run_arguments
    assert "--volume" not in run_arguments
    assert "-v" not in run_arguments

    probe_script = run_arguments[-1]
    assert "claude --version" in probe_script
    assert "codex --version" in probe_script
    assert "codex features list" in probe_script
    assert probe_script.index('mkdir -p "$CODEX_HOME"') < probe_script.index(
        "codex features list"
    )
    assert "claude --init-only" in probe_script
    assert "claude -p" not in probe_script
    assert "codex exec" not in probe_script
    assert "auth login" not in probe_script


def test_preflight_container_has_resource_limits_and_an_independent_hard_deadline(
    tmp_path: Path,
) -> None:
    _, calls = _run_check(tmp_path, mode="success")

    run_arguments = next(call["arguments"] for call in calls if call["arguments"][0] == "run")
    assert _option_value(run_arguments, "--pids-limit") == "128"
    assert _option_value(run_arguments, "--memory") == "512m"
    assert _option_value(run_arguments, "--cpus") == "1"

    image_position = run_arguments.index(EXPECTED["resolved"]["image_id"])
    assert run_arguments[image_position + 1 : image_position + 6] == [
        "timeout",
        "--signal=KILL",
        "25s",
        "sh",
        "-c",
    ]


def test_preflight_fails_closed_without_echoing_provider_output_on_contract_mismatch(
    tmp_path: Path,
) -> None:
    completed, _ = _run_check(tmp_path, mode="contract_mismatch")

    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert completed.stderr == ""
    assert result["schema_version"] == EXPECTED["schema_version"]
    assert result["status"] == "failed"
    assert result["gate"] == "contract_mismatch"
    assert result["checks"]["claude_version_matches"] is False
    assert set(result) == set(EXPECTED)
    assert set(result["checks"]) == set(EXPECTED["checks"])
    assert "provider raw output" not in completed.stdout
    assert "synthetic-secret" not in completed.stdout


def test_preflight_blocks_without_starting_a_container_when_pinned_image_is_missing(
    tmp_path: Path,
) -> None:
    completed, calls = _run_check(tmp_path, mode="image_missing")

    result = json.loads(completed.stdout)
    assert completed.returncode == 2
    assert completed.stderr == ""
    assert result["schema_version"] == EXPECTED["schema_version"]
    assert result["status"] == "blocked"
    assert result["gate"] == "pinned_image_missing"
    assert result["checks"]["image_available"] is False
    assert set(result) == set(EXPECTED)
    assert set(result["checks"]) == set(EXPECTED["checks"])
    assert all(call["arguments"][0] != "run" for call in calls)


def test_preflight_does_not_treat_a_generic_inspect_failure_as_container_absence(
    tmp_path: Path,
) -> None:
    completed, _ = _run_check(tmp_path, mode="cleanup_unverifiable")

    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert completed.stderr == ""
    assert result["status"] == "failed"
    assert result["gate"] == "container_cleanup_failed"
    assert result["checks"]["container_removed"] is False


def test_preflight_rejects_malformed_probe_output_without_echoing_it(tmp_path: Path) -> None:
    completed, _ = _run_check(tmp_path, mode="malformed_probe")

    result = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert completed.stderr == ""
    assert result["status"] == "failed"
    assert result["gate"] == "probe_schema_invalid"
    assert set(result) == set(EXPECTED)
    assert set(result["checks"]) == set(EXPECTED["checks"])
    assert "untrusted provider output" not in completed.stdout


def test_preflight_removes_and_proves_container_absence_after_probe_timeout(
    monkeypatch,
    capsys,
) -> None:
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
            raise subprocess.TimeoutExpired(command, 30)
        if arguments[:2] == ["container", "rm"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if arguments[:2] == ["container", "inspect"]:
            name = arguments[2]
            error = f"Error response from daemon: No such container: {name}\n"
            return subprocess.CompletedProcess(command, 1, "[]\n", error)
        raise AssertionError(arguments)

    monkeypatch.setattr(check.shutil, "which", lambda _: "/synthetic/docker")
    monkeypatch.setattr(check.subprocess, "run", run_at_docker_boundary)

    exit_code = check.main()
    result = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert result["status"] == "failed"
    assert result["gate"] == "probe_timeout"
    assert result["checks"]["container_removed"] is True
    assert calls[-2][0:2] == ["container", "rm"]
    assert calls[-1][0:2] == ["container", "inspect"]


def _option_value(arguments: list[str], option: str) -> str:
    return arguments[arguments.index(option) + 1]
