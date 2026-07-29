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
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment,
    RepositoryRevisionEvaluatorBinding,
)
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.models.outcomes import Completed, CompletedBenchmarkRun
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.repository_scenario.evaluator_catalog import load_evaluator_catalog
from agent_memory_lab.run_records.recorder import RunRecorder


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = PROJECT_ROOT / "benchmarks/coding_agent_memory_continuity"
SUITE_PATH = BENCHMARK_ROOT / "suites/long-v1/suite.yaml"
SCENARIO_STORE = BENCHMARK_ROOT / "repository_scenarios"
CATALOG_PATH = BENCHMARK_ROOT / "suites/long-v1/evaluator-catalog.yaml"
REFERENCE_AGENT_IMAGE = (
    "agent-memory-lab-runtime@sha256:"
    "a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
)
SCENARIO_TASK_COUNTS = {
    "swe-context-django-16": 16,
    "swe-context-sympy-10": 10,
    "swe-context-sphinx-16": 16,
    "featurebench-pandas-large-3": 3,
}


def _required_images_are_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    expanded = expand_benchmark_suite(SUITE_PATH, SCENARIO_STORE)
    catalog = load_evaluator_catalog(CATALOG_PATH, expanded_suite=expanded)
    references = (REFERENCE_AGENT_IMAGE,) + tuple(
        binding.image_reference for binding in catalog.bindings
    )
    return all(
        subprocess.run(
            ["docker", "image", "inspect", reference],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
        for reference in references
    )


pytestmark = pytest.mark.skipif(
    not _required_images_are_ready(),
    reason="exact long-v1 evaluator images are absent",
)


@pytest.mark.parametrize("scenario_id", tuple(SCENARIO_TASK_COUNTS))
def test_long_v1_reference_solutions_pass_exact_routed_evaluators(
    scenario_id: str,
    tmp_path: Path,
) -> None:
    expanded = expand_benchmark_suite(SUITE_PATH, SCENARIO_STORE)
    catalog = load_evaluator_catalog(CATALOG_PATH, expanded_suite=expanded)
    evaluator = SWEBenchEvaluator()
    routes = tuple(
        RepositoryRevisionEvaluatorBinding(
            repository_revision=revision,
            evaluator_image=binding.image_reference,
            evaluator=evaluator,
            resources=binding.resources,
        )
        for binding in catalog.bindings
        for revision in binding.repository_revisions
    )
    policies = resolve_suite_policies(
        expanded.suite,
        attempt_policy_override=AttemptPolicy(
            max_attempts_per_coding_task=1,
            agent_phase_timeout_seconds=120,
        ),
        phase_deadline_policy_override=PhaseDeadlinePolicy(
            agent_phase_close_timeout_seconds=30,
            memory_setup_timeout_seconds=30,
            evaluation_invocation_timeout_seconds=1800,
            evaluation_phase_timeout_seconds=2100,
            evaluation_overhead_margin_seconds=180,
            finalization_timeout_seconds=30,
            memory_cleanup_timeout_seconds=30,
            environment_close_timeout_seconds=30,
        ),
    )
    scenario = next(
        value for value in expanded.repository_scenarios if value.scenario_id == scenario_id
    )
    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id=f"long-v1-reference:{scenario.scenario_id}",
            scenario=scenario,
            task_position=None,
            work_root=tmp_path / scenario.scenario_id / "work",
            policies=policies,
            agent=ReferenceSolutionAgent(
                scenario.bundle_root / "private/reference_solutions"
            ),
            memory_mechanism=NoneMemoryMechanism(),
            execution_environment=DockerExecutionEnvironment(
                agent_image=REFERENCE_AGENT_IMAGE,
                evaluator_bindings=routes,
            ),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=RunRecorder(tmp_path / scenario.scenario_id / "records"),
        )
    )

    assert isinstance(result.raw_benchmark_run_outcome, CompletedBenchmarkRun)
    assert all(
        isinstance(task.outcome, Completed) and task.first_green_attempt == 1
        for task in result.raw_coding_task_results
    )
    assert len(result.raw_coding_task_results) == SCENARIO_TASK_COUNTS[scenario_id]
