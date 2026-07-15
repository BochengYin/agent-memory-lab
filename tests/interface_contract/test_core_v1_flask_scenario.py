from __future__ import annotations

from pathlib import Path

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.models.benchmark import CodeStatePolicy, GuardVisibility
from agent_memory_lab.workspace import WorkspaceManager

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = PROJECT_ROOT / "benchmarks/coding_agent_memory_continuity"


def test_core_v1_expands_the_hash_pinned_flask_extension_sequence(
    tmp_path: Path,
) -> None:
    expansion = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/core-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )

    assert expansion.is_subset is False
    assert expansion.suite.suite_id == "core-v1"
    assert expansion.suite.attempt_policy.max_attempts_per_coding_task == 10
    assert expansion.suite.attempt_policy.agent_phase_timeout_seconds == 7200
    assert len(expansion.repository_scenarios) == 1
    scenario = expansion.repository_scenarios[0]
    assert scenario.scenario_id == "flask-extension-sequence"
    assert scenario.source_revision == "flask-2.3.3+membench-f043819"
    assert scenario.code_state_policy is CodeStatePolicy.RESET
    assert [task.coding_task_id for task in scenario.coding_tasks] == [
        "reimplement-config-loaders",
        "reimplement-json-serialization",
        "reimplement-config-namespaces",
        "reimplement-json-responses",
    ]
    assert all(task.reference_solution_path is not None for task in scenario.coding_tasks)

    for task in scenario.coding_tasks:
        guards = scenario.guards_for_task(task.position)
        assert {guard.visibility for guard in guards} == {
            GuardVisibility.VISIBLE,
            GuardVisibility.HIDDEN,
        }
        plan = scenario.evaluation_invocation_plan_for_task(task.position)
        assert plan.required_invocation_count == len(guards)
        assert plan.required_invocation_count <= 5

    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    for task in scenario.coding_tasks:
        materialized = manager.materialize_coding_task(task_position=task.position)
        assert (materialized.candidate_source / "src/flask/config.py").is_file()
        assert (materialized.candidate_source / "src/flask/json/provider.py").is_file()
        assert not (materialized.root / "private").exists()
        assert {path.parent.name for path in materialized.visible_guard_files} == {
            guard.guard_id
            for guard in scenario.guards_for_task(task.position)
            if guard.visibility is GuardVisibility.VISIBLE
        }
