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
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.evaluation import EvaluationExecutionResult, EvaluationPhase
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    Completed,
    CompletedBenchmarkRun,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy, PolicySource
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
            evaluation_phase_timeout_seconds=8,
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

    evaluations = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, EvaluationExecutionResult)
    ]
    assert [evaluation.snapshot.phase for evaluation in evaluations] == [
        EvaluationPhase.PRE_SETUP,
        EvaluationPhase.TASK_ENTRY,
        EvaluationPhase.ATTEMPT,
    ]
    assert [observation.test_id for observation in evaluations[-1].snapshot.observations] == [
        "public-api",
        "add-correctness",
    ]
    finalization = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, FinalizationEvidence)
    )
    assert finalization.session_summary.model_usage == 0
    assert finalization.finalize_call_count == 1
    assert isinstance(recorder.envelopes[-1].payload, MemoryAuditVerdict)
