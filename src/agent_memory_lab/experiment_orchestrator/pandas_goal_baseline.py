"""Frozen baseline-relative Pandas goal calibration, separate from benchmark scores.

Only unchanged task-entry selector results determine the new regression set.
Candidate outcomes never select tests. Existing assets, target selectors, masked
revision, and evaluator image remain pinned. No hidden test text is exported.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.formal_admission import FormalEvaluatorCatalog
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import project_probe_catalog
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    load_probe_task, probe_task_content_sha256,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_study import canonical_hash
from agent_memory_lab.models.benchmark import RepositoryScenario

SCENARIO_ID = "featurebench-pandas-large-3"
TASK_ID = "large-test-all-methods"
GOAL_SCENARIO_ID = f"memory-probe-v1-pandas-goal-v1-{SCENARIO_ID}-{TASK_ID}"
EVALUATOR_IMAGE_ID = "sha256:ec502fcb8d6db7cd037b0e23324f35422bd6eb12af777fb1220d21c74b49b24e"
BASELINE_TREE_SHA256 = "02d100ee0f1269ccef9e7cf36444ac4418e615d870316982ee893636ef6988e9"
MASKED_REVISION = "d4b6dbfb135a2405e5989d844a635c2d77c54b89"
UPSTREAM_REVISION = "82fa27153e5b646ecdb78cfc6ecf3e1750443892"
_DIAGNOSTIC = "artifacts/pandas-memory-v1/preflight/regression-selector-diagnostic-all-methods-001/result.json"
_BASELINE = "artifacts/pandas-memory-v1/preflight/baseline-evaluation-all-methods-001/result.json"
_STAGE = "artifacts/pandas-memory-v1/codex/stage1-source-calibration-03"
_WORK = f"{_STAGE}/work/source-large-test-all-methods"
_EVIDENCE_HASHES = {
    _DIAGNOSTIC: "bab6cdbc241c6a0da4f8ceaa6e91f099010ce0b6a09801b9d24e3695fca29197",
    _BASELINE: "ce32bb5f311b64fb44dd155687f3921eecff1e960910502425b4b3457773e069",
    f"{_STAGE}/plan.json": "ac9624b05d775733d68ccfd01a843bb91d7a50f97f21240088a4ef21ac87b6c3",
    f"{_WORK}/probe-binding.json": "f9be2d1832d43b50448b76c65d28b9494808c7525df09fc0ea21017992c4812a",
    f"{_WORK}/telemetry.json": "57a1ee65f4d1b59a712186dee90435345c06177dc70cd27559ae9e945ed57de3",
}


class PandasGoalBaselineError(ValueError):
    """The frozen baseline evidence or requested goal projection has changed."""


def _require(value: bool, message: str) -> None:
    if not value:
        raise PandasGoalBaselineError(message)


def _read_evidence(project_root: Path) -> dict[str, dict]:
    values = {}
    for relative, expected in _EVIDENCE_HASHES.items():
        raw = (project_root / relative).read_bytes()
        _require(hashlib.sha256(raw).hexdigest() == expected,
                 f"frozen baseline evidence changed: {relative}")
        values[relative] = json.loads(raw)
    return values


def _baseline_partition(diagnostic: dict, selectors: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    # Deliberately ignore all attempt rows and all candidate-derived summaries.
    rows = [row for row in diagnostic["rows"] if row["snapshot"] == "task-entry"]
    _require(len(rows) == len(selectors) == 5, "baseline must cover five selectors exactly")
    indexed = {row["selector_id"]: row for row in rows}
    _require(len(indexed) == len(rows), "duplicate baseline selector")
    passed, failed = [], []
    for index, selector in enumerate(selectors, 1):
        row = indexed.get(f"regression-selector-{index}", {})
        _require(row.get("selector_sha256") == hashlib.sha256(selector.encode()).hexdigest(),
                 "baseline selector identity mismatch")
        _require(row.get("snapshot_sha256") == BASELINE_TREE_SHA256,
                 "baseline selector used another tree")
        _require(row.get("infrastructure_failure_reason") is None
                 and all(row.get(k) is True for k in (
                     "guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent")),
                 "baseline selector lacks clean completed evaluation")
        status = row.get("regression_status")
        _require(status in {"pass", "fail"} and row.get("passed") is (status == "pass"),
                 "baseline selector outcome is not conclusive")
        (passed if status == "pass" else failed).append(selector)
    _require(len(passed) == 4 and len(failed) == 1, "frozen baseline is not four pass and one fail")
    return tuple(passed), tuple(failed)


def goal_baseline_manifest(scenario_root: Path) -> dict:
    """Verify hash-bound historical metadata and task-entry; return safe audit data."""
    scenario_root = Path(scenario_root).resolve()
    _require(scenario_root.name == SCENARIO_ID, "goal calibration requires the pinned Pandas scenario")
    project_root = scenario_root.parents[3]
    evidence = _read_evidence(project_root)
    diagnostic = evidence[_DIAGNOSTIC]
    baseline = evidence[_BASELINE]
    stage = evidence[f"{_STAGE}/plan.json"]
    binding = evidence[f"{_WORK}/probe-binding.json"]
    telemetry = evidence[f"{_WORK}/telemetry.json"]
    original = load_probe_task(scenario_root, TASK_ID)
    source = original.coding_tasks[0].repository_source
    _require(source is not None and source.revision == MASKED_REVISION
             and source.upstream_revision == UPSTREAM_REVISION, "Pandas source revision changed")
    _require(canonical_hash(stage["config"]) == stage["sha256"] == diagnostic["source_stage_sha256"],
             "original stage commitment mismatch")
    task_commitment = stage["config"]["task_commitments"][f"{SCENARIO_ID}/{TASK_ID}"]
    _require(probe_task_content_sha256(original) == task_commitment["projection_sha256"],
             "original task semantics changed")
    _require(binding["catalog_sha256"] == diagnostic["evaluation_catalog_sha256"]
             == baseline["evaluation_catalog_sha256"] == task_commitment["catalog_sha256"],
             "original evaluator catalog mismatch")
    semantic = binding["run"]["positions"][0]["evaluation_semantic_commitment"]
    _require(semantic == diagnostic["original_evaluation_semantic_commitment"]
             == baseline["evaluation_semantic_commitment"], "original evaluator semantics mismatch")
    _require(diagnostic["image_content_id"] == baseline["image_content_id"] == EVALUATOR_IMAGE_ID
             == "sha256:" + semantic["evaluator_runtime_sha256"], "evaluator image changed")
    _require(diagnostic["repository_revision"] == baseline["repository_revision"] == source.revision
             and diagnostic["upstream_revision"] == baseline["upstream_revision"] == source.upstream_revision,
             "historical evidence uses another revision")
    task_entry = project_root / _WORK / "private-candidate-snapshots/position-1/task-entry"
    _require(candidate_tree_sha256(task_entry) == BASELINE_TREE_SHA256
             == diagnostic["snapshot_sha256"]["task-entry"] == baseline["baseline_snapshot_sha256"]
             == telemetry["attempts"][0]["delta_base_tree_sha256"], "task-entry baseline hash mismatch")
    _require(baseline["target_passed"] is False and baseline["regression_passed"] is False
             and baseline["infrastructure_failure_reason"] is None, "original baseline verdict changed")
    _require(all(diagnostic[k] is True for k in (
        "all_original_snapshots_unchanged", "all_independent_copies_unchanged",
        "all_evaluator_containers_network_none", "all_evaluator_containers_removed", "evaluator_quiescent")),
        "baseline diagnosis lacks isolation and cleanup proof")
    guards = original.guards_for_task(1)
    _require(len(guards) == 1 and guards[0].repository_test is not None,
             "goal calibration requires the original single repository guard")
    guard = guards[0]
    _require(hashlib.sha256((scenario_root / guard.source_path).read_bytes()).hexdigest() == guard.content_sha256,
             "original guard asset changed")
    passing, known_failure = _baseline_partition(diagnostic, guard.repository_test.pass_to_pass)
    return {
        "schema_version": "pandas-goal-v1.baseline-relative-projection/v1",
        "original_scenario_id": SCENARIO_ID, "task_id": TASK_ID,
        "evidence_sha256": dict(_EVIDENCE_HASHES),
        "original_projection_sha256": task_commitment["projection_sha256"],
        "original_evaluation_semantic_commitment": semantic,
        "baseline_snapshot_sha256": BASELINE_TREE_SHA256,
        "repository_revision": source.revision, "upstream_revision": source.upstream_revision,
        "evaluator_image_content_id": EVALUATOR_IMAGE_ID,
        "guard_asset_sha256": guard.content_sha256,
        "target_selectors": list(guard.repository_test.fail_to_pass),
        "regression_selectors": list(passing), "known_baseline_failures": list(known_failure),
        "selection_rule": "unchanged task-entry outcomes only; candidate outcomes ignored",
        "benchmark_score_eligible": False,
        "interpretation": "Target plus baseline-passing file selectors; not original FeatureBench full-suite success.",
    }


def load_goal_task(scenario_root: Path, coding_task_id: str) -> RepositoryScenario:
    """Drop only the frozen baseline-failing regression selector in a new identity."""
    _require(coding_task_id == TASK_ID, "goal calibration supports only large-test-all-methods")
    manifest = goal_baseline_manifest(scenario_root)
    original = load_probe_task(scenario_root, coding_task_id)
    guard = original.authoritative_guards[0]
    projected_guard = replace(guard, repository_test=replace(
        guard.repository_test, pass_to_pass=tuple(manifest["regression_selectors"])))
    projection = replace(original, scenario_id=GOAL_SCENARIO_ID,
                         authoritative_guards=(projected_guard,),
                         source_revision=f"memory-probe-v1:sha256:{canonical_hash(manifest)}")
    return replace(projection, source_revision=f"memory-probe-v1:sha256:{probe_task_content_sha256(projection)}")


def goal_catalog(catalog: FormalEvaluatorCatalog, original_scenario_id: str,
                 projection: RepositoryScenario) -> FormalEvaluatorCatalog:
    """Preserve the admitted image/resources and commit the changed goal semantics."""
    _require(original_scenario_id == SCENARIO_ID and projection.scenario_id == GOAL_SCENARIO_ID,
             "goal evaluator projection identity mismatch")
    _require(projection == load_goal_task(projection.bundle_root, TASK_ID),
             "goal evaluator projection differs from frozen baseline policy")
    # Reuse the canonical route selector, then give the actual goal semantics
    # their own identity and content hash. The temporary catalog is never used.
    temporary = project_probe_catalog(catalog, original_scenario_id, replace(
        projection, scenario_id=f"memory-probe-v1-{SCENARIO_ID}-{TASK_ID}"))
    route = replace(temporary.routes[0], scenario_id=projection.scenario_id,
                    binding_id=f"pandas-goal-v1-{temporary.routes[0].binding_id}")
    _require(route.image.image_content_id == EVALUATOR_IMAGE_ID, "goal evaluator image is not pinned")
    semantic = goal_baseline_manifest(projection.bundle_root)["original_evaluation_semantic_commitment"]
    _require(catalog.evaluator_id == semantic["evaluator_id"]
             and catalog.configuration_sha256 == semantic["evaluator_configuration_sha256"],
        "goal evaluator configuration changed")
    payload = {"schema_version": "pandas-goal-v1.evaluator-catalog/v1",
               "parent_catalog_sha256": catalog.content_sha256,
               "projection_sha256": probe_task_content_sha256(projection),
               "route_id": route.binding_id, "evaluator_id": catalog.evaluator_id,
               "configuration_sha256": catalog.configuration_sha256,
               "image_content_id": route.image.image_content_id,
               "resources": asdict(route.resources)}
    return replace(temporary, catalog_id=f"pandas-goal-v1-{temporary.catalog_id}",
                   content_sha256=canonical_hash(payload), routes=(route,))
