from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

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
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.metrics.regressions import derive_regression_timeline
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import EvaluationExecutionResult, EvaluationPhase
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    Completed,
    CompletedBenchmarkRun,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy, PolicySource
from agent_memory_lab.models.regressions import RegressionKind
from agent_memory_lab.models.run_records import AttemptRecord
from agent_memory_lab.run_records.recorder import RunRecorder

PYTEST_IMAGE = "swe-chain:pytest-8.3.5"


def docker_is_ready() -> bool:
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


pytestmark = pytest.mark.skipif(not docker_is_ready(), reason="cached pytest Docker image absent")


class RegressionThenSolutionAgent(CodingAgent):
    def __init__(self) -> None:
        self.session = RegressionThenSolutionSession()
        self.start_count = 0

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        self.start_count += 1
        self.session.coding_task_id = request.coding_task_id
        return self.session


class RegressionThenSolutionSession(CodingTaskSession):
    def __init__(self) -> None:
        self._agent_session_id = "regress-then-recover-session"
        self.coding_task_id = ""
        self.requests: list[AgentPhaseRequest] = []
        self.finalize_count = 0

    @property
    def agent_session_id(self) -> str:
        return self._agent_session_id

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        self.requests.append(request)
        source = (
            "value = 'regressed'\n"
            if request.public_feedback is None
            else "def add(left, right):\n    return left + right\n"
        )
        process = transport.execute_agent_process(
            AgentProcessRequest(
                (
                    "python",
                    "-c",
                    "from pathlib import Path; "
                    f"Path('calculator.py').write_text({source!r}, encoding='utf-8')",
                )
            )
        )
        return AgentPhaseResult(
            self.agent_session_id,
            request.attempt_id,
            (
                AgentPhaseTerminationReason.COMPLETED
                if process.exit_code == 0
                else AgentPhaseTerminationReason.ERROR
            ),
            tool_action_count=1,
        )

    def finalize(
        self, request: FinalizeCodingTaskSessionRequest, transport: AgentProcessTransport
    ) -> CodingTaskSessionSummary:
        del transport
        self.finalize_count += 1
        return CodingTaskSessionSummary(
            self.agent_session_id,
            request.coding_task_id,
            finalized=True,
            model_usage=0,
        )


class CountingNoneMemoryMechanism(NoneMemoryMechanism):
    def __init__(self) -> None:
        self.setup_count = 0

    def build_coding_task_setup(self, context):
        self.setup_count += 1
        return super().build_coding_task_setup(context)


def test_reference_solution_completes_one_task_in_one_attempt(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(
            max_attempts_per_coding_task=1,
            agent_phase_timeout_seconds=5,
        ),
        phase_deadline_policy_override=PhaseDeadlinePolicy(
            agent_phase_close_timeout_seconds=2,
            memory_setup_timeout_seconds=2,
            evaluation_invocation_timeout_seconds=3,
            evaluation_phase_timeout_seconds=11,
            evaluation_overhead_margin_seconds=2,
            finalization_timeout_seconds=2,
            memory_cleanup_timeout_seconds=2,
            environment_close_timeout_seconds=2,
        ),
    )
    scenario = expansion.repository_scenarios[0]
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    )
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="diagnostic-run-1",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
            memory_mechanism=NoneMemoryMechanism(),
            execution_environment=environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    assert policies.source is PolicySource.EXPLICIT_OVERRIDE
    assert policies.canonical is False
    assert policies.comparative is False
    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert result.raw_coding_task_result.first_green_attempt == 1
    assert isinstance(result.raw_benchmark_run_outcome, CompletedBenchmarkRun)
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert result.memory_audit.verdict.status is MemoryAuditStatus.CLEAN
    assert isinstance(result.memory_audit.effective_results[0].outcome, Completed)
    assert (result.materialized_task.candidate_source / "calculator.py").read_text(
        encoding="utf-8"
    ) == "def add(left, right):\n    return left + right\n"
    assert not (result.materialized_task.root / "private").exists()

    evaluations = []
    for envelope in recorder.envelopes:
        if isinstance(envelope.payload, EvaluationExecutionResult):
            evaluations.append(envelope.payload)
        elif isinstance(envelope.payload, AttemptRecord):
            evaluations.append(envelope.payload.evaluation)
    assert [evaluation.snapshot.phase for evaluation in evaluations] == [
        EvaluationPhase.PRE_SETUP,
        EvaluationPhase.TASK_ENTRY,
        EvaluationPhase.ATTEMPT,
    ]
    assert [observation.test_id for observation in evaluations[-1].snapshot.observations] == [
        "public-api",
        "add-correctness",
        "hidden-api",
    ]
    finalization = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, FinalizationEvidence)
    )
    assert finalization.session_summary.model_usage == 0
    assert finalization.finalize_call_count == 1
    assert isinstance(recorder.envelopes[-1].payload, MemoryAuditVerdict)


def test_second_attempt_recovers_visible_and_hidden_regressions(tmp_path: Path) -> None:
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
    scenario = expansion.repository_scenarios[0]
    agent = RegressionThenSolutionAgent()
    mechanism = CountingNoneMemoryMechanism()
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="continuation-smoke",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent,
            memory_mechanism=mechanism,
            execution_environment=DockerExecutionEnvironment(
                agent_image=PYTEST_IMAGE,
                evaluator_image=PYTEST_IMAGE,
                evaluator=PytestEvaluator(),
            ),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    attempts = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    )
    snapshots = tuple(
        envelope.payload.snapshot
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, EvaluationExecutionResult)
    ) + tuple(attempt.evaluation.snapshot for attempt in attempts)
    timeline = derive_regression_timeline(
        guards=scenario.authoritative_guards,
        snapshots=snapshots,
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert result.raw_coding_task_result.first_green_attempt == 2
    assert mechanism.setup_count == 1
    assert agent.start_count == 1
    assert agent.session.finalize_count == 1
    assert len(agent.session.requests) == 2
    assert agent.session.requests[0].public_feedback is None
    assert isinstance(agent.session.requests[1].public_feedback, PublicFeedback)
    assert agent.session.requests[1].public_feedback == attempts[0].published_feedback
    assert [attempt.agent_result.agent_session_id for attempt in attempts] == [
        agent.session.agent_session_id,
        agent.session.agent_session_id,
    ]
    assert [attempt.phase_evidence.grant_id for attempt in attempts] == [
        "continuation-smoke:task-1:attempt-1:grant",
        "continuation-smoke:task-1:attempt-2:grant",
    ]
    assert all(attempt.evaluation.evaluator_containers_removed for attempt in attempts)
    assert {event.kind for event in timeline.regressions} == {RegressionKind.NEW_ATTEMPT}
    assert {event.visibility for event in timeline.regressions} == {
        GuardVisibility.VISIBLE,
        GuardVisibility.HIDDEN,
    }
    assert {recovery.regression_id for recovery in timeline.recoveries} == {
        event.regression_id for event in timeline.regressions
    }
