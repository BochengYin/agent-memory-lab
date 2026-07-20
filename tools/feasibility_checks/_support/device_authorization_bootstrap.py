"""Sanitize one user-assisted device-authorization bootstrap process."""

from __future__ import annotations

import json
import math
import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from typing import NoReturn

from tools.feasibility_checks._support.sensitive_output_inspector import (
    SensitiveOutputInspection,
    SensitiveOutputInspector,
)

CODEX_DEVICE_AUTHORIZATION_URL = "https://auth.openai.com/codex/device"

_CANONICAL_USER_CODE = re.compile(rb"(?<![A-Za-z0-9-])[A-Z0-9]{4}-[A-Z0-9]{5}(?![A-Za-z0-9-])")
_URL_BYTES = CODEX_DEVICE_AUTHORIZATION_URL.encode("ascii")
_URL_CONTINUATION_BYTES = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789" b":/?#[]@!$&'()*+,;=%._~-"
)
_DEFAULT_MAXIMUM_OUTPUT_BYTES = 64 * 1024
_OUTPUT_READ_CHUNK_BYTES = 16 * 1024
_SELECT_INTERVAL_SECONDS = 0.025
_PROCESS_CLEANUP_TIMEOUT_SECONDS = 1.0
CONTAINER_LOCAL_BOOTSTRAP_CLEANUP_RESERVE_SECONDS = 2.0 * _PROCESS_CLEANUP_TIMEOUT_SECONDS
_APP_SERVER_CLOSE_TIMEOUT_SECONDS = 2.0
_CANONICAL_LOGIN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CODEX_APP_SERVER_INITIALIZE_INPUT = b"".join(
    json.dumps(message, separators=(",", ":"), sort_keys=True).encode("utf-8") + b"\n"
    for message in (
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "capabilities": {
                    "optOutNotificationMethods": [
                        "account/updated",
                        "configWarning",
                        "remoteControl/status/changed",
                    ]
                },
                "clientInfo": {
                    "name": "agent-memory-lab-feasibility",
                    "title": "Agent Memory Lab Feasibility",
                    "version": "v8.1",
                },
            },
        },
    )
)
_CODEX_APP_SERVER_LOGIN_INPUT = b"".join(
    json.dumps(message, separators=(",", ":"), sort_keys=True).encode("utf-8") + b"\n"
    for message in (
        {"method": "initialized", "params": {}},
        {
            "id": 2,
            "method": "account/login/start",
            "params": {"type": "chatgptDeviceCode"},
        },
    )
)


class DeviceAuthorizationBootstrapFailureKind(str, Enum):
    """Fixed caller-visible categories that never contain process output."""

    PROCESS_START_FAILED = "process_start_failed"
    TIMEOUT = "timeout"
    PROCESS_FAILED = "process_failed"
    OUTPUT_LIMIT_EXCEEDED = "output_limit_exceeded"
    OUTPUT_INVALID = "output_invalid"
    SENSITIVE_OUTPUT = "sensitive_output"
    PROMPT_DELIVERY_FAILED = "prompt_delivery_failed"
    PROCESS_DRAIN_FAILED = "process_drain_failed"


@dataclass(frozen=True)
class DeviceAuthorizationPrompt:
    """The only provider values permitted to cross the bootstrap boundary."""

    verification_url: str
    user_code: str = field(repr=False)
    login_id: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.verification_url != CODEX_DEVICE_AUTHORIZATION_URL:
            raise ValueError("verification_url is not allowlisted")
        try:
            encoded_code = self.user_code.encode("ascii")
        except (AttributeError, UnicodeEncodeError) as error:
            raise ValueError("user_code is not canonical") from error
        if _CANONICAL_USER_CODE.fullmatch(encoded_code) is None:
            raise ValueError("user_code is not canonical")
        if self.login_id is not None and (
            type(self.login_id) is not str or _CANONICAL_LOGIN_ID.fullmatch(self.login_id) is None
        ):
            raise ValueError("login_id is not canonical")


@dataclass(frozen=True)
class DeviceAuthorizationBootstrapFailure:
    """A sanitized bootstrap failure with no raw output or exception detail."""

    kind: DeviceAuthorizationBootstrapFailureKind


