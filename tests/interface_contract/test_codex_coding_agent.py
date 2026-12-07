from __future__ import annotations

import hashlib
import json
from inspect import signature

import pytest

from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
    CodingAgentError,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
    AgentProcessDeadlineExceeded,
    AgentProcessOutputLimitExceeded,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    AgentProcessResult,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)
from agent_memory_lab.models.policies import AttemptPolicy


def codex_output(thread_id: str, *, tool_actions: int = 0) -> str:
    events: list[dict[str, object]] = [
        {"type": "thread.started", "thread_id": thread_id},
        {"type": "turn.started"},
    ]
    events.extend(
        {
            "type": "item.completed",
            "item": {"id": f"tool-{index}", "type": "command_execution"},
        }
        for index in range(tool_actions)
    )
    events.append(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 3, "cached_input_tokens": 0, "output_tokens": 2},
        }
    )
    return "".join(json.dumps(event) + "\n" for event in events)


class SequencedTransport(AgentProcessTransport):
    def __init__(self, results: list[AgentProcessResult]) -> None:
        self._results = iter(results)
        self.requests: list[AgentProcessRequest] = []

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        self.requests.append(request)
        return next(self._results)


class RequestCapExhaustedTransport(SequencedTransport):
    @property
    def model_request_limit_exhausted(self) -> bool:
        return True


def start_session(
    agent: CodexCodingAgent,
    coding_task_id: str = "task-1",
    initial_input: str = "Implement the task.",
):
    return agent.start_coding_task_session(
        StartCodingTaskSessionRequest(
            benchmark_run_id="run-1",
            scenario_id="scenario-1",
            coding_task_id=coding_task_id,
            task_position=1,
            initial_input=initial_input,
        )
    )


def phase(attempt_id: str, input_text: str) -> AgentPhaseRequest:
    return AgentPhaseRequest(attempt_id, input_text, AttemptPolicy())


def output_limit_error(partial_stdout: str) -> AgentProcessOutputLimitExceeded:
    stdout_bytes = partial_stdout.encode("utf-8")
    return AgentProcessOutputLimitExceeded(
        "synthetic output limit",
        partial_stdout=partial_stdout,
        partial_stderr="",
        output_evidence=AgentProcessOutputEvidence(
            output_limit_bytes=len(stdout_bytes),
            stdout=AgentProcessStreamCaptureEvidence(
                len(stdout_bytes) + 1,
                len(stdout_bytes),
                hashlib.sha256(stdout_bytes + b"x").hexdigest(),
                True,
            ),
            stderr=AgentProcessStreamCaptureEvidence(
                0,
                0,
                hashlib.sha256(b"").hexdigest(),
                True,
            ),
            output_limit_exceeded=True,
            termination_requested=True,
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        ),
    )


def test_codex_creates_one_thread_then_resumes_it_for_the_next_attempt() -> None:
    agent = CodexCodingAgent(executable="codex-fixture", model="gpt-test")
    session = start_session(agent)
    transport = SequencedTransport(
        [
            AgentProcessResult(0, codex_output("thread-123", tool_actions=1), ""),
            AgentProcessResult(0, codex_output("thread-123"), ""),
        ]
    )

    first = session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    second = session.run_agent_phase(phase("attempt-2", "Fix the visible failure."), transport)

    assert first.agent_session_id == second.agent_session_id == session.agent_session_id
    assert first.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert first.model_turn_count == 1
    assert first.tool_action_count == 1
    assert transport.requests[0].arguments == (
        "codex-fixture",
        "--ask-for-approval",
        "never",
        "--sandbox",
        "read-only",
        "exec",
        "--json",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--model",
        "gpt-test",
        "--",
        "Implement the task.",
    )
    assert transport.requests[1].arguments == (
        "codex-fixture",
        "--ask-for-approval",
        "never",
        "--sandbox",
        "read-only",
        "exec",
        "resume",
        "--json",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--model",
        "gpt-test",
        "thread-123",
        "--",
        "Fix the visible failure.",
    )
    assert all(
        "timeout" not in argument
        for request in transport.requests
        for argument in request.arguments
    )


