from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CODEX_DEVICE_AUTHORIZATION_URL,
    DeviceAuthorizationBootstrapFailureKind,
    DeviceAuthorizationPrompt,
    run_device_authorization_bootstrap,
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
    maximum_output_bytes: int = 16 * 1024,
    sensitive_output_inspector=None,
    on_prompt=None,
):
    return run_device_authorization_bootstrap(
        arguments=(sys.executable, "-c", script),
        environment_allowlist={},
        timeout_seconds=timeout_seconds,
        maximum_output_bytes=maximum_output_bytes,
        sensitive_output_inspector=sensitive_output_inspector,
        on_prompt=on_prompt,
    )


def test_returns_only_the_allowlisted_prompt_and_never_forwards_raw_streams(
    capfd: pytest.CaptureFixture[str],
) -> None:
    ignored_output = "provider-noise-that-must-not-be-forwarded"
    inspector = _CleanInspector()
    delivered: list[DeviceAuthorizationPrompt] = []
    script = f"""
import sys

print({('visit ' + CODEX_DEVICE_AUTHORIZATION_URL)!r}, file=sys.stderr, flush=True)
print("enter 9JU8-2BECM", flush=True)
print({ignored_output!r}, file=sys.stderr, flush=True)
"""

    result = _run_script(
        script,
        sensitive_output_inspector=inspector,
        on_prompt=delivered.append,
    )

    assert result.succeeded
    assert result.failure is None
    assert result.prompt is not None
    assert result.prompt.verification_url == CODEX_DEVICE_AUTHORIZATION_URL
    assert result.prompt.user_code == "9JU8-2BECM"
    assert delivered == [result.prompt]
    assert len(inspector.calls) == 1
    captured_stdout, captured_stderr = inspector.calls[0]
    assert b"9JU8-2BECM" in captured_stdout
    assert ignored_output.encode() in captured_stderr
    assert ignored_output not in repr(result)
    assert "9JU8-2BECM" not in repr(result)
    terminal = capfd.readouterr()
    assert terminal.out == ""
    assert terminal.err == ""


def test_delivers_the_sanitized_prompt_while_the_device_process_is_running(
    tmp_path: Path,
) -> None:
    authorization_completed = tmp_path / "authorization-completed"
    script = f"""
import time
from pathlib import Path

print({CODEX_DEVICE_AUTHORIZATION_URL!r}, flush=True)
print("9JU8-2BECM", flush=True)
deadline = time.monotonic() + 1
while not Path({str(authorization_completed)!r}).exists():
    if time.monotonic() >= deadline:
        raise SystemExit(23)
    time.sleep(0.005)
"""

    def complete_authorization(prompt: DeviceAuthorizationPrompt) -> None:
        assert prompt.user_code == "9JU8-2BECM"
        authorization_completed.write_text("complete", encoding="utf-8")

    result = _run_script(script, on_prompt=complete_authorization)

    assert result.succeeded
    assert authorization_completed.read_text(encoding="utf-8") == "complete"


@pytest.mark.parametrize(
    ("url", "code"),
    (
        ("https://auth.openai.com/codex/device.evil", "9JU8-2BECM"),
        ("https://auth.openai.com/codex/device?redirect=evil", "9JU8-2BECM"),
        (CODEX_DEVICE_AUTHORIZATION_URL, "9JU8-2BEC"),
        (CODEX_DEVICE_AUTHORIZATION_URL, "9JU8-2BECMX"),
        (CODEX_DEVICE_AUTHORIZATION_URL, "9ju8-2becm"),
        (CODEX_DEVICE_AUTHORIZATION_URL, "X9JU8-2BECMY"),
    ),
)
def test_rejects_non_allowlisted_urls_and_noncanonical_codes(url: str, code: str) -> None:
    result = _run_script(f"print({url!r}); print({code!r})")

    assert not result.succeeded
    assert result.prompt is None
    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
    assert url not in repr(result)
    assert code not in repr(result)


def test_rejects_conflicting_one_time_codes() -> None:
    result = _run_script(f"""
print({CODEX_DEVICE_AUTHORIZATION_URL!r})
print("9JU8-2BECM")
print("7AAA-8BBBB")
""")

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID


def test_nonzero_failure_has_only_a_fixed_category_and_no_provider_output() -> None:
    secret = "provider-error-secret-must-not-escape"
    result = _run_script(f"""
import sys
print({secret!r})
print({secret!r}, file=sys.stderr)
raise SystemExit(19)
""")

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED
    assert result.prompt is None
    assert secret not in repr(result)
    assert "19" not in repr(result.failure)


