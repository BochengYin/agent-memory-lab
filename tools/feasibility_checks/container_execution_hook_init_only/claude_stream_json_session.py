"""Bounded sequential Claude stream-json session for the H2 long-lived strategy."""

from __future__ import annotations

import hashlib
import json
import math
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol

from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)

_READ_CHUNK_BYTES = 64 * 1024
_MAXIMUM_FRAME_BYTES = 1024 * 1024
_SUCCESSFUL_OPERATIONS = (
    "process/start",
    "turn/completed:1",
    "turn/completed:2",
    "stdin/closed",
    "process/exited",
)


class ClaudeStreamJsonProtocolError(RuntimeError):
    """The pinned stream-json protocol did not prove one sequential two-turn run."""


@dataclass
class _StreamCapture:
    retained: bytearray = field(default_factory=bytearray)
    digest: object = field(default_factory=hashlib.sha256)
    observed_bytes: int = 0

    def observe(self, chunk: bytes, *, retain_bytes: int) -> None:
        self.observed_bytes += len(chunk)
        self.digest.update(chunk)  # type: ignore[attr-defined]
        if retain_bytes > 0:
            self.retained.extend(chunk[:retain_bytes])

    def evidence(self, *, force_truncated: bool) -> AgentProcessStreamCaptureEvidence:
        return AgentProcessStreamCaptureEvidence(
            observed_bytes=self.observed_bytes,
            captured_bytes=len(self.retained),
            observed_sha256=self.digest.hexdigest(),  # type: ignore[attr-defined]
            truncated=force_truncated or len(self.retained) != self.observed_bytes,
        )

    def clear(self) -> None:
        self.retained[:] = b"\x00" * len(self.retained)
        self.retained.clear()


@dataclass(frozen=True)
class ClaudeStreamJsonTurnResult:
    """Two complete stream-json turns from one sequential Claude process."""

    canonical_turn_outputs: tuple[str, str]
    session_id: str
    operations: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            type(self.canonical_turn_outputs) is not tuple
            or len(self.canonical_turn_outputs) != 2
            or any(type(value) is not str or not value for value in self.canonical_turn_outputs)
            or type(self.session_id) is not str
            or not self.session_id
            or self.operations != _SUCCESSFUL_OPERATIONS
        ):
            raise ValueError("Claude stream-json turn result is invalid")


class ClaudeStreamJsonSessionPort(Protocol):
    @property
    def output_evidence(self) -> AgentProcessOutputEvidence | None: ...

    def run_two_turns(
        self,
        prompts: tuple[str, str],
        *,
        timeout_seconds: float,
    ) -> ClaudeStreamJsonTurnResult: ...

    def stop(self, timeout_seconds: float) -> int: ...

    def drain(self, timeout_seconds: float) -> bool: ...


PopenFactory = Callable[..., subprocess.Popen[bytes]]


