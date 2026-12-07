from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
from shutil import copytree

import pytest

from agent_memory_lab.experiment_orchestrator import pandas_goal_baseline as baseline
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import build_probe_run_plan, probe_policies
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
from tests.unit.test_memory_probe_bindings import _catalog, _plan

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / baseline.SCENARIO_ID


@dataclass(frozen=True)
class SyntheticBaseline:
    scenario_root: Path
    tree_sha256: str
    evidence_sha256: dict[str, str]
    diagnostic: dict


@pytest.fixture(scope="module")
def synthetic_baseline(tmp_path_factory):
    """Use tracked benchmark assets and synthetic, independently pinned evidence."""
    project = tmp_path_factory.mktemp("pandas-goal-baseline")
    scenario_root = project / SCENARIO.relative_to(ROOT)
    copytree(SCENARIO, scenario_root)
    task_entry = project / baseline._WORK / "private-candidate-snapshots/position-1/task-entry"
    task_entry.mkdir(parents=True)
    (task_entry / "public_example.py").write_text("VALUE = 1\n", encoding="utf-8")
    tree_sha256 = baseline.candidate_tree_sha256(task_entry)
    task = load_probe_task(scenario_root, baseline.TASK_ID)
    source = task.coding_tasks[0].repository_source
    assert source is not None
    guard = task.authoritative_guards[0].repository_test
    assert guard is not None
    catalog_sha256 = "a" * 64
    semantic = {
        "evaluator_id": "swebench",
        "evaluator_configuration_sha256": "b" * 64,
        "evaluator_runtime_sha256": baseline.EVALUATOR_IMAGE_ID.removeprefix("sha256:"),
    }
    config = {
        "task_commitments": {
            f"{baseline.SCENARIO_ID}/{baseline.TASK_ID}": {
                "projection_sha256": probe_task_content_sha256(task),
                "catalog_sha256": catalog_sha256,
            },
        },
    }
    stage_sha256 = baseline.canonical_hash(config)
    details = {
        "evaluation_catalog_sha256": catalog_sha256,
        "image_content_id": baseline.EVALUATOR_IMAGE_ID,
        "repository_revision": source.revision,
        "upstream_revision": source.upstream_revision,
    }
    rows = []
    for index, selector in enumerate(guard.pass_to_pass, start=1):
        passed = index <= 4
        rows.append({
            "snapshot": "task-entry",
            "selector_id": f"regression-selector-{index}",
            "selector_sha256": hashlib.sha256(selector.encode()).hexdigest(),
            "snapshot_sha256": tree_sha256,
            "guard_assets_verified": True,
            "evaluator_containers_removed": True,
            "evaluator_quiescent": True,
            "infrastructure_failure_reason": None,
            "regression_status": "pass" if passed else "fail",
            "passed": passed,
        })
    diagnostic = {
        **details,
        "source_stage_sha256": stage_sha256,
        "original_evaluation_semantic_commitment": semantic,
        "snapshot_sha256": {"task-entry": tree_sha256},
        "rows": [*rows, {"snapshot": "candidate-attempt"}],
        "all_original_snapshots_unchanged": True,
        "all_independent_copies_unchanged": True,
        "all_evaluator_containers_network_none": True,
        "all_evaluator_containers_removed": True,
        "evaluator_quiescent": True,
    }
    evidence = {
        baseline._DIAGNOSTIC: diagnostic,
        baseline._BASELINE: {
            **details,
            "evaluation_semantic_commitment": semantic,
            "baseline_snapshot_sha256": tree_sha256,
            "target_passed": False,
            "regression_passed": False,
            "infrastructure_failure_reason": None,
        },
        f"{baseline._STAGE}/plan.json": {"config": config, "sha256": stage_sha256},
        f"{baseline._WORK}/probe-binding.json": {
            "catalog_sha256": catalog_sha256,
            "run": {"positions": [{"evaluation_semantic_commitment": semantic}]},
        },
        f"{baseline._WORK}/telemetry.json": {"attempts": [{"delta_base_tree_sha256": tree_sha256}]},
    }
    pins = {}
    for relative, document in evidence.items():
        raw = json.dumps(document, sort_keys=True).encode()
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        pins[relative] = hashlib.sha256(raw).hexdigest()
    return SyntheticBaseline(scenario_root, tree_sha256, pins, diagnostic)


@pytest.fixture
def scenario(synthetic_baseline, monkeypatch):
    monkeypatch.setattr(baseline, "BASELINE_TREE_SHA256", synthetic_baseline.tree_sha256)
    monkeypatch.setattr(baseline, "_EVIDENCE_HASHES", synthetic_baseline.evidence_sha256)
    return synthetic_baseline.scenario_root


@pytest.fixture
def original(scenario):
    return load_probe_task(scenario, baseline.TASK_ID)


@pytest.fixture
def diagnostic(synthetic_baseline):
    return synthetic_baseline.diagnostic


