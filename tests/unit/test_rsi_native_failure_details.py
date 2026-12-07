"""Replay the actual MED transport seam without a provider, image or benchmark."""
import json
from types import SimpleNamespace

import pytest

from agent_memory_lab.models.agent import (AgentProcessRequest, AgentProcessResult,
    AgentPhaseRequest, StartCodingTaskSessionRequest)
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
from tools.rsi_memory_study import diagnostics, native_failure_details as details
from tools.rsi_memory_study.diagnostics import DiagnosticAgent, DiagnosticTransport


def test_unknown_native_failure_is_diagnosable_at_actual_transport(tmp_path):
    result = AgentProcessResult(1, json.dumps({"type": "turn.failed", "error": {
        "code": "response_stream_incomplete", "message": "stream ended before response.completed",
        "request_id": "req_synthetic_123", "status": 200}}), "ERROR event stream ended prematurely")
    output = tmp_path / "diagnostic.json"
    transport = DiagnosticTransport(SimpleNamespace(execute_agent_process=lambda _: result), output, [],
        observe_codex_medium_sequence_workflow=True)
    # Runtime must bind its own mutable credential registry, not an unrelated filter.
    transport.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    row = json.loads(output.read_text())["processes"][0]
    details = row["native_failure"]
    assert details["terminal_events"][0]["fields"]["code"]["text"] == "response_stream_incomplete"
    assert details["terminal_events"][0]["fields"]["message"]["text"] == "stream ended before response.completed"
    assert details["terminal_events"][0]["fields"]["request_id"]["text"] == "req_synthetic_123"
    assert details["stderr"]["lines"][0]["text"] == "ERROR event stream ended prematurely"
    assert row["process_ordinal"] == 1
    assert row["timing"]["elapsed_seconds"] >= 0


def _events(*events):
    return "\n".join(json.dumps(event) for event in events)


def _terminal(message="stream ended unexpectedly", **fields):
    return {"type": "turn.failed", "error": {"message": message, **fields}}


def _observe(tmp_path, stdout, stderr="", *, code=1, registry=None, **kwargs):
    result = AgentProcessResult(code, stdout, stderr)
    output = tmp_path / "details.json"
    calls = []
    def execute(request):
        calls.append(request)
        return result
    transport = DiagnosticTransport(SimpleNamespace(execute_agent_process=execute), output, [],
        observe_codex_medium_sequence_workflow=True, **kwargs)
    if registry is not None:
        transport.bind_secret_filter(registry)
    assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    assert len(calls) == 1
    return json.loads(output.read_text())["processes"][0], output.read_text(), transport


def test_no_registry_suppresses_diagnostic_text_without_raw_fallback(tmp_path):
    private = "SYNTHETIC_UNBOUND_TEXT_DO_NOT_STORE"
    row, encoded, _ = _observe(tmp_path, _events(_terminal(private)), private)
    assert private not in encoded
    assert row["native_failure"]["terminal_events"][0]["fields"]["message"] == {
        "status": "suppressed", "reason": "run_secret_filter_unbound"}
    assert row["native_failure"]["stderr"]["lines"][0]["status"] == "suppressed"


def test_newly_registered_unlabelled_secret_suppresses_only_affected_fields(tmp_path):
    registry = RejectingExactValueRunRecordSecretFilter()
    secret = "SYNTHETIC_ROTATED_OPAQUE_VALUE_23456789"
    result = AgentProcessResult(1, _events(_terminal("remote trace " + secret,
        code="response_stream_incomplete", request_id="req_safe_diagnostic")), secret)
    output = tmp_path / "rotated.json"
    transport = DiagnosticTransport(SimpleNamespace(execute_agent_process=lambda _: result), output, [],
        observe_codex_medium_sequence_workflow=True)
    transport.bind_secret_filter(registry)
    registry.register_secret_values((secret,))  # Rotation after binding must be visible.
    assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    encoded = output.read_text()
    fields = json.loads(encoded)["processes"][0]["native_failure"]["terminal_events"][0]["fields"]
    assert secret not in encoded
    assert fields["message"]["status"] == "suppressed" and "text" not in fields["message"]
    assert fields["code"]["text"] == "response_stream_incomplete"
    assert fields["request_id"]["text"] == "req_safe_diagnostic"


