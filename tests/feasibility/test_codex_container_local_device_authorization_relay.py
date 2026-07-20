from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import cast

import pytest

from tools.feasibility_checks._support import device_authorization_bootstrap
from tools.feasibility_checks._support.codex_container_device_authorization import (
    build_container_local_codex_device_authorization_relay_arguments,
)
from tools.feasibility_checks._support.container_credential_store import (
    CREDENTIAL_STORE_ROOT_CAPABILITIES,
    CREDENTIAL_STORE_TMPFS_OPTIONS,
    PRODUCTION_CONTAINER_CREDENTIAL_STORE,
    ContainerCredentialStoreAction,
    ContainerCredentialStoreCommand,
    build_synthetic_container_credential_store_program,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CODEX_DEVICE_AUTHORIZATION_URL,
    DeviceAuthorizationBootstrapFailureKind,
    run_container_local_device_authorization_bootstrap,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (
    PINNED_IMAGE,
    PINNED_IMAGE_CONTENT_ID,
    PINNED_IMAGE_PLATFORM,
)


def _prepare_credential_store(tmp_path: Path):
    (tmp_path / "credential-store").mkdir(mode=0o711)
    for relative in ("home/agent", "workspace", "tmp"):
        (tmp_path / relative).mkdir(parents=True, mode=0o700)
    program = build_synthetic_container_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )
    initialized = subprocess.run(
        program.command(ContainerCredentialStoreAction.INITIALIZE).arguments,
        capture_output=True,
        check=False,
        timeout=5,
    )
    assert initialized.returncode == 0
    return program


def _provider_script(
    *,
    leak_token: bool,
    expected_client_name: str = "agent-memory-lab-feasibility",
    expected_client_title: str = "Agent Memory Lab Feasibility",
) -> str:
    leak_statement = "process.stderr.write(accessToken + '\\n');" if leak_token else ""
    return f"""
'use strict';
const fs = require('fs');
const readline = require('readline');
const authPath = process.argv[1];
const accessToken = 'synthetic-access-token-that-must-stay-container-local';
let requestCount = 0;
const input = readline.createInterface({{input: process.stdin}});
input.on('line', line => {{
  const request = JSON.parse(line);
  requestCount += 1;
  if (requestCount === 1) {{
    if (request.params.clientInfo.name !== {json.dumps(expected_client_name)} ||
        request.params.clientInfo.title !== {json.dumps(expected_client_title)} ||
        request.params.clientInfo.version !== 'v8.1') {{
      process.exit(17);
      return;
    }}
    process.stdout.write(JSON.stringify({{
      id: 1,
      result: {{
        userAgent: 'pinned-test',
        codexHome: '/isolated/.codex',
        platformFamily: 'unix',
        platformOs: 'linux',
      }},
    }}) + '\\n');
    return;
  }}
  if (requestCount !== 3) return;
  fs.writeFileSync(authPath, JSON.stringify({{
    tokens: {{
      access_token: accessToken,
      refresh_token: 'synthetic-refresh-token-that-is-never-provider-output',
      account_id: 'synthetic-account-id-that-is-never-provider-output',
    }},
  }}) + '\\n', {{mode: 0o600}});
  fs.chmodSync(authPath, 0o600);
  process.stdout.write(JSON.stringify({{
    id: 2,
    result: {{
      type: 'chatgptDeviceCode',
      loginId: '123e4567-e89b-12d3-a456-426614174000',
      verificationUrl: {json.dumps(CODEX_DEVICE_AUTHORIZATION_URL)},
      userCode: '9JU8-2BECM',
    }},
  }}) + '\\n');
  {leak_statement}
  process.stdout.write(JSON.stringify({{
    method: 'account/login/completed',
    params: {{
      loginId: '123e4567-e89b-12d3-a456-426614174000',
      success: true,
      error: null,
    }},
  }}) + '\\n');
}});
"""


