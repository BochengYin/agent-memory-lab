from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from textwrap import dedent

import pytest

from agent_memory_lab.implementations.agents.codex.agent import _parse_codex_turn
from tools.feasibility_checks.container_execution_hook_init_only.codex_app_server_session import (
    CodexAppServerProcessSession,
    CodexAppServerProtocolError,
)

_THREAD_ID = "019f6e37-a071-7643-9163-eac98bbfbf3d"
_TURN_IDS = (
    "019f6e37-a071-7643-9163-eac98bbfbf3e",
    "019f6e37-a071-7643-9163-eac98bbfbf3f",
)


def _fixture_source(variant: str) -> str:
    return dedent(f"""
        import json
        import sys

        VARIANT = {variant!r}
        THREAD_ID = {_THREAD_ID!r}
        TURN_IDS = {_TURN_IDS!r}

        def read_message():
            line = sys.stdin.buffer.readline()
            if not line:
                raise SystemExit(80)
            return json.loads(line)

        def serialized(value):
            return (
                json.dumps(
                    value,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
                + b"\\n"
            )

        def emit(value, *, fragmented=False):
            payload = serialized(value)
            if fragmented:
                split = max(1, len(payload) // 2)
                sys.stdout.buffer.write(payload[:split])
                sys.stdout.buffer.flush()
                sys.stdout.buffer.write(payload[split:])
            else:
                sys.stdout.buffer.write(payload)
            sys.stdout.buffer.flush()

        def emit_many(*values):
            sys.stdout.buffer.write(b"".join(serialized(value) for value in values))
            sys.stdout.buffer.flush()

        if VARIANT == "early_eof":
            raise SystemExit(0)

        initialize = read_message()
        assert initialize["id"] == 1
        assert initialize["method"] == "initialize"
        assert initialize["params"]["clientInfo"]["name"] == "agent-memory-lab-h2"
        opt_out = initialize["params"]["capabilities"]["optOutNotificationMethods"]
        assert "remoteControl/status/changed" in opt_out

        if VARIANT == "stdout_structured_log":
            emit(
                {{
                    "level": "ERROR",
                    "secret": "must-not-be-ignored",
                    "timestamp": "2026-07-17T00:00:00Z",
                }}
            )
        if VARIANT == "stderr_invalid_log":
            sys.stderr.buffer.write(
                serialized(
                    {{
                        "level": "WARN",
                        "timestamp": "2026-07-17T00:00:00Z",
                        "unexpected": "not-an-admitted-log-schema",
                    }}
                )
            )
            sys.stderr.buffer.flush()
        if VARIANT == "stderr_valid_log":
            sys.stderr.buffer.write(
                serialized(
                    {{
                        "fields": {{"message": "bounded fixture warning"}},
                        "level": "WARN",
                        "target": "agent_memory_lab_fixture",
                        "timestamp": "2026-07-17T00:00:00Z",
                    }}
                )
            )
            sys.stderr.buffer.flush()
        if VARIANT == "output_overflow":
            sys.stdout.buffer.write(b"x" * 4096)
            sys.stdout.buffer.flush()
            while sys.stdin.buffer.read(1):
                pass
            raise SystemExit(0)
        if VARIANT == "oversized_frame":
            sys.stdout.buffer.write(
                b'{{"method":"warning","params":{{"message":"'
                + b"x" * (1024 * 1024)
                + b'"}}}}\\n'
            )
            sys.stdout.buffer.flush()
            while sys.stdin.buffer.read(1):
                pass
            raise SystemExit(0)

        response_id = 1
        if VARIANT == "bool_response_id":
            response_id = True
        elif VARIANT == "float_response_id":
            response_id = 1.0
        emit(
            {{
                "id": response_id,
                "result": {{
                    "codexHome": "/credential-store/.codex",
                    "platformFamily": "unix",
                    "platformOs": "linux",
                    "userAgent": (
                        "drift/"
                        if VARIANT == "initialize_user_agent_drift"
                        else ""
                    )
                    + (
                        "agent-memory-lab-h2/0.144.1 "
                        "(Debian 12.0.0; aarch64) unknown "
                        "(agent-memory-lab-h2; 1)"
                    ),
                }},
            }},
            fragmented=True,
        )
        if VARIANT in ("bool_response_id", "float_response_id"):
            while sys.stdin.buffer.read(1):
                pass
            raise SystemExit(0)

        initialized = read_message()
        assert initialized["method"] == "initialized"
        thread_start = read_message()
        assert thread_start["id"] == 2
        assert thread_start["method"] == "thread/start"
        assert thread_start["params"] == {{
            "approvalPolicy": "never",
            "cwd": "/workspace",
            "ephemeral": True,
            "model": "gpt-5.6-sol",
            "sandbox": "workspace-write",
        }}

        thread = {{
            "cliVersion": "0.144.1",
            "cwd": "/workspace",
            "ephemeral": True,
            "id": THREAD_ID,
            "modelProvider": (
                "unexpected-provider"
                if VARIANT == "nested_thread_provider_mismatch"
                else "aml_local"
            ),
            "sessionId": THREAD_ID,
            "status": {{"type": "idle"}},
        }}
        notification_thread = dict(thread)
        if VARIANT == "thread_started_contract_mismatch":
            notification_thread["cwd"] = "/unexpected"
        emit_many(
            {{
                "id": 2,
                "result": {{
                    "approvalPolicy": "never",
                    "approvalsReviewer": "user",
                    "cwd": "/workspace",
                    "model": "gpt-5.6-sol",
                    "modelProvider": "aml_local",
                    "sandbox": {{
                        "networkAccess": False,
                        "type": "workspaceWrite",
                        "writableRoots": (
                            ["/workspace"]
                            if VARIANT == "unexpected_sandbox_contract"
                            else []
                        ),
                    }},
                    "thread": thread,
                }},
            }},
            {{
                "method": "thread/started",
                "params": {{"thread": notification_thread}},
            }},
        )

        for index, turn_id in enumerate(TURN_IDS, start=1):
            turn_start = read_message()
            assert turn_start["id"] == index + 2
            assert turn_start["method"] == "turn/start"
            assert turn_start["params"]["threadId"] == THREAD_ID
            assert turn_start["params"]["input"][0]["type"] == "text"

            turn_result = {{
                "id": turn_id,
                "items": (
                    [{{"id": "unattributed-item", "type": "userMessage"}}]
                    if VARIANT == "prepopulated_turn_items" and index == 1
                    else []
                ),
                "status": "inProgress",
            }}
            completed_item = {{
                "method": "item/completed",
                "params": {{
                    "completedAtMs": index,
                    "item": {{
                        "id": f"message-{{index}}",
                        "text": f"assistant-{{index}}",
                        "type": "agentMessage",
                    }},
                    "threadId": THREAD_ID,
                    "turnId": turn_id,
                }},
            }}
            if VARIANT == "pending_then_wrong_id" and index == 1:
                emit_many(
                    completed_item,
                    {{"id": 999, "result": {{"turn": turn_result}}}},
                )
                while sys.stdin.buffer.read(1):
                    pass
                raise SystemExit(0)

            delayed_turn_start_response = (
                VARIANT == "delayed_turn_start_response_with_valid_tail"
                and index == 2
            )
            if not delayed_turn_start_response:
                emit({{"id": index + 2, "result": {{"turn": turn_result}}}})
            if VARIANT == "turn_started_nested_identity_mismatch" and index == 1:
                emit(
                    {{
                        "method": "turn/started",
                        "params": {{
                            "threadId": THREAD_ID,
                            "turn": {{
                                "id": TURN_IDS[1],
                                "items": [],
                                "status": "inProgress",
                            }},
                        }},
                    }}
                )
            if VARIANT == "duplicate_completed_item" and index == 1:
                emit_many(completed_item, completed_item)
            else:
                emit(completed_item)
            completed_params = {{
                "threadId": THREAD_ID,
                "turn": {{
                    "error": None,
                    "id": turn_id,
                    "items": [],
                    "status": "completed",
                }},
                "turnId": turn_id,
            }}
            if VARIANT == "terminal_missing_thread_id" and index == 1:
                completed_params.pop("threadId")
            if VARIANT == "terminal_missing_turn_id" and index == 1:
                completed_params.pop("turnId")
            if VARIANT == "terminal_turn_id_mismatch" and index == 1:
                completed_params["turnId"] = TURN_IDS[1]
            terminal = {{"method": "turn/completed", "params": completed_params}}

            if index == 2 and VARIANT == "duplicate_terminal":
                emit_many(terminal, terminal)
            elif index == 2 and VARIANT == "late_completed_item":
                emit_many(terminal, completed_item)
            else:
                emit(terminal)

            if delayed_turn_start_response:
                emit_many(
                    {{
                        "method": "thread/status/changed",
                        "params": {{"threadId": THREAD_ID}},
                    }},
                    {{"id": index + 2, "result": {{"turn": turn_result}}}},
                )

        if VARIANT == "exit_after_success":
            raise SystemExit(0)
        while sys.stdin.buffer.read(1):
            pass
        """)


