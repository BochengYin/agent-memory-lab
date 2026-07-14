from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Iterator

import pytest

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunRequest,
    execute_diagnostic_run,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import (
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.interfaces.coding_agent import CodingAgent
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    ExecutionEnvironment,
)
from agent_memory_lab.interfaces.transport import AgentPhaseLease, FinalizationPhaseLease
from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from agent_memory_lab.models.evaluation import EvaluationPhaseRequest
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    FinalizationEvidence,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.outcomes import Completed
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.models.run_records import AttemptRecord
from agent_memory_lab.run_records.recorder import RunRecorder

PYTEST_IMAGE = "swe-chain:pytest-8.3.5"


def _docker_is_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return (
        subprocess.run(
            ["docker", "image", "inspect", PYTEST_IMAGE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(
    not _docker_is_ready(), reason="cached pytest Docker image absent"
)


_PROVIDER_FIXTURE_SCRIPT = """
import json
import os
from pathlib import Path

attempt_marker = Path(".provider-fixture-attempt")
attempt_number = (
    int(attempt_marker.read_text(encoding="utf-8")) + 1
    if attempt_marker.exists()
    else 1
)
if attempt_number not in (1, 2):
    raise RuntimeError("fixture supports exactly two provider invocations")
attempt_marker.write_text(str(attempt_number), encoding="utf-8")

if attempt_number == 2:
    Path("calculator.py").write_text(
        "def add(left, right):\\n    return left + right\\n",
        encoding="utf-8",
    )

provider = os.environ["FIXTURE_PROVIDER"]
session_id = os.environ["FIXTURE_PROVIDER_SESSION_ID"]
session_marker = Path(".provider-fixture-session")
if session_marker.exists():
    if session_marker.read_text(encoding="utf-8") != session_id:
        raise RuntimeError("provider session identity changed between Attempts")
else:
    session_marker.write_text(session_id, encoding="utf-8")

if provider == "claude-code":
    content = []
    if attempt_number == 2:
        content.append(
            {"type": "tool_use", "id": "fixture-edit", "name": "Bash", "input": {}}
        )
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
elif provider == "codex":
    events = [
        {"type": "thread.started", "thread_id": session_id},
        {"type": "turn.started"},
    ]
    if attempt_number == 2:
        events.append(
            {
                "type": "item.completed",
                "item": {"id": "fixture-edit", "type": "command_execution"},
            }
        )
    events.append(
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
            },
        }
    )
else:
    raise RuntimeError("unknown fixture provider")

for event in events:
    print(json.dumps(event, separators=(",", ":")))
"""


class ProviderFixtureExecutionEnvironment(ExecutionEnvironment):
    """Route only the true external provider process to a deterministic fixture."""

    def __init__(self, *, provider: str, delegate: ExecutionEnvironment) -> None:
        if provider not in {"claude-code", "codex"}:
            raise ValueError("fixture provider must be claude-code or codex")
        self._provider = provider
        self._delegate = delegate

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        return _ProviderFixtureCodingTaskEnvironment(
            provider=self._provider,
            delegate=self._delegate.open_coding_task_environment(request),
        )

    def run_evaluation_phase(
        self, request: EvaluationPhaseRequest
    ) -> EvaluationPhaseExecution:
        return self._delegate.run_evaluation_phase(request)


class _ProviderFixtureCodingTaskEnvironment(CodingTaskEnvironment):
    def __init__(self, *, provider: str, delegate: CodingTaskEnvironment) -> None:
        self._provider = provider
        self._delegate = delegate

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest) -> Iterator[AgentPhaseLease]:
        with self._delegate.agent_phase(request) as lease:
            yield _ProviderFixtureAgentPhaseLease(
                provider=self._provider,
                delegate=lease,
            )

    def finalization_phase(
        self, request: OpenFinalizationPhaseRequest
    ) -> AbstractContextManager[FinalizationPhaseLease]:
        return self._delegate.finalization_phase(request)

    def detach_memory_mount_bindings(self, *, deadline_monotonic: float) -> None:
        self._delegate.detach_memory_mount_bindings(
            deadline_monotonic=deadline_monotonic
        )

    def close(self) -> EnvironmentCloseResult:
        return self._delegate.close()


class _ProviderFixtureAgentPhaseLease(AgentPhaseLease):
    def __init__(self, *, provider: str, delegate: AgentPhaseLease) -> None:
        self._provider = provider
        self._delegate = delegate

    @property
    def evidence(self) -> AgentPhaseEvidence:
        return self._delegate.evidence

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        session_id = self._provider_session_id(request)
        return self._delegate.execute_agent_process(
            AgentProcessRequest(
                arguments=("python", "-c", _PROVIDER_FIXTURE_SCRIPT),
                working_directory=request.working_directory,
                environment=(
                    ("FIXTURE_PROVIDER", self._provider),
                    ("FIXTURE_PROVIDER_SESSION_ID", session_id),
                ),
            )
        )

    def _provider_session_id(self, request: AgentProcessRequest) -> str:
        if self._provider == "codex":
            session_id = "fixture-codex-thread"
            if "resume" in request.arguments and session_id not in request.arguments:
                raise AssertionError("Codex fixture resumed a different provider thread")
            return session_id

        session_flags = tuple(
            flag for flag in ("--session-id", "--resume") if flag in request.arguments
        )
        if len(session_flags) != 1:
            raise AssertionError("Claude fixture requires one provider session flag")
        flag = session_flags[0]
        return request.arguments[request.arguments.index(flag) + 1]


@pytest.mark.parametrize(
    ("provider", "agent_factory"),
    (
        (
            "claude-code",
            lambda: ClaudeCodeAgent(
                executable="claude-code-fixture",
                model="claude-fixture-model",
                externally_sandboxed=True,
            ),
        ),
        (
            "codex",
            lambda: CodexCodingAgent(
                executable="codex-fixture",
                model="codex-fixture-model",
                externally_sandboxed=True,
            ),
        ),
    ),
)
def test_production_agent_completes_minimal_harness_through_public_execution_seam(
    tmp_path: Path,
    provider: str,
    agent_factory: Callable[[], CodingAgent],
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(2, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    execution_environment = ProviderFixtureExecutionEnvironment(
        provider=provider,
        delegate=DockerExecutionEnvironment(
            agent_image=PYTEST_IMAGE,
            evaluator_image=PYTEST_IMAGE,
            evaluator=PytestEvaluator(),
        ),
    )
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id=f"{provider}-fixture-smoke",
            scenario=expansion.repository_scenarios[0],
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent_factory(),
            memory_mechanism=NoneMemoryMechanism(),
            execution_environment=execution_environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    attempts = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    )
    finalization = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, FinalizationEvidence)
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert result.raw_coding_task_result.first_green_attempt == 2
    assert len(attempts) == 2
    assert attempts[0].published_feedback is not None
    assert (
        attempts[0].agent_result.agent_session_id
        == attempts[1].agent_result.agent_session_id
    )
    assert [attempt.agent_result.model_turn_count for attempt in attempts] == [1, 1]
    assert [attempt.agent_result.tool_action_count for attempt in attempts] == [0, 1]
    assert finalization.session_summary.model_usage == 0
    assert finalization.finalize_call_count == 1
    assert (result.materialized_task.candidate_source / "calculator.py").read_text(
        encoding="utf-8"
    ) == "def add(left, right):\n    return left + right\n"
