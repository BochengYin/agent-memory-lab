from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CODEX_DEVICE_AUTHORIZATION_URL,
    DeviceAuthorizationBootstrapFailureKind,
    DeviceAuthorizationPrompt,
    run_absolute_deadline_container_local_device_authorization_bootstrap,
    run_codex_app_server_device_authorization_bootstrap,
    run_container_local_device_authorization_bootstrap,
)
from tools.feasibility_checks._support.sensitive_output_inspector import (
    SensitiveOutputInspection,
)


class _CleanInspector:
    def __init__(self) -> None:
        self.calls: list[tuple[bytes, bytes]] = []

    def inspect(self, *, stdout: bytes, stderr: bytes) -> SensitiveOutputInspection:
        self.calls.append((stdout, stderr))
        return SensitiveOutputInspection(
            inspection_completed=True,
            secret_exposure_detected=False,
        )


def _run_script(
    script: str,
    *,
    timeout_seconds: float = 2.0,
    sensitive_output_inspector=None,
    on_prompt=None,
):
    return run_codex_app_server_device_authorization_bootstrap(
        arguments=(sys.executable, "-c", script),
        environment_allowlist={},
        expected_user_agent="pinned-test",
        expected_codex_home="/isolated/.codex",
        timeout_seconds=timeout_seconds,
        sensitive_output_inspector=sensitive_output_inspector,
        on_prompt=on_prompt,
    )


def _run_sanitized_relay_script(
    script: str,
    *,
    timeout_seconds: float = 2.0,
    on_prompt=None,
):
    return run_container_local_device_authorization_bootstrap(
        arguments=(sys.executable, "-c", script),
        environment_allowlist={},
        timeout_seconds=timeout_seconds,
        on_prompt=on_prompt,
    )