@pytest.mark.parametrize("text,forbidden", [
    ("Authorization: Bearer SYNTHETIC_BEARER_123456", "SYNTHETIC_BEARER_123456"),
    ('refresh_token="SYNTHETIC_REFRESH_123456"', "SYNTHETIC_REFRESH_123456"),
    ("cookie: session=SYNTHETIC_COOKIE_123456", "SYNTHETIC_COOKIE_123456"),
    ("connect https://example.invalid/path?secret=PRIVATE_QUERY", "example.invalid"),
    ("reading /credential-store/codex/auth.json failed", "/credential-store/codex/auth.json"),
    ("body=SYNTHETIC_TASK_CONTENT_123456", "SYNTHETIC_TASK_CONTENT_123456"),
    ("headers={Authorization:PRIVATE_HEADER}", "PRIVATE_HEADER"),
])
def test_pattern_redaction_never_persists_common_credentials_payloads_or_paths(text, forbidden):
    value = details.safe_text(text, RejectingExactValueRunRecordSecretFilter())
    assert value["status"] in ("redacted", "suppressed")
    assert forbidden not in json.dumps(value)


def test_tool_payload_cannot_be_mislabelled_as_terminal_failure_detail(tmp_path):
    tool_private = "SYNTHETIC_TOOL_OUTPUT_NEVER_RETAIN_PERMISSION_DENIED"
    stdout = _events({"type": "item.completed", "item": {"type": "command_execution",
        "status": "failed", "exit_code": 1, "aggregated_output": tool_private}},
        _terminal("connection reset", code="ECONNRESET"))
    row, encoded, _ = _observe(tmp_path, stdout, registry=RejectingExactValueRunRecordSecretFilter())
    assert tool_private not in encoded
    terminal = row["native_failure"]["terminal_events"]
    assert len(terminal) == 1 and terminal[0]["event_type"] == "turn.failed"
    assert terminal[0]["fields"]["message"]["text"] == "connection reset"
    assert row["codex_terminal_errors"]["category_counts_by_event"]["turn.failed"]["permission_denied"] == 0


def test_notice_tool_and_stderr_error_do_not_turn_success_into_failure(tmp_path):
    stdout = _events({"type": "item.completed", "item": {"type": "error", "message": "permission denied"}},
        {"type": "error", "message": "connection reset"}, {"type": "turn.completed"})
    row, encoded, _ = _observe(tmp_path, stdout, "SYNTHETIC_SUCCESS_STDERR_NOT_RETAINED", code=0,
        registry=RejectingExactValueRunRecordSecretFilter())
    assert row["exit_code"] == 0
    assert row["codex_terminal_errors"]["event_counts"]["turn.failed"] == 0
    assert row["codex_terminal_errors"]["termination_observation"] == "zero_exit_with_completed_turn"
    assert row["native_failure"]["terminal_events"][0]["event_type"] == "error"
    assert row["native_failure"]["stderr"]["status"] == "not_retained_for_zero_exit"
    assert "SYNTHETIC_SUCCESS_STDERR_NOT_RETAINED" not in encoded


def test_agent_fake_two_role_phase_binds_context_registry_and_scrubs_actual_input(tmp_path):
    task_text = "SYNTHETIC_TASK_TEXT_MUST_NOT_PERSIST_123456"
    memory_text = "SYNTHETIC_MEMORY_TEXT_MUST_NOT_PERSIST_789012"
    phase_input = task_text + "\n" + memory_text
    result1 = AgentProcessResult(0, _events({"type": "turn.completed"}), "")
    result2 = AgentProcessResult(1, _events(_terminal("implementation mentioned in error: " + phase_input,
        code="response_stream_incomplete", request_id="req_review_123")), "input_text=" + phase_input)
    returned, calls = [result1, result2], []
    registry = RejectingExactValueRunRecordSecretFilter()
    class FakeMEDSession:
        agent_session_id = "synthetic-logical-session"
        def run_agent_phase(self, request, transport):
            return tuple(transport.execute_agent_process(AgentProcessRequest(("codex", "--", request.input_text)))
                for _ in range(2))
        def finalize(self, *_):
            return "synthetic-finalized"
    def execute(request):
        calls.append(request)
        return returned[len(calls) - 1]
    delegate = SimpleNamespace(start_coding_task_session=lambda _: FakeMEDSession(), capabilities=None, setup_renderer=None)
    output = tmp_path / "two-role.json"
    agent = DiagnosticAgent(delegate, output, observe_codex_medium_sequence_workflow=True)
    agent.bind_secret_filter(registry)
    session = agent.start_coding_task_session(StartCodingTaskSessionRequest(
        "synthetic-run", "synthetic-scenario", "synthetic-task", 4, phase_input))
    result = session.run_agent_phase(AgentPhaseRequest("synthetic-attempt", phase_input, AttemptPolicy(1, 900)),
        SimpleNamespace(execute_agent_process=execute))
    assert result[0] is result1 and result[1] is result2 and len(calls) == 2
    encoded = output.read_text()
    rows = json.loads(encoded)["processes"]
    assert task_text not in encoded and memory_text not in encoded
    assert [r["process_ordinal"] for r in rows] == [1, 2]
    assert [r["workflow_role_by_call_order"] for r in rows] == ["implementation", "review"]
    for row in rows:
        assert row["context"] == {"run_id": "synthetic-run", "scenario_id": "synthetic-scenario", "coding_task_id": "synthetic-task",
            "task_position": 4, "agent_session_id": "synthetic-logical-session", "attempt_id": "synthetic-attempt"}
    assert rows[1]["exit_code"] == 1
    assert rows[1]["native_failure"]["terminal_events"][0]["fields"]["request_id"]["text"] == "req_review_123"