def _session(
    variant: str = "ok",
    *,
    output_limit_bytes: int = 256 * 1024,
) -> CodexAppServerProcessSession:
    return CodexAppServerProcessSession(
        arguments=(sys.executable, "-I", "-c", _fixture_source(variant)),
        environment=None,
        output_limit_bytes=output_limit_bytes,
        input_limit_bytes=64 * 1024,
    )


def _cleanup(session: CodexAppServerProcessSession) -> None:
    try:
        session.stop(1.0)
    finally:
        session.drain(2.0)


def test_real_process_drives_two_turns_and_stays_active_until_revoke() -> None:
    session = _session()
    result = session.run_two_turns(("first prompt", "second prompt"), timeout_seconds=2.0)

    assert result.thread_id == _THREAD_ID
    assert result.turn_ids == _TURN_IDS
    assert tuple(_parse_codex_turn(value).thread_id for value in result.canonical_turn_outputs) == (
        _THREAD_ID,
        _THREAD_ID,
    )
    assert session.process_active is True

    assert session.stop(1.0) == 1
    assert session.drain(2.0) is True
    assert session.process_active is False
    assert session.output_evidence is not None
    assert session.output_evidence.lifecycle_proven is True
    assert session.output_evidence.termination_requested is True


def test_close_drain_accepts_valid_tail_buffered_before_turn_start_response() -> None:
    session = _session("delayed_turn_start_response_with_valid_tail")
    result = session.run_two_turns(("first prompt", "second prompt"), timeout_seconds=2.0)

    assert result.turn_ids == _TURN_IDS
    assert session.stop(1.0) == 1
    assert session.drain(2.0) is True
    assert session.output_evidence is not None
    assert session.output_evidence.lifecycle_proven is True


