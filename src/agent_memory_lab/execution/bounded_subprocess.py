"""Bounded streaming capture for host subprocesses."""

from __future__ import annotations

import hashlib
import math
import os
import selectors
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from agent_memory_lab.execution.agent_session_trace import AgentSessionJsonlProjector
from agent_memory_lab.execution.host_deadline import HostDeadlineExpired
from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)

_READ_CHUNK_SIZE = 64 * 1024


@dataclass(frozen=True)
class BoundedSubprocessResult:
    returncode: int
    stdout: str
    stderr: str
    output_evidence: AgentProcessOutputEvidence


class BoundedSubprocessOutputStream(str, Enum):
    """Payload-free identity of one observed subprocess output stream."""

    STDOUT = "stdout"
    STDERR = "stderr"


class BoundedSubprocessOutputLimitExceeded(RuntimeError):
    """The aggregate stream quota was exceeded and the process was reaped."""

    def __init__(
        self,
        *,
        stdout: str,
        stderr: str,
        output_evidence: AgentProcessOutputEvidence,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.output_evidence = output_evidence
        super().__init__("subprocess output exceeded its bounded capture quota")


class BoundedSubprocessTimeoutExpired(subprocess.TimeoutExpired):
    """A subprocess timeout carrying the same bounded stream evidence."""

    def __init__(
        self,
        command: tuple[str, ...],
        timeout_seconds: float,
        *,
        stdout: str,
        stderr: str,
        output_evidence: AgentProcessOutputEvidence,
    ) -> None:
        self.output_evidence = output_evidence
        super().__init__(command, timeout_seconds, output=stdout, stderr=stderr)


class BoundedSubprocessEvidenceUnproven(RuntimeError):
    """Termination could not prove drained streams and a quiescent process group."""

    def __init__(
        self,
        *,
        stdout: str,
        stderr: str,
        output_evidence: AgentProcessOutputEvidence,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.output_evidence = output_evidence
        super().__init__("subprocess lifecycle evidence was not proven")


@dataclass
class _StreamCapture:
    retained: bytearray
    digest: object
    observed_bytes: int = 0

    @classmethod
    def empty(cls) -> _StreamCapture:
        return cls(bytearray(), hashlib.sha256())

    def observe(self, chunk: bytes, *, retain_at_most: int) -> None:
        self.observed_bytes += len(chunk)
        self.digest.update(chunk)  # type: ignore[attr-defined]
        if retain_at_most > 0:
            self.retained.extend(chunk[:retain_at_most])

    def evidence(self, *, force_truncated: bool) -> AgentProcessStreamCaptureEvidence:
        return AgentProcessStreamCaptureEvidence(
            observed_bytes=self.observed_bytes,
            captured_bytes=len(self.retained),
            observed_sha256=self.digest.hexdigest(),  # type: ignore[attr-defined]
            truncated=force_truncated or len(self.retained) != self.observed_bytes,
        )


def run_bounded_subprocess(
    arguments: tuple[str, ...],
    *,
    timeout_seconds: float,
    absolute_deadline_monotonic: float | None = None,
    termination_timeout_seconds: float,
    output_limit_bytes: int,
    input_bytes: bytes | None = None,
    input_limit_bytes: int = 64 * 1024,
    environment: dict[str, str] | None = None,
    working_directory: Path | None = None,
    output_observer: Callable[[], None] | None = None,
    output_stream_observer: Callable[[BoundedSubprocessOutputStream], None] | None = None,
    process_running_observer: Callable[[], None] | None = None,
    process_running_observation_interval_seconds: float = 60.0,
    session_projector: AgentSessionJsonlProjector | None = None,
) -> BoundedSubprocessResult:
    """Run a process while retaining at most one aggregate stdout/stderr quota."""

    if not arguments or any(not argument for argument in arguments):
        raise ValueError("arguments must contain non-empty strings")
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
        raise ValueError("output_limit_bytes must be a positive int")
    if type(input_limit_bytes) is not int or input_limit_bytes <= 0:
        raise ValueError("input_limit_bytes must be a positive int")
    if input_bytes is not None and type(input_bytes) is not bytes:
        raise ValueError("input_bytes must be immutable bytes or None")
    if input_bytes is not None and len(input_bytes) > input_limit_bytes:
        raise ValueError("input_bytes exceeds its bounded input quota")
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
    if working_directory is not None and (
        not isinstance(working_directory, Path) or not working_directory.is_absolute()
    ):
        raise ValueError("working_directory must be an absolute Path or None")
    if output_observer is not None and not callable(output_observer):
        raise ValueError("output_observer must be callable or None")
    if output_stream_observer is not None and not callable(output_stream_observer):
        raise ValueError("output_stream_observer must be callable or None")
    if process_running_observer is not None and not callable(
        process_running_observer
    ):
        raise ValueError("process_running_observer must be callable or None")
    if (
        isinstance(process_running_observation_interval_seconds, bool)
        or not isinstance(
            process_running_observation_interval_seconds,
            (int, float),
        )
        or not math.isfinite(process_running_observation_interval_seconds)
        or process_running_observation_interval_seconds <= 0
    ):
        raise ValueError(
            "process_running_observation_interval_seconds must be positive and finite"
        )
    if session_projector is not None and type(session_projector) is not AgentSessionJsonlProjector:
        raise ValueError("session_projector must be an exact AgentSessionJsonlProjector or None")
    started_monotonic = time.monotonic()
    relative_deadline_monotonic = started_monotonic + timeout_seconds
    deadline_monotonic = (
        relative_deadline_monotonic
        if absolute_deadline_monotonic is None
        else min(
            relative_deadline_monotonic,
            float(absolute_deadline_monotonic),
        )
    )
    lifecycle_deadline_monotonic = deadline_monotonic + termination_timeout_seconds
    if deadline_monotonic <= started_monotonic:
        raise subprocess.TimeoutExpired(arguments, timeout_seconds)

    input_stream = None
    if input_bytes is not None:
        # The anonymous file must outlive Popen and is closed in the process cleanup finally.
        input_stream = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115
        input_stream.write(input_bytes)
        input_stream.seek(0)
    try:
        process = subprocess.Popen(
            arguments,
            stdin=input_stream if input_stream is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            start_new_session=True,
            env=environment,
            cwd=working_directory,
        )
    except BaseException:
        if input_stream is not None:
            input_stream.close()
        raise
    assert process.stdout is not None
    assert process.stderr is not None
    stdout_capture = _StreamCapture.empty()
    stderr_capture = _StreamCapture.empty()
    captures = {
        process.stdout.fileno(): stdout_capture,
        process.stderr.fileno(): stderr_capture,
    }
    output_limit_exceeded = False
    timed_out = False
    process_reaped = False
    termination_sent = False
    streams_drained = False
    process_group_quiescent = False
    termination_deadline_monotonic: float | None = None
    selector = selectors.DefaultSelector()
    next_process_running_observation = (
        None
        if process_running_observer is None
        else started_monotonic
        + float(process_running_observation_interval_seconds)
    )
    try:
        for descriptor in captures:
            os.set_blocking(descriptor, False)
            selector.register(descriptor, selectors.EVENT_READ)
        while selector.get_map():
            remaining_seconds = deadline_monotonic - time.monotonic()
            if remaining_seconds <= 0:
                timed_out = True
                break
            observation_wait = (
                remaining_seconds
                if next_process_running_observation is None
                else max(
                    0.0,
                    min(
                        remaining_seconds,
                        next_process_running_observation - time.monotonic(),
                    ),
                )
            )
            events = selector.select(observation_wait)
            if not events:
                observed_now = time.monotonic()
                if (
                    next_process_running_observation is not None
                    and observed_now >= next_process_running_observation
                ):
                    if process.poll() is None:
                        assert process_running_observer is not None
                        process_running_observer()
                        interval = float(
                            process_running_observation_interval_seconds
                        )
                        while next_process_running_observation <= observed_now:
                            next_process_running_observation += interval
                    else:
                        next_process_running_observation = None
                    continue
                timed_out = True
                break
            for key, _ in events:
                total_observed = stdout_capture.observed_bytes + stderr_capture.observed_bytes
                remaining_quota = max(0, output_limit_bytes - total_observed)
                read_size = min(_READ_CHUNK_SIZE, remaining_quota + 1)
                if _read_stream_descriptor(
                    selector,
                    key.fd,
                    captures=captures,
                    stdout_capture=stdout_capture,
                    stderr_capture=stderr_capture,
                    output_limit_bytes=output_limit_bytes,
                    read_size=read_size,
                    output_observer=output_observer,
                    output_stream_observer=output_stream_observer,
                    session_projector=session_projector,
                ):
                    output_limit_exceeded = True
                    break
            if output_limit_exceeded:
                break

        process_reaped = process.poll() is not None
        if not output_limit_exceeded and not timed_out and not process_reaped:
            remaining_seconds = deadline_monotonic - time.monotonic()
            if remaining_seconds <= 0:
                timed_out = True
            else:
                try:
                    process.wait(timeout=remaining_seconds)
                    process_reaped = True
                except subprocess.TimeoutExpired:
                    timed_out = True

        termination_requested = output_limit_exceeded or timed_out
        if process_reaped and not termination_requested:
            streams_drained = not selector.get_map()
            process_group_quiescent = _process_group_is_quiescent(process.pid)
            termination_requested = not process_group_quiescent
        if (
            not termination_requested
            and process_reaped
            and streams_drained
            and process_group_quiescent
            and deadline_monotonic - time.monotonic() <= 0
        ):
            timed_out = True
        if termination_requested:
            _kill_process_group(process)
            termination_sent = True
            termination_deadline_monotonic = min(
                time.monotonic() + termination_timeout_seconds,
                lifecycle_deadline_monotonic,
            )
            (
                streams_drained,
                process_reaped,
                process_group_quiescent,
            ) = _collect_termination_proof(
                process=process,
                selector=selector,
                captures=captures,
                stdout_capture=stdout_capture,
                stderr_capture=stderr_capture,
                output_limit_bytes=output_limit_bytes,
                deadline_monotonic=termination_deadline_monotonic,
                output_observer=output_observer,
                output_stream_observer=output_stream_observer,
                session_projector=session_projector,
            )
        output_evidence = _output_evidence(
            output_limit_bytes=output_limit_bytes,
            stdout_capture=stdout_capture,
            stderr_capture=stderr_capture,
            output_limit_exceeded=output_limit_exceeded,
            termination_requested=termination_requested,
            process_reaped=process_reaped,
            streams_drained=streams_drained,
            process_group_quiescent=process_group_quiescent,
        )
        stdout = bytes(stdout_capture.retained).decode("utf-8", errors="replace")
        stderr = bytes(stderr_capture.retained).decode("utf-8", errors="replace")
        if not output_evidence.lifecycle_proven:
            raise BoundedSubprocessEvidenceUnproven(
                stdout=stdout,
                stderr=stderr,
                output_evidence=output_evidence,
            )
        if output_limit_exceeded:
            raise BoundedSubprocessOutputLimitExceeded(
                stdout=stdout,
                stderr=stderr,
                output_evidence=output_evidence,
            )
        if timed_out:
            raise BoundedSubprocessTimeoutExpired(
                arguments,
                timeout_seconds,
                stdout=stdout,
                stderr=stderr,
                output_evidence=output_evidence,
            )
        return BoundedSubprocessResult(
            process.returncode,
            stdout,
            stderr,
            output_evidence,
        )
    except HostDeadlineExpired as error:
        timed_out = True
        if not termination_sent:
            _kill_process_group(process)
            termination_sent = True
            termination_deadline_monotonic = min(
                time.monotonic() + termination_timeout_seconds,
                lifecycle_deadline_monotonic,
            )
        assert termination_deadline_monotonic is not None
        (
            streams_drained,
            process_reaped,
            process_group_quiescent,
        ) = _collect_termination_proof(
            process=process,
            selector=selector,
            captures=captures,
            stdout_capture=stdout_capture,
            stderr_capture=stderr_capture,
            output_limit_bytes=output_limit_bytes,
            deadline_monotonic=termination_deadline_monotonic,
            output_observer=output_observer,
            output_stream_observer=output_stream_observer,
            session_projector=session_projector,
        )
        output_evidence = _output_evidence(
            output_limit_bytes=output_limit_bytes,
            stdout_capture=stdout_capture,
            stderr_capture=stderr_capture,
            output_limit_exceeded=output_limit_exceeded,
            termination_requested=True,
            process_reaped=process_reaped,
            streams_drained=streams_drained,
            process_group_quiescent=process_group_quiescent,
        )
        stdout = bytes(stdout_capture.retained).decode("utf-8", errors="replace")
        stderr = bytes(stderr_capture.retained).decode("utf-8", errors="replace")
        if not output_evidence.lifecycle_proven:
            raise BoundedSubprocessEvidenceUnproven(
                stdout=stdout,
                stderr=stderr,
                output_evidence=output_evidence,
            ) from error
        raise BoundedSubprocessTimeoutExpired(
            arguments,
            timeout_seconds,
            stdout=stdout,
            stderr=stderr,
            output_evidence=output_evidence,
        ) from error
    finally:
        if not (process_reaped and streams_drained and process_group_quiescent):
            if not termination_sent:
                _kill_process_group(process)
                termination_sent = True
                termination_deadline_monotonic = min(
                    time.monotonic() + termination_timeout_seconds,
                    lifecycle_deadline_monotonic,
                )
            assert termination_deadline_monotonic is not None
            with suppress(BaseException):
                streams_drained = _drain_registered_streams(
                    selector,
                    captures=captures,
                    stdout_capture=stdout_capture,
                    stderr_capture=stderr_capture,
                    output_limit_bytes=output_limit_bytes,
                    deadline_monotonic=termination_deadline_monotonic,
                    output_observer=output_observer,
                    output_stream_observer=output_stream_observer,
                    session_projector=session_projector,
                )
            with suppress(BaseException):
                process_reaped = _reap_process(
                    process,
                    deadline_monotonic=termination_deadline_monotonic,
                )
            with suppress(BaseException):
                process_group_quiescent = _wait_for_process_group_quiescence(
                    process.pid,
                    deadline_monotonic=termination_deadline_monotonic,
                )
        selector.close()
        process.stdout.close()
        process.stderr.close()
        if input_stream is not None:
            input_stream.close()


def _read_stream_descriptor(
    selector: selectors.BaseSelector,
    descriptor: int,
    *,
    captures: dict[int, _StreamCapture],
    stdout_capture: _StreamCapture,
    stderr_capture: _StreamCapture,
    output_limit_bytes: int,
    read_size: int,
    output_observer: Callable[[], None] | None = None,
    output_stream_observer: Callable[[BoundedSubprocessOutputStream], None] | None = None,
    session_projector: AgentSessionJsonlProjector | None = None,
) -> bool:
    try:
        chunk = os.read(descriptor, read_size)
    except BlockingIOError:
        return False
    if not chunk:
        selector.unregister(descriptor)
        return False
    retained_total = len(stdout_capture.retained) + len(stderr_capture.retained)
    captures[descriptor].observe(
        chunk,
        retain_at_most=max(0, output_limit_bytes - retained_total),
    )
    if output_observer is not None:
        output_observer()
    if output_stream_observer is not None:
        output_stream_observer(
            BoundedSubprocessOutputStream.STDOUT
            if captures[descriptor] is stdout_capture
            else BoundedSubprocessOutputStream.STDERR
        )
    if session_projector is not None and captures[descriptor] is stdout_capture:
        session_projector.observe_stdout_chunk(chunk)
    return stdout_capture.observed_bytes + stderr_capture.observed_bytes > output_limit_bytes


def _drain_registered_streams(
    selector: selectors.BaseSelector,
    *,
    captures: dict[int, _StreamCapture],
    stdout_capture: _StreamCapture,
    stderr_capture: _StreamCapture,
    output_limit_bytes: int,
    deadline_monotonic: float,
    output_observer: Callable[[], None] | None = None,
    output_stream_observer: Callable[[BoundedSubprocessOutputStream], None] | None = None,
    session_projector: AgentSessionJsonlProjector | None = None,
) -> bool:
    """Hash every remaining byte and observe EOF for both nonblocking pipes."""

    while selector.get_map():
        remaining_seconds = deadline_monotonic - time.monotonic()
        if remaining_seconds <= 0:
            return False
        events = selector.select(remaining_seconds)
        if not events:
            return False
        for key, _ in events:
            _read_stream_descriptor(
                selector,
                key.fd,
                captures=captures,
                stdout_capture=stdout_capture,
                stderr_capture=stderr_capture,
                output_limit_bytes=output_limit_bytes,
                read_size=_READ_CHUNK_SIZE,
                output_observer=output_observer,
                output_stream_observer=output_stream_observer,
                session_projector=session_projector,
            )
    return True


def _reap_process(
    process: subprocess.Popen[bytes],
    *,
    deadline_monotonic: float,
) -> bool:
    if process.poll() is not None:
        return True
    remaining_seconds = deadline_monotonic - time.monotonic()
    if remaining_seconds <= 0:
        return process.poll() is not None
    try:
        process.wait(timeout=remaining_seconds)
    except subprocess.TimeoutExpired:
        return process.poll() is not None
    return True


def _collect_termination_proof(
    *,
    process: subprocess.Popen[bytes],
    selector: selectors.BaseSelector,
    captures: dict[int, _StreamCapture],
    stdout_capture: _StreamCapture,
    stderr_capture: _StreamCapture,
    output_limit_bytes: int,
    deadline_monotonic: float,
    output_observer: Callable[[], None] | None = None,
    output_stream_observer: Callable[[BoundedSubprocessOutputStream], None] | None = None,
    session_projector: AgentSessionJsonlProjector | None = None,
) -> tuple[bool, bool, bool]:
    streams_drained = _drain_registered_streams(
        selector,
        captures=captures,
        stdout_capture=stdout_capture,
        stderr_capture=stderr_capture,
        output_limit_bytes=output_limit_bytes,
        deadline_monotonic=deadline_monotonic,
        output_observer=output_observer,
        output_stream_observer=output_stream_observer,
        session_projector=session_projector,
    )
    process_reaped = _reap_process(process, deadline_monotonic=deadline_monotonic)
    process_group_quiescent = _wait_for_process_group_quiescence(
        process.pid,
        deadline_monotonic=deadline_monotonic,
    )
    return streams_drained, process_reaped, process_group_quiescent


def _process_group_is_quiescent(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _wait_for_process_group_quiescence(
    process_group_id: int,
    *,
    deadline_monotonic: float,
) -> bool:
    while not _process_group_is_quiescent(process_group_id):
        remaining_seconds = deadline_monotonic - time.monotonic()
        if remaining_seconds <= 0:
            return False
        time.sleep(min(0.01, remaining_seconds))
    return True


def _kill_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        if process.poll() is None:
            process.kill()


def _output_evidence(
    *,
    output_limit_bytes: int,
    stdout_capture: _StreamCapture,
    stderr_capture: _StreamCapture,
    output_limit_exceeded: bool,
    termination_requested: bool,
    process_reaped: bool,
    streams_drained: bool,
    process_group_quiescent: bool,
) -> AgentProcessOutputEvidence:
    return AgentProcessOutputEvidence(
        output_limit_bytes=output_limit_bytes,
        stdout=stdout_capture.evidence(force_truncated=not streams_drained),
        stderr=stderr_capture.evidence(force_truncated=not streams_drained),
        output_limit_exceeded=output_limit_exceeded,
        termination_requested=termination_requested,
        process_reaped=process_reaped,
        streams_drained=streams_drained,
        process_group_quiescent=process_group_quiescent,
    )