def test_med_diagnostic_lambda_build_forwards_same_registry_without_runtime_or_benchmark(tmp_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_workflow import CodexMediumSequenceWorkflowWrapper
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    # Exercise the real composition method only. Its unrelated image/catalog
    # constructor is intentionally outside this synthetic-only binding test.
    wrapper = object.__new__(CodexMediumSequenceWorkflowWrapper)
    wrapper._built, wrapper._secret_filter = False, None
    wrapper.diagnostic_wrapper = lambda child: DiagnosticAgent(child, tmp_path / "bound.json",
        observe_codex_medium_sequence_workflow=True)
    registry = RejectingExactValueRunRecordSecretFilter()
    wrapper.bind_secret_filter(registry)
    diagnostic = wrapper.build(CodexCodingAgent(model="gpt-6.1-sol", externally_sandboxed=True), lambda x: x)
    assert diagnostic._secret_filter is registry
    assert diagnostic.delegate.wrapper is wrapper


def test_registry_cannot_be_rebound_to_an_unrelated_run(tmp_path):
    transport = DiagnosticTransport(SimpleNamespace(), tmp_path / "unused.json", [])
    registry = RejectingExactValueRunRecordSecretFilter()
    transport.bind_secret_filter(registry)
    transport.bind_secret_filter(registry)
    with pytest.raises(ValueError):
        transport.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())


@pytest.mark.parametrize("failure_site", ["parser", "writer"])
@pytest.mark.parametrize("delegate_raises", [False, True])
def test_observer_failure_never_changes_original_result_or_exception(tmp_path, monkeypatch, failure_site, delegate_raises):
    result = AgentProcessResult(1, _events(_terminal()), "")
    original = RuntimeError("SYNTHETIC_ORIGINAL_TRANSPORT_ERROR")
    original.__cause__ = ValueError("SYNTHETIC_ORIGINAL_CAUSE")
    calls = []
    def execute(request):
        calls.append(request)
        if delegate_raises:
            raise original
        return result
    transport = DiagnosticTransport(SimpleNamespace(execute_agent_process=execute), tmp_path / "failure.json", [],
        observe_codex_medium_sequence_workflow=True)
    transport.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    def observer_failed(*_args, **_kwargs):
        raise OSError("SYNTHETIC_OBSERVER_PRIVATE_FAILURE")
    if failure_site == "parser":
        monkeypatch.setattr(details, "observe_native_failure", observer_failed)
    else:
        monkeypatch.setattr(transport, "_record", observer_failed)
    if delegate_raises:
        with pytest.raises(RuntimeError) as raised:
            transport.execute_agent_process(AgentProcessRequest(("codex",)))
        assert raised.value is original and raised.value.__cause__ is original.__cause__
    else:
        assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    assert len(calls) == 1 and transport.recording_failed is True


def test_recording_timer_failure_cannot_prevent_delegate_call(tmp_path, monkeypatch):
    result = AgentProcessResult(1, _events(_terminal()), "")
    calls = []
    def execute(request):
        calls.append(request)
        return result
    def clock_failed():
        raise RuntimeError("SYNTHETIC_DIAGNOSTIC_CLOCK_FAILURE")
    transport = DiagnosticTransport(SimpleNamespace(execute_agent_process=execute), tmp_path / "clock.json", [],
        observe_codex_medium_sequence_workflow=True)
    monkeypatch.setattr(diagnostics, "time", SimpleNamespace(monotonic=clock_failed))
    assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    assert len(calls) == 1 and transport.recording_failed is True