def test_codex_treats_leading_dash_inputs_as_prompts_on_start_and_resume() -> None:
    session = start_session(
        CodexCodingAgent(executable="codex-fixture"),
        initial_input="--help",
    )
    transport = SequencedTransport(
        [
            AgentProcessResult(0, codex_output("thread-123"), ""),
            AgentProcessResult(0, codex_output("thread-123"), ""),
        ]
    )

    session.run_agent_phase(phase("attempt-1", "--help"), transport)
    session.run_agent_phase(
        phase("attempt-2", "--dangerously-bypass-approvals-and-sandbox"),
        transport,
    )

    assert transport.requests[0].arguments[-2:] == ("--", "--help")
    assert transport.requests[1].arguments[-3:] == (
        "thread-123",
        "--",
        "--dangerously-bypass-approvals-and-sandbox",
    )


def test_codex_keeps_workspace_write_and_hook_trust_blocked_with_external_isolation() -> None:
    assert "external_hook_hashes_verified" not in signature(CodexCodingAgent).parameters

    session = start_session(
        CodexCodingAgent(
            executable="codex-fixture",
            externally_sandboxed=True,
        )
    )
    transport = SequencedTransport(
        [
            AgentProcessResult(0, codex_output("thread-123"), ""),
            AgentProcessResult(0, codex_output("thread-123"), ""),
        ]
    )

    session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(phase("attempt-2", "Fix the task."), transport)

    expected_prefix = (
        "codex-fixture",
        "--ask-for-approval",
        "never",
        "--sandbox",
        "workspace-write",
        "exec",
    )
    assert all(request.arguments[:6] == expected_prefix for request in transport.requests)
    assert transport.requests[0].arguments[6] == "--json"
    assert transport.requests[1].arguments[6:8] == ("resume", "--json")
    assert all(
        "--dangerously-bypass-approvals-and-sandbox" not in request.arguments
        for request in transport.requests
    )
    assert all(
        "--dangerously-bypass-hook-trust" not in request.arguments for request in transport.requests
    )


@pytest.mark.parametrize(
    "lifecycle_event",
    ("item.started", "item.updated", "item.completed"),
)
def test_codex_counts_a_tool_action_from_each_item_lifecycle_event(
    lifecycle_event: str,
) -> None:
    events = (
        {"type": "thread.started", "thread_id": "thread-123"},
        {"type": "turn.started"},
        {
            "type": lifecycle_event,
            "item": {"id": "tool-1", "type": "command_execution"},
        },
        {"type": "turn.completed"},
    )
    output = "".join(json.dumps(event) + "\n" for event in events)
    session = start_session(CodexCodingAgent(executable="codex-fixture"))

    result = session.run_agent_phase(
        phase("attempt-1", "Implement the task."),
        SequencedTransport([AgentProcessResult(0, output, "")]),
    )

    assert result.tool_action_count == 1


def test_codex_deduplicates_a_tool_across_its_item_lifecycle() -> None:
    events: list[dict[str, object]] = [
        {"type": "thread.started", "thread_id": "thread-123"},
        {"type": "turn.started"},
    ]
    events.extend(
        {
            "type": lifecycle_event,
            "item": {"id": "tool-1", "type": "command_execution"},
        }
        for lifecycle_event in ("item.started", "item.updated", "item.completed")
    )
    events.append({"type": "turn.completed"})
    output = "".join(json.dumps(event) + "\n" for event in events)
    session = start_session(CodexCodingAgent(executable="codex-fixture"))

    result = session.run_agent_phase(
        phase("attempt-1", "Implement the task."),
        SequencedTransport([AgentProcessResult(0, output, "")]),
    )

    assert result.tool_action_count == 1


def test_codex_counts_exact_v0144_collab_tool_call_as_one_tool_action() -> None:
    events: list[dict[str, object]] = [
        {"type": "thread.started", "thread_id": "thread-123"},
        {"type": "turn.started"},
    ]
    events.extend(
        {
            "type": lifecycle_event,
            "item": {"id": "collab-1", "type": "collab_tool_call"},
        }
        for lifecycle_event in ("item.started", "item.updated", "item.completed")
    )
    events.append({"type": "turn.completed"})
    output = "".join(json.dumps(event) + "\n" for event in events)
    session = start_session(CodexCodingAgent(executable="codex-fixture"))

    result = session.run_agent_phase(
        phase("attempt-1", "Implement the task."),
        SequencedTransport([AgentProcessResult(0, output, "")]),
    )

    assert result.tool_action_count == 1


def test_codex_accepts_exact_v0144_nonfatal_error_item_without_tool_count() -> None:
    events = (
        {"type": "thread.started", "thread_id": "thread-123"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"id": "error-1", "type": "error"},
        },
        {"type": "turn.completed"},
    )
    output = "".join(json.dumps(event) + "\n" for event in events)
    session = start_session(CodexCodingAgent(executable="codex-fixture"))

    result = session.run_agent_phase(
        phase("attempt-1", "Implement the task."),
        SequencedTransport([AgentProcessResult(0, output, "")]),
    )

    assert result.tool_action_count == 0


