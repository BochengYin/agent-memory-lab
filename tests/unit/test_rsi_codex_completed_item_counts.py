"""Prepared synthetic-only optional completed-item observations; NOT RUN in live batch."""
import json
from types import SimpleNamespace

import pytest

from tools.rsi_memory_study import diagnostics as d
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.models.agent import (AgentProcessRequest, AgentProcessResult,
    AgentPhaseRequest, AgentPhaseTerminationReason, StartCodingTaskSessionRequest,
    FinalizeCodingTaskSessionRequest)
from agent_memory_lab.models.policies import AttemptPolicy

PRIVATE = "SYNTHETIC_PRIVATE_VALUE_NEVER_EXPORT"


def item(kind, **values):
    return {"type": "item.completed", "item": {"id": "synthetic-id", "type": kind, **values}}


def lines(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


def counts(stdout):
    return d.classify_process_output(stdout, PRIVATE, observe_codex_items=True)["codex_completed_items"]


def test_finite_schema_counts_known_types_without_payload_or_success_claim():
    events = [item("agent_message", text=PRIVATE), item("reasoning", text=PRIVATE),
        item("command_execution", status="completed", exit_code=0, command=PRIVATE, aggregated_output=PRIVATE),
        item("file_change", status="failed", changes=[{"path": PRIVATE, "kind": "add"}, {"path": PRIVATE, "kind": "update"}]),
        item("mcp_tool_call", status="failed", server=PRIVATE, tool=PRIVATE, arguments={PRIVATE: PRIVATE}),
        item("collab_tool_call", status="completed", prompt=PRIVATE, agents_states={PRIVATE: PRIVATE}),
        item("web_search", query=PRIVATE, results=[PRIVATE]), item("todo_list", items=[PRIVATE]),
        item("error", message=PRIVATE)]
    observation = counts(lines(*events))
    assert set(observation["items_by_type"]) == {"agent_message", "reasoning", "command_execution", "file_change",
        "mcp_tool_call", "collab_tool_call", "web_search", "todo_list", "error"}
    assert set(observation["items_by_type"].values()) == {1}
    assert observation["counters"]["completed_item_events"] == 9
    assert observation["statuses_by_type"]["file_change"]["failed"] == 1
    assert observation["command_exits"] == {"zero": 1, "nonzero": 0, "unknown": 0}
    assert observation["file_change_items"] == 1 and observation["file_change_entries"] == 2
    assert not observation["scan_truncated"] and not observation["count_saturated"]
    encoded = json.dumps(observation)
    assert PRIVATE not in encoded and "synthetic-id" not in encoded
    assert "not unique" in observation["scope"] and "not" in observation["scope"]
    assert "exhaustive filesystem writes" in observation["scope"]


def test_only_completed_event_occurrences_count_without_deduplicating_ids():
    completed = item("command_execution", status="completed", exit_code=0)
    started = {**completed, "type": "item.started"}
    updated = {**completed, "type": "item.updated"}
    result = counts(lines(started, updated, completed, completed, {"type": "error", "message": PRIVATE}))
    assert result["items_by_type"]["command_execution"] == 2
    assert result["command_exits"]["zero"] == 2
    assert result["counters"]["completed_item_events"] == 2
    assert result["counters"]["unknown_event_types"] == 0
    assert result["items_by_type"]["error"] == 0


@pytest.mark.parametrize(("code", "bucket"), [(0, "zero"), (7, "nonzero"), (-1, "nonzero"),
    (2**31-1, "nonzero"), (-(2**31), "nonzero"), (None, "unknown"),
    (True, "unknown"), (False, "unknown"), (0.0, "unknown"), ("0", "unknown"),
    (2**31, "unknown"), (-(2**31)-1, "unknown")])
def test_command_exit_counts_require_exact_native_int32_type(code, bucket):
    result = counts(lines(item("command_execution", status="completed", exit_code=code)))
    assert result["command_exits"] == {key: int(key == bucket) for key in ("zero", "nonzero", "unknown")}
    assert result["items_by_type"]["command_execution"] == 1


@pytest.mark.parametrize(("kind", "status"), [
    ("command_execution", "in_progress"), ("command_execution", "completed"),
    ("command_execution", "failed"), ("command_execution", "declined"),
    ("file_change", "in_progress"), ("file_change", "completed"), ("file_change", "failed"),
    ("mcp_tool_call", "in_progress"), ("mcp_tool_call", "completed"), ("mcp_tool_call", "failed"),
    ("collab_tool_call", "in_progress"), ("collab_tool_call", "completed"), ("collab_tool_call", "failed")])
def test_only_primary_schema_statuses_are_fixed_output_keys(kind, status):
    extra = {"changes": []} if kind == "file_change" else {}
    result = counts(lines(item(kind, status=status, **extra)))
    assert result["statuses_by_type"][kind][status] == 1
    assert result["counters"]["unknown_statuses"] == 0


@pytest.mark.parametrize("status", [PRIVATE, [], {}, None, True, 1])
def test_unknown_status_values_are_never_echoed(status):
    result = counts(lines(item("command_execution", status=status, exit_code=None)))
    assert result["statuses_by_type"]["command_execution"]["unknown"] == 1
    assert result["counters"]["unknown_statuses"] == 1
    assert PRIVATE not in json.dumps(result)


def test_malformed_and_unknown_are_finite_counts_without_unknown_names():
    no_id = item("command_execution", status="completed", exit_code=0)
    del no_id["item"]["id"]
    data = "not-json\n" + lines([], {"type": []})
    data += '{"type":"item.completed","type":"error"}\n'
    data += '{"type":"item.completed","item":{"id":"i","type":"command_execution","exit_code":NaN}}\n'
    data += lines({"type":"item.completed"}, {"type":"item.completed","item":{"type":True}},
        no_id, item("file_change", status="completed", changes={PRIVATE: PRIVATE}),
        {"type":PRIVATE}, item(PRIVATE), item("command_execution", status=[], exit_code=None))
    result = counts(data)
    assert result["counters"]["malformed_lines"] == 5
    assert result["counters"]["malformed_completed_items"] == 5
    assert result["counters"]["unknown_event_types"] == 1
    assert result["counters"]["unknown_completed_item_types"] == 1
    assert result["counters"]["completed_item_events"] == 6
    assert result["file_change_entries"] == 0
    assert PRIVATE not in json.dumps(result)


def test_old_generic_tool_call_is_unknown_for_pinned01591_schema():
    result = counts(lines(item("tool_call", status="completed", payload=PRIVATE)))
    assert result["counters"]["unknown_completed_item_types"] == 1
    assert "tool_call" not in result["items_by_type"]


def test_file_entries_are_array_occurrences_not_paths_unique_files_or_success():
    event = item("file_change", status="failed", changes=[PRIVATE, PRIVATE])
    result = counts(lines(event, event))
    assert result["file_change_items"] == 2 and result["file_change_entries"] == 4
    assert result["statuses_by_type"]["file_change"]["failed"] == 2
    assert PRIVATE not in json.dumps(result)


def test_utf8_byte_limit_and_line_scan_limit_are_explicit(monkeypatch):
    raw = json.dumps(item("reasoning", text="é" * 20), ensure_ascii=False)
    monkeypatch.setattr(d, "MAX_CODEX_ITEM_LINE_BYTES", len(raw) + 1)
    assert len(raw) < d.MAX_CODEX_ITEM_LINE_BYTES < len(raw.encode())
    result = counts(raw + "\n")
    assert result["counters"]["oversize_lines"] == 1 and result["counters"]["completed_item_events"] == 0
    monkeypatch.setattr(d, "MAX_CODEX_ITEM_LINE_BYTES", 1_048_576)
    monkeypatch.setattr(d, "MAX_CODEX_ITEM_LINES", 2)
    result = counts(lines(item("error"), item("error"), item("error")))
    assert result["lines_examined"] == 2 and result["scan_truncated"] is True
    assert result["items_by_type"]["error"] == 2


def test_counters_saturate_without_keeping_unbounded_values(monkeypatch):
    monkeypatch.setattr(d, "MAX_CODEX_ITEM_COUNT", 2)
    result = counts(lines(item("command_execution", status="completed", exit_code=0),
        item("command_execution", status="completed", exit_code=0),
        item("command_execution", status="completed", exit_code=0),
        item("file_change", status="completed", changes=[PRIVATE] * 5)))
    assert result["count_saturated"] is True and result["scan_truncated"] is False
    assert result["counters"]["completed_item_events"] == 2
    assert result["command_exits"]["zero"] == 2 and result["file_change_entries"] == 2


def test_absent_false_none_preserve_legacy_fields_exactly():
    data = lines({"type":"thread.started"}, item("file_change", status="completed", changes=[]),
        {"type":"turn.completed"}, {"type":"error","message":PRIVATE})
    old = d.classify_process_output(data, PRIVATE)
    assert old == d.classify_process_output(data, PRIVATE, observe_codex_items=False)
    assert old == d.classify_process_output(data, PRIVATE, observe_codex_items=None)
    assert "codex_completed_items" not in old
    observed = d.classify_process_output(data, PRIVATE, observe_codex_items=True)
    observed.pop("codex_completed_items")
    assert observed == old


def test_optional_counter_failure_preserves_legacy_observations_without_payload(monkeypatch):
    data = lines({"type":"turn.completed"})
    old = d.classify_process_output(data, PRIVATE)
    def broken(_stdout): raise RuntimeError(PRIVATE)
    monkeypatch.setattr(d, "_codex_completed_item_counts", broken)
    observed = d.classify_process_output(data, PRIVATE, observe_codex_items=True)
    extra = observed.pop("codex_completed_items")
    assert observed == old and extra["status"] == "unavailable"
    assert PRIVATE not in json.dumps(extra)


def test_real_public_codex_session_keeps_typed_result_and_local_finalization(tmp_path):
    stdout = lines({"type":"thread.started","thread_id":"synthetic-thread"}, {"type":"turn.started"},
        item("command_execution", status="completed", exit_code=0, command=PRIVATE, aggregated_output=PRIVATE),
        {"type":"turn.completed"})
    original = AgentProcessResult(0, stdout, "")
    delegate = SimpleNamespace(model_request_limit_exhausted=False, execute_agent_process=lambda request: original)
    agent = d.DiagnosticAgent(CodexCodingAgent(model="gpt-5.6-sol", externally_sandboxed=True),
        tmp_path / "diagnostics.json", observe_codex_items=True)
    session = agent.start_coding_task_session(StartCodingTaskSessionRequest("synthetic-run", "synthetic", "task", 1, "SYNTHETIC_INPUT"))
    result = session.run_agent_phase(AgentPhaseRequest("attempt", "SYNTHETIC_INPUT", AttemptPolicy(1, 900)), delegate)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 1 and result.tool_action_count == 1
    assert result.model_turn_count_observed and result.tool_action_count_observed
    final = session.finalize(FinalizeCodingTaskSessionRequest("task"), delegate)
    assert final.finalized is True and final.model_usage == 0
    artifact = (tmp_path / "diagnostics.json").read_text()
    assert PRIVATE not in artifact and "synthetic-thread" not in artifact
    assert json.loads(artifact)["processes"][0]["codex_completed_items"]["command_exits"]["zero"] == 1


def test_transport_preserves_exact_result_and_original_error_with_observation_enabled(tmp_path, monkeypatch):
    original = AgentProcessResult(7, lines(item("error", message=PRIVATE)), PRIVATE)
    delegate = SimpleNamespace(model_request_limit_exhausted=True, execute_agent_process=lambda request: original)
    observer = d.DiagnosticTransport(delegate, tmp_path / "returned.json", [], observe_codex_items=True)
    assert observer.execute_agent_process(AgentProcessRequest(("codex",))) is original
    assert observer.model_request_limit_exhausted is True
    assert json.loads((tmp_path / "returned.json").read_text())["processes"][0]["exit_code"] == 7
    monkeypatch.setattr(observer, "_record", lambda row: (_ for _ in ()).throw(OSError(PRIVATE)))
    assert observer.execute_agent_process(AgentProcessRequest(("codex",))) is original
    assert observer.recording_failed is True
    error = RuntimeError(PRIVATE)
    def fail(_request): raise error
    broken = d.DiagnosticTransport(SimpleNamespace(execute_agent_process=fail), tmp_path / "broken.json", [], observe_codex_items=True)
    monkeypatch.setattr(broken, "_record", lambda row: (_ for _ in ()).throw(OSError(PRIVATE)))
    with pytest.raises(RuntimeError) as raised: broken.execute_agent_process(AgentProcessRequest(("codex",)))
    assert raised.value is error and broken.recording_failed is True


@pytest.mark.parametrize("flag", [1, 0, "true", [], {}])
def test_observation_flag_is_explicit_boolean_not_truthy(flag):
    with pytest.raises(TypeError): d.classify_process_output("", "", observe_codex_items=flag)
    with pytest.raises(TypeError): d.DiagnosticTransport(object(), PathUnused(), [], observe_codex_items=flag)


class PathUnused:
    """Never dereferenced: invalid opt-in rejects at construction."""


@pytest.mark.parametrize(("client", "expected"), [(None, False), ("codex01591-astra-max-none-v1", True)])
def test_stage_wrapper_enables_only_separately_validated_native_binding(tmp_path, monkeypatch, client, expected):
    from tools.rsi_memory_study import run_stage
    captured = []
    monkeypatch.setattr(run_stage, "DiagnosticAgent", lambda agent, output, **kwargs: captured.append(kwargs) or agent)
    config = {} if client is None else {"native_client": client}
    wrapper = run_stage.cell_agent_wrapper(config, {"cell_id":"synthetic-cell"}, tmp_path)
    agent = object()
    assert wrapper(agent) is agent
    assert captured == [{"observe_codex_items": expected}]