def test_stop_group_kills_descendants_when_stdin_close_reaps_the_leader(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    child_pid_path = tmp_path / "child.pid"
    pending_child_pid_path = tmp_path / "child.pid.pending"
    original_killpg = os.killpg
    group_kill_calls: list[tuple[int, int]] = []
    started_processes: list[subprocess.Popen[bytes]] = []

    def record_group_kill(process_group_id: int, requested_signal: int) -> None:
        if requested_signal == signal.SIGKILL:
            group_kill_calls.append((process_group_id, requested_signal))
        original_killpg(process_group_id, requested_signal)

    monkeypatch.setattr(os, "killpg", record_group_kill)

    def popen_factory(*args, **kwargs):
        process = subprocess.Popen(*args, **kwargs)
        stdin = process.stdin
        assert stdin is not None
        started_processes.append(process)

        class ExitWaitingStdin:
            def close(self) -> None:
                if not stdin.closed:
                    stdin.close()
                    process.wait(timeout=1.0)

        process.stdin = ExitWaitingStdin()
        return process

    session = CodexAppServerProcessSession(
        arguments=(
            sys.executable,
            "-I",
            "-c",
            dedent(f"""
                import os
                import sys
                import time

                child_pid = os.fork()
                if child_pid == 0:
                    for descriptor in (0, 1, 2):
                        try:
                            os.close(descriptor)
                        except OSError:
                            pass
                    time.sleep(60)
                    raise SystemExit(0)

                with open(
                    {str(pending_child_pid_path)!r},
                    "w",
                    encoding="ascii",
                ) as stream:
                    stream.write(str(child_pid))
                os.replace(
                    {str(pending_child_pid_path)!r},
                    {str(child_pid_path)!r},
                )
                sys.stdin.buffer.read()
                raise SystemExit(0)
                """),
        ),
        environment=None,
        output_limit_bytes=1024,
        input_limit_bytes=1024,
        popen_factory=popen_factory,
    )

    deadline = time.monotonic() + 2.0
    while not child_pid_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert child_pid_path.exists()
    child_pid = int(child_pid_path.read_text(encoding="ascii"))
    leader_pid = started_processes[0].pid

    try:
        assert session.stop(1.0) == 1
        assert group_kill_calls == [(leader_pid, signal.SIGKILL)]
        assert session.process_active is False
        assert session.drain(1.0) is True
        assert session.output_evidence is not None
        assert session.output_evidence.lifecycle_proven is True
        assert session.output_evidence.process_group_quiescent is True
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
    finally:
        with suppress(PermissionError, ProcessLookupError):
            original_killpg(leader_pid, signal.SIGKILL)


def test_process_group_quiescence_retries_transient_permission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _session()
    now = [0.0]
    probe_count = 0

    def probe_process_group(_process_group_id: int, requested_signal: int) -> None:
        nonlocal probe_count
        assert requested_signal == 0
        probe_count += 1
        if probe_count == 1:
            raise PermissionError("process group state is temporarily inconclusive")
        raise ProcessLookupError("process group is absent")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_clock", lambda: now[0])
            patch.setattr(time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
            patch.setattr(os, "killpg", probe_process_group)

            assert session._wait_for_process_group(1.0) is True
    finally:
        _cleanup(session)

    assert probe_count == 2
    assert now == [0.01]


def test_process_group_quiescence_fails_closed_on_persistent_permission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _session()
    now = [0.0]
    probe_count = 0

    def reject_process_group_probe(
        _process_group_id: int,
        requested_signal: int,
    ) -> None:
        nonlocal probe_count
        assert requested_signal == 0
        probe_count += 1
        raise PermissionError("process group state remains inconclusive")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_clock", lambda: now[0])
            patch.setattr(time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
            patch.setattr(os, "killpg", reject_process_group_probe)

            assert session._wait_for_process_group(0.025) is False
    finally:
        _cleanup(session)

    assert probe_count == 4
    assert now == [0.025]


def test_stop_falls_back_to_exact_process_kill_when_active_group_kill_is_forbidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_killpg = os.killpg
    started_processes: list[subprocess.Popen[bytes]] = []
    exact_kill_calls: list[int] = []

    def reject_group_kill(process_group_id: int, requested_signal: int) -> None:
        if requested_signal == signal.SIGKILL:
            raise PermissionError("group signal forbidden")
        original_killpg(process_group_id, requested_signal)

    def popen_factory(*args, **kwargs):
        process = subprocess.Popen(*args, **kwargs)
        original_kill = process.kill

        def record_exact_kill() -> None:
            exact_kill_calls.append(process.pid)
            original_kill()

        process.kill = record_exact_kill
        started_processes.append(process)
        return process

    monkeypatch.setattr(os, "killpg", reject_group_kill)
    session = CodexAppServerProcessSession(
        arguments=(sys.executable, "-I", "-c", "import time; time.sleep(60)"),
        environment=None,
        output_limit_bytes=1024,
        input_limit_bytes=1024,
        popen_factory=popen_factory,
    )

    assert session.stop(1.0) == 1
    assert exact_kill_calls == [started_processes[0].pid]
    assert session.drain(1.0) is True
    assert session.process_active is False
    assert session.output_evidence is not None
    assert session.output_evidence.lifecycle_proven is True
    assert session.output_evidence.process_group_quiescent is True


@pytest.mark.parametrize("variant", ["bool_response_id", "float_response_id"])
def test_response_id_must_be_an_exact_integer(variant: str) -> None:
    session = _session(variant)
    try:
        with pytest.raises(CodexAppServerProtocolError, match="response id"):
            session.run_two_turns(("first", "second"), timeout_seconds=1.0)
    finally:
        _cleanup(session)


def test_initialize_user_agent_is_exact_for_the_pinned_image_and_client() -> None:
    session = _session("initialize_user_agent_drift")
    try:
        with pytest.raises(CodexAppServerProtocolError, match="initialize identity"):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)


def test_turn_completion_requires_outer_thread_identity() -> None:
    session = _session("terminal_missing_thread_id")
    try:
        with pytest.raises(CodexAppServerProtocolError, match="identity"):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)


def test_turn_completion_allows_redundant_outer_turn_id_to_be_absent() -> None:
    session = _session("terminal_missing_turn_id")
    try:
        result = session.run_two_turns(("first", "second"), timeout_seconds=2.0)
        assert result.turn_ids == _TURN_IDS
    finally:
        _cleanup(session)


def test_turn_completion_rejects_mismatched_outer_turn_id_when_present() -> None:
    session = _session("terminal_turn_id_mismatch")
    try:
        with pytest.raises(CodexAppServerProtocolError, match="identity"):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)