def _sanitized_relay_success_script() -> str:
    prompt = json.dumps(
        {
            "event": "device_prompt",
            "schema_version": 1,
            "verification_url": CODEX_DEVICE_AUTHORIZATION_URL,
            "user_code": "9JU8-2BECM",
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    terminal = json.dumps(
        {
            "event": "terminal",
            "inspection_completed": True,
            "provider_sensitive_output_contained": False,
            "schema_version": 1,
            "secret_exposure_detected": False,
            "status": "succeeded",
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"print({prompt!r}, flush=True); print({terminal!r}, flush=True)"


def test_absolute_deadline_container_relay_does_not_restart_clock_after_popen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.feasibility_checks._support import device_authorization_bootstrap as bootstrap

    real_popen = bootstrap.subprocess.Popen

    def delayed_process_start(*arguments: object, **options: object):
        time.sleep(0.15)
        return real_popen(*arguments, **options)

    monkeypatch.setattr(bootstrap.subprocess, "Popen", delayed_process_start)
    result = run_absolute_deadline_container_local_device_authorization_bootstrap(
        arguments=(
            sys.executable,
            "-c",
            _sanitized_relay_success_script(),
        ),
        environment_allowlist={},
        absolute_deadline_monotonic=time.monotonic() + 0.1,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT


def test_container_local_relay_accepts_only_allowlisted_prompt_and_fixed_terminal() -> None:
    delivered: list[DeviceAuthorizationPrompt] = []

    result = _run_sanitized_relay_script(
        _sanitized_relay_success_script(),
        on_prompt=delivered.append,
    )

    assert result.succeeded
    assert result.prompt is not None
    assert result.prompt.user_code == "9JU8-2BECM"
    assert delivered == [result.prompt]
    assert "9JU8-2BECM" not in repr(result)


@pytest.mark.parametrize(
    "raw_line",
    (
        "provider-sensitive-output-must-not-cross",
        '{"event":"terminal","schema_version":1,"status":"succeeded",'
        '"inspection_completed":true,"secret_exposure_detected":false,'
        '"provider_sensitive_output_contained":false,'
        '"provider_detail":"must-not-cross"}',
        '{"event":"device_prompt","schema_version":1,'
        f'"verification_url":"{CODEX_DEVICE_AUTHORIZATION_URL}",'
        '"user_code":"9JU8-2BECM","user_code":"AAAA-BBBBB"}',
    ),
)
def test_container_local_relay_fails_closed_on_any_non_allowlisted_output(raw_line: str) -> None:
    result = _run_sanitized_relay_script(f"print({raw_line!r}, flush=True)")

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
    assert raw_line not in repr(result)


def test_container_local_relay_maps_fixed_sensitive_terminal_without_detail() -> None:
    terminal = json.dumps(
        {
            "event": "terminal",
            "failure_kind": "sensitive_output",
            "schema_version": 1,
            "status": "failed",
        },
        separators=(",", ":"),
        sort_keys=True,
    )

    result = _run_sanitized_relay_script(f"print({terminal!r}, flush=True)")

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT


def _success_script(
    *,
    late_output: str | None = None,
    initialize_response_id: object = 1,
    login_response_id: object = 2,
) -> str:
    late_output_statement = (
        f"sys.stdin.read(); print({late_output!r}, flush=True)"
        if late_output is not None
        else "pass"
    )
    return f"""
import json
import os
import sys

initialize_request = json.loads(sys.stdin.readline())
assert initialize_request == {{
    "id": 1,
    "method": "initialize",
    "params": {{
        "capabilities": {{
            "optOutNotificationMethods": [
                "account/updated",
                "configWarning",
                "remoteControl/status/changed",
            ]
        }},
        "clientInfo": {{
            "name": "agent-memory-lab-feasibility",
            "title": "Agent Memory Lab Feasibility",
            "version": "v8.1",
        }}
    }},
}}
os.set_blocking(sys.stdin.fileno(), False)
try:
    pre_ack_input = sys.stdin.buffer.peek(1)
except BlockingIOError:
    pre_ack_input = b""
finally:
    os.set_blocking(sys.stdin.fileno(), True)
assert pre_ack_input == b""
print(json.dumps({{
    "id": {initialize_response_id!r},
    "result": {{
        "userAgent": "pinned-test",
        "codexHome": "/isolated/.codex",
        "platformFamily": "unix",
        "platformOs": "linux",
    }},
}}), flush=True)
remaining_requests = [json.loads(sys.stdin.readline()) for _ in range(2)]
assert remaining_requests == [
    {{"method": "initialized", "params": {{}}}},
    {{
        "id": 2,
        "method": "account/login/start",
        "params": {{"type": "chatgptDeviceCode"}},
    }},
]
print(json.dumps({{
    "id": {login_response_id!r},
    "result": {{
        "type": "chatgptDeviceCode",
        "loginId": "123e4567-e89b-12d3-a456-426614174000",
        "verificationUrl": {CODEX_DEVICE_AUTHORIZATION_URL!r},
        "userCode": "9JU8-2BECM",
    }},
}}), flush=True)
print(json.dumps({{
    "method": "account/login/completed",
    "params": {{
        "loginId": "123e4567-e89b-12d3-a456-426614174000",
        "success": True,
        "error": None,
    }},
}}), flush=True)
{late_output_statement}
"""


def test_sends_only_fixed_non_sensitive_json_rpc_and_relays_allowlisted_prompt(
    capfd: pytest.CaptureFixture[str],
) -> None:
    inspector = _CleanInspector()
    delivered: list[DeviceAuthorizationPrompt] = []

    result = _run_script(
        _success_script(),
        sensitive_output_inspector=inspector,
        on_prompt=delivered.append,
    )

    assert result.succeeded
    assert result.prompt is not None
    assert result.prompt.verification_url == CODEX_DEVICE_AUTHORIZATION_URL
    assert result.prompt.user_code == "9JU8-2BECM"
    assert delivered == [result.prompt]
    assert "9JU8-2BECM" not in repr(result)
    assert len(inspector.calls) == 1
    assert b"pinned-test" in inspector.calls[0][0]
    terminal = capfd.readouterr()
    assert terminal.out == ""
    assert terminal.err == ""


def test_scans_output_emitted_after_success_before_returning() -> None:
    inspector = _CleanInspector()

    result = _run_script(
        _success_script(late_output="late-output-must-be-scanned"),
        sensitive_output_inspector=inspector,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
    assert len(inspector.calls) == 1
    assert b"late-output-must-be-scanned" in inspector.calls[0][0]


@pytest.mark.parametrize(
    ("verification_url", "user_code"),
    (
        ("https://auth.openai.com/codex/device.evil", "9JU8-2BECM"),
        (CODEX_DEVICE_AUTHORIZATION_URL, "9ju8-2becm"),
        (CODEX_DEVICE_AUTHORIZATION_URL, "9JU8-2BEC"),
    ),
)
def test_rejects_noncanonical_structured_prompt(
    verification_url: str,
    user_code: str,
) -> None:
    script = (
        _success_script()
        .replace(repr(CODEX_DEVICE_AUTHORIZATION_URL), repr(verification_url))
        .replace('"9JU8-2BECM"', repr(user_code))
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
    assert result.prompt is None


@pytest.mark.parametrize(
    ("expected", "replacement"),
    (
        ('"userAgent": "pinned-test"', '"userAgent": "drifted-provider"'),
        ('"codexHome": "/isolated/.codex"', '"codexHome": "/unexpected"'),
    ),
)
def test_rejects_pinned_initialize_identity_drift(
    expected: str,
    replacement: str,
) -> None:
    result = _run_script(_success_script().replace(expected, replacement, 1))

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


@pytest.mark.parametrize(
    ("initialize_response_id", "login_response_id"),
    (
        pytest.param(True, 2, id="boolean-initialize-id"),
        pytest.param(1.0, 2, id="float-initialize-id"),
        pytest.param(1, 2.0, id="float-login-id"),
    ),
)
def test_rejects_non_exact_json_rpc_response_ids(
    initialize_response_id: object,
    login_response_id: object,
) -> None:
    result = _run_script(
        _success_script(
            initialize_response_id=initialize_response_id,
            login_response_id=login_response_id,
        )
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


def test_rejects_completion_for_a_different_login() -> None:
    script = _success_script().replace(
        '"loginId": "123e4567-e89b-12d3-a456-426614174000",\n' '        "success": True,',
        '"loginId": "123e4567-e89b-12d3-a456-426614174999",\n' '        "success": True,',
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


def test_provider_reported_login_failure_is_sanitized() -> None:
    script = _success_script().replace(
        '"success": True,\n        "error": None,',
        '"success": False,\n        "error": "provider-secret-detail",',
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED
    assert "provider-secret-detail" not in repr(result)


def test_protocol_failure_output_is_scanned_before_fixed_failure() -> None:
    inspector = _CleanInspector()
    script = """
import json
import sys

sys.stdin.readline()
print(json.dumps({
    "id": 1,
    "result": {
        "userAgent": "pinned-test",
        "codexHome": "/isolated/.codex",
        "platformFamily": "unix",
        "platformOs": "linux",
    },
}), flush=True)
[sys.stdin.readline() for _ in range(2)]
print(json.dumps({"id": 2, "error": {"message": "bounded-provider-detail"}}), flush=True)
"""

    result = _run_script(script, sensitive_output_inspector=inspector)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
    assert len(inspector.calls) == 1
    assert b"bounded-provider-detail" in inspector.calls[0][0]


def test_timeout_is_sanitized_and_does_not_return_a_partial_prompt(tmp_path: Path) -> None:
    started = tmp_path / "started"
    initialize_response = json.dumps(
        {
            "id": 1,
            "result": {
                "userAgent": "pinned-test",
                "codexHome": "/isolated/.codex",
                "platformFamily": "unix",
                "platformOs": "linux",
            },
        },
        separators=(",", ":"),
    )
    script = f"""
import sys
import time
from pathlib import Path

sys.stdin.readline()
print({initialize_response!r}, flush=True)
[sys.stdin.readline() for _ in range(2)]
Path({str(started)!r}).write_text("yes", encoding="utf-8")
time.sleep(10)
"""

    result = _run_script(script, timeout_seconds=0.15)

    assert started.read_text(encoding="utf-8") == "yes"
    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT
    assert result.prompt is None


@pytest.mark.parametrize(
    "unexpected_line",
    (
        '{"method":"unexpected","params":{"ephemeral_secret":"not-allowlisted"}}',
        '{"id":99,"result":{}}',
        '{"id":1,"id":2,"result":{}}',
        '{"method":"account/login/completed","params":{"loginId":"a","loginId":"b","success":true,"error":null}}',
    ),
)
def test_rejects_unknown_messages_and_duplicate_json_keys(unexpected_line: str) -> None:
    script = (
        _success_script()
        .replace(
            "import sys\n",
            f"import sys\nunexpected_line = {unexpected_line!r}\n",
        )
        .replace(
            'print(json.dumps({\n    "id": 1,',
            'print(unexpected_line, flush=True)\nprint(json.dumps({\n    "id": 1,',
            1,
        )
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


def test_rejects_duplicate_keys_inside_an_allowlisted_notification() -> None:
    duplicate = (
        '{"method":"account/updated","params":'
        '{"authMode":null,"authMode":"chatgpt","planType":null}}'
    )
    script = _success_script().replace(
        "remaining_requests =",
        f"print({duplicate!r}, flush=True)\nremaining_requests =",
        1,
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


def test_rejects_even_known_notifications_because_the_client_opts_out() -> None:
    valid_notification = json.dumps(
        {
            "method": "account/updated",
            "params": {"authMode": "chatgpt", "planType": "plus"},
        },
        separators=(",", ":"),
    )
    script = _success_script().replace(
        'print(json.dumps({\n    "method": "account/login/completed",',
        f"print({valid_notification!r}, flush=True)\n"
        'print(json.dumps({\n    "method": "account/login/completed",',
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


def test_rejects_extra_fields_on_an_allowlisted_notification() -> None:
    invalid_notification = json.dumps(
        {
            "method": "account/updated",
            "params": {
                "authMode": "chatgpt",
                "planType": "plus",
                "ephemeralSecret": "must-not-be-ignored",
            },
        },
        separators=(",", ":"),
    )
    script = _success_script().replace(
        'print(json.dumps({\n    "method": "account/login/completed",',
        f"print({invalid_notification!r}, flush=True)\n"
        'print(json.dumps({\n    "method": "account/login/completed",',
    )

    result = _run_script(script)

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