@dataclass(frozen=True)
class DeviceAuthorizationBootstrapResult:
    """Exactly one sanitized prompt or fixed failure category."""

    prompt: DeviceAuthorizationPrompt | None = field(repr=False)
    failure: DeviceAuthorizationBootstrapFailure | None = None

    def __post_init__(self) -> None:
        if (self.prompt is None) == (self.failure is None):
            raise ValueError("result must contain exactly one prompt or failure")

    @property
    def succeeded(self) -> bool:
        return self.failure is None


@dataclass(frozen=True)
class _PromptParse:
    prompt: DeviceAuthorizationPrompt | None
    ambiguous: bool


def _load_json_object_without_duplicate_keys(line: bytes) -> dict[str, object]:
    def build_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        value: dict[str, object] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    def reject_constant(_: str) -> NoReturn:
        raise ValueError("non-JSON numeric constant")

    parsed = json.loads(
        line.decode("utf-8"),
        object_pairs_hook=build_object,
        parse_constant=reject_constant,
    )
    if not isinstance(parsed, dict):
        raise ValueError("top-level JSON value must be an object")
    return parsed


@dataclass
class _CodexAppServerDeviceProtocol:
    """Parse only the structured fields needed for one device login."""

    expected_user_agent: str = field(repr=False)
    expected_codex_home: str = field(repr=False)
    initialize_acknowledged: bool = False
    login_request_sent: bool = False
    prompt: DeviceAuthorizationPrompt | None = None
    login_id: str | None = field(default=None, repr=False)
    completed: bool = False
    provider_failed: bool = False
    invalid: bool = False
    pending_stdout: bytearray = field(default_factory=bytearray, repr=False)

    @property
    def needs_login_request(self) -> bool:
        return self.initialize_acknowledged and not self.login_request_sent

    def mark_login_request_sent(self) -> None:
        if not self.needs_login_request or self.pending_stdout:
            self.invalid = True
            return
        self.login_request_sent = True

    def feed_stdout(self, chunk: bytes) -> None:
        self.pending_stdout.extend(chunk)
        while True:
            if self.needs_login_request:
                return
            newline_index = self.pending_stdout.find(b"\n")
            if newline_index < 0:
                return
            line = bytes(self.pending_stdout[:newline_index])
            del self.pending_stdout[: newline_index + 1]
            if line.strip():
                self._accept_line(line)
            if self.invalid or self.provider_failed:
                return

    def finish_stdout(self) -> None:
        if self.pending_stdout.strip():
            self.invalid = True
        self.pending_stdout.clear()

    def _accept_line(self, line: bytes) -> None:
        try:
            message = _load_json_object_without_duplicate_keys(line)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self.invalid = True
            return

        message_id = message.get("id")
        method = message.get("method")
        if type(message_id) is int and message_id == 1 and set(message) == {"id", "result"}:
            self._accept_initialize_response(message)
        elif type(message_id) is int and message_id == 2 and set(message) == {"id", "result"}:
            self._accept_login_response(message)
        elif method == "account/login/completed" and set(message) == {"method", "params"}:
            self._accept_completion(message)
        else:
            self.invalid = True

    def _accept_initialize_response(self, message: dict[str, object]) -> None:
        result = message.get("result")
        if (
            self.initialize_acknowledged
            or not isinstance(result, dict)
            or set(result) != {"userAgent", "codexHome", "platformFamily", "platformOs"}
            or not all(isinstance(value, str) and value for value in result.values())
            or result.get("userAgent") != self.expected_user_agent
            or result.get("codexHome") != self.expected_codex_home
            or result.get("platformFamily") != "unix"
            or result.get("platformOs") != "linux"
        ):
            self.invalid = True
            return
        self.initialize_acknowledged = True

    def _accept_login_response(self, message: dict[str, object]) -> None:
        if not self.login_request_sent or self.prompt is not None:
            self.invalid = True
            return
        result = message.get("result")
        if "error" in message or not isinstance(result, dict):
            self.invalid = True
            return
        if set(result) != {
            "type",
            "loginId",
            "verificationUrl",
            "userCode",
        }:
            self.invalid = True
            return
        login_id = result.get("loginId")
        if (
            result.get("type") != "chatgptDeviceCode"
            or not isinstance(login_id, str)
            or _CANONICAL_LOGIN_ID.fullmatch(login_id) is None
        ):
            self.invalid = True
            return
        verification_url = result.get("verificationUrl")
        user_code = result.get("userCode")
        if not isinstance(verification_url, str) or not isinstance(user_code, str):
            self.invalid = True
            return
        try:
            prompt = DeviceAuthorizationPrompt(
                verification_url=verification_url,
                user_code=user_code,
            )
        except (TypeError, ValueError):
            self.invalid = True
            return
        self.login_id = login_id
        self.prompt = prompt

    def _accept_completion(self, message: dict[str, object]) -> None:
        params = message.get("params")
        if (
            self.login_id is None
            or self.completed
            or not isinstance(params, dict)
            or set(params) != {"loginId", "success", "error"}
            or params.get("loginId") != self.login_id
        ):
            self.invalid = True
            return
        if params.get("success") is True and params.get("error") is None:
            self.completed = True
            return
        if params.get("success") is False:
            self.provider_failed = True
            return
        self.invalid = True


