from contextlib import contextmanager
from pathlib import Path

import pytest

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunError,
    DiagnosticRunRequest,
    execute_diagnostic_run,
)
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationSnapshot,
    GuardAssetDivergence,
    PrivateEvaluationResult,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.evaluation import TestExecutionState as ObservationExecutionState
from agent_memory_lab.models.evaluation import TestObservation as Observation
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
from agent_memory_lab.models.execution import (
    OpenAgentPhaseRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition, RunAbort
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.models.run_records import PositionSealed
from agent_memory_lab.run_records.recorder import RunRecorder


class FailingEvaluationEnvironment(ExecutionEnvironment):
    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after pre-setup evaluator failure")

    def run_evaluation_phase(self, request) -> EvaluationExecutionResult:
        observation = Observation(
            "guard:public-api",
            "public-api",
            request.authoritative_guards[0].visibility,
            ObservationOutcome.NOT_RUN,
            ObservationExecutionState.NOT_RUN,
            EvaluationAttribution.INFRASTRUCTURE,
        )
        snapshot = EvaluationSnapshot(
            request.snapshot_id,
            request.phase,
            request.task_position,
            request.attempt_number,
            (observation,),
        )
        return EvaluationExecutionResult(
            PrivateEvaluationResult(snapshot, TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE, ()),
            guard_assets_verified=True,
            evaluator_containers_removed=False,
            infrastructure_failure_reason="synthetic evaluator failure",
        )


class RaisingEvaluationEnvironment(ExecutionEnvironment):
    def __init__(self, error: Exception) -> None:
        self.error = error

    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after evaluator failure")

    def run_evaluation_phase(self, request) -> EvaluationExecutionResult:
        raise self.error


class SuccessfulTransport(AgentProcessTransport):
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        return AgentProcessResult(0, "ok", "")


class CloseFailingTaskEnvironment(CodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        yield SuccessfulTransport()

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        yield SuccessfulTransport()

    def close(self) -> None:
        raise ExecutionEnvironmentError("synthetic close failure")


class CloseFailingEnvironment(ExecutionEnvironment):
    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        return CloseFailingTaskEnvironment()

    def run_evaluation_phase(self, request) -> EvaluationExecutionResult:
        observations = tuple(
            Observation(
                invocation.invocation_id,
                invocation.guard_id,
                invocation.visibility,
                ObservationOutcome.PASS,
                ObservationExecutionState.COMPLETED,
                EvaluationAttribution.CANDIDATE,
            )
            for invocation in request.invocation_plan.invocations_for(request.phase)
        )
        snapshot = EvaluationSnapshot(
            request.snapshot_id,
            request.phase,
            request.task_position,
            request.attempt_number,
            observations,
        )
        return EvaluationExecutionResult(
            PrivateEvaluationResult(snapshot, TaskCorrectnessVerdict.PASS, ()),
            guard_assets_verified=True,
            evaluator_containers_removed=True,
        )


def test_reached_position_is_sealed_when_pre_setup_evaluator_fails(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(1, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 1, 3, 1, 2, 2, 2),
    )
    scenario = expansion.repository_scenarios[0]
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="synthetic evaluator failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-incident",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                FailingEvaluationEnvironment(),
                recorder,
            )
        )

    assert recorder.position_reached(1) is True
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


@pytest.mark.parametrize(
    ("error", "expected_disposition"),
    [
        (
            ExecutionEnvironmentError("synthetic evaluator control failure"),
            BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        ),
        (
            GuardAssetDivergence("synthetic pristine guard mismatch"),
            BenchmarkRunDisposition.BENCHMARK_INVALID,
        ),
    ],
)
def test_direct_evaluator_errors_still_seal_reached_position(
    tmp_path: Path,
    error: Exception,
    expected_disposition: BenchmarkRunDisposition,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-direct-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                RaisingEvaluationEnvironment(error),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is expected_disposition


def test_normal_environment_close_failure_uses_incident_rule(tmp_path: Path) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="synthetic close failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-close-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                CloseFailingEnvironment(),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def diagnostic_inputs():
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(1, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 1, 3, 1, 2, 2, 2),
    )
    return expansion.repository_scenarios[0], policies
