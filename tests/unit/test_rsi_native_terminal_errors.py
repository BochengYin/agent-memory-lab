"""Native error observations separate terminal events from normal tool output."""
import json
from types import SimpleNamespace

from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from tools.rsi_memory_study import diagnostics


def mixed_stream(tool_text, terminal_text):
    return "\n".join(json.dumps(event) for event in (
        {"type": "thread.started"}, {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": tool_text}},
        {"type": "error"}, {"type": "turn.failed", "error": {"message": terminal_text}},
    ))


def observe(tmp_path, stdout, *, enabled=True, exit_code=1):
    result = AgentProcessResult(exit_code, stdout, "SYNTHETIC_PRIVATE_STDERR")
    delegate = SimpleNamespace(execute_agent_process=lambda request: result)
    output = tmp_path / "diagnostic.json"
    transport = diagnostics.DiagnosticTransport(delegate, output, [],
        observe_codex_medium_sequence_workflow=enabled)
    assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    return json.loads(output.read_text())["processes"][0]


def test_actual_observer_distinguishes_terminal_cause_signals_from_tool_errors(tmp_path):
    first = mixed_stream("permission denied", "connection reset")
    second = mixed_stream("connection reset", "permission denied")
    # This collision is the old observer's real information loss.
    assert diagnostics.classify_process_output(first, "") == diagnostics.classify_process_output(second, "")
    row = observe(tmp_path, first)
    facts = row["codex_terminal_errors"]
    assert facts["category_counts_by_event"]["turn.failed"]["connection_failed"] == 1
    assert facts["category_counts_by_event"]["turn.failed"]["permission_denied"] == 0
    assert facts["termination_observation"] == "nonzero_exit_with_failed_turn"
    assert "SYNTHETIC_PRIVATE_STDERR" not in json.dumps(row)


def test_legacy_observer_stays_unchanged_and_observation_cannot_replace_result(tmp_path, monkeypatch):
    assert "codex_terminal_errors" not in observe(tmp_path, "", enabled=False)
    result = AgentProcessResult(1, mixed_stream("", "unknown synthetic detail"), "")
    transport = diagnostics.DiagnosticTransport(SimpleNamespace(execute_agent_process=lambda _: result),
        tmp_path / "broken.json", [], observe_codex_medium_sequence_workflow=True)
    monkeypatch.setattr(transport, "_record", lambda _: (_ for _ in ()).throw(OSError("synthetic write failed")))
    assert transport.execute_agent_process(AgentProcessRequest(("codex",))) is result
    assert transport.recording_failed is True


def test_failed_terminal_observation_retains_other_facts_without_error_text(tmp_path, monkeypatch):
    from tools.rsi_memory_study import native_terminal_errors
    def fail(*args, **kwargs):
        raise ValueError("SYNTHETIC_PRIVATE_EXCEPTION")
    monkeypatch.setattr(native_terminal_errors, "classify_terminal_events", fail)
    row = observe(tmp_path, mixed_stream("", "unknown"))
    assert row["exit_code"] == 1
    assert row["event_counts"]["turn.failed"] == 1
    assert row["codex_terminal_errors"]["status"] == "unproven"
    assert "SYNTHETIC_PRIVATE_EXCEPTION" not in json.dumps(row)


import json
import unittest
from tools.rsi_memory_study import native_terminal_errors as classifier
classify = classifier.classify_terminal_events
def mixed_pair():
    return (mixed_stream("permission denied", "connection reset"),
            mixed_stream("connection reset", "permission denied"))


class SyntheticTerminalTests(unittest.TestCase):
    def test_mixed_tool_permission_does_not_contaminate_terminal_connection(self):
        first, second = mixed_pair()
        a, b = classify(first, exit_code=1), classify(second, exit_code=1)
        self.assertEqual(a["category_counts"]["connection_failed"], 1)
        self.assertEqual(a["category_counts"]["permission_denied"], 0)
        self.assertEqual(b["category_counts"]["permission_denied"], 1)
        self.assertEqual(b["category_counts"]["connection_failed"], 0)
        self.assertEqual(a["category_counts_by_event"]["turn.failed"]["connection_failed"], 1)
        self.assertEqual(a["category_counts_by_event"]["error"]["unknown"], 1)
        self.assertEqual(a["termination_observation"], "nonzero_exit_with_failed_turn")

    def test_structured_errno_is_separate_from_terminal_text_pattern(self):
        a = classify(json.dumps({"type": "turn.failed", "error": {"errno": 13}}), exit_code=1)
        b = classify(json.dumps({"type": "turn.failed", "error": {"message": "[Errno 13] permission denied"}}), exit_code=1)
        self.assertEqual(a["structured_errno_counts"]["EACCES"], 1)
        self.assertEqual(a["terminal_message_errno_pattern_counts"]["EACCES"], 0)
        self.assertEqual(b["structured_errno_counts"]["EACCES"], 0)
        self.assertEqual(b["terminal_message_errno_pattern_counts"]["EACCES"], 1)

    def test_auth_quota_connection_are_distinct_closed_code_categories(self):
        for code, expected in (("invalid_api_key", "authentication_failed"),
                               ("quota_exceeded", "provider_quota"),
                               ("ECONNRESET", "connection_failed")):
            with self.subTest(category=expected):
                value = classify(json.dumps({"type": "error", "error": {"code": code}}), exit_code=1)
                self.assertEqual(value["category_counts"][expected], 1)
                self.assertEqual(sum(value["category_counts"].values()), 1)

    def test_arbitrary_payload_values_never_enter_output(self):
        sentinel = "SYNTHETIC_" + "DO_NOT_RETAIN_123456789"
        value = classify(json.dumps({"type": "turn.failed", "error": {
            "code": sentinel, "message": sentinel, "path": sentinel, "body": sentinel,
            "token": sentinel, "errno": 999}}), exit_code=1)
        self.assertNotIn(sentinel, json.dumps(value))
        self.assertEqual(value["category_counts"]["unknown"], 1)
        self.assertEqual(sum(value["structured_errno_counts"].values()), 0)

    def test_tool_or_stderr_permission_is_not_a_terminal_permission(self):
        value = classify(json.dumps({"type": "item.completed", "message": "permission denied"})
                         + '\n{"type":"turn.completed"}', exit_code=0)
        self.assertEqual(sum(value["category_counts"].values()), 0)
        self.assertEqual(value["termination_observation"], "zero_exit_with_completed_turn")

    def test_nonzero_without_supported_terminal_event_is_unknown(self):
        value = classify('{"type":"thread.started"}', exit_code=1)
        self.assertEqual(value["termination_observation"], "nonzero_exit_terminal_unknown")
        self.assertEqual(sum(value["category_counts"].values()), 0)

    def test_unknown_shape_and_bool_errno_do_not_become_an_os_error(self):
        value = classify('{"type":"error","error":{"errno":true}}', exit_code=1)
        self.assertEqual(value["category_counts"]["unknown"], 1)
        self.assertEqual(sum(value["structured_errno_counts"].values()), 0)

    def test_duplicate_json_and_malformed_lines_do_not_leak_values(self):
        value = classify('{"type":"error","type":"turn.failed"}\nnot-json', exit_code=1)
        self.assertEqual(value["malformed_json_lines"], 2)
        self.assertEqual(sum(value["event_counts"].values()), 0)

    def test_error_notice_before_success_does_not_assert_a_failed_turn(self):
        value = classify('{"type":"error","message":"connection reset"}\n{"type":"turn.completed"}', exit_code=0)
        self.assertEqual(value["event_counts"]["turn.failed"], 0)
        self.assertEqual(value["category_counts_by_event"]["error"]["connection_failed"], 1)
        self.assertEqual(sum(value["category_counts_by_event"]["turn.failed"].values()), 0)
        self.assertEqual(value["termination_observation"], "zero_exit_with_completed_turn")

    def test_scan_bounds_are_explicit(self):
        previous = classifier.MAX_LINES
        classifier.MAX_LINES = 1
        try:
            value = classify('{"type":"turn.started"}\n{"type":"turn.failed"}', exit_code=1)
        finally:
            classifier.MAX_LINES = previous
        self.assertTrue(value["scan_truncated"])
        self.assertEqual(value["event_counts"]["turn.failed"], 0)
        self.assertEqual(value["termination_observation"], "nonzero_exit_terminal_unknown")