@dataclass
class _ContainerLocalDeviceAuthorizationRelayProtocol:
    """Parse only the fixed, already-sanitized container relay envelope."""

    require_login_id: bool = False
    prompt: DeviceAuthorizationPrompt | None = None
    terminal_succeeded: bool = False
    provider_sensitive_output_contained: bool | None = None
    terminal_failure_kind: DeviceAuthorizationBootstrapFailureKind | None = None
    invalid: bool = False
    pending_stdout: bytearray = field(default_factory=bytearray, repr=False)

    @property
    def terminal_received(self) -> bool:
        return self.terminal_succeeded or self.terminal_failure_kind is not None

    def feed_stdout(self, chunk: bytes) -> None:
        self.pending_stdout.extend(chunk)
        while True:
            newline_index = self.pending_stdout.find(b"\n")
            if newline_index < 0:
                return
            line = bytes(self.pending_stdout[:newline_index])
            del self.pending_stdout[: newline_index + 1]
            if not line.strip():
                self.invalid = True
                return
            self._accept_line(line)
            if self.invalid:
                return

    def finish_stdout(self) -> None:
        if self.pending_stdout:
            self.invalid = True
        self.pending_stdout.clear()

    def _accept_line(self, line: bytes) -> None:
        try:
            message = _load_json_object_without_duplicate_keys(line)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self.invalid = True
            return
        if self.terminal_received:
            self.invalid = True
            return
        if message.get("event") == "device_prompt":
            self._accept_prompt(message)
            return
        if message.get("event") == "terminal":
            self._accept_terminal(message)
            return
        self.invalid = True

    def _accept_prompt(self, message: dict[str, object]) -> None:
        expected_keys = {
            "event",
            "schema_version",
            "verification_url",
            "user_code",
        }
        if self.require_login_id:
            expected_keys.add("login_id")
        if self.prompt is not None or set(message) != expected_keys:
            self.invalid = True
            return
        if type(message.get("schema_version")) is not int or message["schema_version"] != 1:
            self.invalid = True
            return
        verification_url = message.get("verification_url")
        user_code = message.get("user_code")
        login_id = message.get("login_id") if self.require_login_id else None
        if not isinstance(verification_url, str) or not isinstance(user_code, str):
            self.invalid = True
            return
        try:
            self.prompt = DeviceAuthorizationPrompt(
                verification_url=verification_url,
                user_code=user_code,
                login_id=login_id,  # type: ignore[arg-type]
            )
        except (TypeError, ValueError):
            self.invalid = True

    def _accept_terminal(self, message: dict[str, object]) -> None:
        if type(message.get("schema_version")) is not int or message["schema_version"] != 1:
            self.invalid = True
            return
        status = message.get("status")
        if status == "succeeded":
            if (
                self.prompt is None
                or set(message)
                != {
                    "event",
                    "inspection_completed",
                    "provider_sensitive_output_contained",
                    "schema_version",
                    "secret_exposure_detected",
                    "status",
                }
                or message.get("inspection_completed") is not True
                or type(message.get("provider_sensitive_output_contained")) is not bool
                or message.get("secret_exposure_detected") is not False
            ):
                self.invalid = True
                return
            self.provider_sensitive_output_contained = message[
                "provider_sensitive_output_contained"
            ]
            self.terminal_succeeded = True
            return
        if status != "failed" or set(message) != {
            "event",
            "failure_kind",
            "schema_version",
            "status",
        }:
            self.invalid = True
            return
        failure_kind = message.get("failure_kind")
        if not isinstance(failure_kind, str):
            self.invalid = True
            return
        try:
            self.terminal_failure_kind = DeviceAuthorizationBootstrapFailureKind(failure_kind)
        except ValueError:
            self.invalid = True