@pytest.mark.parametrize(
    ("variant", "match"),
    [
        ("nested_thread_provider_mismatch", "thread/start identity"),
        ("thread_started_contract_mismatch", "thread notification"),
        ("unexpected_sandbox_contract", "thread/start identity"),
        ("turn_started_nested_identity_mismatch", "turn identity"),
        ("prepopulated_turn_items", "turn/start identity"),
    ],
)
def test_nested_thread_turn_and_sandbox_identities_are_exact(
    variant: str,
    match: str,
) -> None:
    session = _session(variant)
    try:
        with pytest.raises(CodexAppServerProtocolError, match=match):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)


def test_duplicate_item_completion_is_not_a_second_protocol_event() -> None:
    session = _session("duplicate_completed_item")
    try:
        with pytest.raises(CodexAppServerProtocolError, match="duplicated|duplicate"):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)


@pytest.mark.parametrize(
    ("variant", "drain_succeeds"),
    [
        ("duplicate_terminal", False),
        ("late_completed_item", False),
        ("stderr_valid_log", True),
        ("stderr_invalid_log", True),
    ],
)
def test_close_drain_rejects_late_protocol_frames_and_discards_bounded_stderr(
    variant: str,
    drain_succeeds: bool,
) -> None:
    session = _session(variant)
    session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    assert session.stop(1.0) == 1
    assert session.drain(2.0) is drain_succeeds


