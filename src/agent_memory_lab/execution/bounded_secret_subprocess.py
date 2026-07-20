"""Mutable subprocess capture for bounded one-time secret handoffs."""

from __future__ import annotations

import math
import os
import selectors
import signal
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum

_READ_CHUNK_SIZE = 64 * 1024


class BoundedSecretSubprocessFailureKind(str, Enum):
    TIMED_OUT = "secret_subprocess_timed_out"
    OUTPUT_LIMIT_EXCEEDED = "secret_subprocess_output_limit_exceeded"
    LIFECYCLE_UNPROVEN = "secret_subprocess_lifecycle_unproven"
    EXECUTION_FAILED = "secret_subprocess_execution_failed"


class BoundedSecretSubprocessFailed(RuntimeError):
    """One output-free failure safe for records and exception surfaces."""

    def __init__(self, kind: BoundedSecretSubprocessFailureKind) -> None:
        if type(kind) is not BoundedSecretSubprocessFailureKind:
            raise TypeError("kind must be a BoundedSecretSubprocessFailureKind")
        self.kind = kind
        super().__init__(kind.value)


@dataclass
class BoundedSecretSubprocessResult:
    """Owned mutable output whose stdout ownership may be transferred once."""

    returncode: int
    stdout: bytearray = field(repr=False)
    stderr: bytearray = field(repr=False)
    process_reaped: bool
    streams_drained: bool
    process_group_quiescent: bool

    def __post_init__(self) -> None:
        if type(self.returncode) is not int:
            raise ValueError("returncode must be an integer")
        if type(self.stdout) is not bytearray or type(self.stderr) is not bytearray:
            raise ValueError("secret subprocess output must use mutable buffers")
        for name in ("process_reaped", "streams_drained", "process_group_quiescent"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a boolean")

    @property
    def lifecycle_proven(self) -> bool:
        return self.process_reaped and self.streams_drained and self.process_group_quiescent

    def take_stdout(self) -> bytearray:
        value = self.stdout
        self.stdout = bytearray()
        return value

    def clear(self) -> None:
        _clear(self.stdout)
        _clear(self.stderr)


def run_bounded_secret_subprocess(
    arguments: tuple[str, ...],
    *,
    timeout_seconds: float,
    absolute_deadline_monotonic: float | None = None,
    termination_timeout_seconds: float,
    output_limit_bytes: int,
    environment: dict[str, str] | None = None,
    secret_stdin: bytearray | None = None,
    input_limit_bytes: int | None = None,
) -> BoundedSecretSubprocessResult:
    """Exchange bounded mutable secret buffers without using argv or environment."""

    _validate_request(
        arguments=arguments,
        timeout_seconds=timeout_seconds,
        absolute_deadline_monotonic=absolute_deadline_monotonic,
        termination_timeout_seconds=termination_timeout_seconds,
        output_limit_bytes=output_limit_bytes,
        environment=environment,
        secret_stdin=secret_stdin,
        input_limit_bytes=input_limit_bytes,
    )
    started = time.monotonic()
    relative_deadline = started + float(timeout_seconds)
    deadline = (
        relative_deadline
        if absolute_deadline_monotonic is None
        else min(relative_deadline, float(absolute_deadline_monotonic))
    )
    lifecycle_deadline = deadline + float(termination_timeout_seconds)
    if deadline <= started:
        raise BoundedSecretSubprocessFailed(BoundedSecretSubprocessFailureKind.TIMED_OUT)
    try:
        process = subprocess.Popen(
            arguments,
            stdin=subprocess.PIPE if secret_stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            start_new_session=True,
            close_fds=True,
            env=environment,
        )
    except BaseException:
        raise BoundedSecretSubprocessFailed(
            BoundedSecretSubprocessFailureKind.EXECUTION_FAILED
        ) from None
    if (
        process.stdout is None
        or process.stderr is None
        or (secret_stdin is not None and process.stdin is None)
    ):
        with suppress(BaseException):
            _terminate(process)
        raise BoundedSecretSubprocessFailed(BoundedSecretSubprocessFailureKind.LIFECYCLE_UNPROVEN)

    stdout = bytearray()
    stderr = bytearray()
    captures = {
        process.stdout.fileno(): stdout,
        process.stderr.fileno(): stderr,
    }
    selector = selectors.DefaultSelector()
    input_offset = 0
    input_descriptor = process.stdin.fileno() if process.stdin is not None else None
    transferred = False
    failure_kind: BoundedSecretSubprocessFailureKind | None = None
    process_reaped = False
    streams_drained = False
    process_group_quiescent = False
    try:
        for descriptor in captures:
            os.set_blocking(descriptor, False)
            selector.register(
                descriptor,
                selectors.EVENT_READ,
                ("read", captures[descriptor]),
            )
        if input_descriptor is not None:
            os.set_blocking(input_descriptor, False)
            if secret_stdin:
                selector.register(input_descriptor, selectors.EVENT_WRITE, ("write", None))
            else:
                process.stdin.close()
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure_kind = BoundedSecretSubprocessFailureKind.TIMED_OUT
                break
            events = selector.select(remaining)
            if not events:
                failure_kind = BoundedSecretSubprocessFailureKind.TIMED_OUT
                break
            for key, _mask in events:
                operation, target = key.data
                if operation == "write":
                    try:
                        input_offset = _write_secret_chunk(
                            descriptor=key.fd,
                            value=secret_stdin,
                            offset=input_offset,
                        )
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        failure_kind = BoundedSecretSubprocessFailureKind.EXECUTION_FAILED
                        break
                    assert secret_stdin is not None
                    if input_offset == len(secret_stdin):
                        selector.unregister(key.fd)
                        assert process.stdin is not None
                        process.stdin.close()
                    continue
                if _read_retained_chunk(
                    selector=selector,
                    descriptor=key.fd,
                    target=target,
                    stdout=stdout,
                    stderr=stderr,
                    output_limit_bytes=output_limit_bytes,
                ):
                    failure_kind = BoundedSecretSubprocessFailureKind.OUTPUT_LIMIT_EXCEEDED
                    break
            if failure_kind is not None:
                break

        if failure_kind is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure_kind = BoundedSecretSubprocessFailureKind.TIMED_OUT
            else:
                try:
                    process.wait(timeout=remaining)
                    process_reaped = True
                except subprocess.TimeoutExpired:
                    failure_kind = BoundedSecretSubprocessFailureKind.TIMED_OUT
        streams_drained = not selector.get_map()
        if process_reaped:
            process_group_quiescent = _process_group_is_quiescent(process.pid)
        if failure_kind is None and not (
            process_reaped and streams_drained and process_group_quiescent
        ):
            failure_kind = BoundedSecretSubprocessFailureKind.LIFECYCLE_UNPROVEN
        if failure_kind is None and deadline - time.monotonic() <= 0:
            failure_kind = BoundedSecretSubprocessFailureKind.TIMED_OUT

        if failure_kind is not None:
            _close_secret_stdin(selector=selector, process=process)
            (
                process_reaped,
                streams_drained,
                process_group_quiescent,
            ) = _terminate_and_prove(
                process=process,
                selector=selector,
                deadline=min(
                    time.monotonic() + float(termination_timeout_seconds),
                    lifecycle_deadline,
                ),
            )
            if not (process_reaped and streams_drained and process_group_quiescent):
                failure_kind = BoundedSecretSubprocessFailureKind.LIFECYCLE_UNPROVEN
            raise BoundedSecretSubprocessFailed(failure_kind)

        result = BoundedSecretSubprocessResult(
            returncode=process.returncode,
            stdout=stdout,
            stderr=stderr,
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        )
        stdout = bytearray()
        stderr = bytearray()
        transferred = True
        return result
    except BoundedSecretSubprocessFailed:
        raise
    except BaseException:
        _close_secret_stdin(selector=selector, process=process)
        process_reaped, streams_drained, process_group_quiescent = _terminate_and_prove(
            process=process,
            selector=selector,
            deadline=min(
                time.monotonic() + float(termination_timeout_seconds),
                lifecycle_deadline,
            ),
        )
        kind = (
            BoundedSecretSubprocessFailureKind.EXECUTION_FAILED
            if process_reaped and streams_drained and process_group_quiescent
            else BoundedSecretSubprocessFailureKind.LIFECYCLE_UNPROVEN
        )
        raise BoundedSecretSubprocessFailed(kind) from None
    finally:
        selector.close()
        with suppress(OSError):
            process.stdout.close()
        with suppress(OSError):
            process.stderr.close()
        if process.stdin is not None:
            with suppress(OSError):
                process.stdin.close()
        if not transferred:
            _clear(stdout)
            _clear(stderr)


def _validate_request(
    *,
    arguments: tuple[str, ...],
    timeout_seconds: float,
    absolute_deadline_monotonic: float | None,
    termination_timeout_seconds: float,
    output_limit_bytes: int,
    environment: dict[str, str] | None,
    secret_stdin: bytearray | None,
    input_limit_bytes: int | None,
) -> None:
    if (
        type(arguments) is not tuple
        or not arguments
        or any(type(value) is not str or not value or "\x00" in value for value in arguments)
    ):
        raise ValueError("arguments must contain strict non-empty strings")
    for name, value in (
        ("timeout_seconds", timeout_seconds),
        ("termination_timeout_seconds", termination_timeout_seconds),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError(f"{name} must be positive and finite")
    if absolute_deadline_monotonic is not None and (
        isinstance(absolute_deadline_monotonic, bool)
        or not isinstance(absolute_deadline_monotonic, (int, float))
        or not math.isfinite(absolute_deadline_monotonic)
    ):
        raise ValueError("absolute_deadline_monotonic must be finite or None")
    if type(output_limit_bytes) is not int or output_limit_bytes <= 0:
        raise ValueError("output_limit_bytes must be a positive integer")
    if secret_stdin is None:
        if input_limit_bytes is not None:
            raise ValueError("input_limit_bytes requires mutable secret_stdin")
    elif (
        type(secret_stdin) is not bytearray
        or type(input_limit_bytes) is not int
        or input_limit_bytes <= 0
        or len(secret_stdin) > input_limit_bytes
    ):
        raise ValueError("secret_stdin must fit one positive explicit input limit")
    if environment is not None and (
        type(environment) is not dict
        or any(
            type(name) is not str
            or not name
            or "=" in name
            or "\x00" in name
            or type(value) is not str
            or "\x00" in value
            for name, value in environment.items()
        )
    ):
        raise ValueError("environment must be a strict string mapping or None")


def _write_secret_chunk(
    *,
    descriptor: int,
    value: bytearray | None,
    offset: int,
) -> int:
    if value is None:
        raise OSError
    view = memoryview(value)
    try:
        written = os.write(descriptor, view[offset : offset + _READ_CHUNK_SIZE])
    finally:
        view.release()
    if written <= 0:
        raise OSError
    return offset + written


def _close_secret_stdin(
    *,
    selector: selectors.BaseSelector,
    process: subprocess.Popen[bytes],
) -> None:
    if process.stdin is None or process.stdin.closed:
        return
    try:
        descriptor = process.stdin.fileno()
    except (OSError, ValueError):
        return
    with suppress(KeyError):
        selector.unregister(descriptor)
    with suppress(OSError, ValueError):
        process.stdin.close()


def _read_retained_chunk(
    *,
    selector: selectors.BaseSelector,
    descriptor: int,
    target: bytearray,
    stdout: bytearray,
    stderr: bytearray,
    output_limit_bytes: int,
) -> bool:
    retained = len(stdout) + len(stderr)
    read_size = min(_READ_CHUNK_SIZE, max(1, output_limit_bytes - retained + 1))
    try:
        chunk = os.read(descriptor, read_size)
    except BlockingIOError:
        return False
    if not chunk:
        selector.unregister(descriptor)
        return False
    target.extend(chunk)
    return len(stdout) + len(stderr) > output_limit_bytes


def _terminate_and_prove(
    *,
    process: subprocess.Popen[bytes],
    selector: selectors.BaseSelector,
    deadline: float,
) -> tuple[bool, bool, bool]:
    _terminate(process)
    while selector.get_map():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        events = selector.select(remaining)
        if not events:
            break
        for key, _mask in events:
            try:
                chunk = os.read(key.fd, _READ_CHUNK_SIZE)
            except BlockingIOError:
                continue
            if not chunk:
                selector.unregister(key.fd)
    remaining = max(0.0, deadline - time.monotonic())
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=remaining)
    while not _process_group_is_quiescent(process.pid):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.01, remaining))
    return (
        process.poll() is not None,
        not selector.get_map(),
        _process_group_is_quiescent(process.pid),
    )


def _terminate(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        if process.poll() is None:
            with suppress(ProcessLookupError):
                process.kill()


def _process_group_is_quiescent(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _clear(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0
    value.clear()