class _BoundedOutputCapture:
    def __init__(self, maximum_bytes_per_stream: int) -> None:
        self._maximum_bytes_per_stream = maximum_bytes_per_stream
        self._stdout = bytearray()
        self._stderr = bytearray()
        self.limit_exceeded = False

    def append(self, stream_name: str, chunk: bytes) -> None:
        destination = self._stdout if stream_name == "stdout" else self._stderr
        remaining = self._maximum_bytes_per_stream - len(destination)
        if remaining > 0:
            destination.extend(chunk[:remaining])
        if len(chunk) > remaining:
            self.limit_exceeded = True

    def collected(self) -> tuple[bytes, bytes]:
        return bytes(self._stdout), bytes(self._stderr)

    def clear(self) -> None:
        self._stdout.clear()
        self._stderr.clear()


def run_container_local_device_authorization_bootstrap(
    *,
    arguments: Sequence[str],
    environment_allowlist: Mapping[str, str],
    timeout_seconds: float,
    on_prompt: Callable[[DeviceAuthorizationPrompt], None] | None = None,
    maximum_output_bytes: int = _DEFAULT_MAXIMUM_OUTPUT_BYTES,
    require_login_id: bool = False,
) -> DeviceAuthorizationBootstrapResult:
    """Consume only a fixed envelope from a container-local provider driver.

    The process named by ``arguments`` owns provider parsing and credential-derived
    output scanning inside the isolated container.  This host seam accepts exactly
    one allowlisted prompt followed by one fixed terminal verdict; it never accepts
    provider RPC fields or an opaque diagnostic string.
    """

    _require_positive_timeout(timeout_seconds)
    _require_positive_output_limit(maximum_output_bytes)
    if type(require_login_id) is not bool:
        raise TypeError("require_login_id must be a bool")
    if on_prompt is not None and not callable(on_prompt):
        raise TypeError("on_prompt must be callable or None")
    deadline_monotonic = time.monotonic() + timeout_seconds
    return _run_container_local_device_authorization_bootstrap(
        arguments=arguments,
        environment_allowlist=environment_allowlist,
        deadline_monotonic=deadline_monotonic,
        on_prompt=on_prompt,
        maximum_output_bytes=maximum_output_bytes,
        require_login_id=require_login_id,
    )


def run_absolute_deadline_container_local_device_authorization_bootstrap(
    *,
    arguments: Sequence[str],
    environment_allowlist: Mapping[str, str],
    absolute_deadline_monotonic: float,
    on_prompt: Callable[[DeviceAuthorizationPrompt], None] | None = None,
    maximum_output_bytes: int = _DEFAULT_MAXIMUM_OUTPUT_BYTES,
    require_login_id: bool = False,
) -> DeviceAuthorizationBootstrapResult:
    """Start a container-local relay without restarting its absolute host clock."""

    if (
        isinstance(absolute_deadline_monotonic, bool)
        or not isinstance(absolute_deadline_monotonic, (int, float))
        or not math.isfinite(absolute_deadline_monotonic)
    ):
        raise ValueError("absolute_deadline_monotonic must be finite")
    _require_positive_output_limit(maximum_output_bytes)
    if type(require_login_id) is not bool:
        raise TypeError("require_login_id must be a bool")
    if on_prompt is not None and not callable(on_prompt):
        raise TypeError("on_prompt must be callable or None")

    if float(absolute_deadline_monotonic) <= time.monotonic():
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.TIMEOUT)
    return _run_container_local_device_authorization_bootstrap(
        arguments=arguments,
        environment_allowlist=environment_allowlist,
        deadline_monotonic=float(absolute_deadline_monotonic),
        on_prompt=on_prompt,
        maximum_output_bytes=maximum_output_bytes,
        require_login_id=require_login_id,
    )