def test_protocol_failure_clears_pending_raw_notifications_during_drain() -> None:
    session = _session("pending_then_wrong_id")
    with pytest.raises(CodexAppServerProtocolError, match="response id"):
        session.run_two_turns(("first", "second"), timeout_seconds=2.0)

    assert session.stop(1.0) == 1
    assert session.drain(2.0) is False
    assert session._pending_notifications == []


def test_protocol_error_still_allows_bounded_lifecycle_drain() -> None:
    session = _session("bool_response_id")
    with pytest.raises(CodexAppServerProtocolError, match="response id"):
        session.run_two_turns(("first", "second"), timeout_seconds=2.0)

    assert session.stop(1.0) == 1
    assert session.drain(2.0) is True
    assert session.output_evidence is not None
    assert session.output_evidence.lifecycle_proven is True


def test_stdout_structured_log_cannot_be_mistaken_for_protocol() -> None:
    session = _session("stdout_structured_log")
    try:
        with pytest.raises(CodexAppServerProtocolError, match="frame|notification|JSONL"):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)


def test_early_eof_fails_immediately_instead_of_consuming_the_strategy_deadline() -> None:
    session = _session("early_eof")
    started = time.monotonic()
    try:
        with pytest.raises(CodexAppServerProtocolError):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        elapsed = time.monotonic() - started
        _cleanup(session)

    assert elapsed < 0.5


def test_successful_protocol_that_exits_before_revoke_cannot_seal_lifecycle() -> None:
    session = _session("exit_after_success")
    session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    deadline = time.monotonic() + 1.0
    while session.process_active and time.monotonic() < deadline:
        time.sleep(0.01)

    assert session.process_active is False
    assert session.stop(1.0) == 0
    assert session.drain(2.0) is False


def test_output_overflow_fails_closed_and_still_drains_after_stop() -> None:
    session = _session("output_overflow", output_limit_bytes=1024)
    try:
        with pytest.raises(CodexAppServerProtocolError, match="output limit"):
            session.run_two_turns(("first", "second"), timeout_seconds=1.0)
    finally:
        _cleanup(session)

    assert session.output_evidence is not None
    assert session.output_evidence.output_limit_exceeded is True


def test_one_mebibyte_protocol_frame_limit_is_independent_from_total_output_limit() -> None:
    session = _session("oversized_frame", output_limit_bytes=2 * 1024 * 1024)
    try:
        with pytest.raises(CodexAppServerProtocolError, match="frame limit|frame boundary"):
            session.run_two_turns(("first", "second"), timeout_seconds=2.0)
    finally:
        _cleanup(session)
