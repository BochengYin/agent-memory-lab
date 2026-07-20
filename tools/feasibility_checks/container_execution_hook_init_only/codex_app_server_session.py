"""Bounded interactive Codex app-server session for the H2 long-lived strategy."""

from __future__ import annotations

import hashlib
import json
import math
import os
import selectors
import signal
import subprocess
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol

from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_MODEL_ID,
    CODEX_DECLARED_GATEWAY_MODEL_PROVIDER,
)
from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)

_READ_CHUNK_BYTES = 64 * 1024
_MAXIMUM_FRAME_BYTES = 1024 * 1024
_EXPECTED_CLI_VERSION = "0.144.1"
_EXPECTED_MODEL = CODEX_DECLARED_GATEWAY_MODEL_ID
_EXPECTED_MODEL_PROVIDER = CODEX_DECLARED_GATEWAY_MODEL_PROVIDER
_EXPECTED_CODEX_HOME = "/credential-store/.codex"
_EXPECTED_WORKING_DIRECTORY = "/workspace"
_EXPECTED_USER_AGENT = (
    "agent-memory-lab-h2/0.144.1 (Debian 12.0.0; aarch64) " "unknown (agent-memory-lab-h2; 1)"
)
_TURN_NOTIFICATION_METHODS = frozenset(
    {
        "thread/status/changed",
        "thread/tokenUsage/updated",
        "turn/started",
        "hook/started",
        "hook/completed",
        "turn/diff/updated",
        "turn/plan/updated",
        "item/started",
        "item/autoApprovalReview/started",
        "item/autoApprovalReview/completed",
        "item/completed",
        "item/agentMessage/delta",
        "item/plan/delta",
        "command/exec/outputDelta",
        "process/outputDelta",
        "process/exited",
        "item/commandExecution/outputDelta",
        "item/commandExecution/terminalInteraction",
        "item/fileChange/outputDelta",
        "item/fileChange/patchUpdated",
        "serverRequest/resolved",
        "item/mcpToolCall/progress",
        "item/reasoning/summaryTextDelta",
        "item/reasoning/summaryPartAdded",
        "item/reasoning/textDelta",
        "model/rerouted",
        "model/verification",
        "turn/moderationMetadata",
        "model/safetyBuffering/updated",
        "warning",
        "guardianWarning",
        "deprecationNotice",
        "configWarning",
    }
)
_TAIL_NOTIFICATION_METHODS = frozenset(
    {
        "thread/closed",
        "thread/status/changed",
        "thread/tokenUsage/updated",
        "warning",
        "guardianWarning",
        "deprecationNotice",
        "configWarning",
    }
)
_ITEM_TYPE_PROJECTION = {
    "agentMessage": "agent_message",
    "reasoning": "reasoning",
    "plan": "todo_list",
    "commandExecution": "command_execution",
    "fileChange": "file_change",
    "mcpToolCall": "mcp_tool_call",
    "dynamicToolCall": "tool_call",
    "webSearch": "web_search",
}
_IGNORED_ITEM_TYPES = frozenset(
    {
        "userMessage",
        "hookPrompt",
        "collabAgentToolCall",
        "subAgentActivity",
        "imageView",
        "sleep",
        "imageGeneration",
        "enteredReviewMode",
        "exitedReviewMode",
    }
)
_SUCCESSFUL_CLOSE_OPERATIONS = (
    "initialize",
    "initialized",
    "thread/start",
    "turn/start:1",
    "turn/completed:1",
    "turn/start:2",
    "turn/completed:2",
)