def test_secret_filter_failure_suppresses_field_but_keeps_safe_record(tmp_path, monkeypatch):
    registry = RejectingExactValueRunRecordSecretFilter()
    def broken(_):
        raise RuntimeError("SYNTHETIC_FILTER_FAILURE")
    monkeypatch.setattr(registry, "reject_bytes", broken)
    value = details.safe_text("ordinary unknown failure detail", registry)
    assert value == {"status": "suppressed", "reason": "credential_inspection_rejected_or_failed"}
    assert "SYNTHETIC_FILTER_FAILURE" not in json.dumps(value)


def test_partial_exception_streams_have_only_sanitized_details_and_preserve_exception(tmp_path):
    secret = "SYNTHETIC_PARTIAL_STREAM_CREDENTIAL_123456"
    registry = RejectingExactValueRunRecordSecretFilter((secret,))
    original = RuntimeError("unlabelled " + secret)
    original.partial_stdout = _events({"type": "item.completed", "item": {"type": "error", "message": secret}},
        _terminal("backend closed early", request_id="req_partial_123"))
    original.partial_stderr = secret
    def execute(_):
        raise original
    output = tmp_path / "partial.json"
    transport = DiagnosticTransport(SimpleNamespace(execute_agent_process=execute), output, [],
        observe_codex_medium_sequence_workflow=True)
    transport.bind_secret_filter(registry)
    with pytest.raises(RuntimeError) as raised:
        transport.execute_agent_process(AgentProcessRequest(("codex",)))
    assert raised.value is original
    encoded = output.read_text()
    facts = json.loads(encoded)["processes"][0]["native_failure"]
    assert secret not in encoded and facts["partial_streams"] is True
    assert facts["terminal_events"][0]["fields"]["message"]["text"] == "backend closed early"
    assert facts["transport_exception_message"]["status"] == "suppressed"
    assert "partial_stdout" not in facts and "partial_stderr" not in facts


def test_bounded_event_tail_and_scan_counts_are_truthful(monkeypatch):
    monkeypatch.setattr(details, "MAX_EVENTS", 2)
    monkeypatch.setattr(details, "MAX_LINES", 3)
    stream = _events(*(_terminal("unknown detail " + str(i)) for i in range(4)))
    value = details.observe_native_failure(stream, "", exit_code=1,
        secret_filter=RejectingExactValueRunRecordSecretFilter())
    assert value["terminal_events_seen"] == 3 and value["scan_truncated"] is True
    assert value["terminal_events_truncated"] is True and len(value["terminal_events"]) == 2
    assert [x["line"] for x in value["terminal_events"]] == [2, 3]
    assert value["bounds"]["events"] == 2 and value["bounds"]["lines"] == 3


def test_blank_stderr_lines_do_not_falsely_claim_nonempty_tail_was_truncated(monkeypatch):
    monkeypatch.setattr(details, "MAX_EVENTS", 2)
    value = details.observe_native_failure("", "\n\nonly one real line\n", exit_code=1,
        secret_filter=RejectingExactValueRunRecordSecretFilter())
    assert len(value["stderr"]["lines"]) == 1
    assert value["stderr"]["lines_examined"] == 3
    assert value["stderr"]["tail_truncated"] is False


def test_duplicate_json_and_oversize_lines_do_not_fallback_to_raw(monkeypatch):
    monkeypatch.setattr(details, "MAX_LINE_BYTES", 128)
    secret = "SYNTHETIC_MALFORMED_VALUE_NEVER_RETAIN"
    stream = '{"type":"error","type":"turn.failed","message":"' + secret + '"}\n' + "X" * 129
    value = details.observe_native_failure(stream, "", exit_code=1,
        secret_filter=RejectingExactValueRunRecordSecretFilter())
    assert value["malformed_lines"] == 1 and value["oversized_lines"] == 1
    assert value["terminal_events_seen"] == 0 and value["terminal_events"] == []
    assert secret not in json.dumps(value)


