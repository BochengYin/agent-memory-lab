from __future__ import annotations

import sys
import time

import pytest

from agent_memory_lab.execution import bounded_secret_subprocess
from agent_memory_lab.execution.bounded_secret_subprocess import (
    BoundedSecretSubprocessFailed,
    BoundedSecretSubprocessFailureKind,
    run_bounded_secret_subprocess,
)


def test_completed_secret_process_returns_only_owned_mutable_output() -> None:
    result = run_bounded_secret_subprocess(
        (
            sys.executable,
            "-I",
            "-c",
            "import os;os.write(1,b'one-time-handoff')",
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        output_limit_bytes=64,
        environment={"PATH": "/usr/bin:/bin"},
    )

    assert result.returncode == 0
    assert type(result.stdout) is bytearray
    assert result.stdout == b"one-time-handoff"
    assert result.stderr == bytearray()
    assert result.lifecycle_proven is True

    result.clear()

    assert result.stdout == bytearray()
    assert result.stderr == bytearray()


def test_bounded_mutable_secret_input_uses_stdin_without_entering_argv_or_environment() -> None:
    secret_input = bytearray(b"synthetic-project-keychain-envelope")
    arguments = (
        sys.executable,
        "-I",
        "-c",
        "import os; value=os.read(0, 128); os.write(1, value)",
    )
    environment = {"PATH": "/usr/bin:/bin"}

    result = run_bounded_secret_subprocess(
        arguments,
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        output_limit_bytes=128,
        environment=environment,
        secret_stdin=secret_input,
        input_limit_bytes=128,
    )

    assert result.stdout == secret_input
    assert result.lifecycle_proven is True
    assert bytes(secret_input) not in "\x00".join(arguments).encode()
    assert all(bytes(secret_input) not in value.encode() for value in environment.values())

    result.clear()
    secret_input.clear()


def test_output_limit_after_secret_stdin_close_is_still_sanitized_and_reaped() -> None:
    secret_input = bytearray(b"synthetic-keychain-write-payload")

    with pytest.raises(BoundedSecretSubprocessFailed) as raised:
        run_bounded_secret_subprocess(
            (
                sys.executable,
                "-I",
                "-c",
                ("import os;" "os.read(0,128);" "os.write(1,b'sensitive-output-prefix'+b'x'*4096)"),
            ),
            timeout_seconds=2.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=32,
            environment={"PATH": "/usr/bin:/bin"},
            secret_stdin=secret_input,
            input_limit_bytes=128,
        )

    assert raised.value.kind is BoundedSecretSubprocessFailureKind.OUTPUT_LIMIT_EXCEEDED
    assert str(raised.value) == "secret_subprocess_output_limit_exceeded"
    assert "sensitive-output-prefix" not in str(raised.value)
    secret_input.clear()


@pytest.mark.parametrize(
    ("script", "timeout_seconds", "output_limit_bytes", "expected_kind"),
    (
        (
            "import os;os.write(1,b'secret-prefix'+b'x'*4096)",
            2.0,
            32,
            BoundedSecretSubprocessFailureKind.OUTPUT_LIMIT_EXCEEDED,
        ),
        (
            "import time;time.sleep(5)",
            0.05,
            64,
            BoundedSecretSubprocessFailureKind.TIMED_OUT,
        ),
    ),
)
def test_secret_process_failure_is_bounded_reaped_and_exposes_no_output(
    script: str,
    timeout_seconds: float,
    output_limit_bytes: int,
    expected_kind: BoundedSecretSubprocessFailureKind,
) -> None:
    started = time.monotonic()

    with pytest.raises(BoundedSecretSubprocessFailed) as raised:
        run_bounded_secret_subprocess(
            (sys.executable, "-I", "-c", script),
            timeout_seconds=timeout_seconds,
            termination_timeout_seconds=1.0,
            output_limit_bytes=output_limit_bytes,
            environment={"PATH": "/usr/bin:/bin"},
        )

    assert time.monotonic() - started < 2.0
    assert raised.value.kind is expected_kind
    assert str(raised.value) == expected_kind.value
    assert "secret-prefix" not in str(raised.value)
    assert not hasattr(raised.value, "stdout")
    assert not hasattr(raised.value, "stderr")


def test_secret_process_absolute_deadline_is_not_restarted_after_popen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    real_popen = bounded_secret_subprocess.subprocess.Popen

    def advance_clock_after_start(*arguments: object, **options: object):
        process = real_popen(*arguments, **options)
        clock[0] = 200.5
        return process

    monkeypatch.setattr(bounded_secret_subprocess.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        bounded_secret_subprocess.subprocess,
        "Popen",
        advance_clock_after_start,
    )

    with pytest.raises(BoundedSecretSubprocessFailed) as raised:
        run_bounded_secret_subprocess(
            (sys.executable, "-I", "-c", "print('fixed-but-too-late')"),
            timeout_seconds=500.0,
            absolute_deadline_monotonic=200.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=64,
        )

    assert raised.value.kind is BoundedSecretSubprocessFailureKind.TIMED_OUT


def test_secret_process_relative_timeout_remains_a_ceiling_with_later_absolute_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    real_popen = bounded_secret_subprocess.subprocess.Popen

    def advance_clock_after_start(*arguments: object, **options: object):
        process = real_popen(*arguments, **options)
        clock[0] = 110.5
        return process

    monkeypatch.setattr(bounded_secret_subprocess.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        bounded_secret_subprocess.subprocess,
        "Popen",
        advance_clock_after_start,
    )

    with pytest.raises(BoundedSecretSubprocessFailed) as raised:
        run_bounded_secret_subprocess(
            (sys.executable, "-I", "-c", "print('child-ceiling-expired')"),
            timeout_seconds=10.0,
            absolute_deadline_monotonic=200.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=64,
        )

    assert raised.value.kind is BoundedSecretSubprocessFailureKind.TIMED_OUT


def test_secret_success_validation_cannot_cross_the_fixed_process_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    real_group_check = bounded_secret_subprocess._process_group_is_quiescent

    def expire_after_group_check(process_group_id: int) -> bool:
        result = real_group_check(process_group_id)
        clock[0] = 111.0
        return result

    monkeypatch.setattr(bounded_secret_subprocess.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        bounded_secret_subprocess,
        "_process_group_is_quiescent",
        expire_after_group_check,
    )

    with pytest.raises(BoundedSecretSubprocessFailed) as raised:
        run_bounded_secret_subprocess(
            (sys.executable, "-I", "-c", "pass"),
            timeout_seconds=10.0,
            absolute_deadline_monotonic=200.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=64,
        )

    assert raised.value.kind is BoundedSecretSubprocessFailureKind.TIMED_OUT