def test_projection_keeps_targets_assets_and_masked_source(original, scenario):
    projected = baseline.load_goal_task(scenario, baseline.TASK_ID)
    before, after = original.authoritative_guards[0], projected.authoritative_guards[0]
    assert projected.coding_tasks == original.coding_tasks
    assert projected.evaluation_invocation_plan == original.evaluation_invocation_plan
    assert after == replace(before, repository_test=replace(
        before.repository_test, pass_to_pass=before.repository_test.pass_to_pass[:4]))
    assert projected.scenario_id != original.scenario_id
    assert projected.source_revision != original.source_revision
    assert probe_task_content_sha256(projected) != probe_task_content_sha256(original)
    assert len(before.repository_test.pass_to_pass) == 5  # original unmodified
    manifest = baseline.goal_baseline_manifest(scenario)
    assert manifest["known_baseline_failures"] == [before.repository_test.pass_to_pass[4]]
    assert manifest["benchmark_score_eligible"] is False


def test_partition_never_uses_candidate_results_or_summaries(original, diagnostic):
    changed = deepcopy(diagnostic)
    changed["rows"] = [row for row in changed["rows"] if row["snapshot"] == "task-entry"]
    changed["baseline_passing_selector_ids"] = []
    changed["baseline_passing_selector_count"] = 0
    changed["newly_failing_selector_ids"] = ["arbitrary"]
    selectors = original.authoritative_guards[0].repository_test.pass_to_pass
    assert baseline._baseline_partition(changed, selectors) == (selectors[:4], selectors[4:])


@pytest.mark.parametrize("field,value", [
    ("selector_sha256", "0" * 64), ("snapshot_sha256", "1" * 64),
    ("regression_status", "unknown"), ("infrastructure_failure_reason", "timeout"),
    ("guard_assets_verified", False), ("evaluator_containers_removed", False),
    ("evaluator_quiescent", False), ("passed", False),
])
def test_partition_fails_closed_on_invalid_baseline_row(original, diagnostic, field, value):
    changed = deepcopy(diagnostic)
    changed["rows"][0][field] = value
    with pytest.raises(baseline.PandasGoalBaselineError):
        baseline._baseline_partition(changed, original.authoritative_guards[0].repository_test.pass_to_pass)


def test_duplicate_selector_is_rejected(original, diagnostic):
    changed = deepcopy(diagnostic)
    changed["rows"][1]["selector_id"] = changed["rows"][0]["selector_id"]
    with pytest.raises(baseline.PandasGoalBaselineError, match="duplicate"):
        baseline._baseline_partition(changed, original.authoritative_guards[0].repository_test.pass_to_pass)


def test_evidence_bytes_are_pinned_before_reading_payload(tmp_path):
    path = tmp_path / baseline._DIAGNOSTIC
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    with pytest.raises(baseline.PandasGoalBaselineError, match="evidence changed"):
        baseline._read_evidence(tmp_path)


def test_live_entry_tree_is_reverified(monkeypatch, scenario):
    monkeypatch.setattr(baseline, "candidate_tree_sha256", lambda _: "0" * 64)
    with pytest.raises(baseline.PandasGoalBaselineError, match="task-entry baseline"):
        baseline.goal_baseline_manifest(scenario)


def test_another_task_is_not_silently_projected():
    with pytest.raises(baseline.PandasGoalBaselineError, match="only large-test-all-methods"):
        baseline.load_goal_task(SCENARIO, "large-test-info")


def test_goal_catalog_is_bound_to_new_semantics_and_builds_run_plan(tmp_path, monkeypatch, scenario):
    projection = baseline.load_goal_task(scenario, baseline.TASK_ID)
    fake = _catalog(tmp_path, projection)
    manifest = baseline.goal_baseline_manifest(scenario)
    fake = replace(fake, configuration_sha256=manifest["original_evaluation_semantic_commitment"]["evaluator_configuration_sha256"],
                   routes=(replace(fake.routes[0], scenario_id=baseline.SCENARIO_ID),))
    monkeypatch.setattr(baseline, "EVALUATOR_IMAGE_ID", fake.routes[0].image.image_content_id)
    # Check evaluator-image admission separately from the already verified projection.
    monkeypatch.setattr(baseline, "load_goal_task", lambda *_: projection)
    monkeypatch.setattr(baseline, "goal_baseline_manifest", lambda *_: manifest)
    projected_catalog = baseline.goal_catalog(fake, baseline.SCENARIO_ID, projection)
    assert projected_catalog.routes[0].image is fake.routes[0].image
    assert projected_catalog.routes[0].resources is fake.routes[0].resources
    assert projected_catalog.routes[0].scenario_id == projection.scenario_id
    assert projected_catalog.content_sha256 != fake.content_sha256
    policies, _ = probe_policies(_plan(), True, 2)
    run = build_probe_run_plan("pandas-goal-test", projection, "codex", "none", projected_catalog, policies)
    assert run.scenario_id == projection.scenario_id
    assert run.positions[0].evaluation_semantic_commitment.evaluator_runtime_sha256 == fake.routes[0].image.image_content_id[7:]
    with pytest.raises(baseline.PandasGoalBaselineError, match="differs from frozen"):
        baseline.goal_catalog(fake, baseline.SCENARIO_ID, replace(projection, source_revision="memory-probe-v1:sha256:" + "0" * 64))
    monkeypatch.setattr(baseline, "EVALUATOR_IMAGE_ID", "sha256:" + "0" * 64)
    with pytest.raises(baseline.PandasGoalBaselineError, match="image is not pinned"):
        baseline.goal_catalog(fake, baseline.SCENARIO_ID, projection)
