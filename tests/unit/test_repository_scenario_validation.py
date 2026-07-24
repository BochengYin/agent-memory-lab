from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath

import pytest
import yaml

from agent_memory_lab.models.benchmark import (
    CodeStatePolicy,
    GuardVisibility,
    RepositoryTestRunner,
    TaskRepositorySource,
)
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


def test_task_repository_source_rejects_an_escaping_bundle_path() -> None:
    with pytest.raises(ValueError, match="private/repository_bundles"):
        TaskRepositorySource(
            bundle_path=PurePosixPath("../repository.bundle"),
            content_sha256="0" * 64,
            revision="1" * 40,
            upstream_revision="2" * 40,
        )


def test_repository_scenario_builds_ordered_tasks_and_verified_guards(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")

    scenario = load_repository_scenario(scenario_root)

    assert scenario.scenario_id == "minimal-sequence"
    assert scenario.code_state_policy is CodeStatePolicy.RESET
    assert scenario.candidate_python_path == PurePosixPath(".")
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


def test_repository_scenario_validates_candidate_python_path_inside_repository(
    tmp_path: Path,
) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    (scenario_root / "public/repository/src").mkdir()
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["candidate_python_path"] = "src"
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    scenario = load_repository_scenario(scenario_root)

    assert scenario.candidate_python_path == PurePosixPath("src")


@pytest.mark.parametrize("candidate_python_path", ("missing", "../private"))
def test_repository_scenario_rejects_unsafe_or_missing_candidate_python_path(
    tmp_path: Path,
    candidate_python_path: str,
) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["candidate_python_path"] = candidate_python_path
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(RepositoryScenarioValidationError, match="candidate_python_path"):
        load_repository_scenario(scenario_root)


def test_repository_scenario_selects_only_guards_active_for_the_coding_task(
    tmp_path: Path,
) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    second_specification = scenario_root / "public/coding_tasks/task-two.md"
    second_specification.write_text("Complete task two.\n", encoding="utf-8")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["coding_tasks"].append(
        {
            "coding_task_id": "task-two",
            "position": 2,
            "specification_path": "public/coding_tasks/task-two.md",
        }
    )
    task_two_guard = dict(manifest["authoritative_guards"][0])
    task_two_guard.update(
        {
            "guard_id": "task-two-visible",
            "evaluator_mount_path": "/authoritative/visible/test_task_two.py",
            "active_task_positions": [2],
        }
    )
    manifest["authoritative_guards"].append(task_two_guard)
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    scenario = load_repository_scenario(scenario_root)

    assert scenario.authoritative_guards[1].active_task_positions == (2,)
    assert [guard.guard_id for guard in scenario.guards_for_task(1)] == ["visible-answer"]
    assert [guard.guard_id for guard in scenario.guards_for_task(2)] == [
        "visible-answer",
        "task-two-visible",
    ]
    assert [
        invocation.guard_id
        for invocation in scenario.evaluation_invocation_plan_for_task(2).invocations
    ] == ["visible-answer", "task-two-visible"]


@pytest.mark.parametrize("active_task_positions", ([2], [1, 1], [True]))
def test_repository_scenario_rejects_invalid_active_task_positions(
    tmp_path: Path,
    active_task_positions: list[object],
) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["authoritative_guards"][0]["active_task_positions"] = active_task_positions
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(
        RepositoryScenarioValidationError,
        match="active_task_positions",
    ):
        load_repository_scenario(scenario_root)


def test_repository_scenario_rejects_a_reactivated_guard_identity(
    tmp_path: Path,
) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    for position in (2, 3):
        specification = scenario_root / f"public/coding_tasks/task-{position}.md"
        specification.write_text(f"Complete task {position}.\n", encoding="utf-8")
        manifest["coding_tasks"].append(
            {
                "coding_task_id": f"task-{position}",
                "position": position,
                "specification_path": f"public/coding_tasks/task-{position}.md",
            }
        )
    manifest["authoritative_guards"][0]["active_task_positions"] = [1, 3]
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(
        RepositoryScenarioValidationError,
        match="active_task_positions must be contiguous",
    ):
        load_repository_scenario(scenario_root)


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


def test_schema_v2_loads_a_hash_pinned_task_repository_bundle(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    bundle = scenario_root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"offline repository bundle")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = 2
    manifest["coding_tasks"][0]["repository_source"] = {
        "bundle_path": "private/repository_bundles/repository.bundle",
        "content_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
        "revision": "1" * 40,
        "upstream_revision": "2" * 40,
    }
    hidden_guard = scenario_root / "private/hidden_tests/test_answer.patch"
    hidden_guard.parent.mkdir(parents=True)
    hidden_guard.write_text(
        """diff --git a/tests/test_product.py b/tests/test_product.py
index 0000000..1111111 100644
--- a/tests/test_product.py
+++ b/tests/test_product.py
@@ -0,0 +1 @@
+def test_answer(): pass
""",
        encoding="utf-8",
    )
    manifest["authoritative_guards"][0].update(
        {
            "visibility": "hidden",
            "source_path": "private/hidden_tests/test_answer.patch",
            "content_sha256": hashlib.sha256(hidden_guard.read_bytes()).hexdigest(),
            "evaluator_mount_path": "/authoritative/hidden/test_answer.patch",
            "selector": "test_answer.patch",
        }
    )
    manifest["authoritative_guards"][0]["repository_test"] = {
        "runner": "swebench_pytest",
        "fail_to_pass": ["tests/test_product.py::test_answer"],
        "pass_to_pass": ["tests/test_product.py::test_regression"],
    }
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    scenario = load_repository_scenario(scenario_root)

    task_source = scenario.coding_tasks[0].repository_source
    assert task_source is not None
    assert task_source.revision == "1" * 40
    assert task_source.upstream_revision == "2" * 40
    test_plan = scenario.authoritative_guards[0].repository_test
    assert test_plan is not None
    assert test_plan.runner is RepositoryTestRunner.SWEBENCH_PYTEST
    assert test_plan.fail_to_pass == ("tests/test_product.py::test_answer",)
    assert test_plan.test_file_paths == (PurePosixPath("tests/test_product.py"),)


def test_schema_v2_rejects_task_bundle_hash_drift(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    bundle = scenario_root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"offline repository bundle")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = 2
    manifest["coding_tasks"][0]["repository_source"] = {
        "bundle_path": "private/repository_bundles/repository.bundle",
        "content_sha256": "0" * 64,
        "revision": "1" * 40,
        "upstream_revision": "2" * 40,
    }
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(RepositoryScenarioValidationError, match="bundle content hash mismatch"):
        load_repository_scenario(scenario_root)


def test_task_repository_sources_require_reset_code_state(tmp_path: Path) -> None:
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    bundle = scenario_root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"offline repository bundle")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = 2
    manifest["code_state_policy"] = "continue"
    manifest["coding_tasks"][0]["repository_source"] = {
        "bundle_path": "private/repository_bundles/repository.bundle",
        "content_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
        "revision": "1" * 40,
        "upstream_revision": "2" * 40,
    }
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(RepositoryScenarioValidationError, match="require code_state_policy reset"):
        load_repository_scenario(scenario_root)
