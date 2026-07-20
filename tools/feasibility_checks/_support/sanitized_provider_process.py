"""Run one provider process without inheriting or retaining unsafe process data."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from typing import BinaryIO, Generic, TypeVar

from tools.feasibility_checks._support.credential_sandbox import CredentialMaterial
from tools.feasibility_checks._support.sensitive_output_inspector import (
    CredentialMaterialSensitiveOutputInspector,
    SensitiveOutputInspection,
    SensitiveOutputInspector,
)

ParsedOutput = TypeVar("ParsedOutput")

_DEFAULT_MAXIMUM_OUTPUT_BYTES = 1024 * 1024
_OUTPUT_READ_CHUNK_BYTES = 64 * 1024
_PROCESS_DRAIN_TIMEOUT_SECONDS = 1.0
_PROCESS_POLL_INTERVAL_SECONDS = 0.01


class ProviderProcessFailureKind(str, Enum):
    """Caller-visible failure categories that contain no provider output."""

    TIMEOUT = "timeout"
    NONZERO = "nonzero"
    OUTPUT_SCHEMA_INVALID = "output_schema_invalid"
    SECRET_EXPOSURE = "secret_exposure"
    OUTPUT_LIMIT_EXCEEDED = "output_limit_exceeded"
    STDIN_WRITE_FAILED = "stdin_write_failed"
    PROCESS_DRAIN_FAILED = "process_drain_failed"
    PRE_TERMINATION_BARRIER_FAILED = "pre_termination_barrier_failed"


@dataclass(frozen=True)
class ProviderProcessFailure:
    """Sanitized failure evidence for one provider process."""

    kind: ProviderProcessFailureKind
    exit_code: int | None = None


@dataclass(frozen=True)
class SanitizedProviderProcessResult(Generic[ParsedOutput]):
    """Parsed success evidence or one sanitized failure, never raw process output."""

    parsed_output: ParsedOutput | None = field(repr=False)
    failure: ProviderProcessFailure | None = None

    @property
    def succeeded(self) -> bool:
        return self.failure is None

    @property
    def secret_exposure_detected(self) -> bool:
        return (
            self.failure is not None
            and self.failure.kind is ProviderProcessFailureKind.SECRET_EXPOSURE
        )


def _sensitive_output_requires_fail_closed(
    materials: tuple[CredentialMaterial, ...],
    inspectors: tuple[SensitiveOutputInspector, ...],
    stdout: bytes,
    stderr: bytes,
) -> bool:
    try:
        all_inspectors = (
            tuple(CredentialMaterialSensitiveOutputInspector(material) for material in materials)
            + inspectors
        )
    except BaseException:
        return True

    for inspector in all_inspectors:
        try:
            inspection = inspector.inspect(stdout=stdout, stderr=stderr)
        except BaseException:
            return True
        if type(inspection) is not SensitiveOutputInspection:
            return True
        if not inspection.inspection_completed or inspection.secret_exposure_detected:
            return True
    return False


class _BoundedOutputCapture:
    """Capture both provider streams under one aggregate retained-byte quota."""

    def __init__(self, maximum_bytes: int) -> None:
        self._maximum_bytes = maximum_bytes
        self._retained_bytes = 0
        self._stdout = bytearray()
        self._stderr = bytearray()
        self.limit_exceeded = False

    def append(self, stream_name: str, chunk: bytes) -> None:
        destination = self._stdout if stream_name == "stdout" else self._stderr
        remaining = self._maximum_bytes - self._retained_bytes
        if remaining > 0:
            retained = chunk[:remaining]
            destination.extend(retained)
            self._retained_bytes += len(retained)
        if len(chunk) > remaining:
            self.limit_exceeded = True

    def collected(self) -> tuple[bytes, bytes]:
        return bytes(self._stdout), bytes(self._stderr)


def run_sanitized_provider_process(
    *,
    arguments: Sequence[str],
    environment_allowlist: Mapping[str, str],
    timeout_seconds: float,
    parse_stdout: Callable[[str], ParsedOutput],
    credential_material: Iterable[CredentialMaterial],
    sensitive_output_inspectors: Iterable[SensitiveOutputInspector] = (),
    before_process_termination: Callable[[], None] | None = None,
    write_stdin: Callable[[BinaryIO], None] | None = None,
    maximum_output_bytes: int = _DEFAULT_MAXIMUM_OUTPUT_BYTES,
) -> SanitizedProviderProcessResult[ParsedOutput]:
    """Run with exactly the supplied environment and return parsed stdout only.

    ``maximum_output_bytes`` is one aggregate retained-byte quota shared by stdout
    and stderr.  The default bounds total retained provider output to at most 1 MiB.

    Credential exposure or an incomplete inspection takes precedence over timeout,
    nonzero exit, and parsing so callers cannot accidentally report a less
    security-relevant failure. ``credential_material`` remains the file-backed
    compatibility path; other credential stores can supply output inspectors.
    """

    if (
        isinstance(maximum_output_bytes, bool)
        or not isinstance(maximum_output_bytes, int)
        or maximum_output_bytes <= 0
    ):
        raise ValueError("maximum_output_bytes must be a positive integer")
    if before_process_termination is not None and not callable(before_process_termination):
        raise TypeError("before_process_termination must be callable or None")
    materials = tuple(credential_material)
    try:
        inspectors = tuple(sensitive_output_inspectors)
    except BaseException:
        return _secret_exposure_result()
    started_at = time.monotonic()
    process = subprocess.Popen(
        tuple(arguments),
        env=dict(environment_allowlist),
        stdin=subprocess.PIPE if write_stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    capture = _BoundedOutputCapture(maximum_output_bytes)
    output_selector = _open_output_selector(process)
    writer_failed = threading.Event()
    writer_done = threading.Event()
    writer: threading.Thread | None = None
    if write_stdin is not None:
        destination = process.stdin
        assert destination is not None

        def stream_input() -> None:
            try:
                write_stdin(destination)
            except BaseException:
                writer_failed.set()
            finally:
                try:
                    destination.close()
                except BaseException:
                    writer_failed.set()
                writer_done.set()

        writer = threading.Thread(target=stream_input, daemon=True)
        writer.start()
    else:
        writer_done.set()

    try:
        failure_kind, output_read_failed = _wait_for_process(
            process=process,
            output_selector=output_selector,
            capture=capture,
            writer_failed=writer_failed,
            writer_done=writer_done,
            deadline_monotonic=started_at + timeout_seconds,
        )
        if output_read_failed:
            failure_kind = ProviderProcessFailureKind.PROCESS_DRAIN_FAILED
        drained = True
        if failure_kind is not None:
            callback_failed = False
            if before_process_termination is not None:
                try:
                    before_process_termination()
                except BaseException:
                    callback_failed = True
            drained = _kill_process_group_and_drain(
                process=process,
                output_selector=output_selector,
                capture=capture,
                writer=writer,
                writer_done=writer_done,
            )
            if callback_failed:
                failure_kind = ProviderProcessFailureKind.PRE_TERMINATION_BARRIER_FAILED
    finally:
        _close_output_selector(output_selector)
        if writer_done.is_set():
            process.stdin = None
        process.stdout = None
        process.stderr = None

    stdout, stderr = capture.collected()
    if failure_kind is not None:
        if _sensitive_output_requires_fail_closed(
            materials,
            inspectors,
            stdout,
            stderr,
        ):
            return _secret_exposure_result()
        if not drained:
            return _process_drain_failed_result()
        return _failure_result(failure_kind)
    if _sensitive_output_requires_fail_closed(
        materials,
        inspectors,
        stdout,
        stderr,
    ):
        return _secret_exposure_result(exit_code=process.returncode)
    if process.returncode != 0:
        return _failure_result(
            ProviderProcessFailureKind.NONZERO,
            exit_code=process.returncode,
        )
    try:
        parsed_output = parse_stdout(stdout.decode("utf-8"))
    except Exception:
        return _failure_result(
            ProviderProcessFailureKind.OUTPUT_SCHEMA_INVALID,
            exit_code=process.returncode,
        )
    return SanitizedProviderProcessResult(parsed_output=parsed_output)


def _open_output_selector(
    process: subprocess.Popen[bytes],
) -> selectors.BaseSelector:
    output_selector = selectors.DefaultSelector()
    for stream_name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
        assert stream is not None
        os.set_blocking(stream.fileno(), False)
        output_selector.register(stream, selectors.EVENT_READ, stream_name)
    return output_selector


def _wait_for_process(
    *,
    process: subprocess.Popen[bytes],
    output_selector: selectors.BaseSelector,
    capture: _BoundedOutputCapture,
    writer_failed: threading.Event,
    writer_done: threading.Event,
    deadline_monotonic: float,
) -> tuple[ProviderProcessFailureKind | None, bool]:
    output_read_failed = False
    while True:
        if capture.limit_exceeded:
            return ProviderProcessFailureKind.OUTPUT_LIMIT_EXCEEDED, output_read_failed
        if writer_failed.is_set():
            return ProviderProcessFailureKind.STDIN_WRITE_FAILED, output_read_failed
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            return ProviderProcessFailureKind.TIMEOUT, output_read_failed
        output_read_failed = (
            _read_available_output(
                output_selector,
                capture,
                timeout_seconds=min(_PROCESS_POLL_INTERVAL_SECONDS, remaining),
            )
            or output_read_failed
        )
        if output_read_failed:
            return ProviderProcessFailureKind.PROCESS_DRAIN_FAILED, True
        if process.poll() is not None and not output_selector.get_map() and writer_done.is_set():
            return None, False


def _read_available_output(
    output_selector: selectors.BaseSelector,
    capture: _BoundedOutputCapture,
    *,
    timeout_seconds: float,
) -> bool:
    try:
        ready = output_selector.select(timeout_seconds)
    except OSError:
        return True
    read_failed = False
    for key, _ in ready:
        stream = key.fileobj
        try:
            chunk = os.read(stream.fileno(), _OUTPUT_READ_CHUNK_BYTES)
        except BlockingIOError:
            continue
        except OSError:
            read_failed = True
            _close_registered_output(output_selector, stream)
            continue
        if chunk:
            capture.append(key.data, chunk)
        else:
            read_failed = _close_registered_output(output_selector, stream) or read_failed
    return read_failed


def _kill_process_group_and_drain(
    *,
    process: subprocess.Popen[bytes],
    output_selector: selectors.BaseSelector,
    capture: _BoundedOutputCapture,
    writer: threading.Thread | None,
    writer_done: threading.Event,
) -> bool:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        process.kill()
    drain_deadline = time.monotonic() + _PROCESS_DRAIN_TIMEOUT_SECONDS
    read_failed = False
    while time.monotonic() < drain_deadline:
        remaining = drain_deadline - time.monotonic()
        read_failed = (
            _read_available_output(
                output_selector,
                capture,
                timeout_seconds=min(_PROCESS_POLL_INTERVAL_SECONDS, remaining),
            )
            or read_failed
        )
        process_exited = process.poll() is not None
        writer_exited = writer is None or writer_done.is_set()
        if process_exited and writer_exited and not output_selector.get_map():
            return not read_failed
    streams_drained = not output_selector.get_map()
    _close_output_selector(output_selector)
    if process.poll() is None:
        process.kill()
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=0.25)
    if writer is not None:
        writer.join(0.25)
    return (
        streams_drained
        and not read_failed
        and process.poll() is not None
        and (writer is None or not writer.is_alive())
    )


def _close_registered_output(
    output_selector: selectors.BaseSelector,
    stream: BinaryIO,
) -> bool:
    close_failed = False
    with suppress(KeyError, ValueError):
        output_selector.unregister(stream)
    try:
        stream.close()
    except OSError:
        close_failed = True
    return close_failed


def _close_output_selector(output_selector: selectors.BaseSelector) -> None:
    registered = output_selector.get_map()
    if registered is None:
        return
    for key in tuple(registered.values()):
        _close_registered_output(output_selector, key.fileobj)
    output_selector.close()


def _secret_exposure_result(
    *, exit_code: int | None = None
) -> SanitizedProviderProcessResult[ParsedOutput]:
    return SanitizedProviderProcessResult(
        parsed_output=None,
        failure=ProviderProcessFailure(
            kind=ProviderProcessFailureKind.SECRET_EXPOSURE,
            exit_code=exit_code,
        ),
    )


def _failure_result(
    kind: ProviderProcessFailureKind,
    *,
    exit_code: int | None = None,
) -> SanitizedProviderProcessResult[ParsedOutput]:
    return SanitizedProviderProcessResult(
        parsed_output=None,
        failure=ProviderProcessFailure(kind=kind, exit_code=exit_code),
    )


def _process_drain_failed_result() -> SanitizedProviderProcessResult[ParsedOutput]:
    return _failure_result(
        ProviderProcessFailureKind.PROCESS_DRAIN_FAILED,
    )
