"""Finite opt-in tests; no CLI, network, Docker, or provider calls."""
import json
from pathlib import PurePosixPath
from types import SimpleNamespace
import uuid

import pytest

from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from tools.rsi_memory_study import diagnostics as d


def request():
    return AgentProcessRequest(arguments=("/usr/local/bin/claude", "--print", "--output-format", "stream-json",
        "--verbose", "--include-hook-events", "--permission-mode", "bypassPermissions",
        "--dangerously-skip-permissions", "--model", "claude-sonnet-4-5", "--session-id", str(uuid.uuid4()),
        "--", "public input whose text must not be retained"), working_directory=PurePosixPath("."),
        environment=(("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"), ("DISABLE_AUTOUPDATER", "1")))


class Transport:
    model_request_limit_exhausted = False
    def __init__(self, error=None):
        self.error = error
        self.result = AgentProcessResult(exit_code=0, stdout='{"type":"result","secret":"not retained"}\n', stderr="")
    def execute_agent_process(self, req):
        if self.error:
            raise self.error
        return self.result


def parser(monkeypatch, fn):
    import sys
    monkeypatch.setitem(sys.modules,
        "agent_memory_lab.experiment_orchestrator.memory_probe_claude_review_workflow",
        SimpleNamespace(claude_review_native_observation=fn))


def test_default_diagnostics_never_calls_new_parser(monkeypatch, tmp_path):
    parser(monkeypatch, lambda *_: pytest.fail("default used new observer"))
    native = Transport(); rows = []; output = tmp_path / "diagnostics.json"
    result = d.DiagnosticTransport(native, output, rows).execute_agent_process(request())
    assert result is native.result and "claude_review_native" not in rows[0]
    assert rows[0]["claude_public_native_argument"]["input_bytes"] > 0
    assert "not retained" not in output.read_text() and "public input" not in output.read_text()


def test_opt_in_preserves_independent_process_result_and_only_parser_metadata(monkeypatch, tmp_path):
    seen = []
    facts = {"schema": "rsi-memory-v1.claude-review-native/v1", "status": "observed", "input_sha256": "a"*64}
    parser(monkeypatch, lambda args, stdout: seen.append((args, stdout)) or dict(facts))
    native = Transport(); rows = []; req = request()
    result = d.DiagnosticTransport(native, tmp_path / "d.json", rows,
        observe_claude_review_workflow=True).execute_agent_process(req)
    assert result is native.result and seen == [(req.arguments, native.result.stdout)]
    assert rows[0]["claude_review_native"] == facts
    assert "not retained" not in (tmp_path / "d.json").read_text()


def test_opt_in_rejects_wrong_native_shape_without_parser(monkeypatch, tmp_path):
    parser(monkeypatch, lambda *_: pytest.fail("invalid native reached parser"))
    native = Transport(); rows = []
    req = AgentProcessRequest(arguments=("other", "raw body"))
    d.DiagnosticTransport(native, tmp_path / "d.json", rows,
        observe_claude_review_workflow=True).execute_agent_process(req)
    assert rows[0]["claude_review_native"]["error"] == "native_argument_invalid"
    assert not rows[0].get("claude_public_native_argument")


@pytest.mark.parametrize("error_type", [ValueError, CodingAgentError])
def test_parser_shape_failure_stays_unproven_without_altering_solver_result(monkeypatch, tmp_path, error_type):
    def bad(*_):
        raise error_type("sensitive parser context must not be recorded")
    parser(monkeypatch, bad)
    native = Transport(); rows = []
    transport = d.DiagnosticTransport(native, tmp_path / "d.json", rows,
        observe_claude_review_workflow=True)
    assert transport.execute_agent_process(request()) is native.result
    assert rows[0]["claude_review_native"]["error"] == "native_observation_invalid"
    assert not transport.recording_failed
    assert "sensitive parser" not in (tmp_path / "d.json").read_text()


def test_transport_failure_is_never_replaced(monkeypatch, tmp_path):
    parser(monkeypatch, lambda *_: {"schema":"rsi-memory-v1.claude-review-native/v1", "status":"unproven"})
    error = RuntimeError("original transport error"); rows = []
    with pytest.raises(RuntimeError) as caught:
        d.DiagnosticTransport(Transport(error), tmp_path / "d.json", rows,
            observe_claude_review_workflow=True).execute_agent_process(request())
    assert caught.value is error and rows[0]["status"] == "transport_exception"
    assert rows[0]["claude_review_native"]["status"] == "unproven"


@pytest.mark.parametrize("value", [None, 1, "true"])
def test_opt_in_requires_strict_bool(tmp_path, value):
    with pytest.raises(TypeError):
        d.DiagnosticTransport(Transport(), tmp_path / "d.json", [], observe_claude_review_workflow=value)
    with pytest.raises(TypeError):
        d.DiagnosticAgent(SimpleNamespace(), tmp_path / "d.json", observe_claude_review_workflow=value)


def test_agent_session_passes_opt_in_to_actual_transport(monkeypatch, tmp_path):
    parser(monkeypatch, lambda *_: {"schema":"rsi-memory-v1.claude-review-native/v1", "status":"observed"})
    req = request()
    class Session:
        agent_session_id = "logical-session"
        def run_agent_phase(self, phase, transport):
            return transport.execute_agent_process(req)
        def finalize(self, *_):
            return "closed"
    agent = SimpleNamespace(start_coding_task_session=lambda _: Session(), capabilities=None, setup_renderer=None)
    session = d.DiagnosticAgent(agent, tmp_path / "d.json", observe_claude_review_workflow=True).start_coding_task_session(None)
    native = Transport()
    assert session.run_agent_phase(None, native) is native.result
    assert session.agent_session_id == "logical-session" and session.finalize(None, None) == "closed"
    assert json.loads((tmp_path / "d.json").read_text())["processes"][0]["claude_review_native"]["status"] == "observed"