def test_utf8_text_truncation_and_oversize_field_do_not_emit_uninspected_prefix():
    registry = RejectingExactValueRunRecordSecretFilter()
    text = "é" * (details.MAX_TEXT_BYTES // 2 + 1)
    value = details.safe_text(text, registry)
    assert value["truncated"] is True and value["original_bytes"] == len(text.encode())
    assert len(value["text"].encode()) <= details.MAX_TEXT_BYTES
    large = details.safe_text("X" * (details.MAX_FIELD_BYTES + 1), registry)
    assert large["status"] == "suppressed" and large["reason"] == "field_exceeds_bound"
    assert "text" not in large
    secret = "OPAQUE_KNOWN_SECRET_ACROSS_TRUNCATION_BOUNDARY"
    registry.register_secret_values((secret,))
    boundary = "X" * (details.MAX_TEXT_BYTES - 5) + secret
    suppressed = details.safe_text(boundary, registry)
    assert suppressed["status"] == "suppressed" and "text" not in suppressed


def test_numeric_field_collision_preserves_root_and_nested_origins():
    stream = _events({"type": "error", "status": 401,
        "error": {"status": 429, "message": "unknown safe detail"}})
    value = details.observe_native_failure(stream, "", exit_code=1,
        secret_filter=RejectingExactValueRunRecordSecretFilter())
    fields = value["terminal_events"][0]["fields"]
    assert fields["status"] == 401 and fields["error.status"] == 429


def test_real_med_wrapper_codex_review_exit1_preserves_transport_type_and_diagnostic_chain(tmp_path, monkeypatch):
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as workflow
    from agent_memory_lab.interfaces.coding_agent import AgentTransportError, AgentSessionContinuityError
    from tests.unit.test_rsi_codex_medium_sequence_workflow import wrapper, actor, start, phase, PUBLIC
    from tests.unit.test_rsi_codex_low_review_workflow_draft import stream
    body = "SYNTHETIC_PRIOR_LESSON_MUST_NOT_PERSIST_123456"
    incoming = PUBLIC + workflow.MEMORY_PREFIX + body
    private = "SYNTHETIC_REAL_CHAIN_ROTATED_CREDENTIAL_123456"
    registry = RejectingExactValueRunRecordSecretFilter()
    output = tmp_path / "real-med-diagnostics.json"
    wrap = wrapper(tmp_path, monkeypatch, body=body)
    wrap.diagnostic_wrapper = lambda child: DiagnosticAgent(child, output,
        observe_codex_medium_sequence_workflow=True)
    wrap.bind_secret_filter(registry)
    diagnostic = wrap.build(actor(), lambda x: x)
    session = diagnostic.start_coding_task_session(start(incoming))
    registry.register_secret_values((private,))  # Same registry, after build/start.
    requests = []
    class FakeTransport:
        model_request_limit_exhausted = False
        def execute_agent_process(self, request):
            requests.append(request)
            if len(requests) == 1:
                return AgentProcessResult(0, stream("synthetic-implementation-thread"), "")
            return AgentProcessResult(1, _events(
                {"type": "thread.started", "thread_id": "synthetic-review-thread"},
                {"type": "turn.started"},
                _terminal("remote response incomplete: " + incoming,
                    code="response_stream_incomplete", request_id="req_real_chain_123")), private)
    with pytest.raises(AgentTransportError) as raised:
        session.run_agent_phase(phase(incoming), FakeTransport())
    assert not isinstance(raised.value, AgentSessionContinuityError)
    assert len(requests) == 2
    encoded = output.read_text()
    assert body not in encoded and PUBLIC not in encoded and private not in encoded
    rows = json.loads(encoded)["processes"]
    assert len(rows) == 2 and [row["process_ordinal"] for row in rows] == [1, 2]
    assert [row["workflow_role_by_call_order"] for row in rows] == ["implementation", "review"]
    for row in rows:
        assert row["context"]["run_id"] == "run"
        assert row["context"]["scenario_id"] == "memory-probe-synthetic-v2"
        assert row["context"]["coding_task_id"] == "numeric-related-v1"
        assert row["context"]["attempt_id"] == "attempt"
        assert row["context"]["agent_session_id"] == session.agent_session_id
        assert row["codex_medium_sequence_native_argument"]["layer"] == "sdk"
        assert row["codex_medium_sequence_native_argument"]["input_bytes"] > 0
    failed = rows[1]
    assert failed["exit_code"] == 1
    assert failed["native_failure"]["terminal_events"][0]["fields"]["code"]["text"] == "response_stream_incomplete"
    assert failed["native_failure"]["terminal_events"][0]["fields"]["request_id"]["text"] == "req_real_chain_123"
    assert failed["native_failure"]["stderr"]["lines"][0]["status"] == "suppressed"
    assert failed["codex_medium_sequence_native"]["status"] == "unproven"
    assert failed["codex_terminal_errors"]["category_counts_by_event"]["turn.failed"]["unknown"] == 1


def test_escaped_surrogate_in_terminal_message_is_suppressed_not_raw_fallback():
    value = details.observe_native_failure(_events(_terminal("\ud800")), "", exit_code=1,
        secret_filter=RejectingExactValueRunRecordSecretFilter())
    field = value["terminal_events"][0]["fields"]["message"]
    assert field["status"] == "suppressed" and "text" not in field
