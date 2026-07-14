from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path
from typing import BinaryIO

import pytest

from tools.feasibility_checks._support.credential_sandbox import open_credential_material
from tools.feasibility_checks._support.sanitized_provider_process import (
    ProviderProcessFailureKind,
    run_sanitized_provider_process,
)


def test_provider_process_receives_only_the_explicit_environment_allowlist(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SYNTHETIC_HOST_SECRET", "must-not-reach-provider")
    probe = """
import json
import os

print(json.dumps({
    "allowed": os.environ.get("PROVIDER_CHECK_MARKER"),
    "host_secret_present": "SYNTHETIC_HOST_SECRET" in os.environ,
}))
"""

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={"PROVIDER_CHECK_MARKER": "allowed"},
        timeout_seconds=2.0,
        parse_stdout=json.loads,
        credential_material=(),
    )

    assert result.succeeded
    assert result.parsed_output == {
        "allowed": "allowed",
        "host_secret_present": False,
    }
    assert result.failure is None


def test_provider_process_can_receive_streamed_stdin_without_inheriting_the_terminal(
    tmp_path: Path,
) -> None:
    source = tmp_path / "auth.json"
    secret = "synthetic-stdin-token-1234567890"
    source.write_text(json.dumps({"tokens": {"access_token": secret}}), encoding="utf-8")
    source.chmod(0o600)
    probe = """
import json
import sys

token = sys.stdin.read()
print(json.dumps({"received": bool(token), "length_is_bounded": len(token) < 4096}))
"""

    def stream_access_token(destination: BinaryIO) -> None:
        material.write_json_string_to(destination, ("tokens", "access_token"))

    with open_credential_material(source) as material:
        result = run_sanitized_provider_process(
            arguments=(sys.executable, "-c", probe),
            environment_allowlist={},
            timeout_seconds=2.0,
            parse_stdout=json.loads,
            credential_material=(material,),
            write_stdin=stream_access_token,
        )

    assert result.succeeded
    assert result.parsed_output == {"received": True, "length_is_bounded": True}
    assert secret not in repr(result)


def test_nonzero_exit_is_typed_without_retaining_raw_output() -> None:
    sensitive_output = "provider-sensitive-output-must-not-escape"
    probe = f"""
import sys

print({sensitive_output!r})
print({sensitive_output!r}, file=sys.stderr)
raise SystemExit(17)
"""

    def parser_must_not_run(_: str) -> object:
        raise AssertionError("parser ran for a failed provider process")

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=2.0,
        parse_stdout=parser_must_not_run,
        credential_material=(),
    )

    assert not result.succeeded
    assert result.parsed_output is None
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.NONZERO
    assert result.failure.exit_code == 17
    assert sensitive_output not in repr(result)
    assert sensitive_output not in repr(result.failure)


def test_timeout_is_typed_without_retaining_partial_output() -> None:
    sensitive_output = "partial-provider-output-must-not-escape"
    probe = f"""
import time

print({sensitive_output!r}, flush=True)
time.sleep(10)
"""

    def parser_must_not_run(_: str) -> object:
        raise AssertionError("parser ran for a timed-out provider process")

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=0.05,
        parse_stdout=parser_must_not_run,
        credential_material=(),
    )

    assert not result.succeeded
    assert result.parsed_output is None
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.TIMEOUT
    assert result.failure.exit_code is None
    assert sensitive_output not in repr(result)
    assert sensitive_output not in repr(result.failure)


def test_timeout_kills_descendants_that_keep_capture_pipes_open() -> None:
    probe = """
import subprocess
import sys
import time

subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
time.sleep(2)
"""
    started_at = time.monotonic()

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=0.05,
        parse_stdout=json.loads,
        credential_material=(),
    )

    assert time.monotonic() - started_at < 1.0
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.TIMEOUT


@pytest.mark.parametrize("stream_name", ("stdout", "stderr"))
def test_provider_output_is_killed_at_the_explicit_per_stream_capture_limit(
    stream_name: str,
) -> None:
    probe = f"""
import sys

destination = sys.{stream_name}.buffer
while True:
    destination.write(b"x" * 4096)
    destination.flush()
"""
    started_at = time.monotonic()

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=2.0,
        maximum_output_bytes=8192,
        parse_stdout=json.loads,
        credential_material=(),
    )

    assert time.monotonic() - started_at < 1.0
    assert not result.succeeded
    assert result.parsed_output is None
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.OUTPUT_LIMIT_EXCEEDED
    assert result.failure.exit_code is None


def test_default_provider_output_limit_is_finite() -> None:
    probe = """
import sys

destination = sys.stdout.buffer
while True:
    destination.write(b"x" * 65536)
    destination.flush()
"""

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=2.0,
        parse_stdout=json.loads,
        credential_material=(),
    )

    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.OUTPUT_LIMIT_EXCEEDED


def test_output_limit_kills_a_descendant_in_the_provider_process_group(
    tmp_path: Path,
) -> None:
    descendant_pid_path = tmp_path / "descendant.pid"
    descendant = f"""
import os
import time
from pathlib import Path

Path({str(descendant_pid_path)!r}).write_text(str(os.getpid()), encoding="utf-8")
while True:
    os.write(1, b"x" * 4096)
    time.sleep(0.001)
"""
    probe = f"""
import subprocess
import sys
import time
from pathlib import Path

subprocess.Popen([sys.executable, "-c", {descendant!r}])
deadline = time.monotonic() + 1
while not Path({str(descendant_pid_path)!r}).exists():
    if time.monotonic() >= deadline:
        raise RuntimeError("descendant did not start")
    time.sleep(0.001)
time.sleep(10)
"""

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=2.0,
        maximum_output_bytes=8192,
        parse_stdout=json.loads,
        credential_material=(),
    )

    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.OUTPUT_LIMIT_EXCEEDED
    descendant_pid = int(descendant_pid_path.read_text(encoding="utf-8"))
    disappearance_deadline = time.monotonic() + 1.0
    while _process_exists(descendant_pid) and time.monotonic() < disappearance_deadline:
        time.sleep(0.01)
    assert not _process_exists(descendant_pid)


