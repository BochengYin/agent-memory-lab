from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.models.benchmark import CodeStatePolicy, GuardVisibility
from agent_memory_lab.repository_scenario.validation import (
    RepositoryScenarioValidationError,
    load_repository_scenario,
)


def write_minimal_scenario(root: Path) -> Path:
    repository = root / "public" / "repository"
    coding_tasks = root / "public" / "coding_tasks"
    guards = root / "public" / "visible_guards"
    repository.mkdir(parents=True)
    coding_tasks.mkdir(parents=True)
    guards.mkdir(parents=True)
    (repository / "product.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    (coding_tasks / "keep-answer.md").write_text("Keep answer() returning 42.\n", encoding="utf-8")
    guard = guards / "test_answer.py"
    guard.write_text("def test_answer():\n    assert True\n", encoding="utf-8")
    guard_hash = hashlib.sha256(guard.read_bytes()).hexdigest()
    manifest = {
        "schema_version": 1,
        "scenario_id": "minimal-sequence",
        "version": "1",
        "source_revision": "0123456789abcdef",
        "repository_source_path": "public/repository",
        "code_state_policy": "reset",
        "coding_tasks": [
            {
                "coding_task_id": "keep-answer",
                "position": 1,
                "specification_path": "public/coding_tasks/keep-answer.md",
            }
        ],
        "authoritative_guards": [
            {
                "guard_id": "visible-answer",
                "visibility": "visible",
                "source_path": "public/visible_guards/test_answer.py",
                "content_sha256": guard_hash,
                "evaluator_mount_path": "/authoritative/visible/test_answer.py",
                "selector": "test_answer.py::test_answer",
                "role": "regression",
                "flaky_policy": "stable",
                "expected_phase": "all_snapshots",
            }
        ],
    }
    (root / "scenario.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return root


def test_repository_scenario_builds_ordered_tasks_and_verified_guards(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")

    scenario = load_repository_scenario(scenario_root)

    assert scenario.scenario_id == "minimal-sequence"
    assert scenario.code_state_policy is CodeStatePolicy.RESET
    assert [(task.position, task.coding_task_id) for task in scenario.coding_tasks] == [
        (1, "keep-answer")
    ]
    assert scenario.authoritative_guards[0].visibility is GuardVisibility.VISIBLE
    assert scenario.evaluation_invocation_plan.required_invocation_count == 1
    assert scenario.evaluation_invocation_plan.invocations[0].invocation_id == (
        "guard:visible-answer"
    )
    assert (
        scenario.authoritative_guards[0].content_sha256
        == hashlib.sha256(
            (scenario_root / "public/visible_guards/test_answer.py").read_bytes()
        ).hexdigest()
    )


def test_repository_scenario_rejects_guard_content_changed_after_manifest(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    (scenario_root / "public/visible_guards/test_answer.py").write_text(
        "def test_answer():\n    assert False\n", encoding="utf-8"
    )

    with pytest.raises(RepositoryScenarioValidationError, match="content hash mismatch"):
        load_repository_scenario(scenario_root)


def test_repository_scenario_rejects_guard_id_that_can_escape_materialization(
    tmp_path: Path,
) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["authoritative_guards"][0]["guard_id"] = "../../candidate"
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(RepositoryScenarioValidationError, match="guard_id"):
        load_repository_scenario(scenario_root)


def test_repository_scenario_rejects_symlink_into_private_assets(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    private = scenario_root / "private/hidden_tests"
    private.mkdir(parents=True)
    hidden = private / "test_hidden.py"
    hidden.write_text("private = True\n", encoding="utf-8")
    os.symlink(hidden, scenario_root / "public/repository/private-link.py")

    with pytest.raises(RepositoryScenarioValidationError, match="symlink"):
        load_repository_scenario(scenario_root)


def test_repository_scenario_validates_private_reference_solution(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    solution = scenario_root / "private/reference_solutions/keep-answer"
    solution.mkdir(parents=True)
    (solution / "product.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["coding_tasks"][0][
        "reference_solution_path"
    ] = "private/reference_solutions/keep-answer"
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    scenario = load_repository_scenario(scenario_root)

    assert str(scenario.coding_tasks[0].reference_solution_path) == (
        "private/reference_solutions/keep-answer"
    )