def test_nonzero_failure_output_is_inspected_before_the_fixed_failure_is_returned() -> None:
    inspector = _CleanInspector()

    result = _run_script(
        "import sys; print('bounded-failure-output'); raise SystemExit(19)",
        sensitive_output_inspector=inspector,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED
    assert len(inspector.calls) == 1
    assert b"bounded-failure-output" in inspector.calls[0][0]


def test_sensitive_nonzero_failure_output_overrides_the_process_failure_category() -> None:
    class DetectingInspector:
        def inspect(self, *, stdout: bytes, stderr: bytes) -> SensitiveOutputInspection:
            assert b"provider-secret" in stdout + stderr
            return SensitiveOutputInspection(
                inspection_completed=True,
                secret_exposure_detected=True,
            )

    result = _run_script(
        "import sys; print('provider-secret'); raise SystemExit(19)",
        sensitive_output_inspector=DetectingInspector(),
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT
    assert "provider-secret" not in repr(result)


def test_timeout_is_bounded_sanitized_and_kills_the_process_group(tmp_path: Path) -> None:
    child_pid_path = tmp_path / "device-child.pid"
    partial = "partial-device-output-must-not-escape"
    child_script = f"""
import os
import time
from pathlib import Path

Path({str(child_pid_path)!r}).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(10)
"""
    parent_script = f"""
import subprocess
import sys
import time

print({partial!r}, flush=True)
subprocess.Popen([sys.executable, "-c", {child_script!r}])
time.sleep(10)
"""
    started_at = time.monotonic()

    result = _run_script(parent_script, timeout_seconds=0.15)

    assert time.monotonic() - started_at < 1.5
    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.TIMEOUT
    assert partial not in repr(result)
    child_pid = int(child_pid_path.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 1.0
    while _process_exists(child_pid) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not _process_exists(child_pid)


@pytest.mark.parametrize("stream", ("stdout", "stderr"))
def test_output_overflow_is_bounded_and_sanitized(stream: str) -> None:
    script = f"""
import sys

destination = sys.{stream}.buffer
while True:
    destination.write(b"secret-noise-" * 1024)
    destination.flush()
"""
    started_at = time.monotonic()

    result = _run_script(
        script,
        timeout_seconds=2.0,
        maximum_output_bytes=4096,
    )

    assert time.monotonic() - started_at < 1.5
    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
    assert "secret-noise" not in repr(result)


@pytest.mark.parametrize("inspector_behavior", ("detected", "incomplete", "raises", "wrong-type"))
def test_sensitive_output_inspection_fails_closed_without_leaking(
    inspector_behavior: str,
) -> None:
    class Inspector:
        def inspect(self, *, stdout: bytes, stderr: bytes):
            assert b"9JU8-2BECM" in stdout + stderr
            if inspector_behavior == "detected":
                return SensitiveOutputInspection(True, True)
            if inspector_behavior == "incomplete":
                return SensitiveOutputInspection(False, True)
            if inspector_behavior == "raises":
                raise RuntimeError("scanner-secret-must-not-escape")
            return object()

    result = _run_script(
        f"print({CODEX_DEVICE_AUTHORIZATION_URL!r}); print('9JU8-2BECM')",
        sensitive_output_inspector=Inspector(),
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT
    assert result.prompt is None
    assert "scanner-secret" not in repr(result)


def test_successful_process_output_is_inspected_before_schema_failure() -> None:
    class FailingInspector:
        def inspect(self, *, stdout: bytes, stderr: bytes):
            assert b"malformed-success-output" in stdout
            raise RuntimeError("scanner-detail-must-not-escape")

    result = _run_script(
        "print('malformed-success-output')",
        sensitive_output_inspector=FailingInspector(),
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT
    assert "scanner-detail" not in repr(result)
    assert "malformed-success-output" not in repr(result)


def test_prompt_delivery_failure_is_sanitized() -> None:
    def fail_delivery(_: DeviceAuthorizationPrompt) -> None:
        raise RuntimeError("delivery-secret-must-not-escape")

    result = _run_script(
        f"print({CODEX_DEVICE_AUTHORIZATION_URL!r}); print('9JU8-2BECM')",
        on_prompt=fail_delivery,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED
    assert result.prompt is None
    assert "delivery-secret" not in repr(result)


def test_process_start_failure_is_sanitized() -> None:
    result = run_device_authorization_bootstrap(
        arguments=("/does/not/exist/provider-secret",),
        environment_allowlist={},
        timeout_seconds=1.0,
    )

    assert result.failure is not None
    assert result.failure.kind is DeviceAuthorizationBootstrapFailureKind.PROCESS_START_FAILED
    assert "/does/not/exist" not in repr(result)


def test_provider_receives_only_the_explicit_environment_allowlist() -> None:
    marker_name = "DEVICE_BOOTSTRAP_ALLOWED_MARKER"
    host_only_name = "DEVICE_BOOTSTRAP_HOST_SECRET"
    os.environ[host_only_name] = "must-not-reach-provider"
    try:
        script = f"""
import os
assert os.environ.get({marker_name!r}) == "allowed"
assert {host_only_name!r} not in os.environ
print({CODEX_DEVICE_AUTHORIZATION_URL!r})
print("9JU8-2BECM")
"""
        result = run_device_authorization_bootstrap(
            arguments=(sys.executable, "-c", script),
            environment_allowlist={marker_name: "allowed"},
            timeout_seconds=2.0,
        )
    finally:
        os.environ.pop(host_only_name, None)

    assert result.succeeded


@pytest.mark.parametrize(
    ("keyword", "value"),
    (
        ("timeout_seconds", 0),
        ("timeout_seconds", True),
        ("maximum_output_bytes", 0),
        ("maximum_output_bytes", True),
    ),
)
def test_invalid_bounds_are_rejected(keyword: str, value: object) -> None:
    arguments = {
        "arguments": (sys.executable, "-c", "raise AssertionError"),
        "environment_allowlist": {},
        "timeout_seconds": 1.0,
        "maximum_output_bytes": 1024,
    }
    arguments[keyword] = value

    with pytest.raises(ValueError):
        run_device_authorization_bootstrap(**arguments)  # type: ignore[arg-type]


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        status = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2]
    except (FileNotFoundError, IndexError, PermissionError):
        return True
    return status != "Z"