def test_codex_rejects_an_unknown_item_lifecycle_type() -> None:
    events = (
        {"type": "thread.started", "thread_id": "thread-123"},
        {"type": "turn.started"},
        {
            "type": "item.started",
            "item": {"id": "item-1", "type": "future_unknown_item"},
        },
        {"type": "turn.completed"},
    )
    output = "".join(json.dumps(event) + "\n" for event in events)
    session = start_session(CodexCodingAgent(executable="codex-fixture"))

    with pytest.raises(AgentOutputParserError, match="Codex output schema") as error:
        session.run_agent_phase(
            phase("attempt-1", "Implement the task."),
            SequencedTransport([AgentProcessResult(0, output, "")]),
        )

    assert error.value.safe_reason_code == "tool_action_schema_invalid"


def test_codex_rejects_a_changed_thread_identity_on_resume() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    transport = SequencedTransport(
        [
            AgentProcessResult(0, codex_output("thread-123"), ""),
            AgentProcessResult(0, codex_output("thread-other"), ""),
        ]
    )
    session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)

    with pytest.raises(
        AgentSessionContinuityError,
        match="Codex thread identity changed",
    ):
        session.run_agent_phase(phase("attempt-2", "Try again."), transport)


def test_codex_maps_malformed_output_and_nonzero_exit_to_typed_failures() -> None:
    parser_session = start_session(CodexCodingAgent(executable="codex-fixture"))
    parser_transport = SequencedTransport(
        [
            AgentProcessResult(
                0,
                json.dumps({"type": "thread.started", "thread_id": "thread-parser"})
                + "\nnot-json\n",
                "",
            )
        ]
    )

    with pytest.raises(AgentOutputParserError, match="Codex output schema"):
        parser_session.run_agent_phase(
            phase("attempt-parser", "Implement the task."), parser_transport
        )

    transport_session = start_session(CodexCodingAgent(executable="codex-fixture"), "task-2")
    transport = SequencedTransport(
        [AgentProcessResult(17, codex_output("thread-transport"), "sensitive provider stderr")]
    )
    with pytest.raises(AgentTransportError, match="Codex process exited unsuccessfully") as error:
        transport_session.run_agent_phase(
            phase("attempt-transport", "Implement the task."), transport
        )
    assert "sensitive provider stderr" not in str(error.value)


def test_codex_accepts_one_failed_turn_only_at_authoritative_request_cap() -> None:
    events = (
        {"type": "thread.started", "thread_id": "thread-capped"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"id": "tool-capped", "type": "command_execution"},
        },
        {"type": "turn.failed", "error": {"message": "PRIVATE_PROVIDER_DETAIL"}},
    )
    capped_output = "".join(json.dumps(event) + "\n" for event in events)

    capped_session = start_session(CodexCodingAgent(executable="codex-fixture"))
    result = capped_session.run_agent_phase(
        phase("attempt-capped", "Implement the task."),
        RequestCapExhaustedTransport(
            [AgentProcessResult(17, capped_output, "PRIVATE_PROVIDER_STDERR")]
        ),
    )

    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 1
    assert result.tool_action_count == 1

    uncapped_session = start_session(CodexCodingAgent(executable="codex-fixture"))
    with pytest.raises(AgentTransportError, match="Codex process exited unsuccessfully"):
        uncapped_session.run_agent_phase(
            phase("attempt-uncapped", "Implement the task."),
            SequencedTransport(
                [AgentProcessResult(17, capped_output, "PRIVATE_PROVIDER_STDERR")]
            ),
        )


def test_codex_fails_closed_when_a_process_result_has_no_provider_thread() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    transport = SequencedTransport([AgentProcessResult(17, "", "sensitive provider stderr")])

    with pytest.raises(
        AgentTransportError,
        match="Codex process exited unsuccessfully",
    ) as error:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)

    assert "sensitive provider stderr" not in str(error.value)


@pytest.mark.parametrize(
    "transport_error",
    (RuntimeError("sensitive transport failure"),),
)
def test_codex_fails_closed_when_transport_cannot_return_thread_evidence(
    transport_error: Exception,
) -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))

    class RaisingTransport(AgentProcessTransport):
        def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
            del request
            raise transport_error

    with pytest.raises(
        AgentTransportError,
        match="Codex process transport failed",
    ) as error:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), RaisingTransport())

    assert "sensitive" not in str(error.value)
    assert error.value.__cause__ is transport_error


