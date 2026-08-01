"""Expand hash-pinned BenchmarkSuite members into validated scenarios."""

from __future__ import annotations

import hmac
from collections.abc import Collection
from pathlib import Path

from agent_memory_lab.benchmark_suite.validation import load_benchmark_suite
from agent_memory_lab.models.benchmark import (
    ExpandedBenchmarkSuite,
    LearningBenchmarkSuite,
    RepositoryScenario,
)
from agent_memory_lab.repository_scenario.hashing import calculate_scenario_content_hash
from agent_memory_lab.repository_scenario.validation import load_repository_scenario


class BenchmarkSuiteExpansionError(ValueError):
    """A suite member cannot be resolved to its hash-pinned scenario."""


def expand_benchmark_suite(
    suite_manifest_path: Path,
    scenario_store: Path,
    *,
    selected_scenario_ids: Collection[str] | None = None,
) -> ExpandedBenchmarkSuite:
    suite = load_benchmark_suite(suite_manifest_path)
    all_ids = {reference.scenario_id for reference in suite.repository_scenarios}
    selected_ids = all_ids if selected_scenario_ids is None else set(selected_scenario_ids)
    unknown_ids = selected_ids - all_ids
    if unknown_ids:
        raise BenchmarkSuiteExpansionError(
            f"selected scenarios are not suite members: {', '.join(sorted(unknown_ids))}"
        )
    if not selected_ids:
        raise BenchmarkSuiteExpansionError("selected scenario subset must not be empty")

    scenarios = []
    for reference in suite.repository_scenarios:
        if reference.scenario_id not in selected_ids:
            continue
        scenario_root = scenario_store / reference.scenario_id
        try:
            actual_hash = calculate_scenario_content_hash(scenario_root)
        except ValueError as error:
            raise BenchmarkSuiteExpansionError(str(error)) from error
        if not hmac.compare_digest(actual_hash, reference.content_sha256):
            raise BenchmarkSuiteExpansionError(
                f"scenario {reference.scenario_id} content hash mismatch: "
                f"expected {reference.content_sha256}, got {actual_hash}"
            )
        scenario = load_repository_scenario(scenario_root)
        if scenario.scenario_id != reference.scenario_id:
            raise BenchmarkSuiteExpansionError(
                f"scenario directory {reference.scenario_id} declares id {scenario.scenario_id}"
            )
        try:
            maximum_task_invocation_count = max(
                _evaluation_invocation_count(suite, scenario, task.position)
                for task in scenario.coding_tasks
            )
            suite.phase_deadline_policy.validate_sequential_evaluation(
                maximum_task_invocation_count
            )
        except ValueError as error:
            raise BenchmarkSuiteExpansionError(
                f"scenario {scenario.scenario_id} evaluation plan is not bounded: {error}"
            ) from error
        scenarios.append(scenario)

    return ExpandedBenchmarkSuite(
        suite=suite,
        repository_scenarios=tuple(scenarios),
        is_subset=selected_ids != all_ids,
    )


def _evaluation_invocation_count(
    suite: object,
    scenario: RepositoryScenario,
    task_position: int,
) -> int:
    plan = (
        scenario.learning_evaluation_invocation_plan_for_task(task_position)
        if type(suite) is LearningBenchmarkSuite
        else scenario.evaluation_invocation_plan_for_task(task_position)
    )
    return plan.required_invocation_count
