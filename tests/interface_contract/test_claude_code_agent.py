from __future__ import annotations

import hashlib
import json
from collections.abc import Callable

import pytest

from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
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


def claude_output(session_id: str, *, tool_actions: int = 0) -> str:
    content = [
        {"type": "tool_use", "id": f"tool-{index}", "name": "Bash", "input": {}}
        for index in range(tool_actions)
    ]
    events = [
        {"type": "system", "subtype": "init", "session_id": session_id},
        {"type": "assistant", "message": {"content": content}},
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "session_id": session_id,
            "num_turns": 1,
        },
    ]
    return "".join(json.dumps(event) + "\n" for event in events)


def claude_init_output(session_id: str) -> str:
    return json.dumps({"type": "system", "subtype": "init", "session_id": session_id}) + "\n"


class SequencedTransport(AgentProcessTransport):
    def __init__(self, results: list[AgentProcessResult]) -> None:
        self._results = iter(results)
        self.requests: list[AgentProcessRequest] = []

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        self.requests.append(request)
        return next(self._results)


class RespondingTransport(AgentProcessTransport):
    def __init__(
        self,
        responder: Callable[[AgentProcessRequest, int], AgentProcessResult],
    ) -> None:
        self._responder = responder
        self.requests: list[AgentProcessRequest] = []

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        call_index = len(self.requests)
        self.requests.append(request)
        return self._responder(request, call_index)


def start_session(
    agent: ClaudeCodeAgent,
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


def output_limit_error() -> AgentProcessOutputLimitExceeded:
    return AgentProcessOutputLimitExceeded(
        "synthetic output limit",
        partial_stdout="x",
        partial_stderr="",
        output_evidence=AgentProcessOutputEvidence(
            output_limit_bytes=1,
            stdout=AgentProcessStreamCaptureEvidence(
                2,
                1,
                hashlib.sha256(b"xx").hexdigest(),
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


def test_claude_code_uses_one_provider_session_across_two_headless_attempts() -> None:
    agent = ClaudeCodeAgent(executable="claude-fixture", model="claude-test")
    session = start_session(agent)

    def echo_provider_session(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        flag = "--session-id" if call_index == 0 else "--resume"
        provider_session_id = request.arguments[request.arguments.index(flag) + 1]
        return AgentProcessResult(
            0,
            claude_output(provider_session_id, tool_actions=2 if call_index == 0 else 0),
            "",
        )

    transport = RespondingTransport(echo_provider_session)
    first = session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    second = session.run_agent_phase(phase("attempt-2", "Fix the visible failure."), transport)

    first_provider_session = transport.requests[0].arguments[
        transport.requests[0].arguments.index("--session-id") + 1
    ]

    assert first.agent_session_id == second.agent_session_id == session.agent_session_id
    assert first.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert first.model_turn_count == 1
    assert first.tool_action_count == 2
    assert transport.requests[0].arguments == (
        "claude-fixture",
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-hook-events",
        "--permission-mode",
        "dontAsk",
        "--tools=",
        "--model",
        "claude-test",
        "--session-id",
        first_provider_session,
        "--",
        "Implement the task.",
    )
    assert transport.requests[1].arguments == (
        "claude-fixture",
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-hook-events",
        "--permission-mode",
        "dontAsk",
        "--tools=",
        "--model",
        "claude-test",
        "--resume",
        first_provider_session,
        "--",
        "Fix the visible failure.",
    )
    assert all(
        "timeout" not in argument
        for request in transport.requests
        for argument in request.arguments
    )


def test_claude_code_treats_leading_dash_inputs_as_prompts_on_start_and_resume() -> None:
    session = start_session(
        ClaudeCodeAgent(executable="claude-fixture"),
        initial_input="--help",
    )

    def echo_provider_session(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        flag = "--session-id" if call_index == 0 else "--resume"
        provider_session_id = request.arguments[request.arguments.index(flag) + 1]
        return AgentProcessResult(0, claude_output(provider_session_id), "")

    transport = RespondingTransport(echo_provider_session)

    session.run_agent_phase(phase("attempt-1", "--help"), transport)
    session.run_agent_phase(phase("attempt-2", "--safe-mode"), transport)

    assert transport.requests[0].arguments[-2:] == ("--", "--help")
    assert transport.requests[1].arguments[-2:] == ("--", "--safe-mode")


def test_claude_code_permission_bypass_requires_an_external_sandbox() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture", externally_sandboxed=True))
    transport = RespondingTransport(
        lambda request, call_index: AgentProcessResult(
            0,
            claude_output(request.arguments[request.arguments.index("--session-id") + 1]),
            "",
        )
    )

    session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)

    arguments = transport.requests[0].arguments
    assert "--dangerously-skip-permissions" in arguments
    assert arguments[arguments.index("--permission-mode") + 1] == "bypassPermissions"
    assert "--tools" not in arguments


def test_claude_code_rejects_provider_session_identity_divergence() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    transport = RespondingTransport(
        lambda request, call_index: AgentProcessResult(
            0, claude_output("different-provider-session"), ""
        )
    )

    with pytest.raises(
        AgentSessionContinuityError,
        match="Claude Code session identity changed",
    ):
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)


def test_claude_code_maps_malformed_output_and_failed_process_to_typed_errors() -> None:
    parser_session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    parser_transport = RespondingTransport(
        lambda request, call_index: AgentProcessResult(
            0,
            claude_init_output(request.arguments[request.arguments.index("--session-id") + 1])
            + "not-json\n",
            "",
        )
    )
    with pytest.raises(AgentOutputParserError, match="Claude Code output schema"):
        parser_session.run_agent_phase(
            phase("attempt-parser", "Implement the task."), parser_transport
        )

    transport_session = start_session(ClaudeCodeAgent(executable="claude-fixture"), "task-2")
    transport = RespondingTransport(
        lambda request, call_index: AgentProcessResult(
            17,
            claude_init_output(
                request.arguments[request.arguments.index("--session-id") + 1]
            ),
            "sensitive provider stderr",
        )
    )
    with pytest.raises(
        AgentTransportError,
        match="Claude Code process exited unsuccessfully",
    ) as error:
        transport_session.run_agent_phase(
            phase("attempt-transport", "Implement the task."), transport
        )
    assert "sensitive provider stderr" not in str(error.value)


def test_claude_code_accepts_a_canonical_success_result_despite_wrapper_exit() -> None:
    """A sealed provider success outranks a later wrapper-process exit status."""

    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    transport = RespondingTransport(
        lambda request, call_index: AgentProcessResult(
            17,
            claude_output(request.arguments[request.arguments.index("--session-id") + 1]),
            "sensitive wrapper stderr",
        )
    )

    result = session.run_agent_phase(
        phase("attempt-success-before-wrapper-exit", "Implement the task."),
        transport,
    )

    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 1


def test_claude_code_nonzero_exit_exposes_payload_free_result_rejection_reason() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))

    def rejected_success(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        del call_index
        session_id = request.arguments[request.arguments.index("--session-id") + 1]
        events = [
            {"type": "system", "subtype": "init", "session_id": session_id},
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "session_id": session_id,
                "num_turns": 100,
            },
        ]
        return AgentProcessResult(
            17,
            "".join(json.dumps(event) + "\n" for event in events),
            "PRIVATE_PROVIDER_STDERR",
        )

    with pytest.raises(AgentTransportError) as raised:
        session.run_agent_phase(
            phase("attempt-rejected-success", "Implement the task."),
            RespondingTransport(rejected_success),
        )

    assert raised.value.safe_reason_code == "result_status_invalid"
    assert "PRIVATE_PROVIDER_STDERR" not in str(raised.value)


def test_claude_code_accepts_an_exactly_replayed_success_result() -> None:
    """The pinned CLI may replay one identical terminal event in stream JSON."""

    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))

    def replayed_result(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        del call_index
        session_id = request.arguments[request.arguments.index("--session-id") + 1]
        result = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "session_id": session_id,
            "num_turns": 3,
        }
        events = [
            {"type": "system", "subtype": "init", "session_id": session_id},
            result,
            {"type": "system", "subtype": "init", "session_id": session_id},
            dict(result),
        ]
        return AgentProcessResult(
            0,
            "".join(json.dumps(event) + "\n" for event in events),
            "",
        )

    result = session.run_agent_phase(
        phase("attempt-replayed-result", "Implement the task."),
        RespondingTransport(replayed_result),
    )

    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 3