def test_codex_preserves_typed_agent_phase_deadline() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    deadline = AgentPhaseDeadlineExceeded("typed Agent deadline")

    class DeadlineTransport(AgentProcessTransport):
        def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
            del request
            raise deadline

    with pytest.raises(AgentPhaseDeadlineExceeded) as raised:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), DeadlineTransport())

    assert raised.value is deadline


def test_codex_fails_closed_after_a_first_deadline_without_a_thread_id() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    deadline = AgentPhaseDeadlineExceeded("typed Agent deadline")

    class DeadlineTransport(AgentProcessTransport):
        def __init__(self) -> None:
            self.requests: list[AgentProcessRequest] = []

        def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
            self.requests.append(request)
            raise deadline

    transport = DeadlineTransport()

    with pytest.raises(AgentPhaseDeadlineExceeded):
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    with pytest.raises(
        AgentSessionContinuityError,
        match="Codex provider thread could not be proven",
    ):
        session.run_agent_phase(
            phase("attempt-2", "Continue after the deadline."),
            transport,
        )

    assert len(transport.requests) == 1
    assert "resume" not in transport.requests[0].arguments


def test_codex_resumes_a_thread_observed_before_its_first_process_deadline() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    deadline = AgentProcessDeadlineExceeded(
        "typed Agent process deadline",
        partial_stdout=json.dumps(
            {"type": "thread.started", "thread_id": "thread-before-first-deadline"}
        ),
    )

    class FirstAttemptDeadlineTransport(AgentProcessTransport):
        def __init__(self) -> None:
            self.requests: list[AgentProcessRequest] = []

        def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
            call_index = len(self.requests)
            self.requests.append(request)
            if call_index == 0:
                raise deadline
            return AgentProcessResult(
                0,
                codex_output("thread-before-first-deadline"),
                "",
            )

    transport = FirstAttemptDeadlineTransport()

    with pytest.raises(AgentProcessDeadlineExceeded) as raised:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(
        phase("attempt-2", "Continue after the deadline."),
        transport,
    )

    assert raised.value is deadline
    assert "resume" not in transport.requests[0].arguments
    assert "resume" in transport.requests[1].arguments
    assert "thread-before-first-deadline" in transport.requests[1].arguments


def test_codex_preserves_typed_output_limit_and_resumes_observed_thread() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    error = output_limit_error(
        json.dumps({"type": "thread.started", "thread_id": "thread-before-output-limit"})
    )

    class OutputLimitThenSuccessTransport(AgentProcessTransport):
        def __init__(self) -> None:
            self.requests: list[AgentProcessRequest] = []

        def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
            self.requests.append(request)
            if len(self.requests) == 1:
                raise error
            return AgentProcessResult(0, codex_output("thread-before-output-limit"), "")

    transport = OutputLimitThenSuccessTransport()

    with pytest.raises(AgentProcessOutputLimitExceeded) as raised:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(phase("attempt-2", "Continue after the limit."), transport)

    assert raised.value is error
    assert "resume" not in transport.requests[0].arguments
    assert "resume" in transport.requests[1].arguments
    assert "thread-before-output-limit" in transport.requests[1].arguments


def test_codex_resumes_the_observed_thread_after_a_later_deadline() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    deadline = AgentPhaseDeadlineExceeded("typed Agent deadline")

    class DeadlineOnSecondAttemptTransport(AgentProcessTransport):
        def __init__(self) -> None:
            self.requests: list[AgentProcessRequest] = []

        def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
            call_index = len(self.requests)
            self.requests.append(request)
            if call_index == 1:
                raise deadline
            return AgentProcessResult(0, codex_output("thread-before-deadline"), "")

    transport = DeadlineOnSecondAttemptTransport()

    session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    with pytest.raises(AgentPhaseDeadlineExceeded):
        session.run_agent_phase(phase("attempt-2", "Try until the deadline."), transport)
    session.run_agent_phase(phase("attempt-3", "Continue after the deadline."), transport)

    for request in transport.requests[1:]:
        assert "resume" in request.arguments
        assert "thread-before-deadline" in request.arguments


