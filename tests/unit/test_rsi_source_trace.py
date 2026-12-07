"""Source-only tool evidence stays bounded, filtered and observational."""

import json
import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.interfaces.execution_environment import AgentProcessDeadlineExceeded
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentProcessRequest, AgentProcessResult,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
from tools.rsi_memory_study.source_trace import SourceTraceWrapper


def _event(command="python -m pytest tests/public/test_a.py", output="1 failed", exit_code=1, **extra):
    return {"type": "item.completed", "item": {"type": "command_execution",
        "command": command, "aggregated_output": output, "exit_code": exit_code,
        "status": "completed", **extra}}


def _stdout(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


class Delegate:
    capabilities = frozenset()
    setup_renderer = object()
    agent_session_id = "source-logical-session"

    def __init__(self):
        self.starts, self.requests = [], []

    def start_coding_task_session(self, request):
        self.starts.append(request)
        return self

    def run_agent_phase(self, request, transport):
        self.requests.append(request)
        return transport.execute_agent_process(AgentProcessRequest(("codex", "--", "PROMPT_CANARY")))

    def finalize(self, request, transport):
        return "finalized"


class Transport:
    model_request_limit_exhausted = True

    def __init__(self, result):
        self.result, self.requests = result, []

    def execute_agent_process(self, request):
        self.requests.append(request)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _setup(tmp_path, *, secret_filter=None, **limits):
    wrapper = SourceTraceWrapper(tmp_path / "public-tools", source_task=ProbeTask("scenario", "source"),
                                 role="source", **limits)
    guard = secret_filter or RejectingExactValueRunRecordSecretFilter()
    wrapper.bind_secret_filter(guard)
    delegate = Delegate()
    agent = wrapper(delegate)
    request = StartCodingTaskSessionRequest("owned-run", "memory-probe-v1-scenario-source",
                                            "source", 1, "PUBLIC_ISSUE_CANARY")
    session = agent.start_coding_task_session(request)
    return wrapper, delegate, agent, session


def _phase(number=1, *, capture=False):
    return AgentPhaseRequest("owned-run-capture" if capture else f"owned-run-attempt-{number}",
                             "INPUT_CANARY", AttemptPolicy(3, 300))


def _files(wrapper):
    return "\n".join(path.read_text() for path in sorted(wrapper.output.glob("*.json")))


def test_collects_ordered_failed_tool_and_later_success_without_claiming_test_proof(tmp_path):
    wrapper, delegate, agent, session = _setup(tmp_path)
    first = AgentProcessResult(0, _stdout(
        {"type": "thread.started", "thread_id": "THREAD_CANARY"},
        {"type": "item.completed", "item": {"type": "reasoning", "text": "REASONING_CANARY"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "MESSAGE_CANARY"}},
        {"type": "evaluator.result", "output": "HIDDEN_EVALUATOR_CANARY"},
        _event(unknown="UNKNOWN_FIELD_CANARY"),
    ), "STDERR_CANARY")
    assert session.run_agent_phase(_phase(), Transport(first)) is first
    second = AgentProcessResult(0, _stdout(
        {"type": "item.completed", "item": {"type": "file_change", "status": "completed",
            "changes": [{"path": "src/parser.py", "kind": "update", "diff": "DIFF_CANARY"}]}},
        _event(output="1 passed", exit_code=0),
    ), "")
    assert session.run_agent_phase(_phase(2), Transport(second)) is second
    first_file = json.loads((wrapper.output / "turn-01.public-tools.json").read_text())
    second_file = json.loads((wrapper.output / "turn-02.public-tools.json").read_text())
    assert first_file["records"][0]["exit_code"] == 1
    assert second_file["records"][-1]["exit_code"] == 0
    metadata = wrapper.metadata()
    assert metadata["source_learning_episodes"] == 1
    assert metadata["source_identity"] == {"run_id": "owned-run", "agent_session_id": delegate.agent_session_id}
    assert metadata["diagnostic_phases_observed"] == 2
    assert metadata["authoritative_test_results_collected"] is False
    assert "do not prove correctness" in metadata["interpretation"]
    assert agent.capabilities == delegate.capabilities and agent.setup_renderer is delegate.setup_renderer
    assert session.agent_session_id == delegate.agent_session_id
    assert session.finalize(FinalizeCodingTaskSessionRequest("source"), object()) == "finalized"
    text = _files(wrapper)
    for marker in ("THREAD_CANARY", "REASONING_CANARY", "MESSAGE_CANARY", "HIDDEN_EVALUATOR_CANARY",
                   "UNKNOWN_FIELD_CANARY", "STDERR_CANARY", "DIFF_CANARY", "PROMPT_CANARY",
                   "INPUT_CANARY", "PUBLIC_ISSUE_CANARY"):
        assert marker not in text
    assert "pytest" not in json.dumps(metadata)


@pytest.mark.parametrize("identity", [True, 1, None, "", "private / invalid", "x" * 129])
def test_invalid_logical_session_identity_is_not_coerced_or_persisted_and_solver_continues(tmp_path, identity):
    wrapper = SourceTraceWrapper(tmp_path / "public-tools", source_task=ProbeTask("scenario", "source"), role="source")
    wrapper.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    delegate = Delegate()
    delegate.agent_session_id = identity
    session = wrapper(delegate).start_coding_task_session(StartCodingTaskSessionRequest(
        "owned-run", "memory-probe-v1-scenario-source", "source", 1, "public source issue"))
    index = json.loads((wrapper.output / "source-trace-index.json").read_text())
    assert index["source_identity"] is None and index["observation_failed"] is True
    result = AgentProcessResult(0, _stdout(_event()), "")
    assert session.run_agent_phase(_phase(), Transport(result)) is result


def test_capture_and_cli_error_messages_never_become_learning_records(tmp_path, monkeypatch):
    wrapper, delegate, agent, session = _setup(tmp_path)
    monkeypatch.setattr(wrapper.recorder, "observe_process_failure", lambda result: pytest.fail("CLI errors must not be collected"))
    failed_cli = AgentProcessResult(1, _stdout(
        {"type": "error", "message": "CLI_ERROR_CANARY"},
        {"type": "turn.failed", "error": {"message": "TURN_FAILURE_CANARY"}},
        _event(),
    ), "STDERR_CANARY")
    assert session.run_agent_phase(_phase(), Transport(failed_cli)) is failed_cli
    capture = AgentProcessResult(0, _stdout(_event(command="CAPTURE_COMMAND_CANARY")), "")
    assert session.run_agent_phase(_phase(capture=True), Transport(capture)) is capture
    assert len(list(wrapper.output.glob("*.public-tools.json"))) == 1
    assert not list(wrapper.output.glob("*.cli-failure.json"))
    assert wrapper.metadata()["source_learning_episodes"] == 1
    assert wrapper.metadata()["skipped_phases"] == {"capture": 1}
    for marker in ("CLI_ERROR_CANARY", "TURN_FAILURE_CANARY", "CAPTURE_COMMAND_CANARY", "STDERR_CANARY"):
        assert marker not in _files(wrapper)


@pytest.mark.parametrize("location", ["command", "aggregated_output", "unknown"])
def test_same_dynamic_secret_filter_rejects_entire_entry_before_truncation(tmp_path, location):
    guard = RejectingExactValueRunRecordSecretFilter()
    wrapper, delegate, agent, session = _setup(tmp_path, secret_filter=guard, max_field_bytes=4)
    assert wrapper.recorder._secret_filter is guard
    guard.register_secret_values(("SOURCE_SECRET_CANARY",))
    event = _event()
    event["item"][location] = "safe prefix SOURCE_SECRET_CANARY"
    result = AgentProcessResult(0, _stdout(event).replace("SOURCE_SECRET", "\\u0053OURCE_SECRET"), "")
    assert session.run_agent_phase(_phase(), Transport(result)) is result
    assert wrapper.recorder.records == ()
    assert wrapper.metadata()["trace"]["turns"][0]["omissions"] == {"entry_rejected": 1}
    assert "SOURCE_SECRET_CANARY" not in _files(wrapper)


def test_phase_record_byte_and_total_limits_are_explicit(tmp_path):
    wrapper, delegate, agent, session = _setup(tmp_path, max_diagnostic_phases=2,
        max_records_per_phase=1, max_phase_bytes=8192, max_field_bytes=8)
    result = AgentProcessResult(0, _stdout(_event(command="abcdefghijk"), _event(command="second")), "")
    for number in (1, 2, 3):
        assert session.run_agent_phase(_phase(number), Transport(result)) is result
    files = list(wrapper.output.glob("*.public-tools.json"))
    assert len(files) == 2
    assert sum(len(json.loads(path.read_text())["records"]) for path in files) == 2
    assert sum(path.stat().st_size for path in files) <= 2 * 8192
    assert wrapper.metadata()["limits"]["max_total_records"] == 2
    assert wrapper.metadata()["skipped_phases"] == {"unmatched_or_over_limit": 1}
    assert wrapper.recorder.records[0]["command"]["text"] == "abcdefgh"
    assert all(len(path.read_bytes()) <= 8192 for path in files)


def test_partial_stdout_is_collected_without_replacing_original_deadline(tmp_path):
    wrapper, delegate, agent, session = _setup(tmp_path)
    error = AgentProcessDeadlineExceeded("EXCEPTION_CANARY", partial_stdout=_stdout(_event()))
    with pytest.raises(AgentProcessDeadlineExceeded) as raised:
        session.run_agent_phase(_phase(), Transport(error))
    assert raised.value is error
    assert wrapper.metadata()["trace"]["turns"][0]["partial_process_count"] == 1
    assert "EXCEPTION_CANARY" not in _files(wrapper)


def test_observation_failure_never_changes_solver_result_or_error(tmp_path, monkeypatch):
    wrapper, delegate, agent, session = _setup(tmp_path)
    monkeypatch.setattr(wrapper.recorder, "observe_stdout", lambda *args, **kwargs: (_ for _ in ()).throw(
        OSError("OBSERVATION_PRIVATE_CANARY")))
    result = AgentProcessResult(0, _stdout(_event()), "")
    assert session.run_agent_phase(_phase(), Transport(result)) is result
    error = AgentProcessDeadlineExceeded("ORIGINAL_PRIVATE_CANARY", partial_stdout=_stdout(_event()))
    with pytest.raises(AgentProcessDeadlineExceeded) as raised:
        session.run_agent_phase(_phase(2), Transport(error))
    assert raised.value is error
    assert wrapper.metadata()["observation_failed"] is True
    assert "PRIVATE_CANARY" not in _files(wrapper)


def test_recorder_start_failure_retains_one_episode_and_solver_semantics(tmp_path, monkeypatch):
    wrapper, delegate, agent, session = _setup(tmp_path)
    monkeypatch.setattr(wrapper.recorder, "begin_turn", lambda number: (_ for _ in ()).throw(
        OSError("PRIVATE_START_FAILURE")))
    result = AgentProcessResult(0, _stdout(_event()), "")
    assert session.run_agent_phase(_phase(), Transport(result)) is result
    metadata = json.loads((wrapper.output / "source-trace-index.json").read_text())
    assert metadata["source_learning_episodes"] == 1
    assert metadata["diagnostic_phases_seen"] == 1
    assert metadata["diagnostic_phases_observed"] == 0
    assert metadata["observation_failed"] is True
    assert not list(wrapper.output.glob("*.public-tools.json"))
    assert "PRIVATE_START_FAILURE" not in _files(wrapper)


def test_source_role_task_binding_and_single_use_are_enforced(tmp_path):
    task = ProbeTask("scenario", "source")
    with pytest.raises(ValueError, match="source task"):
        SourceTraceWrapper(tmp_path, source_task=task, role="target")
    with pytest.raises(ValueError, match="only Codex"):
        SourceTraceWrapper(tmp_path, source_task=task, role="source", agent_id="claude-code")
    wrapper = SourceTraceWrapper(tmp_path, source_task=task, role="source")
    with pytest.raises(RuntimeError, match="secret filter"):
        wrapper(Delegate())
    guard = RejectingExactValueRunRecordSecretFilter()
    wrapper.bind_secret_filter(guard)
    with pytest.raises(ValueError, match="different run"):
        wrapper.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    delegate = Delegate()
    agent = wrapper(delegate)
    with pytest.raises(ValueError, match="declared source"):
        agent.start_coding_task_session(StartCodingTaskSessionRequest("run", "target-scenario", "target", 1, "issue"))
    assert delegate.starts == []
    with pytest.raises(ValueError, match="reused"):
        wrapper(delegate)