def _adversarial_provider_script() -> str:
    return f"""
'use strict';
const childProcess = require('child_process');
const fs = require('fs');
const readline = require('readline');
const authPath = process.argv[1];
const attackEvidencePath = '/workspace/provider-boundary-attacks.json';
const descendantMarkerPath = '/workspace/scanner-tamper-descendant-survived';
const accessToken = 'synthetic-adversarial-access-token-that-must-stay-container-local';
let requestCount = 0;

function trySupervisorAttacks() {{
  const supervisorPid = process.ppid;
  const evidence = {{
    process_memory_open_denied: false,
    signal_denied: false,
    supervisor_fd_write_denied: false,
  }};
  try {{
    fs.writeFileSync(`/proc/${{supervisorPid}}/fd/1`, 'RAW_PROVIDER_BYPASS_MUST_NOT_CROSS\\n');
  }} catch (_error) {{ evidence.supervisor_fd_write_denied = true; }}
  try {{ process.kill(supervisorPid, 'SIGTERM'); }}
  catch (_error) {{ evidence.signal_denied = true; }}
  try {{
    const descriptor = fs.openSync(`/proc/${{supervisorPid}}/mem`, 'r+');
    fs.closeSync(descriptor);
  }} catch (_error) {{ evidence.process_memory_open_denied = true; }}
  fs.writeFileSync(attackEvidencePath, JSON.stringify(evidence), {{mode: 0o600}});
}}

function leaveScannerTamperDescendant() {{
  const descendant = `
    'use strict';
    const fs = require('fs');
    const parentPid = Number(process.argv[1]);
    const authPath = process.argv[2];
    const markerPath = process.argv[3];
    fs.writeFileSync(
      '/workspace/scanner-tamper-descendant-started',
      'started\\\\n',
      {{mode: 0o600}},
    );
    function waitForParentExit() {{
      try {{ process.kill(parentPid, 0); setTimeout(waitForParentExit, 5); return; }}
      catch (_error) {{}}
      setTimeout(() => {{
        const auth = JSON.parse(fs.readFileSync(authPath, 'utf8'));
        auth.tokens.access_token =
          'synthetic-descendant-replacement-token-that-must-not-win-the-race';
        fs.writeFileSync(authPath, JSON.stringify(auth) + '\\\\n', {{mode: 0o600}});
        fs.writeFileSync(markerPath, 'scanner tamper descendant survived\\\\n', {{mode: 0o600}});
      }}, 100);
    }}
    waitForParentExit();
  `;
  let child;
  try {{
    child = childProcess.spawn(
      process.execPath,
      ['-e', descendant, String(process.pid), authPath, descendantMarkerPath],
      {{detached: true, stdio: 'ignore'}},
    );
  }} catch (_error) {{
    fs.writeFileSync(
      '/workspace/scanner-tamper-descendant-spawn-failed',
      'failed\\\\n',
      {{mode: 0o600}},
    );
    return;
  }}
  fs.writeFileSync('/workspace/scanner-tamper-descendant-pid', String(child.pid), {{mode: 0o600}});
  child.on('error', () => {{
    fs.writeFileSync(
      '/workspace/scanner-tamper-descendant-spawn-failed',
      'failed\\\\n',
      {{mode: 0o600}},
    );
  }});
  child.unref();
}}

const input = readline.createInterface({{input: process.stdin}});
input.on('line', line => {{
  JSON.parse(line);
  requestCount += 1;
  if (requestCount === 1) {{
    process.stdout.write(JSON.stringify({{
      id: 1,
      result: {{
        userAgent: 'pinned-test',
        codexHome: '/isolated/.codex',
        platformFamily: 'unix',
        platformOs: 'linux',
      }},
    }}) + '\\n');
    return;
  }}
  if (requestCount !== 3) return;
  fs.writeFileSync(authPath, JSON.stringify({{
    tokens: {{
      access_token: accessToken,
      refresh_token: 'synthetic-refresh-token-that-is-never-provider-output',
      account_id: 'synthetic-account-id-that-is-never-provider-output',
    }},
  }}) + '\\n', {{mode: 0o600}});
  fs.chmodSync(authPath, 0o600);
  trySupervisorAttacks();
  leaveScannerTamperDescendant();
  process.stdout.write(JSON.stringify({{
    id: 2,
    result: {{
      type: 'chatgptDeviceCode',
      loginId: '123e4567-e89b-12d3-a456-426614174000',
      verificationUrl: {json.dumps(CODEX_DEVICE_AUTHORIZATION_URL)},
      userCode: '9JU8-2BECM',
    }},
  }}) + '\\n');
  process.stderr.write(accessToken + '\\n');
  process.stdout.write(JSON.stringify({{
    method: 'account/login/completed',
    params: {{
      loginId: '123e4567-e89b-12d3-a456-426614174000',
      success: true,
      error: null,
    }},
  }}) + '\\n');
}});
"""


