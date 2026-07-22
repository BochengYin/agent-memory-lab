from __future__ import annotations

import json
import sys

import pytest

from tools.feasibility_checks.container_execution_hook_init_only.claude_stream_json_session import (
    ClaudeStreamJsonProtocolError,
    ClaudeStreamJsonProcessSession,
)


def test_claude_stream_json_session_runs_two_sequential_turns_and_proves_lifecycle() -> None:
    child = r"""
import json
import select
import sys

session_id = "session-sequential"
for index, line in enumerate(sys.stdin, start=1):
    value = json.loads(line)
    assert value["type"] == "user"
    if index == 1 and select.select([sys.stdin], [], [], 0)[0]:
        raise SystemExit(72)
    prompt = value["message"]["content"][0]["text"]
    print(json.dumps({
        "type": "assistant",
        "session_id": session_id,
        "message": {"content": [{"type": "text", "text": prompt}]},
    }, sort_keys=True), flush=True)
    print(json.dumps({
        "type": "result",
        "session_id": session_id,
        "result": prompt,
        "turn_index": index,
    }, sort_keys=True), flush=True)
"""
    session = ClaudeStreamJsonProcessSession(
        arguments=(sys.executable, "-u", "-c", child),
        environment=None,
        output_limit_bytes=1024 * 1024,
        input_limit_bytes=4096,
    )

    result = session.run_two_turns(
        ("first prompt", "second prompt"),
        timeout_seconds=5.0,
    )

    assert result.session_id == "session-sequential"
    assert tuple(
        json.loads(turn.splitlines()[-1])["turn_index"]
        for turn in result.canonical_turn_outputs
    ) == (1, 2)
    assert tuple(
        json.loads(turn.splitlines()[-1])["result"]
        for turn in result.canonical_turn_outputs
    ) == ("first prompt", "second prompt")
    assert result.operations == (
        "process/start",
        "turn/completed:1",
        "turn/completed:2",
        "stdin/closed",
        "process/exited",
    )
    assert session.stop(1.0) == 0
    assert session.drain(1.0) is True
    assert session.output_evidence is not None
    assert session.output_evidence.lifecycle_proven is True
    assert session.output_evidence.stderr.observed_bytes == 0
    assert session.output_evidence.termination_requested is False


def test_claude_stream_json_protocol_failure_still_proves_process_cleanup() -> None:
    child = r"""
import json
import sys

for index, line in enumerate(sys.stdin, start=1):
    json.loads(line)
    print(json.dumps({
        "type": "result",
        "session_id": f"session-{index}",
        "result": "synthetic",
    }, sort_keys=True), flush=True)
"""
    session = ClaudeStreamJsonProcessSession(
        arguments=(sys.executable, "-u", "-c", child),
        environment=None,
        output_limit_bytes=1024 * 1024,
        input_limit_bytes=4096,
    )

    with pytest.raises(ClaudeStreamJsonProtocolError, match="identity changed"):
        session.run_two_turns(("first", "second"), timeout_seconds=5.0)

    assert session.stop(1.0) == 1
    assert session.drain(2.0) is True
    assert session.output_evidence is not None
    assert session.output_evidence.lifecycle_proven is True
    assert session.output_evidence.termination_requested is True