def _run_container_local_device_authorization_bootstrap(
    *,
    arguments: Sequence[str],
    environment_allowlist: Mapping[str, str],
    deadline_monotonic: float,
    on_prompt: Callable[[DeviceAuthorizationPrompt], None] | None,
    maximum_output_bytes: int,
    require_login_id: bool,
) -> DeviceAuthorizationBootstrapResult:
    try:
        process = subprocess.Popen(
            tuple(arguments),
            env=dict(environment_allowlist),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except BaseException:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROCESS_START_FAILED)

    capture = _BoundedOutputCapture(maximum_output_bytes)
    protocol = _ContainerLocalDeviceAuthorizationRelayProtocol(require_login_id=require_login_id)
    output_selector: selectors.BaseSelector | None = None
    failure_kind: DeviceAuthorizationBootstrapFailureKind | None = None
    delivered_prompt: DeviceAuthorizationPrompt | None = None
    cleanup_required = False
    try:
        output_selector = _open_output_selector(process)
        while True:
            remaining_seconds = deadline_monotonic - time.monotonic()
            if remaining_seconds <= 0:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.TIMEOUT
                cleanup_required = True
                break
            events = output_selector.select(min(_SELECT_INTERVAL_SECONDS, remaining_seconds))
            for key, _ in events:
                try:
                    chunk = os.read(key.fileobj.fileno(), _OUTPUT_READ_CHUNK_BYTES)
                except BlockingIOError:
                    continue
                except BaseException:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                    cleanup_required = True
                    break
                if not chunk:
                    output_selector.unregister(key.fileobj)
                    if key.data == "stdout":
                        protocol.finish_stdout()
                    continue
                capture.append(key.data, chunk)
                if capture.limit_exceeded:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
                    cleanup_required = True
                    break
                if key.data == "stderr":
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
                    cleanup_required = True
                    break
                protocol.feed_stdout(chunk)
                if protocol.invalid:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
                    cleanup_required = True
                    break
                if protocol.prompt is not None and delivered_prompt is None:
                    try:
                        if on_prompt is not None:
                            on_prompt(protocol.prompt)
                    except BaseException:
                        failure_kind = (
                            DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED
                        )
                        cleanup_required = True
                        break
                    delivered_prompt = protocol.prompt
            if failure_kind is not None:
                break
            return_code = process.poll()
            if return_code is None:
                continue
            if not output_selector.get_map():
                break
            if not events:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                cleanup_required = True
                break
    except BaseException:
        failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
        cleanup_required = True
    finally:
        if (
            process.poll() is None
            or output_selector is not None
            and (cleanup_required or output_selector.get_map())
        ) and not _kill_process_group_and_drain(process, output_selector, capture):
            failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED

    if capture.limit_exceeded:
        failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
    capture.clear()
    if output_selector is not None:
        _close_output_selector(output_selector)
    process.stdout = None
    process.stderr = None

    if failure_kind is not None:
        return _failure_result(failure_kind)
    if process.returncode != 0:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED)
    if protocol.invalid or not protocol.terminal_received:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID)
    if protocol.terminal_failure_kind is not None:
        return _failure_result(protocol.terminal_failure_kind)
    if (
        not protocol.terminal_succeeded
        or protocol.prompt is None
        or delivered_prompt is not None
        and delivered_prompt != protocol.prompt
    ):
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID)
    if deadline_monotonic - time.monotonic() <= 0:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.TIMEOUT)
    return DeviceAuthorizationBootstrapResult(prompt=protocol.prompt)


