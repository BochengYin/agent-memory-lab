"""Bounded hidden input for the user-assisted Claude OAuth handoff."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Final

LIVE_HANDOFF_TIMEOUT_SECONDS: Final[float] = 300.0
_MAXIMUM_LIVE_HANDOFF_BYTES: Final[int] = 16 * 1024
_MACOS_OSASCRIPT: Final[str] = "/usr/bin/osascript"
_SAFE_PATH: Final[str] = "/usr/bin:/bin:/usr/sbin:/sbin"
_DIALOG_SCRIPT: Final[str] = (
    'set dialogResult to display dialog "Paste the one-time Claude authorization result" '
    'default answer "" buttons {"Cancel", "Continue"} default button "Continue" '
    'cancel button "Cancel" with title "Agent Memory Lab" with hidden answer\n'
    "set answerText to text returned of dialogResult\n"
    'if (count characters of answerText) > 16384 then return ""\n'
    "return answerText"
)
_GETPASS_SCRIPT: Final[str] = """
import getpass
import sys

value = getpass.getpass(
    "Paste the one-time Claude authorization result (input is hidden): "
).encode("utf-8")
if not 1 <= len(value) <= 16384:
    raise SystemExit(78)
sys.stdout.buffer.write(value)
sys.stdout.buffer.flush()
""".strip()

CommandRunner = Callable[..., subprocess.CompletedProcess[bytes]]
MonotonicClock = Callable[[], float]
AvailabilityProbe = Callable[[], bool]


class ClaudeLiveHandoffFailureKind(StrEnum):
    """Sanitized terminal kinds; none can carry provider or handoff material."""

    TIMED_OUT = "live_handoff_timed_out"
    CANCELLED = "live_handoff_cancelled"
    OUTPUT_REJECTED = "live_handoff_output_rejected"
    UNAVAILABLE = "live_handoff_unavailable"
    EXECUTION_FAILED = "live_handoff_execution_failed"


class ClaudeLiveHandoffFailed(RuntimeError):
    """One fixed handoff failure safe for exception and terminal surfaces."""

    def __init__(self, kind: ClaudeLiveHandoffFailureKind) -> None:
        if type(kind) is not ClaudeLiveHandoffFailureKind:
            raise TypeError("kind must be a ClaudeLiveHandoffFailureKind")
        self.kind = kind
        super().__init__(kind.value)


def hidden_handoff_input_available(
    *,
    platform: str | None = None,
    osascript_exists: AvailabilityProbe | None = None,
    stdin_isatty: AvailabilityProbe | None = None,
    python_executable: str | None = None,
) -> bool:
    """Return whether a fixed macOS dialog or a real-TTY fallback is usable."""

    return (
        _select_handoff_command(
            platform=sys.platform if platform is None else platform,
            osascript_exists=osascript_exists,
            stdin_isatty=stdin_isatty,
            python_executable=(sys.executable if python_executable is None else python_executable),
        )
        is not None
    )


def read_hidden_one_time_handoff(
    maximum_bytes: int,
    *,
    platform: str | None = None,
    osascript_exists: AvailabilityProbe | None = None,
    stdin_isatty: AvailabilityProbe | None = None,
    runner: CommandRunner | None = None,
    clock: MonotonicClock | None = None,
    python_executable: str | None = None,
    home: str | None = None,
) -> bytes:
    """Read one hidden value through a fixed, hard-deadlined subprocess."""

    if (
        type(maximum_bytes) is not int
        or maximum_bytes <= 0
        or maximum_bytes > _MAXIMUM_LIVE_HANDOFF_BYTES
    ):
        raise ValueError("maximum_bytes must be positive and at most 16384")
    selected_runner = subprocess.run if runner is None else runner
    selected_clock = time.monotonic if clock is None else clock
    if not callable(selected_runner) or not callable(selected_clock):
        raise TypeError("runner and clock must be callable")
    selected_platform = sys.platform if platform is None else platform
    selected_python = sys.executable if python_executable is None else python_executable
    selected_command = _select_handoff_command(
        platform=selected_platform,
        osascript_exists=osascript_exists,
        stdin_isatty=stdin_isatty,
        python_executable=selected_python,
    )
    if selected_command is None:
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.UNAVAILABLE)
    command, dialog_available = selected_command
    selected_home = os.path.expanduser("~") if home is None else home
    if (
        not isinstance(selected_home, str)
        or not os.path.isabs(selected_home)
        or "\x00" in selected_home
        or "\n" in selected_home
        or "\r" in selected_home
    ):
        raise ValueError("home must be a strict absolute path")

    try:
        started_at = selected_clock()
        completed = selected_runner(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=LIVE_HANDOFF_TIMEOUT_SECONDS,
            check=False,
            env={"HOME": selected_home, "PATH": _SAFE_PATH},
            # A getpass child must retain the caller's controlling TTY so it can
            # open /dev/tty without falling back to an echoing stdin surface.
            start_new_session=dialog_available,
            close_fds=True,
        )
        elapsed = selected_clock() - started_at
    except subprocess.TimeoutExpired:
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.TIMED_OUT) from None
    except KeyboardInterrupt:
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.CANCELLED) from None
    except (OSError, subprocess.SubprocessError, StopIteration, TypeError, ValueError):
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.EXECUTION_FAILED) from None

    if not isinstance(completed, subprocess.CompletedProcess):
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.EXECUTION_FAILED)
    if (
        isinstance(elapsed, bool)
        or not isinstance(elapsed, (int, float))
        or not math.isfinite(elapsed)
        or elapsed < 0
    ):
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.EXECUTION_FAILED)
    if elapsed > LIVE_HANDOFF_TIMEOUT_SECONDS:
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.TIMED_OUT)
    if type(completed.returncode) is not int:
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.EXECUTION_FAILED)
    if completed.returncode != 0:
        kind = (
            ClaudeLiveHandoffFailureKind.OUTPUT_REJECTED
            if completed.returncode == 78
            else ClaudeLiveHandoffFailureKind.CANCELLED
        )
        raise ClaudeLiveHandoffFailed(kind)
    if type(completed.stdout) is not bytes or type(completed.stderr) is not bytes:
        raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.OUTPUT_REJECTED)

    handoff = bytearray(completed.stdout)
    try:
        while handoff.endswith((b"\r", b"\n")):
            handoff.pop()
        if (
            not 1 <= len(handoff) <= maximum_bytes
            or b"\x00" in handoff
            or b"\r" in handoff
            or b"\n" in handoff
        ):
            raise ClaudeLiveHandoffFailed(ClaudeLiveHandoffFailureKind.OUTPUT_REJECTED)
        return bytes(handoff)
    finally:
        _wipe(handoff)


def _select_handoff_command(
    *,
    platform: str,
    osascript_exists: AvailabilityProbe | None,
    stdin_isatty: AvailabilityProbe | None,
    python_executable: str,
) -> tuple[tuple[str, ...], bool] | None:
    if not isinstance(platform, str):
        raise TypeError("platform must be text")
    if not isinstance(python_executable, str):
        raise TypeError("python_executable must be text")
    dialog_probe = (
        (lambda: os.path.isfile(_MACOS_OSASCRIPT) and os.access(_MACOS_OSASCRIPT, os.X_OK))
        if osascript_exists is None
        else osascript_exists
    )
    tty_probe = sys.stdin.isatty if stdin_isatty is None else stdin_isatty
    if not callable(dialog_probe) or not callable(tty_probe):
        raise TypeError("handoff availability probes must be callable")
    if platform == "darwin" and dialog_probe() is True:
        return (_MACOS_OSASCRIPT, "-e", _DIALOG_SCRIPT), True
    if tty_probe() is True and os.path.isabs(python_executable) and "\x00" not in python_executable:
        return (python_executable, "-I", "-c", _GETPASS_SCRIPT), False
    return None


def _wipe(buffer: bytearray) -> None:
    for index in range(len(buffer)):
        buffer[index] = 0
    buffer.clear()