class CodexAppServerProtocolError(RuntimeError):
    """The pinned app-server protocol did not prove one two-turn session."""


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
class CodexAppServerTurnResult:
    """Two canonical exec-like turns derived from validated v2 protocol fields."""

    canonical_turn_outputs: tuple[str, str]
    thread_id: str
    turn_ids: tuple[str, str]
    operations: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            type(self.canonical_turn_outputs) is not tuple
            or len(self.canonical_turn_outputs) != 2
            or any(type(value) is not str or not value for value in self.canonical_turn_outputs)
            or type(self.thread_id) is not str
            or not self.thread_id
            or type(self.turn_ids) is not tuple
            or len(self.turn_ids) != 2
            or len(set(self.turn_ids)) != 2
            or any(type(value) is not str or not value for value in self.turn_ids)
            or self.operations != _SUCCESSFUL_CLOSE_OPERATIONS
        ):
            raise ValueError("Codex app-server turn result is invalid")


class CodexAppServerSessionPort(Protocol):
    @property
    def output_evidence(self) -> AgentProcessOutputEvidence | None: ...

    def run_two_turns(
        self,
        prompts: tuple[str, str],
        *,
        timeout_seconds: float,
    ) -> CodexAppServerTurnResult: ...

    def stop(self, timeout_seconds: float) -> int: ...

    def drain(self, timeout_seconds: float) -> bool: ...


PopenFactory = Callable[..., subprocess.Popen[bytes]]