def run_device_authorization_bootstrap(
    *,
    arguments: Sequence[str],
    environment_allowlist: Mapping[str, str],
    timeout_seconds: float,
    sensitive_output_inspector: SensitiveOutputInspector | None = None,
    on_prompt: Callable[[DeviceAuthorizationPrompt], None] | None = None,
    maximum_output_bytes: int = _DEFAULT_MAXIMUM_OUTPUT_BYTES,
) -> DeviceAuthorizationBootstrapResult:
    """Run a device flow without inheriting or forwarding its raw streams.

    The callback receives only the fixed verification URL and a canonical one-time
    code.  It may run before process exit so a human can complete the browser step.
    Captured stdout and stderr remain bounded and are available only to the injected
    post-success sensitive-output inspector.
    """

    _require_positive_timeout(timeout_seconds)
    _require_positive_output_limit(maximum_output_bytes)
    if on_prompt is not None and not callable(on_prompt):
        raise TypeError("on_prompt must be callable or None")

    try:
        process = subprocess.Popen(
            tuple(arguments),
            env=dict(environment_allowlist),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except BaseException:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROCESS_START_FAILED)

    capture = _BoundedOutputCapture(maximum_output_bytes)
    output_selector: selectors.BaseSelector | None = None
    failure_kind: DeviceAuthorizationBootstrapFailureKind | None = None
    delivered_prompt: DeviceAuthorizationPrompt | None = None
    cleanup_required = False
    try:
        output_selector = _open_output_selector(process)
        deadline_monotonic = time.monotonic() + timeout_seconds
        while True:
            remaining_seconds = deadline_monotonic - time.monotonic()
            if remaining_seconds <= 0:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.TIMEOUT
                cleanup_required = True
                break

            events = output_selector.select(min(_SELECT_INTERVAL_SECONDS, remaining_seconds))
            for key, _ in events:
                try:
                    chunk = os.read(key.fileobj.fileno(), _OUTPUT_READ_CHUNK_BYTES)
                except BlockingIOError:
                    continue
                except BaseException:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                    cleanup_required = True
                    break
                if not chunk:
                    output_selector.unregister(key.fileobj)
                    continue
                capture.append(key.data, chunk)
                if capture.limit_exceeded:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
                    cleanup_required = True
                    break
                prompt_parse = _parse_prompt(*capture.collected())
                if prompt_parse.ambiguous:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
                    cleanup_required = True
                    break
                if prompt_parse.prompt is not None and delivered_prompt is None:
                    try:
                        if on_prompt is not None:
                            on_prompt(prompt_parse.prompt)
                    except BaseException:
                        failure_kind = (
                            DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED
                        )
                        cleanup_required = True
                        break
                    delivered_prompt = prompt_parse.prompt
            if failure_kind is not None:
                break

            return_code = process.poll()
            if return_code is None:
                continue
            if not output_selector.get_map():
                break
            if not events:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                cleanup_required = True
                break
    except BaseException:
        failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
        cleanup_required = True
    finally:
        if (
            process.poll() is None
            or output_selector is not None
            and (cleanup_required or output_selector.get_map())
        ) and not _kill_process_group_and_drain(process, output_selector, capture):
            failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED

    if capture.limit_exceeded:
        failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
    stdout, stderr = capture.collected()
    capture.clear()
    if output_selector is not None:
        _close_output_selector(output_selector)
    process.stdout = None
    process.stderr = None

    if _inspection_requires_fail_closed(
        sensitive_output_inspector,
        stdout=stdout,
        stderr=stderr,
    ):
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT)
    if failure_kind is not None:
        return _failure_result(failure_kind)
    if process.returncode != 0:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED)

    prompt_parse = _parse_prompt(stdout, stderr)
    if prompt_parse.ambiguous or prompt_parse.prompt is None:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID)
    if delivered_prompt is not None and delivered_prompt != prompt_parse.prompt:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID)
    if delivered_prompt is None and on_prompt is not None:
        try:
            on_prompt(prompt_parse.prompt)
        except BaseException:
            return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED)
    if deadline_monotonic - time.monotonic() <= 0:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.TIMEOUT)
    return DeviceAuthorizationBootstrapResult(prompt=prompt_parse.prompt)


