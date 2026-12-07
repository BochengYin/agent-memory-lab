"""Payload-free projections of provider session JSONL output.

Raw stdout bytes are consumed transiently and reduced to an allowlisted event kind.
No prompt, response text, tool identity, command, path, session id, or item id is
retained by this module.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum


class AgentSessionProtocol(str, Enum):
    CLAUDE_STREAM_JSON = "claude_stream_json"
    CODEX_JSONL = "codex_jsonl"


class AgentSessionEventKind(str, Enum):
    SESSION_INITIALIZED = "session_initialized"
    ASSISTANT_MESSAGE_OBSERVED = "assistant_message_observed"
    TURN_STARTED = "turn_started"
    TURN_COMPLETED = "turn_completed"
    TURN_FAILED = "turn_failed"
    TOOL_USE_OBSERVED = "tool_use_observed"
    TOOL_RESULT_OBSERVED = "tool_result_observed"
    TOOL_ITEM_STARTED = "tool_item_started"
    TOOL_ITEM_UPDATED = "tool_item_updated"
    TOOL_ITEM_COMPLETED = "tool_item_completed"
    REASONING_ACTIVITY_OBSERVED = "reasoning_activity_observed"
    HOOK_RESPONSE_OBSERVED = "hook_response_observed"
    RESULT_OBSERVED = "result_observed"
    RESULT_SUCCESS_OBSERVED = "result_success_observed"
    RESULT_MAX_TURNS_OBSERVED = "result_max_turns_observed"
    RESULT_EXECUTION_ERROR_OBSERVED = "result_execution_error_observed"
    RESULT_BUDGET_EXCEEDED_OBSERVED = "result_budget_exceeded_observed"
    RESULT_STRUCTURED_OUTPUT_ERROR_OBSERVED = (
        "result_structured_output_error_observed"
    )
    RESULT_OTHER_ERROR_OBSERVED = "result_other_error_observed"
    UNRECOGNIZED_EVENT_OBSERVED = "unrecognized_event_observed"
    MALFORMED_EVENT_OBSERVED = "malformed_event_observed"
    OVERSIZED_EVENT_OBSERVED = "oversized_event_observed"


@dataclass(frozen=True)
class AgentSessionEventProjection:
    sequence_number: int
    kind: AgentSessionEventKind

    def __post_init__(self) -> None:
        if type(self.sequence_number) is not int or self.sequence_number <= 0:
            raise ValueError("sequence_number must be a positive int")
        if type(self.kind) is not AgentSessionEventKind:
            raise ValueError("kind must be an AgentSessionEventKind")


_CODEX_TOOL_ITEM_TYPES = frozenset(
    {
        "collab_tool_call",
        "command_execution",
        "file_change",
        "mcp_tool_call",
        "tool_call",
    }
)
_CODEX_ITEM_EVENTS = {
    "item.started": AgentSessionEventKind.TOOL_ITEM_STARTED,
    "item.updated": AgentSessionEventKind.TOOL_ITEM_UPDATED,
    "item.completed": AgentSessionEventKind.TOOL_ITEM_COMPLETED,
}


class AgentSessionJsonlProjector:
    """Project serial stdout JSONL streams to phase-wide payload-free events."""

    def __init__(
        self,
        *,
        protocol: AgentSessionProtocol,
        observer: Callable[[AgentSessionEventProjection], None],
        maximum_line_bytes: int = 1024 * 1024,
    ) -> None:
        if type(protocol) is not AgentSessionProtocol:
            raise ValueError("protocol must be an AgentSessionProtocol")
        if not callable(observer):
            raise ValueError("observer must be callable")
        if type(maximum_line_bytes) is not int or maximum_line_bytes <= 0:
            raise ValueError("maximum_line_bytes must be a positive int")
        self._protocol = protocol
        self._observer = observer
        self._maximum_line_bytes = maximum_line_bytes
        self._buffer = bytearray()
        self._discarding_oversized_line = False
        self._next_sequence_number = 1
        self._finished = False

    @property
    def buffered_byte_count(self) -> int:
        return len(self._buffer)

    def observe_stdout_chunk(self, chunk: bytes) -> None:
        if self._finished:
            raise RuntimeError("session projector is already finished")
        if type(chunk) is not bytes or not chunk:
            raise ValueError("chunk must be non-empty immutable bytes")
        cursor = 0
        while cursor < len(chunk):
            newline = chunk.find(b"\n", cursor)
            end = len(chunk) if newline < 0 else newline
            segment = chunk[cursor:end]
            if self._discarding_oversized_line:
                if newline < 0:
                    return
                self._discarding_oversized_line = False
            elif len(self._buffer) + len(segment) > self._maximum_line_bytes:
                self._buffer.clear()
                self._emit(AgentSessionEventKind.OVERSIZED_EVENT_OBSERVED)
                self._discarding_oversized_line = newline < 0
            else:
                self._buffer.extend(segment)
                if newline >= 0:
                    self._project_buffered_line()
            if newline < 0:
                return
            cursor = newline + 1

    def finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._flush_stream_boundary()

    def finish_stream(self) -> None:
        """Flush one process stream without sealing the phase event sequence."""
        if self._finished:
            raise RuntimeError("session projector is already finished")
        self._flush_stream_boundary()

    def _flush_stream_boundary(self) -> None:
        if not self._discarding_oversized_line and self._buffer:
            self._project_buffered_line()
        self._buffer.clear()
        self._discarding_oversized_line = False

    def _project_buffered_line(self) -> None:
        raw = bytes(self._buffer).rstrip(b"\r")
        self._buffer.clear()
        if not raw:
            return
        try:
            value = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, ValueError, json.JSONDecodeError):
            self._emit(AgentSessionEventKind.MALFORMED_EVENT_OBSERVED)
            return
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            self._emit(AgentSessionEventKind.MALFORMED_EVENT_OBSERVED)
            return
        if self._protocol is AgentSessionProtocol.CLAUDE_STREAM_JSON:
            kinds = _project_claude_event(value)
        else:
            kinds = _project_codex_event(value)
        for kind in kinds:
            self._emit(kind)

    def _emit(self, kind: AgentSessionEventKind) -> None:
        event = AgentSessionEventProjection(
            sequence_number=self._next_sequence_number,
            kind=kind,
        )
        self._next_sequence_number += 1
        self._observer(event)


def _project_claude_event(value: dict[str, object]) -> tuple[AgentSessionEventKind, ...]:
    event_type = value["type"]
    if event_type == "system" and value.get("subtype") == "init":
        return (AgentSessionEventKind.SESSION_INITIALIZED,)
    if event_type == "assistant":
        kinds = [AgentSessionEventKind.ASSISTANT_MESSAGE_OBSERVED]
        message = value.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, list):
                kinds.extend(
                    AgentSessionEventKind.TOOL_USE_OBSERVED
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "tool_use"
                )
        return tuple(kinds)
    if event_type == "user":
        message = value.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        results = (
            sum(
                1
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool_result"
            )
            if isinstance(content, list)
            else 0
        )
        if results:
            return (AgentSessionEventKind.TOOL_RESULT_OBSERVED,) * results
    if event_type == "hook_response":
        return (AgentSessionEventKind.HOOK_RESPONSE_OBSERVED,)
    if event_type == "result":
        subtype = value.get("subtype")
        if subtype == "success":
            return (AgentSessionEventKind.RESULT_SUCCESS_OBSERVED,)
        if subtype == "error_max_turns":
            return (AgentSessionEventKind.RESULT_MAX_TURNS_OBSERVED,)
        if subtype == "error_during_execution":
            return (AgentSessionEventKind.RESULT_EXECUTION_ERROR_OBSERVED,)
        if subtype == "error_max_budget_usd":
            return (AgentSessionEventKind.RESULT_BUDGET_EXCEEDED_OBSERVED,)
        if subtype == "error_max_structured_output_retries":
            return (AgentSessionEventKind.RESULT_STRUCTURED_OUTPUT_ERROR_OBSERVED,)
        if isinstance(subtype, str) and subtype.startswith("error_"):
            return (AgentSessionEventKind.RESULT_OTHER_ERROR_OBSERVED,)
        return (AgentSessionEventKind.RESULT_OBSERVED,)
    return (AgentSessionEventKind.UNRECOGNIZED_EVENT_OBSERVED,)


def _project_codex_event(value: dict[str, object]) -> tuple[AgentSessionEventKind, ...]:
    event_type = value["type"]
    if event_type == "thread.started":
        return (AgentSessionEventKind.SESSION_INITIALIZED,)
    if event_type == "hook_response":
        return (AgentSessionEventKind.HOOK_RESPONSE_OBSERVED,)
    if event_type == "turn.started":
        return (AgentSessionEventKind.TURN_STARTED,)
    if event_type == "turn.completed":
        return (AgentSessionEventKind.TURN_COMPLETED,)
    if event_type in {"turn.failed", "error"}:
        return (AgentSessionEventKind.TURN_FAILED,)
    if event_type in _CODEX_ITEM_EVENTS:
        item = value.get("item")
        if not isinstance(item, dict):
            return (AgentSessionEventKind.MALFORMED_EVENT_OBSERVED,)
        item_type = item.get("type")
        if item_type in _CODEX_TOOL_ITEM_TYPES:
            return (_CODEX_ITEM_EVENTS[event_type],)
        if item_type == "reasoning":
            return (AgentSessionEventKind.REASONING_ACTIVITY_OBSERVED,)
        if item_type == "agent_message":
            return (AgentSessionEventKind.ASSISTANT_MESSAGE_OBSERVED,)
        return (AgentSessionEventKind.UNRECOGNIZED_EVENT_OBSERVED,)
    return (AgentSessionEventKind.UNRECOGNIZED_EVENT_OBSERVED,)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")