def test_codex_resumes_an_observed_thread_after_a_nonzero_exit() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    transport = SequencedTransport(
        [
            AgentProcessResult(17, codex_output("thread-before-error"), ""),
            AgentProcessResult(0, codex_output("thread-before-error"), ""),
        ]
    )

    with pytest.raises(AgentTransportError):
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(phase("attempt-2", "Resume after provider error."), transport)

    assert "resume" in transport.requests[1].arguments
    assert "thread-before-error" in transport.requests[1].arguments


def test_codex_finalization_is_idempotent_and_never_executes_a_process() -> None:
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    transport = SequencedTransport([])

    first = session.finalize(FinalizeCodingTaskSessionRequest("task-1"), transport)
    second = session.finalize(FinalizeCodingTaskSessionRequest("task-1"), transport)

    assert first == second
    assert first.finalized is True
    assert first.model_usage == 0
    assert transport.requests == []


def test_codex_starts_a_fresh_logical_session_for_the_next_coding_task() -> None:
    agent = CodexCodingAgent(executable="codex-fixture")

    first = start_session(agent, "task-1")
    second = start_session(agent, "task-2")

    assert first.agent_session_id != second.agent_session_id


@pytest.fixture
def synthetic_transport_only(monkeypatch):
    """These failure repros must never execute a CLI or contact a provider."""
    import socket
    import subprocess

    def forbidden(*_args, **_kwargs):
        pytest.fail("synthetic transport test attempted an external process or socket")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)


@pytest.mark.parametrize("error_type", (AgentTransportError, CodingAgentError, AgentOutputParserError, AgentSessionContinuityError))
def test_codex_preserves_typed_transport_coding_agent_error(synthetic_transport_only, error_type):
    expected = error_type("safe typed transport failure", safe_reason_code="event_schema_invalid")

    class RaisingTransport(AgentProcessTransport):
        def execute_agent_process(self, request):
            raise expected

    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    with pytest.raises(error_type) as observed:
        session.run_agent_phase(phase("attempt-typed", "Implement the task."), RaisingTransport())
    assert observed.value is expected
    assert observed.value.safe_reason_code == "event_schema_invalid"


def test_codex_unexpected_transport_failure_keeps_cause_without_copying_its_text(synthetic_transport_only):
    cause = RuntimeError("SYNTHETIC_SECRET_DO_NOT_COPY")

    class RaisingTransport(AgentProcessTransport):
        def __init__(self):
            self.calls = 0

        def execute_agent_process(self, request):
            self.calls += 1
            raise cause

    transport = RaisingTransport()
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    with pytest.raises(AgentTransportError) as observed:
        session.run_agent_phase(phase("attempt-error", "Implement the task."), transport)
    assert str(observed.value) == "Codex process transport failed"
    assert observed.value.__cause__ is cause
    assert "SYNTHETIC_SECRET" not in str(observed.value)
    with pytest.raises(AgentSessionContinuityError):
        session.run_agent_phase(phase("attempt-later", "Try again."), transport)
    assert transport.calls == 1


@pytest.mark.parametrize("request_capped", (False, True))
def test_codex_nonzero_without_thread_reports_exit_before_missing_identity(synthetic_transport_only, request_capped):
    transport_type = RequestCapExhaustedTransport if request_capped else SequencedTransport
    transport = transport_type([AgentProcessResult(17,
        json.dumps({"type": "turn.failed", "error": {"message": "SYNTHETIC_STDOUT_SECRET"}}),
        "SYNTHETIC_STDERR_SECRET")])
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    with pytest.raises(AgentTransportError) as observed:
        session.run_agent_phase(phase("attempt-exit", "Implement the task."), transport)
    assert str(observed.value) == "Codex process exited unsuccessfully"
    assert not hasattr(observed.value, "partial_stdout") and not hasattr(observed.value, "partial_stderr")
    with pytest.raises(AgentSessionContinuityError):
        session.run_agent_phase(phase("attempt-later", "Try again."), transport)
    assert len(transport.requests) == 1


def test_codex_nonzero_still_rejects_a_proven_changed_thread(synthetic_transport_only):
    transport = SequencedTransport([
        AgentProcessResult(0, codex_output("thread-original"), ""),
        AgentProcessResult(17, codex_output("thread-changed"), "SYNTHETIC_STDERR_SECRET"),
    ])
    session = start_session(CodexCodingAgent(executable="codex-fixture"))
    session.run_agent_phase(phase("attempt-first", "Implement the task."), transport)
    with pytest.raises(AgentSessionContinuityError, match="thread identity changed") as observed:
        session.run_agent_phase(phase("attempt-second", "Try again."), transport)
    assert "SYNTHETIC_STDERR_SECRET" not in str(observed.value)
