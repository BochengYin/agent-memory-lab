from pathlib import Path

from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseErrorKind,
    AgentPhaseRequest,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    AgentProcessResult,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy


class ApplyingTransport(AgentProcessTransport):
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.requests: list[AgentProcessRequest] = []

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        self.requests.append(request)
        environment = dict(request.environment)
        relative_path, content, append = ReferenceSolutionAgent.decode_solution_operation(
            environment
        )
        target = self.workspace / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a" if append else "w", encoding="utf-8") as handle:
            handle.write(content)
        return AgentProcessResult(0, "applied", "")


class FailingTransport(AgentProcessTransport):
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        return AgentProcessResult(1, "", "apply failed")


def test_reference_solution_agent_uses_the_common_session_contract_and_finalizes_once(
    tmp_path: Path,
) -> None:
    solutions = tmp_path / "private/reference_solutions"
    task_solution = solutions / "fix-add"
    task_solution.mkdir(parents=True)
    (task_solution / "calculator.py").write_text(
        "def add(left, right):\n    return left + right\n", encoding="utf-8"
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "calculator.py").write_text(
        "def add(left, right):\n    return left - right\n", encoding="utf-8"
    )
    agent = ReferenceSolutionAgent(solutions)
    session = agent.start_coding_task_session(
        StartCodingTaskSessionRequest("run-1", "minimal", "fix-add", 1, "Fix add")
    )
    transport = ApplyingTransport(workspace)

    result = session.run_agent_phase(
        AgentPhaseRequest("attempt-1", "Fix add", AttemptPolicy()), transport
    )
    continuation = session.run_agent_phase(
        AgentPhaseRequest("attempt-2", "Try again", AttemptPolicy()), transport
    )
    first_summary = session.finalize(FinalizeCodingTaskSessionRequest("fix-add"), transport)
    second_summary = session.finalize(FinalizeCodingTaskSessionRequest("fix-add"), transport)

    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 0
    assert continuation.tool_action_count == 0
    assert (workspace / "calculator.py").read_text(encoding="utf-8") == (
        "def add(left, right):\n    return left + right\n"
    )
    assert first_summary == second_summary
    assert first_summary.model_usage == 0
    assert session.finalize_count == 1
    assert len(transport.requests) == 1


def test_reference_solution_counts_a_failed_apply_process_as_one_tool_action(
    tmp_path: Path,
) -> None:
    solution = tmp_path / "fix-add"
    solution.mkdir()
    (solution / "calculator.py").write_text("answer = 42\n", encoding="utf-8")
    session = ReferenceSolutionAgent(tmp_path).start_coding_task_session(
        StartCodingTaskSessionRequest("run-1", "minimal", "fix-add", 1, "Fix add")
    )

    result = session.run_agent_phase(
        AgentPhaseRequest("attempt-1", "Fix add", AttemptPolicy()), FailingTransport()
    )

    assert result.termination_reason is AgentPhaseTerminationReason.ERROR
    assert result.error_kind is AgentPhaseErrorKind.TRANSPORT
    assert result.tool_action_count == 1


def test_reference_solution_chunks_large_files_without_changing_their_contents(
    tmp_path: Path,
) -> None:
    solution = tmp_path / "fix-large-file"
    solution.mkdir()
    expected = ("0123456789abcdef\n" * 16_384) + "尾部\n"
    (solution / "large.txt").write_text(expected, encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    session = ReferenceSolutionAgent(tmp_path).start_coding_task_session(
        StartCodingTaskSessionRequest(
            "run-1", "minimal", "fix-large-file", 1, "Apply a large solution"
        )
    )
    transport = ApplyingTransport(workspace)

    result = session.run_agent_phase(
        AgentPhaseRequest("attempt-1", "Apply solution", AttemptPolicy()), transport
    )

    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert len(transport.requests) > 1
    assert result.tool_action_count == len(transport.requests)
    assert (workspace / "large.txt").read_text(encoding="utf-8") == expected
    assert all(
        len(dict(request.environment)[ReferenceSolutionAgent._ENVIRONMENT_KEY].encode())
        < 100_000
        for request in transport.requests
    )