def run_codex_app_server_device_authorization_bootstrap(
    *,
    arguments: Sequence[str],
    environment_allowlist: Mapping[str, str],
    expected_user_agent: str,
    expected_codex_home: str,
    timeout_seconds: float,
    sensitive_output_inspector: SensitiveOutputInspector | None = None,
    on_prompt: Callable[[DeviceAuthorizationPrompt], None] | None = None,
    maximum_output_bytes: int = _DEFAULT_MAXIMUM_OUTPUT_BYTES,
) -> DeviceAuthorizationBootstrapResult:
    """Drive Codex's structured RPC inside one already-trusted process boundary.

    The child receives exactly three fixed, non-sensitive JSONL messages.  Its raw
    streams remain bounded and private.  Only the exact verification URL and a
    canonical one-time user code may reach ``on_prompt``.  This helper must not be
    pointed at ``docker exec``: a provider inside a container must instead use
    :func:`run_container_local_device_authorization_bootstrap`, so raw streams never
    cross into the host process in the first place.
    """

    _require_positive_timeout(timeout_seconds)
    _require_positive_output_limit(maximum_output_bytes)
    if not isinstance(expected_user_agent, str) or not expected_user_agent:
        raise ValueError("expected_user_agent must be a non-empty string")
    if not isinstance(expected_codex_home, str) or not expected_codex_home:
        raise ValueError("expected_codex_home must be a non-empty string")
    if on_prompt is not None and not callable(on_prompt):
        raise TypeError("on_prompt must be callable or None")

    try:
        process = subprocess.Popen(
            tuple(arguments),
            env=dict(environment_allowlist),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except BaseException:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROCESS_START_FAILED)

    capture = _BoundedOutputCapture(maximum_output_bytes)
    protocol = _CodexAppServerDeviceProtocol(
        expected_user_agent=expected_user_agent,
        expected_codex_home=expected_codex_home,
    )
    output_selector: selectors.BaseSelector | None = None
    failure_kind: DeviceAuthorizationBootstrapFailureKind | None = None
    delivered_prompt: DeviceAuthorizationPrompt | None = None
    cleanup_required = False
    completion_close_deadline: float | None = None
    try:
        assert process.stdin is not None
        process.stdin.write(_CODEX_APP_SERVER_INITIALIZE_INPUT)
        process.stdin.flush()
        output_selector = _open_output_selector(process)
        deadline_monotonic = time.monotonic() + timeout_seconds
        while True:
            now = time.monotonic()
            if completion_close_deadline is not None and now >= completion_close_deadline:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                cleanup_required = True
                break
            remaining_seconds = deadline_monotonic - now
            if remaining_seconds <= 0:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.TIMEOUT
                cleanup_required = True
                break

            select_timeout = min(_SELECT_INTERVAL_SECONDS, remaining_seconds)
            if completion_close_deadline is not None:
                select_timeout = min(select_timeout, completion_close_deadline - now)
            events = output_selector.select(select_timeout)
            for key, _ in events:
                try:
                    chunk = os.read(key.fileobj.fileno(), _OUTPUT_READ_CHUNK_BYTES)
                except BlockingIOError:
                    continue
                except BaseException:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                    cleanup_required = True
                    break
                if not chunk:
                    output_selector.unregister(key.fileobj)
                    if key.data == "stdout":
                        protocol.finish_stdout()
                    continue
                capture.append(key.data, chunk)
                if capture.limit_exceeded:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
                    cleanup_required = True
                    break
                if key.data == "stdout":
                    protocol.feed_stdout(chunk)
                    if protocol.needs_login_request:
                        protocol.mark_login_request_sent()
                        if protocol.invalid:
                            failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
                            cleanup_required = True
                            break
                        assert process.stdin is not None
                        try:
                            process.stdin.write(_CODEX_APP_SERVER_LOGIN_INPUT)
                            process.stdin.flush()
                        except BaseException:
                            failure_kind = (
                                DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                            )
                            cleanup_required = True
                            break
                if protocol.invalid:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
                    cleanup_required = True
                    break
                if protocol.provider_failed:
                    failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED
                    cleanup_required = True
                    break
                if protocol.prompt is not None and delivered_prompt is None:
                    try:
                        if on_prompt is not None:
                            on_prompt(protocol.prompt)
                    except BaseException:
                        failure_kind = (
                            DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED
                        )
                        cleanup_required = True
                        break
                    delivered_prompt = protocol.prompt
                if protocol.completed and completion_close_deadline is None:
                    if not _close_process_stdin(process):
                        failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                        cleanup_required = True
                        break
                    completion_close_deadline = time.monotonic() + _APP_SERVER_CLOSE_TIMEOUT_SECONDS
            if failure_kind is not None:
                break

            return_code = process.poll()
            if return_code is None:
                continue
            if not output_selector.get_map():
                break
            if not events:
                failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
                cleanup_required = True
                break
    except BaseException:
        failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED
        cleanup_required = True
    finally:
        _close_process_stdin(process)
        if (
            process.poll() is None
            or output_selector is not None
            and (cleanup_required or output_selector.get_map())
        ) and not _kill_process_group_and_drain(process, output_selector, capture):
            failure_kind = DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED

    if capture.limit_exceeded:
        failure_kind = DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED
    stdout, stderr = capture.collected()
    capture.clear()
    if output_selector is not None:
        _close_output_selector(output_selector)
    process.stdout = None
    process.stderr = None

    if _inspection_requires_fail_closed(
        sensitive_output_inspector,
        stdout=stdout,
        stderr=stderr,
    ):
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT)
    if failure_kind is not None:
        return _failure_result(failure_kind)
    if process.returncode != 0:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED)
    if (
        protocol.invalid
        or protocol.provider_failed
        or not protocol.initialize_acknowledged
        or not protocol.login_request_sent
        or protocol.prompt is None
        or not protocol.completed
        or delivered_prompt is not None
        and delivered_prompt != protocol.prompt
    ):
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID)
    if delivered_prompt is None and on_prompt is not None:
        try:
            on_prompt(protocol.prompt)
        except BaseException:
            return _failure_result(DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED)
    if deadline_monotonic - time.monotonic() <= 0:
        return _failure_result(DeviceAuthorizationBootstrapFailureKind.TIMEOUT)
    return DeviceAuthorizationBootstrapResult(prompt=protocol.prompt)


