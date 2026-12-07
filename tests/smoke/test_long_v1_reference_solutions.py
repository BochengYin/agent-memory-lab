from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import replace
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
from agent_memory_lab.implementations.evaluators.swebench_evaluator import (
    _django_selector_outcome,
    _django_test_label,
    _django_mixed_label_evidence,
    _parse_django_test_results,
    _partition_selectors,
)
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment,
    RepositoryRevisionEvaluatorBinding,
)
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.models.outcomes import Completed, CompletedBenchmarkRun
from agent_memory_lab.models.benchmark import RepositoryTestRunner
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.repository_scenario.evaluator_catalog import load_evaluator_catalog
from agent_memory_lab.run_records.recorder import RunRecorder
from tests.support.credential_free_trace import CredentialFreeTraceEnvironment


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
_POSITION_LIMIT_ENV = "AGENT_MEMORY_LAB_LONG_V1_REFERENCE_POSITION_LIMIT"
_SINGLE_REAL_EVALUATION_ENV = (
    "AGENT_MEMORY_LAB_LONG_V1_REFERENCE_SINGLE_REAL_EVALUATION"
)
_SAFE_TRACE_PATH_ENV = "AGENT_MEMORY_LAB_LONG_V1_REFERENCE_SAFE_TRACE_PATH"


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
    safe_classifier_trace: list[dict[str, object]] = []

    class _PayloadFreeTracingEvaluator(SWEBenchEvaluator):
        def classify_completed_process(
            self,
            exit_code: int,
            output: str,
            *,
            guard,
            partition=None,
        ):
            outcome = super().classify_completed_process(
                exit_code,
                output,
                guard=guard,
                partition=partition,
            )
            plan = guard.repository_test
            if plan is not None and plan.runner is RepositoryTestRunner.SWEBENCH_DJANGO:
                selectors = _partition_selectors(plan, partition)
                if any(_django_test_label(selector) is None for selector in selectors):
                    statuses = _parse_django_test_results(output)
                    selector_summaries: list[dict[str, object]] = []
                    for ordinal, selector in enumerate(selectors, start=1):
                        label = _django_test_label(selector)
                        label_parts = () if label is None else tuple(label.split("."))
                        suffix_lengths = []
                        for result_key in statuses:
                            result_label = _django_test_label(result_key)
                            result_parts = (
                                ()
                                if result_label is None
                                else tuple(result_label.split("."))
                            )
                            matched = 0
                            for left, right in zip(
                                reversed(label_parts),
                                reversed(result_parts),
                            ):
                                if left != right:
                                    break
                                matched += 1
                            suffix_lengths.append(matched)
                        best_suffix = max(suffix_lengths, default=0)
                        best_match_count = sum(
                            length == best_suffix and length > 0
                            for length in suffix_lengths
                        )
                        selector_summaries.append(
                            {
                                "ordinal": ordinal,
                                "projectable": label is not None,
                                "exact_match": selector in statuses,
                                "normalized_match_count": sum(
                                    _django_test_label(result_key) == label
                                    for result_key in statuses
                                    if label is not None
                                ),
                                "selector_component_count": len(label_parts),
                                "best_suffix_component_count": best_suffix,
                                "best_suffix_match_count": best_match_count,
                                "matched_outcome": (
                                    None
                                    if _django_selector_outcome(statuses, selector) is None
                                    else _django_selector_outcome(
                                        statuses, selector
                                    ).value
                                ),
                            }
                        )
                    safe_classifier_trace.append(
                        {
                            "invocation_ordinal": len(safe_classifier_trace) + 1,
                            "partition": None if partition is None else partition.value,
                            "exit_code": exit_code,
                            "parsed_status_count": len(statuses),
                            "classified_outcome": outcome.value,
                            "mixed_label_evidence": [
                                {
                                    "ordinal": ordinal,
                                    "exit_code": command_exit_code,
                                    "parsed_status_count": parsed_status_count,
                                }
                                for ordinal, command_exit_code, parsed_status_count in (
                                    _django_mixed_label_evidence(output)
                                )
                            ],
                            "selectors": selector_summaries,
                        }
                    )
            return outcome

    evaluator = _PayloadFreeTracingEvaluator()

    class _SingleRealEvaluationEnvironment(DockerExecutionEnvironment):
        def run_evaluation_phase(self, request):
            if request.task_position == 2 and request.phase is EvaluationPhase.ATTEMPT:
                return super().run_evaluation_phase(request)
            synthetic_request = (
                replace(
                    request,
                    phase=EvaluationPhase.TASK_ENTRY,
                    attempt_number=None,
                )
                if request.phase is EvaluationPhase.ATTEMPT
                else request
            )
            execution = CredentialFreeTraceEnvironment().run_evaluation_phase(
                synthetic_request
            )
            if synthetic_request is not request:
                execution = replace(
                    execution,
                    result=replace(
                        execution.result,
                        private_result=replace(
                            execution.result.private_result,
                            snapshot=replace(
                                execution.result.snapshot,
                                phase=request.phase,
                                attempt_number=request.attempt_number,
                            ),
                        ),
                    ),
                )
            return execution

    environment_type = (
        _SingleRealEvaluationEnvironment
        if os.environ.get(_SINGLE_REAL_EVALUATION_ENV) == "1"
        else DockerExecutionEnvironment
    )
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
    position_limit_raw = os.environ.get(_POSITION_LIMIT_ENV)
    position_limit = None
    if position_limit_raw is not None:
        position_limit = int(position_limit_raw)
        if not 1 <= position_limit <= SCENARIO_TASK_COUNTS[scenario_id]:
            raise ValueError("reference position limit is outside the scenario")
        scenario = replace(
            scenario,
            coding_tasks=scenario.coding_tasks[:position_limit],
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
            execution_environment=environment_type(
                agent_image=REFERENCE_AGENT_IMAGE,
                evaluator_bindings=routes,
            ),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=RunRecorder(tmp_path / scenario.scenario_id / "records"),
        )
    )

    safe_trace_path_raw = os.environ.get(_SAFE_TRACE_PATH_ENV)
    if safe_trace_path_raw is not None:
        safe_trace_path = Path(safe_trace_path_raw).resolve()
        safe_artifact_root = (PROJECT_ROOT / "artifacts").resolve()
        if not safe_trace_path.is_relative_to(safe_artifact_root):
            raise ValueError("safe trace path must be below the project artifact root")
        safe_trace_path.parent.mkdir(parents=True, exist_ok=True)
        safe_trace_path.write_text(
            json.dumps(safe_classifier_trace, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )

    assert isinstance(result.raw_benchmark_run_outcome, CompletedBenchmarkRun), (
        "payload-free classifier trace captured"
    )
    assert all(
        isinstance(task.outcome, Completed) and task.first_green_attempt == 1
        for task in result.raw_coding_task_results
    )
    assert len(result.raw_coding_task_results) == (
        position_limit
        if position_limit is not None
        else SCENARIO_TASK_COUNTS[scenario_id]
    )
