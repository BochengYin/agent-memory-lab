from __future__ import annotations

import json

from agent_memory_lab.execution.agent_session_trace import (
    AgentSessionEventKind,
    AgentSessionJsonlProjector,
    AgentSessionProtocol,
)


def _line(value: object) -> bytes:
    return (json.dumps(value, separators=(",", ":")) + "\n").encode()


def test_claude_session_stream_is_projected_without_retaining_payloads() -> None:
    canary = "PRIVATE_PROVIDER_TEXT_MUST_NOT_CROSS"
    observed: list[tuple[int, AgentSessionEventKind]] = []
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CLAUDE_STREAM_JSON,
        observer=lambda event: observed.append((event.sequence_number, event.kind)),
    )

    payload = b"".join(
        (
            _line({"type": "system", "subtype": "init", "session_id": canary}),
            _line(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "text", "text": canary},
                            {"type": "tool_use", "id": canary, "input": canary},
                        ]
                    },
                }
            ),
            _line(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {"type": "tool_result", "tool_use_id": canary, "content": canary}
                        ]
                    },
                }
            ),
            _line({"type": "result", "result": canary}),
        )
    )
    midpoint = len(payload) // 2
    projector.observe_stdout_chunk(payload[:midpoint])
    projector.observe_stdout_chunk(payload[midpoint:])
    projector.finish()

    assert observed == [
        (1, AgentSessionEventKind.SESSION_INITIALIZED),
        (2, AgentSessionEventKind.ASSISTANT_MESSAGE_OBSERVED),
        (3, AgentSessionEventKind.TOOL_USE_OBSERVED),
        (4, AgentSessionEventKind.TOOL_RESULT_OBSERVED),
        (5, AgentSessionEventKind.RESULT_OBSERVED),
    ]
    assert canary not in repr(observed)
    assert projector.buffered_byte_count == 0


def test_claude_result_subtype_is_projected_without_retaining_payloads() -> None:
    canary = "PRIVATE_RESULT_DETAIL_MUST_NOT_CROSS"
    observed: list[AgentSessionEventKind] = []
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CLAUDE_STREAM_JSON,
        observer=lambda event: observed.append(event.kind),
    )

    projector.observe_stdout_chunk(
        b"".join(
            (
                _line(
                    {
                        "type": "result",
                        "subtype": "success",
                        "result": canary,
                    }
                ),
                _line(
                    {
                        "type": "result",
                        "subtype": "error_max_turns",
                        "result": canary,
                    }
                ),
                _line(
                    {
                        "type": "result",
                        "subtype": "error_during_execution",
                        "result": canary,
                    }
                ),
            )
        )
    )
    projector.finish()

    assert observed == [
        AgentSessionEventKind.RESULT_SUCCESS_OBSERVED,
        AgentSessionEventKind.RESULT_MAX_TURNS_OBSERVED,
        AgentSessionEventKind.RESULT_EXECUTION_ERROR_OBSERVED,
    ]
    assert canary not in repr(observed)


def test_codex_session_stream_projects_lifecycle_without_item_identity() -> None:
    canary = "PRIVATE_COMMAND_AND_ITEM_ID_MUST_NOT_CROSS"
    observed: list[AgentSessionEventKind] = []
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CODEX_JSONL,
        observer=lambda event: observed.append(event.kind),
    )

    projector.observe_stdout_chunk(
        b"".join(
            (
                _line({"type": "thread.started", "thread_id": canary}),
                _line({"type": "turn.started"}),
                _line(
                    {
                        "type": "item.started",
                        "item": {"type": "command_execution", "id": canary, "command": canary},
                    }
                ),
                _line(
                    {
                        "type": "item.updated",
                        "item": {"type": "reasoning", "id": canary, "text": canary},
                    }
                ),
                _line(
                    {
                        "type": "item.completed",
                        "item": {"type": "command_execution", "id": canary, "output": canary},
                    }
                ),
                _line({"type": "hook_response", "raw_hook_output": canary}),
                _line({"type": "turn.completed", "usage": {"private": canary}}),
            )
        )
    )
    projector.finish()

    assert observed == [
        AgentSessionEventKind.SESSION_INITIALIZED,
        AgentSessionEventKind.TURN_STARTED,
        AgentSessionEventKind.TOOL_ITEM_STARTED,
        AgentSessionEventKind.REASONING_ACTIVITY_OBSERVED,
        AgentSessionEventKind.TOOL_ITEM_COMPLETED,
        AgentSessionEventKind.HOOK_RESPONSE_OBSERVED,
        AgentSessionEventKind.TURN_COMPLETED,
    ]
    assert canary not in repr(observed)


def test_codex_exact_v0144_collab_tool_call_projects_as_tool_lifecycle() -> None:
    canary = "PRIVATE_COLLAB_PAYLOAD_MUST_NOT_CROSS"
    observed: list[AgentSessionEventKind] = []
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CODEX_JSONL,
        observer=lambda event: observed.append(event.kind),
    )

    projector.observe_stdout_chunk(
        b"".join(
            _line(
                {
                    "type": lifecycle_event,
                    "item": {
                        "type": "collab_tool_call",
                        "id": canary,
                        "prompt": canary,
                    },
                }
            )
            for lifecycle_event in ("item.started", "item.updated", "item.completed")
        )
    )
    projector.finish()

    assert observed == [
        AgentSessionEventKind.TOOL_ITEM_STARTED,
        AgentSessionEventKind.TOOL_ITEM_UPDATED,
        AgentSessionEventKind.TOOL_ITEM_COMPLETED,
    ]
    assert canary not in repr(observed)


def test_invalid_and_oversized_lines_are_payload_free_observations() -> None:
    observed: list[AgentSessionEventKind] = []
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CODEX_JSONL,
        observer=lambda event: observed.append(event.kind),
        maximum_line_bytes=32,
    )

    projector.observe_stdout_chunk(b"not-json\n")
    projector.observe_stdout_chunk(b'x' * 100 + b"\n")
    projector.finish()

    assert observed == [
        AgentSessionEventKind.MALFORMED_EVENT_OBSERVED,
        AgentSessionEventKind.OVERSIZED_EVENT_OBSERVED,
    ]
    assert projector.buffered_byte_count == 0