class ClaudeStreamJsonProcessSession:
    """Own one Claude process and admit the second prompt only after result one."""

    def __init__(
        self,
        *,
        arguments: tuple[str, ...],
        environment: dict[str, str] | None,
        output_limit_bytes: int,
        input_limit_bytes: int,
        popen_factory: PopenFactory = subprocess.Popen,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not arguments or any(type(value) is not str or not value for value in arguments):
            raise ValueError("Claude stream-json arguments are invalid")
        if type(output_limit_bytes) is not int or output_limit_bytes <= 0:
            raise ValueError("output_limit_bytes must be positive")
        if type(input_limit_bytes) is not int or input_limit_bytes <= 0:
            raise ValueError("input_limit_bytes must be positive")
        if not callable(popen_factory) or not callable(monotonic_clock):
            raise TypeError("Claude stream-json factories must be callable")
        self._clock = monotonic_clock
        self._output_limit_bytes = output_limit_bytes
        self._input_limit_bytes = input_limit_bytes
        self._stdout_capture = _StreamCapture()
        self._stderr_capture = _StreamCapture()
        self._stdout_pending = bytearray()
        self._stdout_lines: list[bytes] = []
        self._input_bytes_written = 0
        self._output_limit_exceeded = False
        self._run_attempted = False
        self._stdin_closed = False
        self._stopped = False
        self._termination_requested = False
        self._drain_requested = False
        self._streams_drained = False
        self._process_reaped = False
        self._process_group_quiescent = False
        self._returncode: int | None = None
        self._output_evidence: AgentProcessOutputEvidence | None = None
        self._session_id: str | None = None
        self._operations = ["process/start"]
        self._process = popen_factory(
            arguments,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            start_new_session=True,
            env=environment,
        )
        if (
            self._process.stdin is None
            or self._process.stdout is None
            or self._process.stderr is None
        ):
            raise RuntimeError("Claude stream-json pipes are unavailable")
        self._selector = selectors.DefaultSelector()
        for stream in (self._process.stdout, self._process.stderr):
            os.set_blocking(stream.fileno(), False)
            self._selector.register(stream.fileno(), selectors.EVENT_READ)

    @property
    def output_evidence(self) -> AgentProcessOutputEvidence | None:
        return self._output_evidence

    def run_two_turns(
        self,
        prompts: tuple[str, str],
        *,
        timeout_seconds: float,
    ) -> ClaudeStreamJsonTurnResult:
        if (
            self._run_attempted
            or type(prompts) is not tuple
            or len(prompts) != 2
            or any(type(prompt) is not str or not prompt for prompt in prompts)
        ):
            raise RuntimeError("Claude stream-json two-turn run is unavailable")
        self._run_attempted = True
        deadline = self._deadline(timeout_seconds)
        turns: list[str] = []
        for index, prompt in enumerate(prompts, start=1):
            self._send_prompt(prompt)
            turns.append(self._collect_turn(deadline=deadline))
            self._operations.append(f"turn/completed:{index}")
        self._close_stdin()
        self._operations.append("stdin/closed")
        self._drain_until_exit(deadline=deadline)
        self._operations.append("process/exited")
        if (
            self._returncode != 0
            or self._stderr_capture.observed_bytes != 0
            or self._stdout_pending
            or self._stdout_lines
            or not self._process_group_quiescent
            or self._session_id is None
        ):
            raise ClaudeStreamJsonProtocolError(
                "Claude stream-json process did not close cleanly"
            )
        return ClaudeStreamJsonTurnResult(
            canonical_turn_outputs=(turns[0], turns[1]),
            session_id=self._session_id,
            operations=tuple(self._operations),
        )

    def stop(self, timeout_seconds: float) -> int:
        self._deadline(timeout_seconds)
        if self._stopped:
            return 0
        self._stopped = True
        was_active = self._process.poll() is None
        self._termination_requested = was_active
        self._close_stdin()
        if was_active:
            try:
                os.killpg(self._process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                if self._process.poll() is None:
                    self._process.kill()
        return int(was_active)

    def drain(self, timeout_seconds: float) -> bool:
        deadline = self._deadline(timeout_seconds)
        if not self._stopped or self._drain_requested:
            return False
        self._drain_requested = True
        try:
            if not self._streams_drained or not self._process_reaped:
                self._drain_until_exit(deadline=deadline)
        except BaseException:
            pass
        self._output_evidence = self._build_output_evidence()
        proven = self._output_evidence.lifecycle_proven
        self._clear_raw_buffers()
        self._close_host_streams()
        return proven

    def _send_prompt(self, prompt: str) -> None:
        payload = _canonical_json_line(
            {
                "message": {
                    "content": [{"text": prompt, "type": "text"}],
                    "role": "user",
                },
                "type": "user",
            }
        )
        self._input_bytes_written += len(payload)
        if self._input_bytes_written > self._input_limit_bytes:
            raise ClaudeStreamJsonProtocolError(
                "Claude stream-json input limit exceeded"
            )
        try:
            self._process.stdin.write(payload)
            self._process.stdin.flush()
        except (BrokenPipeError, OSError):
            raise ClaudeStreamJsonProtocolError(
                "Claude stream-json input closed early"
            ) from None

    def _collect_turn(self, *, deadline: float) -> str:
        content = bytearray()
        result_observed = False
        while not result_observed:
            line = self._next_stdout_line(deadline=deadline)
            content.extend(line)
            try:
                event = json.loads(
                    line,
                    object_pairs_hook=_unique_object,
                    parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
                )
            except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
                raise ClaudeStreamJsonProtocolError(
                    "Claude stream-json emitted invalid JSONL"
                ) from None
            if type(event) is not dict or type(event.get("type")) is not str:
                raise ClaudeStreamJsonProtocolError(
                    "Claude stream-json event shape changed"
                )
            session_id = event.get("session_id")
            if session_id is not None:
                if type(session_id) is not str or not session_id:
                    raise ClaudeStreamJsonProtocolError(
                        "Claude stream-json session identity is invalid"
                    )
                if self._session_id is None:
                    self._session_id = session_id
                elif session_id != self._session_id:
                    raise ClaudeStreamJsonProtocolError(
                        "Claude stream-json session identity changed"
                    )
            result_observed = event["type"] == "result"
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError:
            raise ClaudeStreamJsonProtocolError(
                "Claude stream-json turn is not UTF-8"
            ) from None

    def _next_stdout_line(self, *, deadline: float) -> bytes:
        while not self._stdout_lines:
            if not self._selector.get_map() or self._process.poll() is not None:
                raise ClaudeStreamJsonProtocolError(
                    "Claude stream-json output closed before turn completion"
                )
            self._read_available(deadline=deadline, require_frame=True)
        line = self._stdout_lines.pop(0)
        if not line.endswith(b"\n") or len(line) > _MAXIMUM_FRAME_BYTES:
            raise ClaudeStreamJsonProtocolError(
                "Claude stream-json frame boundary is invalid"
            )
        return line

    def _read_available(self, *, deadline: float, require_frame: bool) -> None:
        remaining = self._remaining(deadline)
        events = self._selector.select(
            remaining if require_frame else min(0.05, remaining)
        )
        if not events:
            if require_frame:
                raise ClaudeStreamJsonProtocolError(
                    "Claude stream-json protocol deadline expired"
                )
            return
        for key, _mask in events:
            chunk = os.read(key.fd, _READ_CHUNK_BYTES)
            capture = (
                self._stdout_capture
                if key.fd == self._process.stdout.fileno()
                else self._stderr_capture
            )
            if not chunk:
                self._selector.unregister(key.fd)
                continue
            retained = len(self._stdout_capture.retained) + len(
                self._stderr_capture.retained
            )
            capture.observe(
                chunk,
                retain_bytes=max(0, self._output_limit_bytes - retained),
            )
            if (
                self._stdout_capture.observed_bytes
                + self._stderr_capture.observed_bytes
                > self._output_limit_bytes
            ):
                self._output_limit_exceeded = True
                raise ClaudeStreamJsonProtocolError(
                    "Claude stream-json output limit exceeded"
                )
            if capture is self._stdout_capture:
                self._stdout_pending.extend(chunk)
                while b"\n" in self._stdout_pending:
                    line, _newline, remainder = self._stdout_pending.partition(b"\n")
                    self._stdout_lines.append(bytes(line + b"\n"))
                    self._stdout_pending[:] = remainder
                if len(self._stdout_pending) > _MAXIMUM_FRAME_BYTES:
                    raise ClaudeStreamJsonProtocolError(
                        "Claude stream-json frame limit exceeded"
                    )

    def _drain_until_exit(self, *, deadline: float) -> None:
        while self._selector.get_map():
            self._read_available(deadline=deadline, require_frame=False)
        self._process.wait(timeout=self._remaining(deadline))
        self._returncode = self._process.returncode
        self._process_reaped = True
        self._streams_drained = not self._selector.get_map()
        self._process_group_quiescent = self._wait_for_process_group(deadline)

    def _close_stdin(self) -> None:
        if self._stdin_closed:
            return
        self._stdin_closed = True
        with suppress(OSError):
            self._process.stdin.close()

    def _build_output_evidence(self) -> AgentProcessOutputEvidence:
        return AgentProcessOutputEvidence(
            output_limit_bytes=self._output_limit_bytes,
            stdout=self._stdout_capture.evidence(
                force_truncated=not self._streams_drained
                or self._output_limit_exceeded
            ),
            stderr=self._stderr_capture.evidence(
                force_truncated=not self._streams_drained
                or self._output_limit_exceeded
            ),
            output_limit_exceeded=self._output_limit_exceeded,
            termination_requested=self._termination_requested,
            process_reaped=self._process_reaped,
            streams_drained=self._streams_drained,
            process_group_quiescent=self._process_group_quiescent,
        )

    def _clear_raw_buffers(self) -> None:
        self._stdout_capture.clear()
        self._stderr_capture.clear()
        self._stdout_pending[:] = b"\x00" * len(self._stdout_pending)
        self._stdout_pending.clear()
        for line in self._stdout_lines:
            mutable = bytearray(line)
            mutable[:] = b"\x00" * len(mutable)
        self._stdout_lines.clear()

    def _close_host_streams(self) -> None:
        self._selector.close()
        for stream in (
            self._process.stdin,
            self._process.stdout,
            self._process.stderr,
        ):
            with suppress(OSError):
                stream.close()

    def _wait_for_process_group(self, deadline: float) -> bool:
        while True:
            try:
                os.killpg(self._process.pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                pass
            if self._clock() >= deadline:
                return False
            time.sleep(min(0.01, self._remaining(deadline)))

    def _deadline(self, timeout_seconds: float) -> float:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("Claude stream-json timeout must be positive")
        return self._clock() + float(timeout_seconds)

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - self._clock()
        if not math.isfinite(remaining) or remaining <= 0:
            raise ClaudeStreamJsonProtocolError(
                "Claude stream-json deadline expired"
            )
        return remaining


def _canonical_json_line(value: dict[str, object]) -> bytes:
    return (
        json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result
