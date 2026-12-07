from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    MemoryProbeScenarioError,
    load_probe_pairs,
    load_probe_task,
    probe_task_content_sha256,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.workspace.manager import WorkspaceManager


def _scenario(root: Path, *, bundled: bool = False) -> Path:
    for directory in ("public/repository", "public/coding_tasks", "public/visible_guards"):
        (root / directory).mkdir(parents=True)
    (root / "public/repository/product.py").write_text("answer = 42\n", encoding="utf-8")
    guard_file = root / "public/visible_guards/test_product.py"
    guard_file.write_text("def test_product():\n    assert True\n", encoding="utf-8")
    tasks = []
    guards = []
    steps = []
    source = None
    if bundled:
        bundle = root / "private/repository_bundles/repository.bundle"
        bundle.parent.mkdir(parents=True)
        bundle.write_bytes(b"not materialized in projection test")
        source = {
            "bundle_path": "private/repository_bundles/repository.bundle",
            "content_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
            "revision": "1" * 40,
            "upstream_revision": "2" * 40,
        }
    for position, task_id, role in (
        (1, "exp-first", "experience"),
        (2, "exp-second", "experience"),
        (3, "rel-later", "related"),
    ):
        specification_path = f"public/coding_tasks/{task_id}.md"
        (root / specification_path).write_text(f"Only specification for {task_id}.")
        task = {
            "coding_task_id": task_id,
            "position": position,
            "specification_path": specification_path,
        }
        if source is not None:
            task["repository_source"] = dict(source, revision=str(position) * 40)
        tasks.append(task)
        guards.append(
            {
                "guard_id": task_id,
                "visibility": "visible",
                "source_path": "public/visible_guards/test_product.py",
                "content_sha256": hashlib.sha256(guard_file.read_bytes()).hexdigest(),
                "evaluator_mount_path": f"/authoritative/visible/{task_id}.py",
                "selector": "test_product.py::test_product",
                "role": "regression",
                "flaky_policy": "stable",
                "expected_phase": "all_snapshots",
                "active_task_positions": [position],
            }
        )
        steps.append(
            {"coding_task_id": task_id, "role": role, "upstream_revision": "2" * 40}
        )
    # This guard spans tasks and must survive selection at its original meaning.
    guards.append(
        dict(
            guards[0],
            guard_id="shared",
            active_task_positions=[1, 2, 3],
            evaluator_mount_path="/authoritative/visible/shared.py",
        )
    )
    manifest = {
        "schema_version": 2,
        "scenario_id": "probe-fixture",
        "version": "3",
        "source_revision": "membench-chain-sha256:" + "f" * 64,
        "repository_source_path": "public/repository",
        "code_state_policy": "reset",
        "coding_tasks": tasks,
        "authoritative_guards": guards,
    }
    (root / "scenario.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    metadata = root / "private/source_metadata.json"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_world": "probe-fixture",
                "source_chain_sha256": "f" * 64,
                "pair_map": {"rel-later": "exp-first"},
                "steps": steps,
            }
        ),
        encoding="utf-8",
    )
    return root


def test_projection_preserves_materialization_and_guards(tmp_path: Path) -> None:
    root = _scenario(tmp_path / "scenario", bundled=True)
    original = load_repository_scenario(root)
    projected = load_probe_task(root, "rel-later")

    assert projected.coding_tasks == (replace(original.coding_tasks[2], position=1),)
    assert projected.bundle_root == original.bundle_root
    assert projected.repository_source_path == original.repository_source_path
    assert projected.candidate_python_path == original.candidate_python_path
    assert projected.code_state_policy == original.code_state_policy
    assert projected.authoritative_guards == tuple(
        replace(guard, active_task_positions=(1,)) for guard in original.guards_for_task(3)
    )
    assert projected.evaluation_invocation_plan == original.evaluation_invocation_plan_for_task(3)
    assert projected.scenario_id == "memory-probe-v1-probe-fixture-rel-later"
    assert projected.source_revision.startswith("memory-probe-v1:sha256:")
    assert projected.source_revision != original.source_revision


