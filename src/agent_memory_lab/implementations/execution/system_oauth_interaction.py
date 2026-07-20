"""Explicit system UI adapter for validated official OAuth interactions."""

from __future__ import annotations

import math
import os
import re
import sys
import time
from collections.abc import Callable

from agent_memory_lab.authentication import (
    ClaudeAuthorizationUrlRejected,
    validate_claude_authorization_url,
)
from agent_memory_lab.authentication.official_oauth import (
    CODEX_DEVICE_VERIFICATION_URL,
    OAuthBootstrapInteractionUnavailable,
)
from agent_memory_lab.execution.bounded_secret_subprocess import (
    BoundedSecretSubprocessResult,
    run_bounded_secret_subprocess,
)
from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessResult,
    run_bounded_subprocess,
)

_BROWSER_OPEN_TIMEOUT_SECONDS = 10.0
_PROCESS_TERMINATION_TIMEOUT_SECONDS = 2.0
_NON_SECRET_OUTPUT_LIMIT_BYTES = 4096
_SAFE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_MACOS_OPEN = "/usr/bin/open"
_MACOS_OSASCRIPT = "/usr/bin/osascript"
_CLAUDE_HANDOFF_TIMEOUT_SECONDS = 300.0
_CODEX_DEVICE_PROMPT_TIMEOUT_SECONDS = 300.0
_CODEX_USER_CODE_BYTES = 10
_CLAUDE_HANDOFF_SCRIPT = (
    'ObjC.import("AppKit"); '
    "function run() { "
    "const app = $.NSApplication.sharedApplication; "
    "app.setActivationPolicy($.NSApplicationActivationPolicyAccessory); "
    "const alert = $.NSAlert.alloc.init; "
    'alert.messageText = "Paste the complete Claude authorization result"; '
    'alert.informativeText = "This one-time enrollment input remains securely hidden."; '
    'alert.addButtonWithTitle("Continue"); '
    'alert.addButtonWithTitle("Cancel"); '
    "const field = $.NSSecureTextField.alloc.initWithFrame("
    "$.NSMakeRect(0, 0, 820, 24)); "
    'field.stringValue = ""; '
    "alert.accessoryView = field; "
    'alert.window.title = "Agent Memory Lab"; '
    "alert.window.setInitialFirstResponder(field); "
    "app.activateIgnoringOtherApps(true); "
    "const response = alert.runModal; "
    "if (Number(response) !== Number($.NSAlertFirstButtonReturn)) throw new Error(); "
    "return ObjC.unwrap(field.stringValue); "
    "}"
)
_CODEX_DEVICE_SCRIPT = (
    'ObjC.import("Foundation"); '
    "function run() { "
    "const input = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile; "
    "const code = ObjC.unwrap("
    "$.NSString.alloc.initWithDataEncoding(input, $.NSUTF8StringEncoding)); "
    "if (!/^[A-Z0-9]{4}-[A-Z0-9]{5}$/.test(code)) { throw new Error(); } "
    "const app = Application.currentApplication(); "
    "app.includeStandardAdditions = true; "
    'app.displayDialog("Complete this one-time enrollment at '
    'https://auth.openai.com/codex/device\\n\\nDevice code: " + code + '
    '"\\n\\nFuture runs reuse the project Keychain item without this dialog.", '
    '{buttons: ["Cancel", "Done"], defaultButton: "Done", '
    'cancelButton: "Cancel", withTitle: "Agent Memory Lab"}); '
    "}"
)
_CODEX_USER_CODE = re.compile(r"[A-Z0-9]{4}-[A-Z0-9]{5}\Z", re.ASCII)

BoundedCommandRunner = Callable[..., BoundedSubprocessResult]
BoundedSecretCommandRunner = Callable[..., BoundedSecretSubprocessResult]
BrowserOpener = Callable[[str], bool]
ClaudeHandoffReader = Callable[[int, float], bytearray]
CodexDevicePresenter = Callable[[str, str, float], bool]


