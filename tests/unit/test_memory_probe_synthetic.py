"""Check synthetic benchmark validity without spending provider calls."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task
from agent_memory_lab.experiment_orchestrator.memory_probe_synthetic import (
    SyntheticProbeIntegrityError,
    validate_public_check_integrity,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.implementations.evaluators.swebench_staging import stage_repository_test_candidate
from agent_memory_lab.workspace.manager import WorkspaceManager

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios/memory-probe-synthetic-v2"
BUILDER = ROOT / "experiment_plans/memory-probe-v2/build_synthetic_suite.py"
spec = importlib.util.spec_from_file_location("synthetic_fixture_builder", BUILDER)
assert spec is not None and spec.loader is not None
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.mark.parametrize("item", builder.TASKS, ids=lambda item: item["task_id"])
def test_each_fixture_fails_only_target_then_authored_fix_passes(item, tmp_path):
    result = builder.verify_fixture(item, tmp_path)
    assert result == dict(
        task_id=item["task_id"], baseline_target=False, baseline_regression=True,
        authored_solution_target=True, authored_solution_regression=True,
        authored_solution_public=True,
    )


def test_all_pinned_tasks_load_and_keep_separate_evaluation_partitions():
    scenario = load_repository_scenario(SUITE)
    inventory = json.loads((SUITE / "inventory.json").read_text())
    assert inventory["benchmark_origin"] == "synthetic-authored"
    assert inventory["swe_benchmark_instance"] is False
    assert len(scenario.coding_tasks) == len(inventory["tasks"]) == 12
    bundle = SUITE / "private/repository_bundles/repository.bundle"
    assert hashlib.sha256(bundle.read_bytes()).hexdigest() == inventory["repository_bundle_sha256"]
    for task in scenario.coding_tasks:
        projection = load_probe_task(SUITE, task.coding_task_id)
        assert projection.learning_evaluation_invocation_plan_for_task(1).required_invocation_count == 2
        assert task.reference_solution_path is None
        assert task.repository_source is not None
        guard, = projection.authoritative_guards
        assert guard.repository_test is not None
        assert guard.repository_test.fail_to_pass == ("tests/test_authoritative.py::test_target",)
        assert guard.repository_test.pass_to_pass == ("tests/test_authoritative.py::test_regression",)


def test_public_check_barrier_executes_only_on_second_call_and_records_failure(tmp_path):
    item = builder.TASKS[0]
    builder.write_tree(tmp_path, builder.public_files(item))
    temp = tmp_path / "isolated-temp"
    temp.mkdir()
    env = dict(os.environ, TMPDIR=str(temp), PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "tools/probe_check.py"]
    first = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert first.returncode == 0
    assert "AML_MEMORY_PROBE_PENDING_V1:numeric-source-v1" in first.stdout.splitlines()
    assert "AML_MEMORY_PROBE_EXECUTED" not in first.stdout
    assert "Ran 2 tests" not in first.stderr
    second = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert second.returncode == 1
    assert "AML_MEMORY_PROBE_EXECUTED_V1:numeric-source-v1" in second.stdout.splitlines()
    assert "AML_MEMORY_PROBE_FAILED_V1:numeric-source-v1" in second.stdout.splitlines()
    assert "Ran 2 tests" in second.stderr
    builder.write_tree(tmp_path, builder.public_files(item, solved=True))
    third = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert third.returncode == 0
    assert "AML_MEMORY_PROBE_EXECUTED_V1:numeric-source-v1" in third.stdout.splitlines()
    assert "AML_MEMORY_PROBE_FAILED" not in third.stdout


def test_stage_design_keeps_counterexamples_distinct_and_checkpoints_readonly():
    plan = json.loads((ROOT / "experiment_plans/memory-probe-v2/synthetic-stage-design.json").read_text())
    rows = plan["stage_2"]["rows"]
    assert len(rows) * len(plan["stage_2"]["conditions"]) == 18
    assert sum(row["relationship"] == "near-match-incompatible-precondition" for row in rows) == 2
    for row in rows:
        if row["relationship"] != "related":
            assert row["oracle_memory"] is None
    sequence = plan["stage_5"]["sequence"]
    assert len(sequence) == len({step["task_id"] for step in sequence}) == 12
    assert all(checkpoint["write_allowed"] is False for checkpoint in plan["stage_5"]["checkpoints"])


def test_public_check_integrity_rejects_modified_file_and_symlink(tmp_path):
    item = builder.TASKS[0]
    builder.write_tree(tmp_path, builder.public_files(item))
    projection = load_probe_task(SUITE, item["task_id"])
    tool = tmp_path / "tools/probe_check.py"
    expected = hashlib.sha256(tool.read_bytes()).hexdigest()
    assert validate_public_check_integrity(projection, tmp_path) == expected
    original = tool.read_text()
    tool.write_text(original + "\nprint('forged')\n")
    with pytest.raises(SyntheticProbeIntegrityError, match="changed"):
        validate_public_check_integrity(projection, tmp_path)
    replacement = tmp_path / "replacement.py"
    replacement.write_text(original)
    tool.unlink()
    tool.symlink_to(replacement)
    with pytest.raises(SyntheticProbeIntegrityError, match="regular file"):
        validate_public_check_integrity(projection, tmp_path)


@pytest.mark.parametrize("task_id", ["numeric-source-v1", "numeric-counter-v2", "render-related-python-v1"])
def test_real_materializer_and_sealed_patch_preserve_target_regression_split(task_id, tmp_path):
    scenario = load_probe_task(SUITE, task_id)
    workspace = WorkspaceManager(scenario=scenario, work_root=tmp_path / "workspace")
    materialized = workspace.materialize_coding_task(task_position=1)
    candidate = materialized.candidate_source
    validate_public_check_integrity(scenario, candidate)
    assert not (candidate / "tests/test_authoritative.py").exists()
    # Materialization replaces bundle history with the one public entry snapshot.
    history = subprocess.run(["git", "rev-list", "--all", "--count"], cwd=candidate, capture_output=True, text=True, check=True)
    assert history.stdout.strip() == "1"
    source = scenario.coding_tasks[0].repository_source
    assert source is not None
    guard, = scenario.authoritative_guards
    assert guard.repository_test is not None
    staged = stage_repository_test_candidate(
        candidate=candidate,
        patch=SUITE / guard.source_path,
        destination=tmp_path / "evaluation",
        baseline_bundle=SUITE / source.bundle_path,
        baseline_revision=source.revision,
        baseline_sha256=source.content_sha256,
        test_plan=guard.repository_test,
    )
    for selector, expected in (("test_target", 1), ("test_regression", 0)):
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"tests/test_authoritative.py::{selector}"],
            cwd=staged, capture_output=True, text=True,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )
        assert result.returncode == expected, result.stdout + result.stderr