def _parse_prompt(stdout: bytes, stderr: bytes) -> _PromptParse:
    combined = stdout + b"\n" + stderr
    url_present = _has_exact_url_token(combined)
    codes = frozenset(match.group(0) for match in _CANONICAL_USER_CODE.finditer(combined))
    if len(codes) > 1:
        return _PromptParse(prompt=None, ambiguous=True)
    if not url_present or len(codes) != 1:
        return _PromptParse(prompt=None, ambiguous=False)
    code = next(iter(codes)).decode("ascii")
    return _PromptParse(
        prompt=DeviceAuthorizationPrompt(
            verification_url=CODEX_DEVICE_AUTHORIZATION_URL,
            user_code=code,
        ),
        ambiguous=False,
    )


def _has_exact_url_token(output: bytes) -> bool:
    search_from = 0
    while True:
        index = output.find(_URL_BYTES, search_from)
        if index < 0:
            return False
        before = output[index - 1] if index > 0 else None
        after_index = index + len(_URL_BYTES)
        after = output[after_index] if after_index < len(output) else None
        if (before is None or before not in _URL_CONTINUATION_BYTES) and (
            after is None or after not in _URL_CONTINUATION_BYTES
        ):
            return True
        search_from = index + 1


def _inspection_requires_fail_closed(
    inspector: SensitiveOutputInspector | None,
    *,
    stdout: bytes,
    stderr: bytes,
) -> bool:
    if inspector is None:
        return False
    try:
        inspection = inspector.inspect(stdout=stdout, stderr=stderr)
    except BaseException:
        return True
    if type(inspection) is not SensitiveOutputInspection:
        return True
    return not inspection.inspection_completed or inspection.secret_exposure_detected


def _open_output_selector(process: subprocess.Popen[bytes]) -> selectors.BaseSelector:
    output_selector = selectors.DefaultSelector()
    for stream_name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
        assert stream is not None
        os.set_blocking(stream.fileno(), False)
        output_selector.register(stream, selectors.EVENT_READ, stream_name)
    return output_selector


def _kill_process_group_and_drain(
    process: subprocess.Popen[bytes],
    output_selector: selectors.BaseSelector | None,
    capture: _BoundedOutputCapture,
) -> bool:
    _close_process_stdin(process)
    cleanup_completed = True
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except BaseException:
        cleanup_completed = False

    try:
        process.wait(timeout=_PROCESS_CLEANUP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        cleanup_completed = False
    except BaseException:
        cleanup_completed = False

    if output_selector is None:
        return cleanup_completed
    deadline_monotonic = time.monotonic() + _PROCESS_CLEANUP_TIMEOUT_SECONDS
    while output_selector.get_map() and time.monotonic() < deadline_monotonic:
        events = output_selector.select(
            min(_SELECT_INTERVAL_SECONDS, deadline_monotonic - time.monotonic())
        )
        for key, _ in events:
            try:
                chunk = os.read(key.fileobj.fileno(), _OUTPUT_READ_CHUNK_BYTES)
            except BlockingIOError:
                continue
            except BaseException:
                cleanup_completed = False
                with suppress(BaseException):
                    output_selector.unregister(key.fileobj)
                continue
            if not chunk:
                output_selector.unregister(key.fileobj)
                continue
            capture.append(key.data, chunk)
    return cleanup_completed and not output_selector.get_map()


def _close_process_stdin(process: subprocess.Popen[bytes]) -> bool:
    stream = process.stdin
    if stream is None:
        return True
    try:
        stream.close()
    except BaseException:
        return False
    finally:
        process.stdin = None
    return True


def _close_output_selector(output_selector: selectors.BaseSelector) -> None:
    for key in tuple(output_selector.get_map().values()):
        with suppress(BaseException):
            output_selector.unregister(key.fileobj)
        with suppress(BaseException):
            key.fileobj.close()
    output_selector.close()


def _require_positive_timeout(value: float) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")


def _require_positive_output_limit(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("maximum_output_bytes must be a positive integer")


def _failure_result(
    kind: DeviceAuthorizationBootstrapFailureKind,
) -> DeviceAuthorizationBootstrapResult:
    return DeviceAuthorizationBootstrapResult(
        prompt=None,
        failure=DeviceAuthorizationBootstrapFailure(kind=kind),
    )
