from __future__ import annotations

import subprocess
import sys

import pytest

from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_handoff import (  # noqa: E501
    LIVE_HANDOFF_TIMEOUT_SECONDS,
    ClaudeLiveHandoffFailed,
    ClaudeLiveHandoffFailureKind,
    hidden_handoff_input_available,
    read_hidden_one_time_handoff,
)

HANDOFF = b"authorization-code-123456789#state-value-abcdefghijklmnopqrstuvwxyz"


class _Clock:
    def __init__(self, *values: float) -> None:
        self._values = iter(values)

    def __call__(self) -> float:
        return next(self._values)


def test_macos_hidden_dialog_is_preferred_without_a_tty_and_keeps_secret_out_of_command(
    capsys,
) -> None:
    captured: dict[str, object] = {}
    osascript_probe_count = 0

    def osascript_exists() -> bool:
        nonlocal osascript_probe_count
        osascript_probe_count += 1
        return True

    def runner(command, **kwargs):
        captured["command"] = tuple(command)
        captured["kwargs"] = dict(kwargs)
        return subprocess.CompletedProcess(command, 0, HANDOFF + b"\n", b"")

    result = read_hidden_one_time_handoff(
        16 * 1024,
        platform="darwin",
        osascript_exists=osascript_exists,
        stdin_isatty=lambda: False,
        runner=runner,
        clock=_Clock(10.0, 11.0),
        home="/tmp/claude-live-test-home",
    )

    assert result == HANDOFF
    assert osascript_probe_count == 1
    command = captured["command"]
    assert isinstance(command, tuple)
    assert command[:2] == ("/usr/bin/osascript", "-e")
    assert "hidden answer" in command[-1]
    assert HANDOFF.decode() not in "\x00".join(command)
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["timeout"] == LIVE_HANDOFF_TIMEOUT_SECONDS == 300.0
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.PIPE
    assert kwargs["check"] is False
    assert kwargs["start_new_session"] is True
    assert kwargs["env"] == {
        "HOME": "/tmp/claude-live-test-home",
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    }
    assert HANDOFF.decode() not in repr(kwargs)
    captured_output = capsys.readouterr()
    assert captured_output.out == ""
    assert captured_output.err == ""


def test_real_tty_uses_a_bounded_getpass_subprocess_fallback() -> None:
    captured: dict[str, object] = {}

    def runner(command, **kwargs):
        captured["command"] = tuple(command)
        captured["kwargs"] = dict(kwargs)
        return subprocess.CompletedProcess(command, 0, HANDOFF, b"")

    result = read_hidden_one_time_handoff(
        16 * 1024,
        platform="linux",
        osascript_exists=lambda: False,
        stdin_isatty=lambda: True,
        runner=runner,
        clock=_Clock(20.0, 21.0),
        python_executable=sys.executable,
        home="/tmp/claude-live-test-home",
    )

    assert result == HANDOFF
    command = captured["command"]
    assert isinstance(command, tuple)
    assert command[:3] == (sys.executable, "-I", "-c")
    assert "getpass.getpass" in command[-1]
    assert HANDOFF.decode() not in "\x00".join(command)
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["timeout"] == LIVE_HANDOFF_TIMEOUT_SECONDS
    assert kwargs["start_new_session"] is False


@pytest.mark.parametrize(
    ("runner_result", "clock", "expected_kind"),
    (
        (
            subprocess.TimeoutExpired(
                ["/usr/bin/osascript"],
                LIVE_HANDOFF_TIMEOUT_SECONDS,
                output=HANDOFF,
                stderr=b"provider detail must not escape",
            ),
            _Clock(0.0),
            ClaudeLiveHandoffFailureKind.TIMED_OUT,
        ),
        (
            subprocess.CompletedProcess(
                ["/usr/bin/osascript"],
                1,
                HANDOFF,
                b"provider detail must not escape",
            ),
            _Clock(0.0, 1.0),
            ClaudeLiveHandoffFailureKind.CANCELLED,
        ),
        (
            subprocess.CompletedProcess(
                ["/usr/bin/osascript"],
                0,
                b"x" * ((16 * 1024) + 1),
                b"",
            ),
            _Clock(0.0, 1.0),
            ClaudeLiveHandoffFailureKind.OUTPUT_REJECTED,
        ),
        (
            subprocess.CompletedProcess(
                ["/usr/bin/osascript"],
                0,
                HANDOFF,
                b"",
            ),
            _Clock(0.0, LIVE_HANDOFF_TIMEOUT_SECONDS + 0.001),
            ClaudeLiveHandoffFailureKind.TIMED_OUT,
        ),
    ),
)
def test_timeout_cancel_oversize_and_late_completion_expose_only_fixed_failure_kind(
    runner_result,
    clock,
    expected_kind: ClaudeLiveHandoffFailureKind,
    capsys,
) -> None:
    def runner(_command, **_kwargs):
        if isinstance(runner_result, BaseException):
            raise runner_result
        return runner_result

    with pytest.raises(ClaudeLiveHandoffFailed) as raised:
        read_hidden_one_time_handoff(
            16 * 1024,
            platform="darwin",
            osascript_exists=lambda: True,
            stdin_isatty=lambda: False,
            runner=runner,
            clock=clock,
            home="/tmp/claude-live-test-home",
        )

    assert raised.value.kind is expected_kind
    assert str(raised.value) == expected_kind.value
    assert HANDOFF.decode() not in str(raised.value)
    assert "provider detail" not in str(raised.value)
    captured_output = capsys.readouterr()
    assert captured_output.out == ""
    assert captured_output.err == ""


def test_non_macos_without_tty_is_unavailable_before_a_runner_is_called() -> None:
    called = False

    def runner(_command, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("runner must not be called")

    assert (
        hidden_handoff_input_available(
            platform="linux",
            osascript_exists=lambda: False,
            stdin_isatty=lambda: False,
        )
        is False
    )
    with pytest.raises(ClaudeLiveHandoffFailed) as raised:
        read_hidden_one_time_handoff(
            16 * 1024,
            platform="linux",
            osascript_exists=lambda: False,
            stdin_isatty=lambda: False,
            runner=runner,
            clock=_Clock(0.0),
        )

    assert raised.value.kind is ClaudeLiveHandoffFailureKind.UNAVAILABLE
    assert called is False