class SystemOfficialOAuthUserInteraction:
    """Use explicit system UI without consulting or changing host auth state."""

    def __init__(
        self,
        *,
        platform: str | None = None,
        home: str | None = None,
        command_runner: BoundedCommandRunner = run_bounded_subprocess,
        secret_command_runner: BoundedSecretCommandRunner = run_bounded_secret_subprocess,
        browser_opener: BrowserOpener | None = None,
        claude_handoff_reader: ClaudeHandoffReader | None = None,
        codex_device_presenter: CodexDevicePresenter | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        selected_platform = sys.platform if platform is None else platform
        selected_home = os.path.expanduser("~") if home is None else home
        if type(selected_platform) is not str or not selected_platform:
            raise ValueError("platform must be non-empty text")
        if (
            type(selected_home) is not str
            or not os.path.isabs(selected_home)
            or "\x00" in selected_home
            or "\n" in selected_home
            or "\r" in selected_home
        ):
            raise ValueError("home must be a strict absolute path")
        if not callable(command_runner):
            raise TypeError("command_runner must be callable")
        if not callable(secret_command_runner):
            raise TypeError("secret_command_runner must be callable")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        for name, callback in (
            ("browser_opener", browser_opener),
            ("claude_handoff_reader", claude_handoff_reader),
            ("codex_device_presenter", codex_device_presenter),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"{name} must be callable or None")
        self._platform = selected_platform
        self._home = selected_home
        self._command_runner = command_runner
        self._secret_command_runner = secret_command_runner
        self._browser_opener = browser_opener
        self._claude_handoff_reader = claude_handoff_reader
        self._codex_device_presenter = codex_device_presenter
        self._clock = monotonic_clock

    def open_official_url(self, authorization_url: str) -> bool:
        try:
            deadline = _absolute_deadline(
                timeout_seconds=_BROWSER_OPEN_TIMEOUT_SECONDS,
                clock=self._clock,
            )
        except (TypeError, ValueError):
            return False
        return self._open_official_url(
            authorization_url,
            timeout_seconds=_BROWSER_OPEN_TIMEOUT_SECONDS,
            absolute_deadline_monotonic=deadline,
        )

    def _open_official_url(
        self,
        authorization_url: str,
        *,
        timeout_seconds: float,
        absolute_deadline_monotonic: float | None = None,
    ) -> bool:
        if not _is_validated_official_url(authorization_url):
            return False
        if self._browser_opener is not None:
            try:
                opened = self._browser_opener(authorization_url) is True
                if opened and absolute_deadline_monotonic is not None:
                    _remaining_seconds(
                        deadline=absolute_deadline_monotonic,
                        clock=self._clock,
                    )
                return opened
            except BaseException:
                return False
        if self._platform != "darwin":
            return False
        return self._run_nonsecret_command(
            (_MACOS_OPEN, authorization_url),
            timeout_seconds=timeout_seconds,
            absolute_deadline_monotonic=absolute_deadline_monotonic,
            output_limit_bytes=_NON_SECRET_OUTPUT_LIMIT_BYTES,
        )

    def read_claude_one_time_handoff(
        self,
        maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray:
        if type(maximum_bytes) is not int or not 1 <= maximum_bytes <= 16 * 1024:
            raise ValueError("maximum_bytes must be between 1 and 16384")
        bounded_timeout_seconds = _bounded_timeout_seconds(
            timeout_seconds,
            maximum_seconds=_CLAUDE_HANDOFF_TIMEOUT_SECONDS,
        )
        try:
            deadline = _absolute_deadline(
                timeout_seconds=bounded_timeout_seconds,
                clock=self._clock,
            )
        except (TypeError, ValueError):
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth hidden handoff interaction failed"
            ) from None
        if self._claude_handoff_reader is not None:
            return self._read_injected_claude_handoff(
                maximum_bytes,
                timeout_seconds=bounded_timeout_seconds,
                absolute_deadline_monotonic=deadline,
            )
        if self._platform != "darwin":
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth hidden handoff interaction is unavailable"
            )
        capture = None
        handoff = None
        try:
            capture = self._secret_command_runner(
                (_MACOS_OSASCRIPT, "-l", "JavaScript", "-e", _CLAUDE_HANDOFF_SCRIPT),
                timeout_seconds=bounded_timeout_seconds,
                absolute_deadline_monotonic=deadline,
                termination_timeout_seconds=_PROCESS_TERMINATION_TIMEOUT_SECONDS,
                output_limit_bytes=maximum_bytes + 2,
                environment={
                    "HOME": self._home,
                    "LANG": "C",
                    "LC_ALL": "C",
                    "PATH": _SAFE_PATH,
                },
            )
            if (
                type(capture) is not BoundedSecretSubprocessResult
                or capture.returncode != 0
                or not capture.lifecycle_proven
                or capture.stderr
            ):
                raise ValueError
            handoff = capture.take_stdout()
            while handoff.endswith((b"\r", b"\n")):
                handoff.pop()
            if not _valid_handoff(handoff, maximum_bytes=maximum_bytes):
                raise ValueError
            _remaining_seconds(deadline=deadline, clock=self._clock)
            return handoff
        except BaseException:
            if type(handoff) is bytearray:
                _clear(handoff)
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth hidden handoff interaction failed"
            ) from None
        finally:
            if type(capture) is BoundedSecretSubprocessResult:
                capture.clear()

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool:
        if (
            verification_url != CODEX_DEVICE_VERIFICATION_URL
            or type(user_code) is not str
            or _CODEX_USER_CODE.fullmatch(user_code) is None
        ):
            return False
        try:
            deadline = _absolute_deadline(
                timeout_seconds=timeout_seconds,
                clock=self._clock,
            )
        except (TypeError, ValueError):
            return False
        if self._codex_device_presenter is None and self._platform != "darwin":
            return False
        try:
            browser_timeout_seconds = min(
                _BROWSER_OPEN_TIMEOUT_SECONDS,
                _remaining_seconds(
                    deadline=deadline,
                    clock=self._clock,
                ),
            )
        except (TimeoutError, ValueError):
            return False
        if not self._open_official_url(
            verification_url,
            timeout_seconds=browser_timeout_seconds,
            absolute_deadline_monotonic=deadline,
        ):
            return False
        try:
            remaining_seconds = _remaining_seconds(
                deadline=deadline,
                clock=self._clock,
            )
        except (TimeoutError, ValueError):
            return False
        bounded_timeout_seconds = min(
            _CODEX_DEVICE_PROMPT_TIMEOUT_SECONDS,
            remaining_seconds,
        )
        if self._codex_device_presenter is not None:
            try:
                presented = (
                    self._codex_device_presenter(
                        verification_url,
                        user_code,
                        bounded_timeout_seconds,
                    )
                    is True
                )
                if presented:
                    _remaining_seconds(deadline=deadline, clock=self._clock)
                return presented
            except BaseException:
                return False
        secret_stdin = bytearray(user_code, "ascii")
        capture = None
        try:
            capture = self._secret_command_runner(
                (
                    _MACOS_OSASCRIPT,
                    "-l",
                    "JavaScript",
                    "-e",
                    _CODEX_DEVICE_SCRIPT,
                ),
                timeout_seconds=bounded_timeout_seconds,
                absolute_deadline_monotonic=deadline,
                termination_timeout_seconds=_PROCESS_TERMINATION_TIMEOUT_SECONDS,
                output_limit_bytes=_NON_SECRET_OUTPUT_LIMIT_BYTES,
                environment={
                    "HOME": self._home,
                    "LANG": "C",
                    "LC_ALL": "C",
                    "PATH": _SAFE_PATH,
                },
                secret_stdin=secret_stdin,
                input_limit_bytes=_CODEX_USER_CODE_BYTES,
            )
            succeeded = (
                type(capture) is BoundedSecretSubprocessResult
                and capture.returncode == 0
                and capture.lifecycle_proven
                and not capture.stdout
                and not capture.stderr
            )
            if succeeded:
                _remaining_seconds(deadline=deadline, clock=self._clock)
            return succeeded
        except BaseException:
            return False
        finally:
            if type(capture) is BoundedSecretSubprocessResult:
                capture.clear()
            _clear(secret_stdin)

    def _read_injected_claude_handoff(
        self,
        maximum_bytes: int,
        *,
        timeout_seconds: float,
        absolute_deadline_monotonic: float,
    ) -> bytearray:
        handoff = None
        try:
            assert self._claude_handoff_reader is not None
            handoff = self._claude_handoff_reader(maximum_bytes, timeout_seconds)
            if type(handoff) is not bytearray or not _valid_handoff(
                handoff,
                maximum_bytes=maximum_bytes,
            ):
                raise ValueError
            _remaining_seconds(
                deadline=absolute_deadline_monotonic,
                clock=self._clock,
            )
            return handoff
        except BaseException:
            if type(handoff) is bytearray:
                _clear(handoff)
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth hidden handoff interaction failed"
            ) from None

    def _run_nonsecret_command(
        self,
        arguments: tuple[str, ...],
        *,
        timeout_seconds: float,
        absolute_deadline_monotonic: float | None = None,
        output_limit_bytes: int,
    ) -> bool:
        try:
            result = self._command_runner(
                arguments,
                timeout_seconds=timeout_seconds,
                absolute_deadline_monotonic=absolute_deadline_monotonic,
                termination_timeout_seconds=_PROCESS_TERMINATION_TIMEOUT_SECONDS,
                output_limit_bytes=output_limit_bytes,
                environment={
                    "HOME": self._home,
                    "LANG": "C",
                    "LC_ALL": "C",
                    "PATH": _SAFE_PATH,
                },
            )
        except BaseException:
            return False
        return (
            type(result) is BoundedSubprocessResult
            and result.returncode == 0
            and not result.stdout
            and not result.stderr
            and result.output_evidence.lifecycle_proven
        )


