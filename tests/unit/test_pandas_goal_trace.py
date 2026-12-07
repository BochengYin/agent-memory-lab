from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.pandas_goal_trace import (
    GoalTraceAgent,
    GoalTraceRecorder,
    _TraceTransport,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.execution_environment import AgentProcessDeadlineExceeded
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentProcessRequest,
    AgentProcessResult,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter


def event(kind="command_execution", **fields):
    return {"type": "item.completed", "item": {"id": "provider-item-identity",
            "type": kind, **fields}}


def output(*events):
    return "".join(json.dumps(value) + "\n" for value in events)


def recorder(tmp_path: Path, **kwargs):
    value = GoalTraceRecorder(tmp_path / "private-tools", **kwargs)
    value.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    value.begin_turn(1)
    return value


def test_records_only_public_tools_and_metadata_omits_text(tmp_path):
    sink = recorder(tmp_path)
    sink.observe_stdout(output(
        {"type": "thread.started", "thread_id": "PRIVATE_PROVIDER_ID"},
        event("reasoning", text="REASONING_CANARY"),
        event("agent_message", text="ASSISTANT_CANARY"),
        event(command="python -m pytest public/test_x.py", aggregated_output="2 passed",
              exit_code=0, status="completed", unknown="UNKNOWN_CANARY"),
        event("file_change", changes=[{"path": "pandas/core/x.py", "kind": "update",
                                      "diff": "DIFF_CANARY"}], status="completed"),
        {"type": "evaluator.result", "output": "PRIVATE_EVALUATOR_CANARY"},
    ))
    stored = next(sink.work_root.glob("*.json")).read_text()
    assert "python -m pytest public/test_x.py" in stored
    assert "2 passed" in stored
    assert "pandas/core/x.py" in stored
    for marker in ("PRIVATE_PROVIDER_ID", "REASONING_CANARY", "ASSISTANT_CANARY",
                   "UNKNOWN_CANARY", "DIFF_CANARY", "provider-item-identity",
                   "PRIVATE_EVALUATOR_CANARY"):
        assert marker not in stored
    assert len(sink.records) == 2
    metadata = json.dumps(sink.metadata())
    assert "python -m pytest" not in metadata
    assert "2 passed" not in metadata
    assert "pandas/core/x.py" not in metadata
    assert sink.metadata()["turns"][0]["records"][0]["exit_code"] == 0
    assert sink.metadata()["turns"][0]["sha256"]


@pytest.mark.parametrize("location", ["command", "aggregated_output", "unknown"])
def test_entire_entry_is_secret_checked_before_truncation_or_projection(tmp_path, location):
    sink = GoalTraceRecorder(tmp_path / "private-tools", max_field_bytes=4)
    guard = RejectingExactValueRunRecordSecretFilter(("a-secret-longer-than-the-limit",))
    sink.bind_secret_filter(guard)
    sink.begin_turn(1)
    fields = {"command": "echo ok", "aggregated_output": "ok", location:
              "safe-prefix a-secret-longer-than-the-limit"}
    sink.observe_stdout(output(event(**fields)))
    assert not sink.records
    assert sink.metadata()["turns"][0]["omissions"] == {"entry_rejected": 1}
    assert "a-secret" not in next(sink.work_root.glob("*.json")).read_text()


def test_json_escaped_secret_is_rejected(tmp_path):
    sink = GoalTraceRecorder(tmp_path / "private-tools")
    sink.bind_secret_filter(RejectingExactValueRunRecordSecretFilter(("SECRETVALUE",)))
    sink.begin_turn(1)
    sink.observe_stdout(output(event(command="SECRETVALUE")).replace("SECRET", "\\u0053ECRET"))
    assert sink.records == ()
    assert sink.metadata()["turns"][0]["omissions"] == {"entry_rejected": 1}


def test_filter_exception_message_is_never_saved(tmp_path):
    class Reject(RejectingExactValueRunRecordSecretFilter):
        def reject_bytes(self, content):
            if b"echo" in content:
                raise RuntimeError("SECRET_IN_FILTER_ERROR")
            return super().reject_bytes(content)
    sink = GoalTraceRecorder(tmp_path / "private-tools")
    sink.bind_secret_filter(Reject())
    sink.begin_turn(1)
    sink.observe_stdout(output(event(command="echo ok")))
    assert "SECRET_IN_FILTER_ERROR" not in next(sink.work_root.glob("*.json")).read_text()
    assert not sink.records


def test_truncation_count_limit_and_turn_files_are_bounded(tmp_path):
    sink = recorder(tmp_path, max_turns=2, max_records_per_turn=1, max_field_bytes=4)
    sink.observe_stdout(output(event(command="abcdef", aggregated_output="汉字测试"),
                               event(command="second")))
    first = sink.records[0]
    assert first["command"]["text"] == "abcd"
    assert first["command"]["truncated"] is True
    assert first["command"]["original_bytes"] == 6
    assert first["aggregated_output"]["text"] == "汉"
    assert first["aggregated_output"]["retained_bytes"] == 3
    sink.begin_turn(2)
    assert sink.records == ()
    sink.observe_stdout(output(event(command="next")))
    assert len(list(sink.work_root.glob("*.json"))) == 2
    assert sink.metadata()["turns"][0]["omissions"]["record_count_limit"] == 1
    with pytest.raises(ValueError):
        sink.begin_turn(3)


def test_total_file_byte_limit(tmp_path):
    sink = recorder(tmp_path, max_turn_bytes=5000, max_field_bytes=6000)
    sink.observe_stdout(output(event(command="x" * 6000)))
    assert sink.records == ()
    assert sink.metadata()["turns"][0]["omissions"] == {"turn_byte_limit": 1}
    assert next(sink.work_root.glob("*.json")).stat().st_size <= 5000


def test_binding_is_required_and_cannot_change_runs(tmp_path):
    sink = GoalTraceRecorder(tmp_path)
    with pytest.raises(RuntimeError):
        sink.begin_turn(1)
    sink.observe_stdout(output(event(command="UNBOUND_CANARY")))
    assert list(tmp_path.iterdir()) == []
    guard = RejectingExactValueRunRecordSecretFilter()
    sink.bind_secret_filter(guard)
    sink.bind_secret_filter(guard)
    with pytest.raises(ValueError):
        sink.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    sink.begin_turn(1)
    with pytest.raises(ValueError):
        sink.begin_turn(1)
    with pytest.raises(ValueError):
        sink.begin_turn(3)


@pytest.mark.parametrize("raw, reason", [
    ('{"type": "item.completed", "type": "error"}', "malformed_event"),
    (output(event(command=4)), "tool_schema_invalid"),
    (output(event(output="not-the-declared-field")), "tool_payload_unavailable"),
    (output(event("file_change", changes=[{"path": "x", "kind": "unexpected"}])), "tool_schema_invalid"),
    ("x" * (1024 * 1024 + 1), "oversized_event"),
])
def test_invalid_or_unknown_schema_does_not_become_evidence(tmp_path, raw, reason):
    sink = recorder(tmp_path)
    sink.observe_stdout(raw)
    assert sink.records == ()
    assert sink.metadata()["turns"][0]["omissions"] == {reason: 1}


class Transport(AgentProcessTransport):
    def __init__(self, result):
        self.result, self.requests = result, []

    @property
    def model_request_limit_exhausted(self):
        return True

    def execute_agent_process(self, request):
        self.requests.append(request)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_transport_does_not_change_request_result_or_budget_property(tmp_path):
    sink = recorder(tmp_path)
    result = AgentProcessResult(0, output(event(command="echo ok")), "STDERR_CANARY")
    original = Transport(result)
    wrapped = _TraceTransport(original, sink)
    request = AgentProcessRequest(("codex", "exec", "--json", "PROMPT_CANARY"))
    assert wrapped.execute_agent_process(request) is result
    assert original.requests == [request]
    assert original.requests[0] is request
    assert wrapped.model_request_limit_exhausted is True
    contents = next(sink.work_root.glob("*.json")).read_text()
    assert "STDERR_CANARY" not in contents
    assert "PROMPT_CANARY" not in contents


def test_partial_stdout_is_observed_and_original_deadline_reraised(tmp_path):
    sink = recorder(tmp_path)
    error = AgentProcessDeadlineExceeded("EXCEPTION_CANARY",
        partial_stdout=output(event(command="python -m pytest", exit_code=1,
                                    aggregated_output="failed")))
    transport = _TraceTransport(Transport(error), sink)
    with pytest.raises(AgentProcessDeadlineExceeded) as observed:
        transport.execute_agent_process(AgentProcessRequest(("codex", "exec")))
    assert observed.value is error
    assert sink.records[0]["exit_code"] == 1
    assert sink.metadata()["turns"][0]["partial_process_count"] == 1
    assert "EXCEPTION_CANARY" not in next(sink.work_root.glob("*.json")).read_text()


def test_real_codex_adapter_session_continuity_and_finalization_unchanged(tmp_path):
    sink = recorder(tmp_path)
    delegate = CodexCodingAgent(executable="codex-fixture", model="fake")
    wrapper = GoalTraceAgent(delegate, sink)
    assert wrapper.capabilities == delegate.capabilities
    assert wrapper.setup_renderer is delegate.setup_renderer
    session = wrapper.start_coding_task_session(StartCodingTaskSessionRequest(
        "run", "scenario", "task", 1, "Implement public task."))
    stdout = output({"type": "thread.started", "thread_id": "same-provider-session"},
                    {"type": "turn.started"}, event(command="python -m pytest", exit_code=1),
                    {"type": "turn.completed"})
    first = Transport(AgentProcessResult(0, stdout, ""))
    first_result = session.run_agent_phase(
        AgentPhaseRequest("a1", "Implement public task.", AttemptPolicy()), first)
    sink.begin_turn(2)
    second = Transport(AgentProcessResult(0, stdout, ""))
    next_result = session.run_agent_phase(
        AgentPhaseRequest("a2", "Continue toward the goal.", AttemptPolicy()), second)
    assert first_result.agent_session_id == next_result.agent_session_id == session.agent_session_id
    assert "resume" in second.requests[0].arguments
    assert "same-provider-session" in second.requests[0].arguments
    assert first_result.tool_action_count == next_result.tool_action_count == 1
    summary = session.finalize(FinalizeCodingTaskSessionRequest("task"), second)
    assert summary.finalized is True
    assert sink.metadata()["turns"][1]["process_count"] == 1


def test_records_are_defensive_copies(tmp_path):
    sink = recorder(tmp_path)
    sink.observe_stdout(output(event(command="original")))
    copied = sink.records[0]
    copied["command"]["text"] = "mutated"
    assert sink.records[0]["command"]["text"] == "original"


def test_existing_turn_artifact_is_not_overwritten(tmp_path):
    first = recorder(tmp_path)
    first.observe_stdout(output(event(command="original")))
    expected = next(first.work_root.glob("*.json")).read_bytes()
    second = GoalTraceRecorder(first.work_root)
    second.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    with pytest.raises(ValueError, match="already exists"):
        second.begin_turn(1)
    assert next(first.work_root.glob("*.json")).read_bytes() == expected


def test_failed_atomic_write_keeps_prior_snapshot_and_reports_mismatch(tmp_path):
    sink = recorder(tmp_path)
    path = next(sink.work_root.glob("*.json"))
    original = path.read_bytes()
    pending = path.with_suffix(".tmp")
    pending.write_text("ANOTHER_WRITER_TEMPORARY_FILE")
    sink.observe_stdout(output(event(command="new content")))
    assert path.read_bytes() == original
    assert pending.read_text() == "ANOTHER_WRITER_TEMPORARY_FILE"
    metadata = sink.metadata()
    assert metadata["turns"][0]["snapshot_persisted"] is False
    assert metadata["turns"][0]["expected_sha256"] != metadata["turns"][0]["sha256"]
    assert metadata["failures"] == {"persistence_failed": 1}
    pending.unlink()
    sink.observe_stdout("")
    assert sink.metadata()["turns"][0]["snapshot_persisted"] is True


def test_failure_diagnostic_keeps_only_secret_checked_error_events(tmp_path):
    from types import SimpleNamespace
    sink = recorder(tmp_path)
    sink._secret_filter.register_secret_values(('failure-secret',))
    text = output({'type':'error','message':'safe startup failure'},
                  {'type':'turn.failed','error':{'message':'failure-secret'}},
                  event('reasoning', text='PRIVATE_THOUGHT'))
    sink.observe_process_failure(SimpleNamespace(exit_code=1, stdout=text))
    data = (sink.work_root/'turn-01.cli-failure.json').read_text()
    assert 'safe startup failure' in data
    assert 'failure-secret' not in data
    assert 'PRIVATE_THOUGHT' not in data