def test_claude_code_rejects_divergent_multiple_success_results() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))

    def divergent_results(
        request: AgentProcessRequest,
        call_index: int,
    ) -> AgentProcessResult:
        del call_index
        session_id = request.arguments[request.arguments.index("--session-id") + 1]
        events = [
            {"type": "system", "subtype": "init", "session_id": session_id},
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "session_id": session_id,
                "num_turns": 1,
            },
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "session_id": session_id,
                "num_turns": 2,
            },
        ]
        return AgentProcessResult(
            0,
            "".join(json.dumps(event) + "\n" for event in events),
            "",
        )

    with pytest.raises(AgentOutputParserError) as raised:
        session.run_agent_phase(
            phase("attempt-divergent-results", "Implement the task."),
            RespondingTransport(divergent_results),
        )

    assert raised.value.safe_reason_code == "result_cardinality_invalid"


def test_claude_code_accepts_result_error_flag_only_at_authoritative_request_cap() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))

    class ExhaustedTransport(RespondingTransport):
        @property
        def model_request_limit_exhausted(self) -> bool:
            return True

    def capped_result(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        del call_index
        session_id = request.arguments[request.arguments.index("--session-id") + 1]
        events = [
            {"type": "system", "subtype": "init", "session_id": session_id},
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "session_id": session_id,
                "num_turns": 100,
            },
        ]
        return AgentProcessResult(
            17,
            "".join(json.dumps(event) + "\n" for event in events),
            "PRIVATE_PROVIDER_STDERR",
        )

    result = session.run_agent_phase(
        phase("attempt-request-cap", "Implement the task."),
        ExhaustedTransport(capped_result),
    )

    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 100


