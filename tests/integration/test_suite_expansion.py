from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.benchmark_suite.expansion import (
    BenchmarkSuiteExpansionError,
    expand_benchmark_suite,
)
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.models.memory import MemorySetupContext, MemoryStateView
from agent_memory_lab.workspace import WorkspaceManager


def scenario_content_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        relative_path = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(relative_path)
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def write_scenario(root: Path) -> None:
    repository = root / "public/repository"
    tasks = root / "public/coding_tasks"
    guards = root / "public/visible_guards"
    hidden_guards = root / "private/hidden_tests"
    repository.mkdir(parents=True)
    tasks.mkdir(parents=True)
    guards.mkdir(parents=True)
    hidden_guards.mkdir(parents=True)
    (repository / "product.py").write_text("answer = 42\n", encoding="utf-8")
    (repository / "product.py").chmod(0o444)
    (tasks / "task.md").write_text("Preserve answer.\n", encoding="utf-8")
    guard = guards / "test_product.py"
    guard.write_text("def test_product():\n    assert True\n", encoding="utf-8")
    hidden_guard = hidden_guards / "test_private.py"
    hidden_guard.write_text("def test_private():\n    assert True\n", encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "scenario_id": "minimal-sequence",
        "version": "1",
        "source_revision": "0123456789abcdef",
        "repository_source_path": "public/repository",
        "code_state_policy": "reset",
        "coding_tasks": [
            {
                "coding_task_id": "preserve-answer",
                "position": 1,
                "specification_path": "public/coding_tasks/task.md",
            }
        ],
        "authoritative_guards": [
            {
                "guard_id": "visible-product",
                "visibility": "visible",
                "source_path": "public/visible_guards/test_product.py",
                "content_sha256": hashlib.sha256(guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/visible/test_product.py",
                "selector": "test_product.py::test_product",
                "role": "regression",
                "flaky_policy": "stable",
                "expected_phase": "all_snapshots",
            },
            {
                "guard_id": "hidden-product",
                "visibility": "hidden",
                "source_path": "private/hidden_tests/test_private.py",
                "content_sha256": hashlib.sha256(hidden_guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/hidden/test_private.py",
                "selector": "test_private.py::test_private",
                "role": "target",
                "flaky_policy": "stable",
                "expected_phase": "attempt",
            },
        ],
    }
    (root / "scenario.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")


def write_suite(path: Path, content_sha256: str) -> None:
    manifest = {
        "schema_version": 1,
        "benchmark_id": "coding_agent_memory_continuity",
        "suite_id": "core-v1",
        "version": "1.0.0",
        "scoring_protocol_id": "ordered-progress-v1",
        "feedback_policy": "sanitized_failure_feedback",
        "attempt_policy": {
            "max_attempts_per_coding_task": 10,
            "agent_phase_timeout_seconds": 7200,
        },
        "phase_deadline_policy": {
            "agent_phase_close_timeout_seconds": 120,
            "memory_setup_timeout_seconds": 600,
            "evaluation_invocation_timeout_seconds": 300,
            "evaluation_phase_timeout_seconds": 700,
            "evaluation_overhead_margin_seconds": 100,
            "finalization_timeout_seconds": 120,
            "memory_cleanup_timeout_seconds": 120,
            "environment_close_timeout_seconds": 60,
        },
        "repository_scenarios": [
            {"scenario_id": "minimal-sequence", "content_sha256": content_sha256}
        ],
    }
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")


def write_learning_scenario(root: Path) -> None:
    repository = root / "public/repository"
    tasks = root / "public/coding_tasks"
    hidden_guards = root / "private/hidden_tests"
    repository.mkdir(parents=True)
    tasks.mkdir(parents=True)
    hidden_guards.mkdir(parents=True)
    (repository / "product.py").write_text("answer = 42\n", encoding="utf-8")
    (tasks / "task.md").write_text("Preserve answer.\n", encoding="utf-8")
    patch = hidden_guards / "repository-tests.patch"
    patch.write_text(
        "diff --git a/tests/test_product.py b/tests/test_product.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/tests/test_product.py\n"
        "@@ -0,0 +1,5 @@\n"
        "+def test_target():\n"
        "+    assert True\n"
        "+\n"
        "+def test_regression():\n"
        "+    assert True\n",
        encoding="utf-8",
    )
    manifest = {
        "schema_version": 2,
        "scenario_id": "learning-sequence",
        "version": "1",
        "source_revision": "0123456789abcdef",
        "repository_source_path": "public/repository",
        "code_state_policy": "reset",
        "coding_tasks": [
            {
                "coding_task_id": "preserve-answer",
                "position": 1,
                "specification_path": "public/coding_tasks/task.md",
            }
        ],
        "authoritative_guards": [
            {
                "guard_id": "repository-tests",
                "visibility": "hidden",
                "source_path": "private/hidden_tests/repository-tests.patch",
                "content_sha256": hashlib.sha256(patch.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/hidden/repository-tests.patch",
                "selector": "repository-tests",
                "role": "both",
                "flaky_policy": "stable",
                "expected_phase": "attempt",
                "repository_test": {
                    "runner": "swebench_pytest",
                    "fail_to_pass": ["tests/test_product.py::test_target"],
                    "pass_to_pass": ["tests/test_product.py::test_regression"],
                },
            }
        ],
    }
    (root / "scenario.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False),
        encoding="utf-8",
    )


def write_learning_suite(path: Path, content_sha256: str) -> None:
    manifest = {
        "schema_version": 2,
        "benchmark_id": "coding_agent_memory_continuity",
        "suite_id": "learning-v1",
        "version": "1.0.0",
        "scoring_protocol_id": "evaluation-driven-learning-v1",
        "learning_policy": {
            "max_diagnostic_attempts_per_coding_task": 3,
            "diagnostic": {
                "effort": "medium",
                "absolute_timeout_seconds": 1200,
                "no_progress_timeout_seconds": 600,
            },
            "capture": {
                "effort": "low",
                "absolute_timeout_seconds": 90,
                "no_progress_timeout_seconds": None,
            },
            "unchanged_candidate_limit": 2,
            "ordinary_unsolved_continues": True,
            "feedback_policy": "structured_target_and_regression",
        },
        "phase_deadline_policy": {
            "agent_phase_close_timeout_seconds": 10,
            "memory_setup_timeout_seconds": 10,
            "evaluation_invocation_timeout_seconds": 20,
            "evaluation_phase_timeout_seconds": 50,
            "evaluation_overhead_margin_seconds": 10,
            "finalization_timeout_seconds": 10,
            "memory_cleanup_timeout_seconds": 10,
            "environment_close_timeout_seconds": 10,
        },
        "repository_scenarios": [
            {"scenario_id": "learning-sequence", "content_sha256": content_sha256}
        ],
    }
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")


def test_suite_expansion_validates_scenario_content_hash_before_building_tasks(
    tmp_path: Path,
) -> None:
    scenario_root = tmp_path / "scenarios/minimal-sequence"
    write_scenario(scenario_root)
    suite_path = tmp_path / "suite.yaml"
    write_suite(suite_path, scenario_content_hash(scenario_root))

    expansion = expand_benchmark_suite(suite_path, tmp_path / "scenarios")
    policies = resolve_suite_policies(expansion.suite)

    assert expansion.is_subset is False
    assert [scenario.scenario_id for scenario in expansion.repository_scenarios] == [
        "minimal-sequence"
    ]
    assert expansion.repository_scenarios[0].coding_tasks[0].coding_task_id == "preserve-answer"
    assert [guard.guard_id for guard in expansion.repository_scenarios[0].authoritative_guards] == [
        "visible-product",
        "hidden-product",
    ]
    assert policies.canonical is True
    assert policies.attempt_policy.agent_phase_timeout_seconds == 7200

    materialized = WorkspaceManager(
        scenario=expansion.repository_scenarios[0],
        work_root=tmp_path / "workspace",
    ).materialize_coding_task(task_position=1)

    assert (materialized.candidate_source / "product.py").read_text(encoding="utf-8") == (
        "answer = 42\n"
    )
    (materialized.candidate_source / "product.py").write_text("answer = 43\n", encoding="utf-8")
    assert (materialized.candidate_source / "product.py").read_text(encoding="utf-8") == (
        "answer = 43\n"
    )
    assert materialized.specification_file.read_text(encoding="utf-8") == "Preserve answer.\n"
    assert len(materialized.visible_guard_files) == 1
    assert materialized.visible_guard_files[0].name == "test_product.py"
    assert materialized.visible_guard_files[0].stat().st_mode & 0o222 == 0
    assert not (materialized.root / "private").exists()

    memory_plan = NoneMemoryMechanism().build_coding_task_setup(
        MemorySetupContext(
            benchmark_run_id="run-1",
            scenario_id=expansion.repository_scenarios[0].scenario_id,
            coding_task_id=materialized.coding_task.coding_task_id,
            task_position=materialized.coding_task.position,
            public_task_specification=materialized.coding_task.specification,
            agent_capabilities=frozenset(),
            memory_state_view=MemoryStateView(scopes=()),
        )
    )

    assert memory_plan.mechanism_id == "none"
    assert memory_plan.contributions == ()

    for directory in (
        materialized.root / "authoritative_visible_guards/visible-product",
        materialized.root / "authoritative_visible_guards",
    ):
        directory.chmod(0o755)


def test_suite_expansion_rejects_scenario_changed_after_suite_hash(tmp_path: Path) -> None:
    scenario_root = tmp_path / "scenarios/minimal-sequence"
    write_scenario(scenario_root)
    suite_path = tmp_path / "suite.yaml"
    write_suite(suite_path, scenario_content_hash(scenario_root))
    product = scenario_root / "public/repository/product.py"
    product.chmod(0o644)
    product.write_text("answer = 0\n", encoding="utf-8")

    with pytest.raises(BenchmarkSuiteExpansionError, match="content hash mismatch"):
        expand_benchmark_suite(suite_path, tmp_path / "scenarios")


def test_suite_deadline_bound_uses_the_largest_task_plan_not_all_scenario_guards(
    tmp_path: Path,
) -> None:
    scenario_root = tmp_path / "scenarios/minimal-sequence"
    write_scenario(scenario_root)
    second_specification = scenario_root / "public/coding_tasks/task-two.md"
    second_specification.write_text("Preserve answer again.\n", encoding="utf-8")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["coding_tasks"].append(
        {
            "coding_task_id": "preserve-answer-again",
            "position": 2,
            "specification_path": "public/coding_tasks/task-two.md",
        }
    )
    task_two_guards = []
    for guard in manifest["authoritative_guards"]:
        guard["active_task_positions"] = [1]
        task_two_guard = dict(guard)
        task_two_guard["guard_id"] = f"task-two-{guard['guard_id']}"
        task_two_guard["evaluator_mount_path"] = (
            f"/authoritative/{guard['visibility']}/task-two-{Path(guard['source_path']).name}"
        )
        task_two_guard["active_task_positions"] = [2]
        task_two_guards.append(task_two_guard)
    manifest["authoritative_guards"].extend(task_two_guards)
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    suite_path = tmp_path / "suite.yaml"
    write_suite(suite_path, scenario_content_hash(scenario_root))

    expansion = expand_benchmark_suite(suite_path, tmp_path / "scenarios")

    scenario = expansion.repository_scenarios[0]
    assert scenario.evaluation_invocation_plan.required_invocation_count == 4
    assert scenario.evaluation_invocation_plan_for_task(1).required_invocation_count == 2
    assert scenario.evaluation_invocation_plan_for_task(2).required_invocation_count == 2


def test_learning_suite_expansion_binds_split_target_and_regression_plan(
    tmp_path: Path,
) -> None:
    scenario_root = tmp_path / "scenarios/learning-sequence"
    write_learning_scenario(scenario_root)
    suite_path = tmp_path / "learning-suite.yaml"
    write_learning_suite(suite_path, scenario_content_hash(scenario_root))

    expansion = expand_benchmark_suite(suite_path, tmp_path / "scenarios")
    scenario = expansion.repository_scenarios[0]
    plan = scenario.learning_evaluation_invocation_plan_for_task(1)

    assert [invocation.partition.value for invocation in plan.invocations] == [
        "target",
        "regression",
    ]
    assert plan.required_invocation_count == 2


def test_learning_suite_deadline_validation_counts_both_partitions(tmp_path: Path) -> None:
    scenario_root = tmp_path / "scenarios/learning-sequence"
    write_learning_scenario(scenario_root)
    suite_path = tmp_path / "learning-suite.yaml"
    write_learning_suite(suite_path, scenario_content_hash(scenario_root))
    manifest = yaml.safe_load(suite_path.read_text(encoding="utf-8"))
    manifest["phase_deadline_policy"]["evaluation_phase_timeout_seconds"] = 49
    suite_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(BenchmarkSuiteExpansionError, match="at least 50"):
        expand_benchmark_suite(suite_path, tmp_path / "scenarios")
