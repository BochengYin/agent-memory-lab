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
from agent_memory_lab.models.audit import MemoryAuditStatus
from agent_memory_lab.models.benchmark import GuardRole
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    EvaluationPhaseRequest,
    TaskCorrectnessVerdict,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    Completed,
    CompletedBenchmarkRun,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.models.run_records import AttemptRecord
from agent_memory_lab.run_records.recorder import RunRecorder

FLASK_IMAGE = "swe-chain@sha256:" "b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f"


def flask_image_is_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return (
        subprocess.run(
            ["docker", "image", "inspect", FLASK_IMAGE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(
    not flask_image_is_ready(),
    reason="pinned local Flask 2.3.3 diagnostic image absent",
)


def test_pristine_flask_source_runs_guards_and_fails_each_task_target(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/core-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    scenario = expansion.repository_scenarios[0]
    policies = resolve_suite_policies(expansion.suite)
    environment = DockerExecutionEnvironment(
        agent_image=FLASK_IMAGE,
        evaluator_image=FLASK_IMAGE,
        evaluator=PytestEvaluator(),
    )

    for task in scenario.coding_tasks:
        candidate = tmp_path / f"pristine-task-{task.position}"
        shutil.copytree(
            scenario.bundle_root / scenario.repository_source_path,
            candidate,
        )
        evaluation = environment.run_evaluation_phase(
            EvaluationPhaseRequest(
                snapshot_id=f"pristine-task-{task.position}:attempt:1",
                phase=EvaluationPhase.ATTEMPT,
                task_position=task.position,
                attempt_number=1,
                candidate_snapshot=candidate,
                scenario_bundle_root=scenario.bundle_root,
                authoritative_guards=scenario.guards_for_task(task.position),
                invocation_plan=scenario.evaluation_invocation_plan_for_task(task.position),
                policy_resolution_id="core-v1-canonical-local-fixture",
                policies=policies,
                candidate_python_path=scenario.candidate_python_path,
            )
        ).result

        assert evaluation.private_result.correctness is TaskCorrectnessVerdict.FAIL
        target_guard_ids = {
            guard.guard_id
            for guard in scenario.guards_for_task(task.position)
            if guard.role is GuardRole.TARGET
        }
        assert target_guard_ids
        assert {
            observation.outcome
            for observation in evaluation.snapshot.observations
            if observation.test_id in target_guard_ids
        } == {ObservationOutcome.FAIL}
        assert {observation.outcome for observation in evaluation.snapshot.observations} <= {
            ObservationOutcome.PASS,
            ObservationOutcome.FAIL,
        }
        assert evaluation.guard_assets_verified is True
        assert evaluation.evaluator_containers_removed is True


def test_reference_solution_completes_the_core_v1_flask_sequence(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/core-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    scenario = expansion.repository_scenarios[0]
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(
            max_attempts_per_coding_task=1,
            agent_phase_timeout_seconds=10,
        ),
        phase_deadline_policy_override=PhaseDeadlinePolicy(
            agent_phase_close_timeout_seconds=5,
            memory_setup_timeout_seconds=5,
            evaluation_invocation_timeout_seconds=10,
            evaluation_phase_timeout_seconds=55,
            evaluation_overhead_margin_seconds=5,
            finalization_timeout_seconds=5,
            memory_cleanup_timeout_seconds=5,
            environment_close_timeout_seconds=5,
        ),
    )
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="core-v1-flask-reference-diagnostic",
            scenario=scenario,
            task_position=None,
            work_root=tmp_path / "work",
            policies=policies,
            agent=ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
            memory_mechanism=NoneMemoryMechanism(),
            execution_environment=DockerExecutionEnvironment(
                agent_image=FLASK_IMAGE,
                evaluator_image=FLASK_IMAGE,
                evaluator=PytestEvaluator(),
            ),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    assert all(
        isinstance(task_result.outcome, Completed) and task_result.first_green_attempt == 1
        for task_result in result.raw_coding_task_results
    )
    assert isinstance(result.raw_benchmark_run_outcome, CompletedBenchmarkRun)
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert result.memory_audit.verdict.status is MemoryAuditStatus.CLEAN
    assert all(not (task.root / "private").exists() for task in result.materialized_tasks)

    attempts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    ]
    assert len(attempts) == 4
    for attempt in attempts:
        expected_guard_ids = {
            guard.guard_id for guard in scenario.guards_for_task(attempt.task_position)
        }
        assert {
            observation.test_id for observation in attempt.evaluation.snapshot.observations
        } == expected_guard_ids

    finalizations = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, FinalizationEvidence)
    ]
    assert len(finalizations) == 4
    assert all(evidence.session_summary.model_usage == 0 for evidence in finalizations)
