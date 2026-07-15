from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    AgentProcessResult,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy


class RecordingTransport(AgentProcessTransport):
    def __init__(self) -> None:
        self.requests: list[AgentProcessRequest] = []

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        self.requests.append(request)
        return AgentProcessResult(exit_code=0, stdout="done", stderr="")


class FakeCodingTaskSession(CodingTaskSession):
    def __init__(self, agent_session_id: str) -> None:
        self._agent_session_id = agent_session_id
        self.finalize_count = 0

    @property
    def agent_session_id(self) -> str:
        return self._agent_session_id

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        transport.execute_agent_process(
            AgentProcessRequest(arguments=("fake-agent", request.attempt_id))
        )
        return AgentPhaseResult(
            agent_session_id=self.agent_session_id,
            attempt_id=request.attempt_id,
            termination_reason=AgentPhaseTerminationReason.COMPLETED,
        )

    def finalize(
        self, request: FinalizeCodingTaskSessionRequest, transport: AgentProcessTransport
    ) -> CodingTaskSessionSummary:
        self.finalize_count += 1
        return CodingTaskSessionSummary(
            agent_session_id=self.agent_session_id,
            coding_task_id=request.coding_task_id,
            finalized=True,
            model_usage=0,
        )


class FakeCodingAgent(CodingAgent):
    def __init__(self) -> None:
        self.session_count = 0

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        self.session_count += 1
        return FakeCodingTaskSession(f"{request.coding_task_id}-session-{self.session_count}")


def test_one_coding_task_session_continues_across_attempts_and_uses_transport() -> None:
    agent = FakeCodingAgent()
    session = agent.start_coding_task_session(
        StartCodingTaskSessionRequest(
            benchmark_run_id="run-1",
            scenario_id="scenario-1",
            coding_task_id="task-1",
            task_position=1,
            initial_input="Implement the task.",
        )
    )
    transport = RecordingTransport()
    policy = AttemptPolicy()

    first = session.run_agent_phase(
        AgentPhaseRequest(attempt_id="attempt-1", input_text="Implement.", attempt_policy=policy),
        transport,
    )
    second = session.run_agent_phase(
        AgentPhaseRequest(attempt_id="attempt-2", input_text="Try again.", attempt_policy=policy),
        transport,
    )

    assert first.agent_session_id == second.agent_session_id == "task-1-session-1"
    assert [request.arguments for request in transport.requests] == [
        ("fake-agent", "attempt-1"),
        ("fake-agent", "attempt-2"),
    ]


def test_new_coding_task_gets_a_new_session_and_finalize_is_local_only() -> None:
    agent = FakeCodingAgent()
    first_session = agent.start_coding_task_session(
        StartCodingTaskSessionRequest("run-1", "scenario-1", "task-1", 1, "First")
    )
    second_session = agent.start_coding_task_session(
        StartCodingTaskSessionRequest("run-1", "scenario-1", "task-2", 2, "Second")
    )
    transport = RecordingTransport()

    summary = first_session.finalize(FinalizeCodingTaskSessionRequest("task-1"), transport)

    assert first_session is not second_session
    assert summary.finalized is True
    assert summary.model_usage == 0
    assert transport.requests == []


def test_agent_requests_are_immutable() -> None:
    request = AgentProcessRequest(arguments=("fake-agent",))

    with pytest.raises(FrozenInstanceError):
        request.arguments = ("changed",)


@pytest.mark.parametrize(
    "build",
    (
        lambda: AgentProcessRequest(arguments=["fake-agent"]),  # type: ignore[arg-type]
        lambda: AgentProcessRequest(arguments=("fake-agent", 1)),  # type: ignore[arg-type]
        lambda: AgentProcessRequest(arguments=("fake-agent",), environment=[]),  # type: ignore[arg-type]
        lambda: AgentProcessRequest(
            arguments=("fake-agent",),
            environment=(("NAME", 1),),  # type: ignore[arg-type]
        ),
    ),
)
def test_agent_process_request_rejects_mutable_or_untyped_containers(build) -> None:
    with pytest.raises(ValueError):
        build()


def test_finalization_summary_rejects_model_usage() -> None:
    with pytest.raises(ValueError, match="model_usage must be zero"):
        CodingTaskSessionSummary(
            agent_session_id="session-1",
            coding_task_id="task-1",
            finalized=True,
            model_usage=1,
        )