def test_output_limit_bounds_drain_when_a_descendant_escapes_the_process_group() -> None:
    descendant = """
import os
import time

while True:
    os.write(1, b"x" * 4096)
    time.sleep(0.001)
"""
    probe = f"""
import subprocess
import sys
import time

subprocess.Popen([sys.executable, "-c", {descendant!r}], start_new_session=True)
time.sleep(10)
"""
    started_at = time.monotonic()

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", probe),
        environment_allowlist={},
        timeout_seconds=3.0,
        maximum_output_bytes=8192,
        parse_stdout=json.loads,
        credential_material=(),
    )

    assert time.monotonic() - started_at < 1.5
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.PROCESS_DRAIN_FAILED


def test_captured_credential_exposure_precedes_output_limit(tmp_path: Path) -> None:
    source = tmp_path / "auth.json"
    secret = "synthetic-output-limit-token-1234567890"
    source.write_text(json.dumps({"access_token": secret}), encoding="utf-8")
    source.chmod(0o600)
    probe = f"""
import sys

destination = sys.stderr.buffer
destination.write({secret.encode()!r})
while True:
    destination.write(b"x" * 4096)
    destination.flush()
"""

    with open_credential_material(source) as material:
        result = run_sanitized_provider_process(
            arguments=(sys.executable, "-c", probe),
            environment_allowlist={},
            timeout_seconds=2.0,
            maximum_output_bytes=8192,
            parse_stdout=json.loads,
            credential_material=(material,),
        )

    assert result.secret_exposure_detected
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.SECRET_EXPOSURE
    assert secret not in repr(result)


def _process_exists(process_id: int) -> bool:
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def test_parser_exception_is_normalized_without_exposing_its_message() -> None:
    sensitive_parser_message = "parser-saw-provider-sensitive-output"

    def failing_parser(_: str) -> object:
        raise RuntimeError(sensitive_parser_message)

    result = run_sanitized_provider_process(
        arguments=(sys.executable, "-c", "print('{}')"),
        environment_allowlist={},
        timeout_seconds=2.0,
        parse_stdout=failing_parser,
        credential_material=(),
    )

    assert not result.succeeded
    assert result.parsed_output is None
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.OUTPUT_SCHEMA_INVALID
    assert result.failure.exit_code == 0
    assert sensitive_parser_message not in repr(result)
    assert sensitive_parser_message not in repr(result.failure)


def test_credential_exposure_in_stderr_is_a_boolean_typed_failure(tmp_path: Path) -> None:
    source = tmp_path / "auth.json"
    secret = "synthetic-provider-token-1234567890"
    source.write_text(json.dumps({"access_token": secret}), encoding="utf-8")
    source.chmod(0o600)

    def parser_must_not_run(_: str) -> object:
        raise AssertionError("parser ran after credential exposure")

    with open_credential_material(source) as material:
        result = run_sanitized_provider_process(
            arguments=(
                sys.executable,
                "-c",
                f"import sys; print({secret!r}, file=sys.stderr)",
            ),
            environment_allowlist={},
            timeout_seconds=2.0,
            parse_stdout=parser_must_not_run,
            credential_material=(material,),
        )

    assert not result.succeeded
    assert result.secret_exposure_detected
    assert result.parsed_output is None
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.SECRET_EXPOSURE
    assert result.failure.exit_code == 0
    assert secret not in repr(result)
    assert secret not in repr(result.failure)


def test_partial_output_is_scanned_for_credentials_before_reporting_timeout(
    tmp_path: Path,
) -> None:
    source = tmp_path / "auth.json"
    secret = "synthetic-timeout-token-1234567890"
    source.write_text(json.dumps({"refresh_token": secret}), encoding="utf-8")
    source.chmod(0o600)
    probe = f"""
import time

print({secret!r}, flush=True)
time.sleep(10)
"""

    with open_credential_material(source) as material:
        result = run_sanitized_provider_process(
            arguments=(sys.executable, "-c", probe),
            environment_allowlist={},
            timeout_seconds=0.05,
            parse_stdout=json.loads,
            credential_material=(material,),
        )

    assert result.secret_exposure_detected
    assert result.failure is not None
    assert result.failure.kind is ProviderProcessFailureKind.SECRET_EXPOSURE
    assert result.failure.exit_code is None
    assert secret not in repr(result)
    assert secret not in repr(result.failure)


@pytest.mark.parametrize(
    "encoded_secret",
    (
        base64.b64encode(b"synthetic-encoded-token-1234567890").decode("ascii"),
        base64.urlsafe_b64encode(b"synthetic-encoded-token-1234567890").decode(
            "ascii"
        ),
        b"synthetic-encoded-token-1234567890".hex(),
    ),
)
def test_reversible_credential_encodings_are_detected(
    tmp_path: Path,
    encoded_secret: str,
) -> None:
    source = tmp_path / "auth.json"
    secret = "synthetic-encoded-token-1234567890"
    source.write_text(json.dumps({"access_token": secret}), encoding="utf-8")
    source.chmod(0o600)

    with open_credential_material(source) as material:
        result = run_sanitized_provider_process(
            arguments=(sys.executable, "-c", f"print({encoded_secret!r})"),
            environment_allowlist={},
            timeout_seconds=2.0,
            parse_stdout=lambda output: output,
            credential_material=(material,),
        )

    assert result.secret_exposure_detected
    assert encoded_secret not in repr(result)