class CodexAppServerProcessSession:
    """Own one interactive app-server process until the D44 close barrier stops it."""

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
            raise ValueError("Codex app-server arguments are invalid")
        if type(output_limit_bytes) is not int or output_limit_bytes <= 0:
            raise ValueError("output_limit_bytes must be positive")
        if type(input_limit_bytes) is not int or input_limit_bytes <= 0:
            raise ValueError("input_limit_bytes must be positive")
        if not callable(popen_factory) or not callable(monotonic_clock):
            raise TypeError("Codex app-server factories must be callable")
        self._clock = monotonic_clock
        self._output_limit_bytes = output_limit_bytes
        self._input_limit_bytes = input_limit_bytes
        self._stdout_capture = _StreamCapture()
        self._stderr_capture = _StreamCapture()
        self._stdout_pending = bytearray()
        self._stdout_lines: list[bytes] = []
        self._input_bytes_written = 0
        self._output_limit_exceeded = False
        self._stopped = False
        self._active_at_stop = False
        self._drained = False
        self._process_reaped = False
        self._process_group_quiescent = False
        self._output_evidence: AgentProcessOutputEvidence | None = None
        self._run_attempted = False
        self._run_completed = False
        self._thread_id: str | None = None
        self._turn_ids: list[str] = []
        self._pending_notifications: list[dict[str, object]] = []
        self._operations: list[str] = []
        self._last_completed_turn_id: str | None = None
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
            raise RuntimeError("Codex app-server pipes are unavailable")
        self._selector = selectors.DefaultSelector()
        for stream in (self._process.stdout, self._process.stderr):
            os.set_blocking(stream.fileno(), False)
            self._selector.register(stream.fileno(), selectors.EVENT_READ)

    @property
    def output_evidence(self) -> AgentProcessOutputEvidence | None:
        return self._output_evidence

    @property
    def process_started(self) -> bool:
        return True

    @property
    def process_active(self) -> bool:
        return self._process.poll() is None

    def run_two_turns(
        self,
        prompts: tuple[str, str],
        *,
        timeout_seconds: float,
    ) -> CodexAppServerTurnResult:
        if (
            self._run_attempted
            or type(prompts) is not tuple
            or len(prompts) != 2
            or any(type(prompt) is not str or not prompt for prompt in prompts)
        ):
            raise RuntimeError("Codex app-server two-turn run is unavailable")
        self._run_attempted = True
        deadline = self._deadline(timeout_seconds)
        self._send_request(
            1,
            "initialize",
            {
                "capabilities": {
                    "experimentalApi": False,
                    "optOutNotificationMethods": [
                        "account/updated",
                        "account/rateLimits/updated",
                        "app/list/updated",
                        "configWarning",
                        "remoteControl/status/changed",
                        "skills/changed",
                    ],
                },
                "clientInfo": {
                    "name": "agent-memory-lab-h2",
                    "title": "Agent Memory Lab H2",
                    "version": "1",
                },
            },
        )
        initialized = self._await_response(1, deadline=deadline)
        self._validate_initialize_result(initialized)
        self._operations.append("initialize")
        self._send_notification("initialized")
        self._operations.append("initialized")
        self._send_request(
            2,
            "thread/start",
            {
                "approvalPolicy": "never",
                "cwd": _EXPECTED_WORKING_DIRECTORY,
                "ephemeral": True,
                "model": _EXPECTED_MODEL,
                "sandbox": "workspace-write",
            },
        )
        thread_result = self._await_response(
            2,
            deadline=deadline,
            allowed_notifications=frozenset({"thread/started"}),
        )
        thread_id = self._validate_thread_start_result(thread_result)
        self._thread_id = thread_id
        self._require_thread_started_notification(deadline=deadline)
        self._operations.append("thread/start")

        canonical_turns: list[str] = []
        for index, prompt in enumerate(prompts, start=1):
            request_id = index + 2
            self._send_request(
                request_id,
                "turn/start",
                {
                    "effort": "high",
                    "input": [{"text": prompt, "type": "text"}],
                    "threadId": thread_id,
                },
            )
            response = self._await_response(
                request_id,
                deadline=deadline,
                allowed_notifications=(_TURN_NOTIFICATION_METHODS | {"turn/completed"}),
            )
            turn_id = self._validate_turn_start_result(response)
            if turn_id in self._turn_ids:
                raise CodexAppServerProtocolError("Codex app-server repeated a turn id")
            self._turn_ids.append(turn_id)
            self._operations.append(f"turn/start:{index}")
            canonical_turns.append(
                self._collect_completed_turn(
                    thread_id=thread_id,
                    turn_id=turn_id,
                    deadline=deadline,
                )
            )
            self._operations.append(f"turn/completed:{index}")
        self._run_completed = True
        return CodexAppServerTurnResult(
            canonical_turn_outputs=(canonical_turns[0], canonical_turns[1]),
            thread_id=thread_id,
            turn_ids=(self._turn_ids[0], self._turn_ids[1]),
            operations=tuple(self._operations),
        )

    def stop(self, timeout_seconds: float) -> int:
        self._deadline(timeout_seconds)
        if self._stopped:
            return 0
        self._stopped = True
        was_active = self._process.poll() is None
        self._active_at_stop = was_active
        with suppress(OSError):
            self._process.stdin.close()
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
        if not self._stopped or self._drained:
            return False
        tail_valid = True
        try:
            while self._selector.get_map():
                self._read_available(deadline=deadline, require_frame=False)
                tail_valid = self._consume_available_tail_lines() and tail_valid
            self._process.wait(timeout=self._remaining(deadline))
            self._process_reaped = True
            self._process_group_quiescent = self._wait_for_process_group(deadline)
            tail_valid = self._consume_available_tail_lines() and tail_valid
            tail_valid = self._validate_terminal_tail() and tail_valid
        except BaseException:
            tail_valid = False
        self._drained = not self._selector.get_map()
        self._output_evidence = self._build_output_evidence()
        lifecycle_proven = self._output_evidence.lifecycle_proven
        self._clear_raw_buffers()
        self._close_host_streams()
        return lifecycle_proven and tail_valid and self._active_at_stop

    def _send_request(
        self,
        request_id: int,
        method: str,
        params: dict[str, object],
    ) -> None:
        self._send({"id": request_id, "method": method, "params": params})

    def _send_notification(self, method: str) -> None:
        self._send({"method": method})

    def _send(self, value: dict[str, object]) -> None:
        if self._stopped:
            raise CodexAppServerProtocolError("Codex app-server is already stopped")
        payload = _canonical_json_line(value)
        self._input_bytes_written += len(payload)
        if self._input_bytes_written > self._input_limit_bytes:
            raise CodexAppServerProtocolError("Codex app-server input limit exceeded")
        try:
            self._process.stdin.write(payload)
            self._process.stdin.flush()
        except (BrokenPipeError, OSError):
            raise CodexAppServerProtocolError("Codex app-server input closed early") from None

    def _await_response(
        self,
        request_id: int,
        *,
        deadline: float,
        allowed_notifications: frozenset[str] = frozenset(),
    ) -> dict[str, object]:
        while True:
            frame = self._next_protocol_frame(deadline=deadline)
            if "id" in frame:
                if "method" in frame:
                    raise CodexAppServerProtocolError(
                        "Codex app-server requested an unsupported client action"
                    )
                if type(frame.get("id")) is not int or frame["id"] != request_id:
                    raise CodexAppServerProtocolError(
                        "Codex app-server returned an unexpected response id"
                    )
                if set(frame) != {"id", "result"} or type(frame["result"]) is not dict:
                    raise CodexAppServerProtocolError(
                        "Codex app-server response is not a successful result"
                    )
                return frame["result"]
            method = frame.get("method")
            if type(method) is not str or method not in allowed_notifications:
                raise CodexAppServerProtocolError(
                    "Codex app-server emitted an unexpected notification"
                )
            self._pending_notifications.append(frame)

    def _require_thread_started_notification(self, *, deadline: float) -> None:
        matches = [
            value
            for value in self._pending_notifications
            if value.get("method") == "thread/started"
        ]
        self._pending_notifications = [
            value
            for value in self._pending_notifications
            if value.get("method") != "thread/started"
        ]
        if not matches:
            frame = self._next_protocol_frame(deadline=deadline)
            matches = [frame]
        if len(matches) != 1:
            raise CodexAppServerProtocolError(
                "Codex app-server thread/started notification count changed"
            )
        frame = matches[0]
        if "id" in frame or frame.get("method") != "thread/started":
            raise CodexAppServerProtocolError("Codex app-server omitted thread/started")
        params = _required_object(frame, "params")
        thread = _required_object(params, "thread")
        if thread.get("id") != self._thread_id:
            raise CodexAppServerProtocolError(
                "Codex app-server thread notification identity changed"
            )
        if (
            thread.get("modelProvider") != _EXPECTED_MODEL_PROVIDER
            or thread.get("cliVersion") != _EXPECTED_CLI_VERSION
            or thread.get("cwd") != _EXPECTED_WORKING_DIRECTORY
            or thread.get("ephemeral") is not True
        ):
            raise CodexAppServerProtocolError(
                "Codex app-server thread notification contract changed"
            )

    def _collect_completed_turn(
        self,
        *,
        thread_id: str,
        turn_id: str,
        deadline: float,
    ) -> str:
        projected = [
            {"thread_id": thread_id, "type": "thread.started"},
        ]
        assistant_message_count = 0
        completed_item_ids: set[str] = set()
        completed = False
        while not completed:
            frame = (
                self._pending_notifications.pop(0)
                if self._pending_notifications
                else self._next_protocol_frame(deadline=deadline)
            )
            if "id" in frame:
                raise CodexAppServerProtocolError("Codex app-server emitted an extra response")
            method = frame.get("method")
            if type(method) is not str or method not in _TURN_NOTIFICATION_METHODS | {
                "turn/completed"
            }:
                raise CodexAppServerProtocolError(
                    "Codex app-server emitted an unexpected turn notification"
                )
            params = _required_object(frame, "params")
            if method == "turn/completed":
                if params.get("threadId") != thread_id or params.get("turnId") != turn_id:
                    raise CodexAppServerProtocolError(
                        "Codex app-server terminal turn identity changed"
                    )
            else:
                _require_matching_optional_identity(
                    params,
                    "threadId",
                    thread_id,
                    label="thread",
                )
                _require_matching_optional_identity(
                    params,
                    "turnId",
                    turn_id,
                    label="turn",
                )
            if method == "item/completed":
                completed_item = _required_object(params, "item")
                completed_item_id = completed_item.get("id")
                if (
                    type(completed_item_id) is not str
                    or not completed_item_id
                    or completed_item_id in completed_item_ids
                ):
                    raise CodexAppServerProtocolError(
                        "Codex app-server duplicated a completed item"
                    )
                completed_item_ids.add(completed_item_id)
                projected_item = _project_completed_item(
                    params,
                    thread_id=thread_id,
                    turn_id=turn_id,
                )
                if projected_item is not None:
                    if projected_item["item"]["type"] == "agent_message":
                        assistant_message_count += 1
                    projected.append(projected_item)
            elif method == "turn/started":
                started_turn = _required_object(params, "turn")
                if started_turn.get("id") != turn_id or started_turn.get("status") != "inProgress":
                    raise CodexAppServerProtocolError("Codex app-server turn identity changed")
            elif method == "turn/completed":
                if self._last_completed_turn_id == turn_id:
                    raise CodexAppServerProtocolError("Codex app-server duplicated turn completion")
                turn = _required_object(params, "turn")
                if (
                    turn.get("id") != turn_id
                    or turn.get("status") != "completed"
                    or turn.get("error") not in (None,)
                ):
                    raise CodexAppServerProtocolError(
                        "Codex app-server turn did not complete successfully"
                    )
                self._last_completed_turn_id = turn_id
                completed = True
        if assistant_message_count <= 0:
            raise CodexAppServerProtocolError(
                "Codex app-server turn has no completed assistant message"
            )
        projected.append({"type": "turn.completed"})
        return b"".join(_canonical_json_line(value) for value in projected).decode("utf-8")

    def _next_protocol_frame(self, *, deadline: float) -> dict[str, object]:
        while True:
            line = self._next_stdout_line(deadline=deadline)
            try:
                frame = json.loads(
                    line,
                    object_pairs_hook=_unique_object,
                    parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
                )
            except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
                raise CodexAppServerProtocolError(
                    "Codex app-server emitted invalid JSONL"
                ) from None
            if type(frame) is not dict:
                raise CodexAppServerProtocolError("Codex app-server frame must be an object")
            if "error" in frame or frame.get("method") == "error":
                raise CodexAppServerProtocolError("Codex app-server emitted an error frame")
            if not (("id" in frame) or type(frame.get("method")) is str):
                raise CodexAppServerProtocolError("Codex app-server emitted an unclassified frame")
            return frame

    def _next_stdout_line(self, *, deadline: float) -> str:
        while not self._stdout_lines:
            if not self._selector.get_map() or self._process.poll() is not None:
                raise CodexAppServerProtocolError(
                    "Codex app-server output closed before protocol completion"
                )
            self._read_available(deadline=deadline, require_frame=True)
        line = self._stdout_lines.pop(0)
        if not line.endswith(b"\n") or len(line) > _MAXIMUM_FRAME_BYTES:
            raise CodexAppServerProtocolError("Codex app-server frame boundary is invalid")
        try:
            return line.decode("utf-8")
        except UnicodeDecodeError:
            raise CodexAppServerProtocolError("Codex app-server frame is not UTF-8") from None

    def _read_available(self, *, deadline: float, require_frame: bool) -> None:
        remaining = self._remaining(deadline)
        events = self._selector.select(remaining if require_frame else min(0.05, remaining))
        if not events:
            if require_frame:
                raise CodexAppServerProtocolError("Codex app-server protocol deadline expired")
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
            retained = len(self._stdout_capture.retained) + len(self._stderr_capture.retained)
            capture.observe(
                chunk,
                retain_bytes=max(0, self._output_limit_bytes - retained),
            )
            if (
                self._stdout_capture.observed_bytes + self._stderr_capture.observed_bytes
                > self._output_limit_bytes
            ):
                self._output_limit_exceeded = True
                raise CodexAppServerProtocolError("Codex app-server output limit exceeded")
            if capture is self._stdout_capture:
                self._stdout_pending.extend(chunk)
                while b"\n" in self._stdout_pending:
                    line, _newline, remainder = self._stdout_pending.partition(b"\n")
                    self._stdout_lines.append(bytes(line + b"\n"))
                    self._stdout_pending[:] = remainder
                if len(self._stdout_pending) > _MAXIMUM_FRAME_BYTES:
                    raise CodexAppServerProtocolError("Codex app-server frame limit exceeded")

    def _validate_initialize_result(self, result: dict[str, object]) -> None:
        required = {"codexHome", "platformFamily", "platformOs", "userAgent"}
        if (
            not required.issubset(result)
            or result.get("codexHome") != _EXPECTED_CODEX_HOME
            or result.get("platformFamily") != "unix"
            or result.get("platformOs") != "linux"
            or result.get("userAgent") != _EXPECTED_USER_AGENT
        ):
            raise CodexAppServerProtocolError("Codex app-server initialize identity changed")

    def _validate_thread_start_result(self, result: dict[str, object]) -> str:
        thread = _required_object(result, "thread")
        sandbox = _required_object(result, "sandbox")
        thread_status = _required_object(thread, "status")
        thread_id = thread.get("id")
        session_id = thread.get("sessionId")
        writable_roots = sandbox.get("writableRoots", [])
        if (
            type(thread_id) is not str
            or not _is_uuidv7(thread_id)
            or type(session_id) is not str
            or not _is_uuidv7(session_id)
            or result.get("approvalPolicy") != "never"
            or result.get("cwd") != _EXPECTED_WORKING_DIRECTORY
            or result.get("model") != _EXPECTED_MODEL
            or result.get("modelProvider") != _EXPECTED_MODEL_PROVIDER
            or result.get("approvalsReviewer") != "user"
            or sandbox.get("type") != "workspaceWrite"
            or "networkAccess" not in sandbox
            or sandbox["networkAccess"] is not False
            or writable_roots != []
            or thread.get("cliVersion") != _EXPECTED_CLI_VERSION
            or thread.get("cwd") != _EXPECTED_WORKING_DIRECTORY
            or thread.get("ephemeral") is not True
            or thread.get("modelProvider") != _EXPECTED_MODEL_PROVIDER
            or thread_status != {"type": "idle"}
        ):
            raise CodexAppServerProtocolError("Codex app-server thread/start identity changed")
        return thread_id

    @staticmethod
    def _validate_turn_start_result(result: dict[str, object]) -> str:
        turn = _required_object(result, "turn")
        turn_id = turn.get("id")
        if (
            type(turn_id) is not str
            or not _is_uuidv7(turn_id)
            or turn.get("items") != []
            or turn.get("status") != "inProgress"
            or turn.get("error") is not None
        ):
            raise CodexAppServerProtocolError("Codex app-server turn/start identity changed")
        return turn_id

    def _validate_terminal_tail(self) -> bool:
        if self._stdout_pending or self._stdout_lines or self._pending_notifications:
            return False
        stderr = bytes(self._stderr_capture.retained)
        return not stderr or all(
            _is_log_line(line)
            for line in stderr.decode("utf-8", errors="strict").splitlines()
            if line
        )

    def _consume_available_tail_lines(self) -> bool:
        valid = True
        while self._stdout_lines:
            line = self._stdout_lines.pop(0)
            try:
                frame = json.loads(
                    line.decode("utf-8"),
                    object_pairs_hook=_unique_object,
                    parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
                )
            except (UnicodeDecodeError, TypeError, ValueError, json.JSONDecodeError):
                valid = False
                continue
            if type(frame) is not dict or _is_structured_log(frame):
                valid = False
                continue
            if "id" in frame or frame.get("method") not in _TAIL_NOTIFICATION_METHODS:
                valid = False
                continue
            params = frame.get("params")
            if type(params) is not dict:
                valid = False
                continue
            thread_id = params.get("threadId")
            turn_id = params.get("turnId")
            if thread_id is not None and thread_id != self._thread_id:
                valid = False
            if turn_id is not None and turn_id not in self._turn_ids:
                valid = False
        return valid

    def _build_output_evidence(self) -> AgentProcessOutputEvidence:
        return AgentProcessOutputEvidence(
            output_limit_bytes=self._output_limit_bytes,
            stdout=self._stdout_capture.evidence(
                force_truncated=not self._drained or self._output_limit_exceeded
            ),
            stderr=self._stderr_capture.evidence(
                force_truncated=not self._drained or self._output_limit_exceeded
            ),
            output_limit_exceeded=self._output_limit_exceeded,
            termination_requested=self._stopped,
            process_reaped=self._process_reaped,
            streams_drained=self._drained,
            process_group_quiescent=self._process_group_quiescent,
        )

    def _clear_raw_buffers(self) -> None:
        self._stdout_capture.clear()
        self._stderr_capture.clear()
        self._stdout_pending[:] = b"\x00" * len(self._stdout_pending)
        self._stdout_pending.clear()
        self._stdout_lines.clear()
        self._pending_notifications.clear()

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
            raise ValueError("Codex app-server timeout must be positive")
        return self._clock() + timeout_seconds

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise CodexAppServerProtocolError("Codex app-server protocol deadline expired")
        return remaining