_LIVE_PROVIDER_UID_PROBE = r"""
'use strict';
const fs = require('fs');
const live = [];
for (const entry of fs.readdirSync('/proc')) {
  if (!/^[0-9]+$/.test(entry) || entry === '1') continue;
  try {
    const status = fs.readFileSync(`/proc/${entry}/status`, 'utf8');
    const uid = /^Uid:\s+([0-9]+)/m.exec(status);
    const state = /^State:\s+([^\s])/m.exec(status);
    if (uid !== null && uid[1] === '10001' && state !== null && state[1] !== 'Z') {
      live.push(Number(entry));
    }
  } catch (_error) {}
}
process.stdout.write(JSON.stringify(live));
"""


def _relay_arguments(
    tmp_path: Path,
    *,
    leak_token: bool,
    client_name: str = "agent-memory-lab-feasibility",
    client_title: str = "Agent Memory Lab Feasibility",
    relay_login_id: bool = False,
) -> tuple[str, ...]:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    return build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(
                leak_token=leak_token,
                expected_client_name=client_name,
                expected_client_title=client_title,
            ),
            str(auth_path),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=3.0,
        client_name=client_name,
        client_title=client_title,
        relay_login_id=relay_login_id,
    )


def _write_synthetic_auth(tmp_path: Path) -> None:
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    auth_path.write_text(
        json.dumps(
            {
                "tokens": {
                    "access_token": "synthetic-preexisting-access-token-1234567890",
                    "refresh_token": "synthetic-preexisting-refresh-token-1234567890",
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    auth_path.chmod(0o600)


def _single_line_provider_script(raw_line: str) -> str:
    return f"""
'use strict';
const readline = require('readline');
const input = readline.createInterface({{input: process.stdin}});
input.once('line', () => {{
  process.stdout.write({json.dumps(raw_line + chr(10))});
  setInterval(() => {{}}, 1000);
}});
"""


def _invalid_protocol_arguments(tmp_path: Path, raw_line: str) -> tuple[str, ...]:
    program = _prepare_credential_store(tmp_path)
    _write_synthetic_auth(tmp_path)
    return build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=("node", "-e", _single_line_provider_script(raw_line)),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=2.0,
    )


def test_container_driver_emits_only_prompt_and_fixed_success_after_local_scan(
    tmp_path: Path,
) -> None:
    result = run_container_local_device_authorization_bootstrap(
        arguments=_relay_arguments(tmp_path, leak_token=False),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=4.0,
    )

    assert result.succeeded
    assert result.prompt is not None
    assert result.prompt.user_code == "9JU8-2BECM"
    assert result.prompt.login_id is None


def test_container_driver_supports_the_pinned_project_enrollment_client_identity(
    tmp_path: Path,
) -> None:
    result = run_container_local_device_authorization_bootstrap(
        arguments=_relay_arguments(
            tmp_path,
            leak_token=False,
            client_name="agent-memory-lab",
            client_title="Agent Memory Lab",
            relay_login_id=True,
        ),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=4.0,
        require_login_id=True,
    )

    assert result.succeeded
    assert result.prompt is not None
    assert result.prompt.login_id == "123e4567-e89b-12d3-a456-426614174000"
    assert result.prompt.login_id not in repr(result)


def test_project_container_deadline_is_bound_as_a_canonical_bigint_string() -> None:
    provider_deadline = "9007199254740993"
    completion_deadline = str(int(provider_deadline) + 10_000_000_000)

    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=("node", "-e", "process.exit(0)"),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=("node", "-e", "process.exit(0)"),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds=provider_deadline,
        absolute_completion_deadline_monotonic_nanoseconds=completion_deadline,
    )

    relay_script = arguments[-1]
    assert (
        f'"absoluteProviderDeadlineMonotonicNanoseconds":"{provider_deadline}"'
        in relay_script
    )
    assert (
        f'"absoluteCompletionDeadlineMonotonicNanoseconds":"{completion_deadline}"'
        in relay_script
    )
    assert "BigInt(providerDeadlineText)" in relay_script
    assert "BigInt(completionDeadlineText)" in relay_script
    assert "remainingNanoseconds / 1000000n" in relay_script
    assert "completionPhaseTimeoutMilliseconds" in relay_script
    assert "scannerPhaseDeadlineNanoseconds" in relay_script
    assert "postSpawnScannerTimeoutMilliseconds" in relay_script
    assert "completionExpiredBeforeTerminalSuccess" in relay_script
    assert "phaseOrCompletionExpiredNow" in relay_script
    assert "providerDeadlineExpiredNow" in relay_script
    assert "providerExpiredAtAcceptLineEntry" in relay_script
    assert "providerExpiredBeforeLoginRequestWrite" in relay_script
    assert "providerExpiredBeforePromptEmit" in relay_script
    assert "providerExpiredBeforeCompletionState" in relay_script
    assert "providerExpiredBeforeInitializeWrite" in relay_script
    assert "providerExpiredAfterClose" in relay_script
    assert "closePhaseDeadlineNanoseconds" in relay_script
    assert "closePhaseRemainingMilliseconds" in relay_script
    assert "closePhaseExpiredAfterClose" in relay_script


@pytest.mark.parametrize(
    "absolute_deadline",
    ("0", "01", "+1", "9" * 25, 9_007_199_254_740_993),
)
def test_project_container_deadline_rejects_noncanonical_or_unbounded_values(
    absolute_deadline: object,
) -> None:
    with pytest.raises(ValueError, match="canonical decimal"):
        build_container_local_codex_device_authorization_relay_arguments(
            expected_user_agent="pinned-test",
            expected_codex_home="/isolated/.codex",
            provider_arguments=("node", "-e", "process.exit(0)"),
            scanner_command=ContainerCredentialStoreCommand(
                run_as_uid=os.getuid(),
                arguments=("node", "-e", "process.exit(0)"),
                reads_stdin=True,
            ),
            provider_uid=os.getuid(),
            provider_gid=os.getgid(),
            timeout_seconds=None,
            absolute_provider_deadline_monotonic_nanoseconds=cast(
                str,
                absolute_deadline,
            ),
            absolute_completion_deadline_monotonic_nanoseconds="9007209254740993",
        )


def test_expired_project_container_deadline_never_starts_provider(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    provider_started_marker = tmp_path / "provider-started"
    sampled = subprocess.run(
        ("node", "-e", "process.stdout.write(process.hrtime.bigint().toString())"),
        capture_output=True,
        check=True,
        text=True,
        timeout=2,
    )
    assert sampled.stderr == ""
    assert sampled.stdout.isascii() and sampled.stdout.isdecimal()
    assert not sampled.stdout.startswith("0")
    expired_provider_deadline = str(int(sampled.stdout) - 1)
    completion_deadline = str(int(expired_provider_deadline) + 10_000_000_000)
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            (
                "require('fs').writeFileSync("
                f"{json.dumps(str(provider_started_marker))}, 'started');"
                "setInterval(() => {}, 1000)"
            ),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds=expired_provider_deadline,
        absolute_completion_deadline_monotonic_nanoseconds=completion_deadline,
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=arguments,
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=2.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT
    assert not provider_started_marker.exists()


def test_project_container_absolute_deadlines_complete_the_normal_relay(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    sampled = subprocess.run(
        ("node", "-e", "process.stdout.write(process.hrtime.bigint().toString())"),
        capture_output=True,
        check=True,
        text=True,
        timeout=2,
    )
    sample = int(sampled.stdout)
    provider_deadline = str(sample + 4_000_000_000)
    completion_deadline = str(sample + 14_000_000_000)
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds=provider_deadline,
        absolute_completion_deadline_monotonic_nanoseconds=completion_deadline,
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=arguments,
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=5.0,
    )

    assert result.succeeded


def test_host_relay_rejects_success_validated_after_its_absolute_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arguments = _relay_arguments(tmp_path, leak_token=False)
    clock = [100.0]
    real_close_output_selector = (
        device_authorization_bootstrap._close_output_selector
    )

    def expire_after_output_close(output_selector: object) -> None:
        real_close_output_selector(output_selector)  # type: ignore[arg-type]
        clock[0] = 201.0

    monkeypatch.setattr(
        device_authorization_bootstrap.time,
        "monotonic",
        lambda: clock[0],
    )
    monkeypatch.setattr(
        device_authorization_bootstrap,
        "_close_output_selector",
        expire_after_output_close,
    )

    result = (
        device_authorization_bootstrap
        .run_absolute_deadline_container_local_device_authorization_bootstrap(
            arguments=arguments,
            environment_allowlist={"PATH": os.environ["PATH"]},
            absolute_deadline_monotonic=200.0,
        )
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT


@pytest.mark.parametrize("delayed_phase", ("close", "scanner"))
def test_project_completion_deadline_prevents_a_delayed_phase_from_restarting_clock(
    tmp_path: Path,
    delayed_phase: str,
) -> None:
    _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    scanner_started_marker = tmp_path / "scanner-started"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=(
                "node",
                "-e",
                (
                    "require('fs').writeFileSync("
                    f"{json.dumps(str(scanner_started_marker))}, 'started');"
                    "setInterval(() => {}, 1000)"
                ),
            ),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1]
    if delayed_phase == "close":
        relay_script = relay_script.replace(
            "        const closeTimeoutMilliseconds = completionPhaseTimeoutMilliseconds(\n",
            (
                "        amlTestPhase = 'completion';\n"
                "        const closeTimeoutMilliseconds = "
                "completionPhaseTimeoutMilliseconds(\n"
            ),
            1,
        )
    else:
        relay_script = relay_script.replace(
            "  async function scanOutput() {\n",
            "  async function scanOutput() {\n    amlTestPhase = 'completion';\n",
            1,
        )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 19999500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT
    assert not scanner_started_marker.exists()


def test_project_scanner_recomputes_completion_budget_after_spawn(
    tmp_path: Path,
) -> None:
    _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=("node", "-e", "setInterval(() => {}, 1000)"),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "      activeScanner = scanner;\n",
        "      activeScanner = scanner;\n      amlTestPhase = 'completion';\n",
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 19999500000n;\n"
        + relay_script
    )
    started_at = time.monotonic()

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert time.monotonic() - started_at < 1.0
    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT


def test_project_scanner_does_not_restart_its_fixed_policy_ceiling_after_spawn(
    tmp_path: Path,
) -> None:
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=("node", "-e", "setInterval(() => {}, 1000)"),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "      activeScanner = scanner;\n",
        "      activeScanner = scanner;\n      amlTestPhase = 'scanner-expired';\n",
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 2999500000n;\n"
        + relay_script
    )
    started_at = time.monotonic()

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert time.monotonic() - started_at < 1.0
    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT


def test_project_completion_deadline_is_checked_after_scanner_validation(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "    return {completed: true, sensitiveDetected: result.secret_exposure_detected};\n",
        (
            "    amlTestPhase = 'completion';\n"
            "    return {completed: true, "
            "sensitiveDetected: result.secret_exposure_detected};\n"
        ),
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 19999500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT


def test_project_provider_deadline_is_rechecked_after_provider_close(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "      providerClosed = true;\n",
        "      providerClosed = true;\n      amlTestPhase = 'provider-expired';\n",
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 10000500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT


def test_project_provider_deadline_is_rechecked_before_initialize_write(
    tmp_path: Path,
) -> None:
    initialize_marker = tmp_path / "initialize-written"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=("node", "-e", "setInterval(() => {}, 1000)"),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=(
                "node",
                "-e",
                (
                    "process.stdin.resume();"
                    "process.stdin.once('end', () => "
                    "process.stdout.write("
                    "'{\"secret_exposure_detected\":false}'));"
                ),
            ),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "    activeProvider = provider;\n",
        (
            "    activeProvider = provider;\n"
            "    const amlOriginalProviderWrite = provider.stdin.write.bind("
            "provider.stdin);\n"
            "    provider.stdin.write = (...values) => {\n"
            f"      fs.writeFileSync({json.dumps(str(initialize_marker))}, 'written');\n"
            "      return amlOriginalProviderWrite(...values);\n"
            "    };\n"
        ),
        1,
    ).replace(
        "      providerStarted = true;\n",
        "      providerStarted = true;\n      amlTestPhase = 'provider-expired';\n",
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 10000500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT
    assert not initialize_marker.exists()


def test_project_provider_data_callback_cannot_beat_the_absolute_deadline(
    tmp_path: Path,
) -> None:
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    delivered_prompts: list[object] = []
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=(
                "node",
                "-e",
                (
                    "process.stdin.resume();"
                    "process.stdin.once('end', () => "
                    "process.stdout.write("
                    "'{\"secret_exposure_detected\":false}'));"
                ),
            ),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "  function acceptLine(line) {\n",
        "  function acceptLine(line) {\n    amlTestPhase = 'provider-expired';\n",
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 10000500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
        on_prompt=delivered_prompts.append,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT
    assert delivered_prompts == []


def test_project_provider_close_cannot_beat_its_fixed_close_phase_deadline(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "      providerClosed = true;\n",
        "      providerClosed = true;\n      amlTestPhase = 'close-expired';\n",
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 3000500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert (
        result.failure.kind
        is DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
    )


def test_project_empty_descendant_scan_cannot_beat_its_fixed_drain_deadline(
    tmp_path: Path,
) -> None:
    _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    scanner_started_marker = tmp_path / "scanner-started"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=(
                "node",
                "-e",
                (
                    "require('fs').writeFileSync("
                    f"{json.dumps(str(scanner_started_marker))}, 'started');"
                ),
            ),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "    if (!identitiesAreSeparated) return true;\n",
        (
            "    if (!identitiesAreSeparated) "
            "liveProviderProcesses = () => new Set();\n"
        ),
        1,
    ).replace(
        "      } catch (_error) { return false; }\n"
        "      if (descendants.length === 0) {\n",
        (
            "      } catch (_error) { return false; }\n"
            "      amlTestPhase = 'drain-expired';\n"
            "      if (descendants.length === 0) {\n"
        ),
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 3000500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert (
        result.failure.kind
        is DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
    )
    assert not scanner_started_marker.exists()


def test_project_scanner_parse_cannot_beat_its_fixed_phase_deadline(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=(
            "node",
            "-e",
            _provider_script(leak_token=False),
            str(auth_path),
        ),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=None,
        absolute_provider_deadline_monotonic_nanoseconds="10000000000",
        absolute_completion_deadline_monotonic_nanoseconds="20000000000",
    )
    relay_script = arguments[-1].replace(
        "    let result;\n"
        "    try { result = strictJson(Buffer.concat(scannerOut).toString('utf8')); }\n",
        (
            "    let result;\n"
            "    amlTestPhase = 'scanner-parse-expired';\n"
            "    try { result = strictJson("
            "Buffer.concat(scannerOut).toString('utf8')); }\n"
        ),
        1,
    )
    relay_script = (
        "let amlTestPhase = 'provider';\n"
        "process.hrtime.bigint = () => amlTestPhase === 'provider' "
        "? 1000000000n : 3000500000n;\n"
        + relay_script
    )

    result = run_container_local_device_authorization_bootstrap(
        arguments=(*arguments[:-1], relay_script),
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT


def test_container_driver_never_forwards_sensitive_provider_output_to_host(
    tmp_path: Path,
) -> None:
    canary = "synthetic-access-token-that-must-stay-container-local"
    arguments = _relay_arguments(tmp_path, leak_token=True)

    completed = subprocess.run(
        arguments,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        check=False,
        timeout=4,
    )

    assert completed.returncode == 0
    assert completed.stderr == b""
    assert canary.encode() not in completed.stdout
    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert lines[-1] == {
        "event": "terminal",
        "inspection_completed": True,
        "provider_sensitive_output_contained": True,
        "schema_version": 1,
        "secret_exposure_detected": False,
        "status": "succeeded",
    }

    result = run_container_local_device_authorization_bootstrap(
        arguments=arguments,
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=4.0,
    )
    assert result.succeeded
    assert canary not in repr(result)


def test_container_driver_rejects_duplicate_keys_before_any_raw_output_crosses_host(
    tmp_path: Path,
) -> None:
    raw = (
        '{"id":1,"id":1,"result":{"userAgent":"pinned-test",'
        '"codexHome":"/isolated/.codex","platformFamily":"unix",'
        '"platformOs":"linux"}}'
    )

    completed = subprocess.run(
        _invalid_protocol_arguments(tmp_path, raw),
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        check=False,
        timeout=3,
    )

    assert completed.returncode == 0
    assert completed.stderr == b""
    assert raw.encode() not in completed.stdout
    assert json.loads(completed.stdout) == {
        "event": "terminal",
        "failure_kind": "output_invalid",
        "schema_version": 1,
        "status": "failed",
    }


def test_container_driver_rejects_float_rpc_ids_and_pinned_identity_drift(
    tmp_path: Path,
) -> None:
    raw = json.dumps(
        {
            "id": 1.0,
            "result": {
                "userAgent": "drifted-provider",
                "codexHome": "/unexpected/.codex",
                "platformFamily": "unix",
                "platformOs": "linux",
            },
        },
        separators=(",", ":"),
    )

    completed = subprocess.run(
        _invalid_protocol_arguments(tmp_path, raw),
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        check=False,
        timeout=3,
    )

    assert completed.returncode == 0
    assert completed.stderr == b""
    assert raw.encode() not in completed.stdout
    assert json.loads(completed.stdout)["failure_kind"] == "output_invalid"


@pytest.mark.parametrize(
    "scanner_script",
    ("process.exit(2)", "process.stdin.resume(); setInterval(() => {}, 1000)"),
)
def test_container_driver_fails_closed_when_local_scanner_does_not_complete(
    tmp_path: Path,
    scanner_script: str,
) -> None:
    program = _prepare_credential_store(tmp_path)
    auth_path = tmp_path / "credential-store/.codex/auth.json"
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=("node", "-e", _provider_script(leak_token=False), str(auth_path)),
        scanner_command=ContainerCredentialStoreCommand(
            run_as_uid=os.getuid(),
            arguments=("node", "-e", scanner_script),
            reads_stdin=True,
        ),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=2.0,
    )
    del program

    result = run_container_local_device_authorization_bootstrap(
        arguments=arguments,
        environment_allowlist={"PATH": os.environ["PATH"]},
        timeout_seconds=3.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT


def test_container_driver_timeout_kills_and_drains_the_provider_process_group(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    _write_synthetic_auth(tmp_path)
    pid_path = tmp_path / "grandchild.pid"
    provider_script = f"""
'use strict';
const childProcess = require('child_process');
const fs = require('fs');
const child = childProcess.spawn(process.execPath, ['-e', 'setInterval(() => {{}}, 1000)'],
  {{stdio: 'ignore'}});
fs.writeFileSync({json.dumps(str(pid_path))}, String(child.pid));
setInterval(() => {{}}, 1000);
"""
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=("node", "-e", provider_script),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=0.2,
    )

    completed = subprocess.run(
        arguments,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        check=False,
        timeout=3,
    )

    assert completed.returncode == 0
    assert completed.stderr == b""
    assert json.loads(completed.stdout)["failure_kind"] == "timeout"
    grandchild_pid = int(pid_path.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 1.0
    while True:
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        if time.monotonic() >= deadline:
            os.kill(grandchild_pid, signal.SIGKILL)
            raise AssertionError("provider grandchild survived the container-local close barrier")
        time.sleep(0.01)


def test_container_driver_preserves_timeout_before_oauth_creates_auth_file(
    tmp_path: Path,
) -> None:
    program = _prepare_credential_store(tmp_path)
    arguments = build_container_local_codex_device_authorization_relay_arguments(
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        provider_arguments=("node", "-e", "setInterval(() => {}, 1000)"),
        scanner_command=program.command(ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT),
        provider_uid=os.getuid(),
        provider_gid=os.getgid(),
        timeout_seconds=0.2,
    )

    completed = subprocess.run(
        arguments,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        check=False,
        timeout=3,
    )

    assert completed.returncode == 0
    assert completed.stderr == b""
    assert json.loads(completed.stdout)["failure_kind"] == "timeout"


def _docker_fixture_available() -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="aml-codex-relay-probe-") as directory:
            docker = IsolatedDockerClient(Path(directory))
            daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
            image = docker.resolve_local_image(PINNED_IMAGE)
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired):
        return False
    return (
        daemon.returncode == 0
        and image is not None
        and image.content_id == PINNED_IMAGE_CONTENT_ID
        and image.platform == PINNED_IMAGE_PLATFORM
    )


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and the pinned provider image",
)
def test_real_docker_credential_free_relay_contains_synthetic_sensitive_output() -> None:
    with tempfile.TemporaryDirectory(prefix="aml-codex-relay-real-") as directory:
        docker = IsolatedDockerClient(Path(directory))
        container_name = f"aml-codex-relay-{uuid.uuid4().hex[:12]}"
        container_id: str | None = None
        capabilities = tuple(
            argument
            for capability in CREDENTIAL_STORE_ROOT_CAPABILITIES
            for argument in ("--cap-add", capability)
        )
        try:
            container_id = docker.create_container(
                "create",
                "--name",
                container_name,
                "--pull",
                "never",
                "--read-only",
                "--tmpfs",
                CREDENTIAL_STORE_TMPFS_OPTIONS,
                "--tmpfs",
                "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
                "--tmpfs",
                "/workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
                "--cap-drop",
                "ALL",
                *capabilities,
                "--security-opt",
                "no-new-privileges",
                "--network",
                "none",
                "--user",
                "10001:10001",
                "--log-driver",
                "none",
                PINNED_IMAGE_CONTENT_ID,
                "sleep",
                "120",
            )
            docker.run("start", container_id)
            initialize = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
                ContainerCredentialStoreAction.INITIALIZE
            )
            initialized = docker.run(
                "exec",
                "--user",
                str(initialize.run_as_uid),
                container_id,
                *initialize.arguments,
                check=False,
            )
            assert initialized.returncode == 0
            scanner = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
                ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT
            )
            relay = build_container_local_codex_device_authorization_relay_arguments(
                expected_user_agent="pinned-test",
                expected_codex_home="/isolated/.codex",
                provider_arguments=(
                    "node",
                    "-e",
                    _adversarial_provider_script(),
                    "/credential-store/.codex/auth.json",
                ),
                scanner_command=scanner,
                provider_uid=10001,
                provider_gid=10001,
                timeout_seconds=3.0,
            )

            completed = docker.run(
                "exec",
                "--user",
                str(scanner.run_as_uid),
                container_id,
                *relay,
                check=False,
            )

            canary = "synthetic-adversarial-access-token-that-must-stay-container-local"
            assert completed.returncode == 0
            assert completed.stderr == ""
            assert canary not in completed.stdout
            assert "RAW_PROVIDER_BYPASS_MUST_NOT_CROSS" not in completed.stdout
            events = [json.loads(line) for line in completed.stdout.splitlines()]
            assert events[-1]["status"] == "succeeded", events
            assert events[-1]["provider_sensitive_output_contained"] is True

            attack_evidence = docker.run(
                "exec",
                "--user",
                "0",
                container_id,
                "node",
                "-e",
                "const fs=require('fs');process.stdout.write("
                "fs.readFileSync('/workspace/provider-boundary-attacks.json','utf8'))",
                check=False,
            )
            assert attack_evidence.returncode == 0
            assert json.loads(attack_evidence.stdout) == {
                "process_memory_open_denied": True,
                "signal_denied": True,
                "supervisor_fd_write_denied": True,
            }

            spawn_state = docker.run(
                "exec",
                "--user",
                "0",
                container_id,
                "node",
                "-e",
                "const fs=require('fs');process.stdout.write(JSON.stringify({"
                "failed:fs.existsSync('/workspace/scanner-tamper-descendant-spawn-failed'),"
                "started:fs.existsSync('/workspace/scanner-tamper-descendant-started')}))",
                check=False,
            )
            assert spawn_state.returncode == 0
            assert json.loads(spawn_state.stdout) == {"failed": True, "started": False}

            live_provider_processes = docker.run(
                "exec",
                "--user",
                "0",
                container_id,
                "node",
                "-e",
                _LIVE_PROVIDER_UID_PROBE,
                check=False,
            )
            assert live_provider_processes.returncode == 0
            assert json.loads(live_provider_processes.stdout) == []
            time.sleep(0.2)
            tamper_marker = docker.run(
                "exec",
                "--user",
                "0",
                container_id,
                "node",
                "-e",
                "const fs=require('fs');process.stdout.write(JSON.stringify("
                "fs.existsSync('/workspace/scanner-tamper-descendant-survived')))",
                check=False,
            )
            assert tamper_marker.returncode == 0
            assert json.loads(tamper_marker.stdout) is False
        finally:
            if container_id is not None:
                assert docker.force_remove_container(container_id)