def test_claude_code_fails_closed_when_a_process_result_has_no_provider_session() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    transport = SequencedTransport([AgentProcessResult(17, "", "sensitive provider stderr")])

    with pytest.raises(
        AgentSessionContinuityError,
        match="Claude Code provider session could not be proven",
    ) as error:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)

    assert "sensitive provider stderr" not in str(error.value)


@pytest.mark.parametrize(
    "transport_error",
    (RuntimeError("sensitive transport failure"),),
)
def test_claude_code_fails_closed_when_transport_cannot_return_session_evidence(
    transport_error: Exception,
) -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    transport = RespondingTransport(
        lambda request, call_index: (_ for _ in ()).throw(transport_error)
    )

    with pytest.raises(
        AgentSessionContinuityError,
        match="Claude Code provider session could not be proven",
    ) as error:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)

    assert "sensitive" not in str(error.value)


def test_claude_code_preserves_typed_agent_phase_deadline() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    deadline = AgentPhaseDeadlineExceeded("typed Agent deadline")
    transport = RespondingTransport(lambda request, call_index: (_ for _ in ()).throw(deadline))

    with pytest.raises(AgentPhaseDeadlineExceeded) as raised:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)

    assert raised.value is deadline


def test_claude_code_resumes_its_preallocated_session_after_the_first_deadline() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    deadline = AgentPhaseDeadlineExceeded("typed Agent deadline")

    def deadline_then_resume(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        if call_index == 0:
            raise deadline
        provider_session_id = request.arguments[request.arguments.index("--resume") + 1]
        return AgentProcessResult(0, claude_output(provider_session_id), "")

    transport = RespondingTransport(deadline_then_resume)

    with pytest.raises(AgentPhaseDeadlineExceeded):
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(
        phase("attempt-2", "Continue after the deadline."),
        transport,
    )

    first_arguments = transport.requests[0].arguments
    second_arguments = transport.requests[1].arguments
    provider_session_id = first_arguments[first_arguments.index("--session-id") + 1]
    assert second_arguments[second_arguments.index("--resume") + 1] == provider_session_id
    assert "--session-id" not in second_arguments


def test_claude_code_resumes_an_observed_session_after_a_nonzero_exit() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))

    def respond(request: AgentProcessRequest, call_index: int) -> AgentProcessResult:
        flag = "--session-id" if call_index == 0 else "--resume"
        provider_session_id = request.arguments[request.arguments.index(flag) + 1]
        if call_index == 0:
            return AgentProcessResult(17, claude_init_output(provider_session_id), "")
        return AgentProcessResult(0, claude_output(provider_session_id), "")

    transport = RespondingTransport(respond)
    with pytest.raises(AgentTransportError):
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(phase("attempt-2", "Resume after provider error."), transport)

    assert "--resume" in transport.requests[1].arguments


def test_claude_code_preserves_typed_output_limit_for_scored_agent_failure() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    error = output_limit_error()

    def output_limit_then_success(
        request: AgentProcessRequest,
        call_index: int,
    ) -> AgentProcessResult:
        if call_index == 0:
            raise error
        provider_session_id = request.arguments[request.arguments.index("--resume") + 1]
        return AgentProcessResult(0, claude_output(provider_session_id), "")

    transport = RespondingTransport(output_limit_then_success)

    with pytest.raises(AgentProcessOutputLimitExceeded) as raised:
        session.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    session.run_agent_phase(phase("attempt-2", "Continue after the limit."), transport)

    assert raised.value is error
    assert "--session-id" in transport.requests[0].arguments
    assert "--resume" in transport.requests[1].arguments


def test_claude_code_finalization_is_idempotent_and_local_only() -> None:
    session = start_session(ClaudeCodeAgent(executable="claude-fixture"))
    transport = SequencedTransport([])

    first = session.finalize(FinalizeCodingTaskSessionRequest("task-1"), transport)
    second = session.finalize(FinalizeCodingTaskSessionRequest("task-1"), transport)

    assert first == second
    assert first.model_usage == 0
    assert transport.requests == []


def test_claude_code_starts_new_logical_and_provider_sessions_for_the_next_task() -> None:
    agent = ClaudeCodeAgent(executable="claude-fixture")
    first = start_session(agent, "task-1")
    second = start_session(agent, "task-2")
    transport = RespondingTransport(
        lambda request, call_index: AgentProcessResult(
            0,
            claude_output(request.arguments[request.arguments.index("--session-id") + 1]),
            "",
        )
    )

    first.run_agent_phase(phase("attempt-1", "Implement the task."), transport)
    second.run_agent_phase(phase("attempt-2", "Implement the task."), transport)
    first_provider_id = transport.requests[0].arguments[
        transport.requests[0].arguments.index("--session-id") + 1
    ]
    second_provider_id = transport.requests[1].arguments[
        transport.requests[1].arguments.index("--session-id") + 1
    ]

    assert first.agent_session_id != second.agent_session_id
    assert first_provider_id != second_provider_id