def _project_completed_item(
    params: dict[str, object],
    *,
    thread_id: str,
    turn_id: str,
) -> dict[str, object] | None:
    if params.get("threadId") != thread_id or params.get("turnId") != turn_id:
        raise CodexAppServerProtocolError("Codex app-server completed item identity changed")
    item = _required_object(params, "item")
    item_type = item.get("type")
    item_id = item.get("id")
    if type(item_type) is not str or type(item_id) is not str or not item_id:
        raise CodexAppServerProtocolError("Codex app-server completed item is invalid")
    if item_type in _IGNORED_ITEM_TYPES:
        return None
    projected_type = _ITEM_TYPE_PROJECTION.get(item_type)
    if projected_type is None:
        raise CodexAppServerProtocolError("Codex app-server completed item type is unknown")
    projected: dict[str, object] = {"id": item_id, "type": projected_type}
    if item_type == "agentMessage":
        text = item.get("text")
        if type(text) is not str or not text:
            raise CodexAppServerProtocolError("Codex app-server assistant message is invalid")
        projected["text"] = text
    return {"item": projected, "type": "item.completed"}


def _required_object(
    value: dict[str, object],
    key: str,
) -> dict[str, object]:
    result = value.get(key)
    if type(result) is not dict:
        raise CodexAppServerProtocolError(f"Codex app-server {key} is invalid")
    return result