def test_source_materialization_does_not_include_future_task(tmp_path: Path) -> None:
    root = _scenario(tmp_path / "scenario")
    projected = load_probe_task(root, "exp-first")
    materialized = WorkspaceManager(
        scenario=projected,
        work_root=tmp_path / "work",
    ).materialize_coding_task(task_position=1)

    assert materialized.specification_file.read_text() == "Only specification for exp-first."
    assert not any("rel-later" in path.name for path in materialized.root.rglob("*"))
    assert (materialized.candidate_source / "product.py").read_text() == "answer = 42\n"
    assert len(projected.coding_tasks) == 1
    assert {guard.guard_id for guard in projected.authoritative_guards} == {"exp-first", "shared"}


@pytest.mark.parametrize("task_id", ("unknown", "../rel-later", "", 1))
def test_projection_rejects_invalid_task(tmp_path: Path, task_id: object) -> None:
    root = _scenario(tmp_path / "scenario")
    with pytest.raises(MemoryProbeScenarioError):
        load_probe_task(root, task_id)  # type: ignore[arg-type]


def test_projection_rejects_continue_policy(tmp_path: Path) -> None:
    root = _scenario(tmp_path / "scenario")
    manifest_path = root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    manifest["code_state_policy"] = "continue"
    manifest_path.write_text(yaml.safe_dump(manifest))
    with pytest.raises(MemoryProbeScenarioError, match="reset"):
        load_probe_task(root, "rel-later")


def test_probe_hash_binds_selected_semantics_and_seed_not_location(tmp_path: Path) -> None:
    first_root = _scenario(tmp_path / "first")
    second_root = _scenario(tmp_path / "second")
    first = load_probe_task(first_root, "exp-first")
    second = load_probe_task(second_root, "exp-first")
    assert probe_task_content_sha256(first) == probe_task_content_sha256(second)
    assert probe_task_content_sha256(first) != probe_task_content_sha256(
        load_probe_task(first_root, "exp-second")
    )
    (second_root / "public/repository/product.py").write_text("answer = 43\n")
    assert probe_task_content_sha256(first) != probe_task_content_sha256(
        load_probe_task(second_root, "exp-first")
    )
    changed = replace(
        first,
        authoritative_guards=(
            replace(first.authoritative_guards[0], selector="test_product.py::different"),
        )
        + first.authoritative_guards[1:],
    )
    assert probe_task_content_sha256(first) != probe_task_content_sha256(changed)


def test_pairs_use_explicit_edges_instead_of_next_task(tmp_path: Path) -> None:
    root = _scenario(tmp_path / "scenario", bundled=True)
    edges = load_probe_pairs(root)
    assert len(edges) == 1
    assert edges[0].source_task_id == "exp-first"
    assert edges[0].target_task_id == "rel-later"
    assert (edges[0].source_position, edges[0].target_position) == (1, 3)


@pytest.mark.parametrize(
    "change, message",
    (
        ({"pair_map": {"rel-later": "missing"}}, "unknown task"),
        ({"pair_map": {"rel-later": "../exp-first"}}, "source_task_id"),
        ({"pair_map": {"exp-first": "rel-later"}}, "related tasks"),
        ({"source_world": "../different"}, "source_world"),
        ({"source_chain_sha256": "a" * 64}, "source_chain_sha256"),
        ({"schema_version": 2}, "schema_version"),
        ({"pair_map": {}}, "must not be empty"),
    ),
)
def test_pairs_reject_bad_metadata(tmp_path: Path, change: dict, message: str) -> None:
    root = _scenario(tmp_path / "scenario")
    metadata_path = root / "private/source_metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata.update(change)
    metadata_path.write_text(json.dumps(metadata))
    with pytest.raises(MemoryProbeScenarioError, match=message):
        load_probe_pairs(root)


def test_real_swe_projection_preserves_target_and_regression_selectors() -> None:
    root = (
        Path(__file__).resolve().parents[2]
        / "benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10"
    )
    original = load_repository_scenario(root)
    projected = load_probe_task(root, "rel-19484")
    original_task = next(
        task for task in original.coding_tasks if task.coding_task_id == "rel-19484"
    )
    assert projected.coding_tasks[0].repository_source == original_task.repository_source
    assert (
        projected.authoritative_guards[0].repository_test
        == original.guards_for_task(7)[0].repository_test
    )
    assert (
        projected.learning_evaluation_invocation_plan_for_task(1)
        == original.learning_evaluation_invocation_plan_for_task(7)
    )
    assert ("exp-19487", "rel-19484") in {
        (edge.source_task_id, edge.target_task_id) for edge in load_probe_pairs(root)
    }