def _is_validated_official_url(value: object) -> bool:
    if value == CODEX_DEVICE_VERIFICATION_URL:
        return True
    if type(value) is not str:
        return False
    try:
        validate_claude_authorization_url(value)
    except ClaudeAuthorizationUrlRejected:
        return False
    return True


def _valid_handoff(value: bytearray, *, maximum_bytes: int) -> bool:
    return (
        1 <= len(value) <= maximum_bytes
        and all(0x20 <= item <= 0x7E for item in value)
        and 0 not in value
    )


def _bounded_timeout_seconds(value: float, *, maximum_seconds: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")
    return min(float(value), maximum_seconds)


def _absolute_deadline(
    *,
    timeout_seconds: float,
    clock: Callable[[], float],
) -> float:
    bounded_timeout_seconds = _bounded_timeout_seconds(
        timeout_seconds,
        maximum_seconds=_CODEX_DEVICE_PROMPT_TIMEOUT_SECONDS,
    )
    started = clock()
    if (
        isinstance(started, bool)
        or not isinstance(started, (int, float))
        or not math.isfinite(started)
        or started < 0
    ):
        raise ValueError("monotonic clock returned an invalid value")
    deadline = float(started) + bounded_timeout_seconds
    if not math.isfinite(deadline):
        raise ValueError("interaction deadline is invalid")
    return deadline


def _remaining_seconds(
    *,
    deadline: float,
    clock: Callable[[], float],
) -> float:
    current = clock()
    if (
        isinstance(current, bool)
        or not isinstance(current, (int, float))
        or not math.isfinite(current)
    ):
        raise ValueError("monotonic clock returned an invalid value")
    remaining = deadline - float(current)
    if not math.isfinite(remaining) or remaining <= 0:
        raise TimeoutError("interaction deadline expired")
    return remaining


def _clear(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0
    value.clear()