def _require_matching_optional_identity(
    value: dict[str, object],
    key: str,
    expected: str,
    *,
    label: str,
) -> None:
    observed = value.get(key)
    if observed is not None and observed != expected:
        raise CodexAppServerProtocolError(f"Codex app-server {label} identity changed")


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
        if type(key) is not str or key in result:
            raise ValueError("duplicate or invalid JSON key")
        result[key] = value
    return result


def _is_structured_log(value: dict[str, object]) -> bool:
    return (
        set(value) == {"fields", "level", "target", "timestamp"}
        and type(value.get("timestamp")) is str
        and bool(value["timestamp"])
        and value.get("level") in {"INFO", "WARN", "info", "warn"}
        and type(value.get("target")) is str
        and bool(value["target"])
        and type(value.get("fields")) is dict
    )


def _is_log_line(value: str) -> bool:
    try:
        parsed = json.loads(
            value,
            object_pairs_hook=_unique_object,
            parse_constant=lambda _constant: (_ for _ in ()).throw(ValueError()),
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    return type(parsed) is dict and _is_structured_log(parsed)


def _is_uuidv7(value: str) -> bool:
    try:
        parsed = uuid.UUID(value)
    except (AttributeError, ValueError):
        return False
    return parsed.version == 7 and str(parsed) == value.casefold()
