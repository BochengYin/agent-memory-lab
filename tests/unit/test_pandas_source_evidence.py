from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

import pytest

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator import pandas_source_evidence as evidence


def write(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture(params=["large-test-all-methods", "large-test-describe"])
def source(tmp_path, request):
    task_id = request.param
    production_paths = evidence.SOURCE_PRODUCTION_PATHS[task_id]
    root = tmp_path / "campaign"
    root.mkdir()
    cell = {"stage": "stage1-pandas-source", "cell_id": "all-methods-source", "run_id": "pandas-source-run",
            "scenario_id": evidence.SCENARIO_ID, "task_id": task_id, "arm": "source", "source": True,
            "status": "completed", "target_pass": True, "regression_pass": True, "cleanup_proven": True,
            "failure_reason": None}
    write(root / "cells.json", [cell])
    projected = f"memory-probe-v1-{evidence.SCENARIO_ID}-{task_id}"
    image = "sha256:" + "f" * 64
    commitment = {"evaluator_id": "fixture-pandas", "evaluator_configuration_sha256": "c" * 64}
    config = {"stage": cell["stage"], "success_capture": False, "image": image,
              "budget": {"source_max_attempts": 3},
              "assignments": [{k: cell[k] for k in ("cell_id", "scenario_id", "task_id", "arm")}],
              "task_commitments": {f"{evidence.SCENARIO_ID}/{task_id}":
                  {"projection_sha256": "a" * 64, "catalog_sha256": "b" * 64}}}
    seal = hashlib.sha256(evidence._canonical(config)).hexdigest()
    write(root / cell["stage"] / "plan.json", {"config": config, "sha256": seal})
    write(root / "solver-image.lock.json", {"image_content_id": image,
                                          "pandas_native_upstream_revision": evidence.UPSTREAM_REVISION})
    files = {}
    for name in ("memory_probe_runtime.py", "memory_probe_study_run.py"):
        relative = "experiment_orchestrator/" + name
        data = b"# Frozen source runtime fixture, not current source code.\n"
        path = root / cell["stage"] / "implementation-source" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        files[relative] = hashlib.sha256(data).hexdigest()
    write(root / cell["stage"] / "implementation.json", {
        "schema_version": "memory-probe-local-implementation-v1", "source_archive": "implementation-source", "files": files})
    work = root / cell["stage"] / "work" / cell["cell_id"]
    snapshots = work / "private-candidate-snapshots/position-1"
    baseline = snapshots / "task-entry"
    for relative in production_paths:
        path = baseline / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("class GroupBy:\n    pass\n")
    (baseline / "pandas/tests").mkdir()
    (baseline / "pandas/tests/test_public.py").write_text("PUBLIC_TEST_BODY_NOT_FOR_WRITER = True\n")
    previous = candidate_tree_sha256(baseline)
    attempts = []
    for number in (1, 2):
        candidate = snapshots / f"attempt-{number}"
        shutil.copytree(baseline, candidate)
        (candidate / "pandas/core/groupby/groupby.py").write_text(
            f"class GroupBy:\n    def size(self):\n        return {number}\n")
        current = candidate_tree_sha256(candidate)
        attempts.append({"attempt_id": f"{cell['run_id']}-attempt-{number}", "agent_session_id": "source-session",
            "candidate_snapshot_sha256": current, "evaluated_snapshot_sha256": current,
            "delta_base_tree_sha256": previous, "evaluation_semantic_commitment": commitment,
            "evaluation_id": f"candidate:{cell['run_id']}:task-1:attempt-{number}:evaluation:evidence",
            "target_passed": number == 2, "regression_passed": number == 2, "infrastructure_failure": False})
        previous = current
    provenance = {"scenario_id": projected, "coding_task_id": cell["task_id"],
        "source_revision": "memory-probe-v1:sha256:" + "d" * 64,
        "evaluation_semantic_commitment": commitment, "scenario_content_sha256": "a" * 64,
        "catalog_sha256": "b" * 64, "agent_image": image}
    write(work / "telemetry.json", {"source": True, "success_capture": False, "cleanup_proven": True,
        "session_id": "source-session", "provenance": provenance, "attempts": attempts,
        "phases": [{"phase": "diagnostic"}, {"phase": "evaluation"}, {"phase": "close"}]})
    write(work / "probe-binding.json", {"agent_image": image, "catalog_sha256": "b" * 64,
        "run": {"run_id": cell["run_id"], "scenario_id": projected, "scenario_content_sha256": "a" * 64,
                "positions": [{"coding_task_id": cell["task_id"], "task_position": 1,
                               "evaluation_semantic_commitment": commitment}]}})
    # Real Pandas public prompt is 104,253 bytes; this ensures no legacy 32KiB cap.
    issue = "Public GroupBy task interface and requirements.\n" * 2300
    issue += '''\nPath: `/testbed/pandas/core/groupby/groupby.py`
```python
class GroupBy:
    def shift(self):
        """The narrative word must not become a symbol."""
```
Path: `/testbed/pandas/tests/test_hidden.py`
```python
def forbidden_hidden_symbol():
    pass
```
'''
    specification = work / "coding-tasks/position-1/materialized-task/coding_task/specification.md"
    specification.parent.mkdir(parents=True)
    specification.write_text(issue)
    public = tmp_path / "public"
    public_issue = public / evidence.SCENARIO_ID / "public/coding_tasks" / (task_id + ".md")
    public_issue.parent.mkdir(parents=True)
    public_issue.write_text(issue)
    scenario_root = public / evidence.SCENARIO_ID
    bundle = scenario_root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"Fixture bundle bytes are hashed, never opened as Git objects.")
    bundle_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
    write(scenario_root / "scenario.yaml", {
        "schema_version": 2, "scenario_id": evidence.SCENARIO_ID,
        "source_revision": "membench-chain-sha256:" + "e" * 64,
        "coding_tasks": [{"coding_task_id": task_id, "specification_path": f"public/coding_tasks/{task_id}.md",
            "repository_source": {"bundle_path": "private/repository_bundles/repository.bundle",
                "content_sha256": bundle_hash, "revision": evidence.SOURCE_REVISIONS[task_id],
                "upstream_revision": evidence.UPSTREAM_REVISION}}]})
    write(scenario_root / "private/source_metadata.json", {
        "source_world": evidence.SCENARIO_ID, "source_chain_sha256": "e" * 64,
        "steps": [{"coding_task_id": task_id, "upstream_revision": evidence.UPSTREAM_REVISION}]})
    (work / "unread-private-reference.txt").write_text("PRIVATE_REFERENCE_MUST_NEVER_BE_READ_OR_EXPORTED")
    return root, cell, work, public


def build(source):
    root, cell, _, public = source
    return evidence.build_pandas_source_evidence(root, cell, public_scenario_root=public)


def test_verified_source_exports_actual_failure_success_without_legacy_capture(source):
    value = build(source)
    encoded = evidence.canonical_pandas_source_evidence_bytes(value)
    assert encoded == evidence.canonical_pandas_source_evidence_bytes(build(source))
    assert [a["target_passed"] for a in value["attempts"]] == [False, True]
    assert [a["regression_passed"] for a in value["attempts"]] == [False, True]
    assert value["source"]["source_outcome"] == "success_after_failure"
    assert value["source"]["success_capture"] is False
    assert value["source"]["successful_candidate_sha256"] == value["attempts"][-1]["candidate_snapshot_sha256"]
    assert value["production_diff_allowlist"] == list(evidence.SOURCE_PRODUCTION_PATHS[value["source_task_id"]])
    assert b"return 1" in encoded and b"return 2" in encoded
    assert b"PUBLIC_TEST_BODY" not in encoded and b"PRIVATE_REFERENCE" not in encoded
    assert len(value["public_issue"]["text"].encode()) > 100_000
    assert set(value["artifact_sha256"]) == {"recorded_cell", "cells_file_at_export", "stage_plan_file",
        "implementation_manifest", "solver_lock", "telemetry", "probe_binding", "repository_bundle",
        "scenario_metadata", "source_metadata"}
    assert value["source"]["upstream_revision"] == evidence.UPSTREAM_REVISION
    assert value["source"]["repository_revision"] == evidence.SOURCE_REVISIONS[value["source_task_id"]]
    assert {"GroupBy", "size", "GroupBy.size", "GroupBy.shift", "pandas.core.groupby.groupby.GroupBy.size"}.issubset(value["supported_symbols"])
    assert "word" not in value["supported_symbols"]
    assert "forbidden_hidden_symbol" not in value["supported_symbols"]


def test_first_try_success_does_not_invent_failure_history(source):
    _, _, work, _ = source
    path = work / "telemetry.json"
    data = json.loads(path.read_bytes())
    data["attempts"] = data["attempts"][:1]
    data["attempts"][0].update(target_passed=True, regression_passed=True)
    write(path, data)
    value = build(source)
    assert value["source"]["source_outcome"] == "first_try_success"
    assert len(value["attempts"]) == 1


@pytest.mark.parametrize("change", ["session", "evaluated_hash", "delta", "verdict_unknown", "final_failure",
                                     "infrastructure", "capture_enabled", "capture_executed", "cleanup", "exception"])
def test_rejects_unproven_lifecycle_or_evaluation(source, change):
    _, _, work, _ = source
    path = work / "telemetry.json"
    data = json.loads(path.read_bytes())
    last = data["attempts"][-1]
    if change == "session": last["agent_session_id"] = "different-session"
    if change == "evaluated_hash": last["evaluated_snapshot_sha256"] = "0" * 64
    if change == "delta": last["delta_base_tree_sha256"] = "0" * 64
    if change == "verdict_unknown": last["regression_passed"] = None
    if change == "final_failure": last["target_passed"] = False
    if change == "infrastructure": last["infrastructure_failure"] = True
    if change == "capture_enabled": data["success_capture"] = True
    if change == "capture_executed": data["phases"].append({"phase": "capture"})
    if change == "cleanup": data["cleanup_proven"] = False
    if change == "exception": data["exception_type"] = "RuntimeError"
    write(path, data)
    with pytest.raises(evidence.PandasSourceEvidenceError): build(source)


@pytest.mark.parametrize("change", ["stage_seal", "archive", "image", "assignment", "legacy_card", "unsupported_task"])
def test_rejects_changed_frozen_records(source, change):
    root, cell, _, _ = source
    if change == "stage_seal":
        path = root / cell["stage"] / "plan.json"
        data = json.loads(path.read_bytes()); data["config"]["success_capture"] = True
        write(path, data)
    if change == "archive":
        (root / cell["stage"] / "implementation-source/experiment_orchestrator/memory_probe_runtime.py").write_text("changed")
    if change == "image": write(root / "solver-image.lock.json", {"image_content_id": "sha256:" + "0" * 64})
    if change == "assignment": cell["run_id"] = "substituted-run"
    if change == "legacy_card":
        cell["memory_file"] = "old-card.json"; write(root / "cells.json", [cell])
    if change == "unsupported_task": cell["task_id"] = "large-test-info"
    with pytest.raises(evidence.PandasSourceEvidenceError): build(source)


def test_rejects_mutated_candidate_and_public_prompt(source):
    _, _, work, _ = source
    path = work / "private-candidate-snapshots/position-1/attempt-2/pandas/core/groupby/groupby.py"
    original = path.read_bytes(); path.write_text("changed")
    with pytest.raises(evidence.PandasSourceEvidenceError, match="snapshot hash"): build(source)
    path.write_bytes(original)
    (work / "coding-tasks/position-1/materialized-task/coding_task/specification.md").write_text("different")
    with pytest.raises(evidence.PandasSourceEvidenceError, match="public issue"): build(source)


def test_rejects_symlinked_evidence(source):
    _, _, work, _ = source
    path = work / "telemetry.json"
    replacement = work / "other.json"
    replacement.write_bytes(path.read_bytes()); path.unlink(); path.symlink_to(replacement)
    with pytest.raises(evidence.PandasSourceEvidenceError): build(source)


def test_rejects_oversized_issue_or_export_instead_of_truncating(source, monkeypatch):
    monkeypatch.setattr(evidence, "MAX_PUBLIC_ISSUE_BYTES", 32 * 1024)
    with pytest.raises(evidence.PandasSourceEvidenceError): build(source)
    monkeypatch.setattr(evidence, "MAX_PUBLIC_ISSUE_BYTES", 128 * 1024)
    monkeypatch.setattr(evidence, "MAX_EVIDENCE_BYTES", 1024)
    with pytest.raises(evidence.PandasSourceEvidenceError, match="total budget"): build(source)


def test_symbol_extractor_ignores_narrative_variables_and_function_local_helpers():
    symbols = evidence._declared_symbols('''
"""def fake(): pass"""
word = "arbitrary"
class GroupBy:
    def shift(self):
        local_name = 1
        def hidden_local():
            pass
''', "pandas/core/groupby/groupby.py")
    assert "GroupBy.shift" in symbols
    assert not {"fake", "word", "arbitrary", "local_name", "hidden_local"} & symbols


@pytest.mark.parametrize("change", ["bundle", "task_revision", "upstream", "metadata_upstream", "solver_upstream"])
def test_rejects_inconsistent_repository_or_upstream_metadata(source, change):
    root, _, _, public = source
    scenario_root = public / evidence.SCENARIO_ID
    if change == "bundle":
        (scenario_root / "private/repository_bundles/repository.bundle").write_bytes(b"changed")
    elif change == "solver_upstream":
        path = root / "solver-image.lock.json"
        value = json.loads(path.read_bytes()); value["pandas_native_upstream_revision"] = "0" * 40
        write(path, value)
    elif change == "metadata_upstream":
        path = scenario_root / "private/source_metadata.json"
        value = json.loads(path.read_bytes()); value["steps"][0]["upstream_revision"] = "0" * 40
        write(path, value)
    else:
        path = scenario_root / "scenario.yaml"
        value = json.loads(path.read_bytes())
        field = "revision" if change == "task_revision" else "upstream_revision"
        value["coding_tasks"][0]["repository_source"][field] = "0" * 40
        write(path, value)
    with pytest.raises(evidence.PandasSourceEvidenceError): build(source)


def test_info_probe_cannot_be_exported_as_training_evidence(source):
    root, cell, _, public = source
    changed = {**cell, "task_id": "large-test-info"}
    write(root / "cells.json", [changed])
    with pytest.raises(evidence.PandasSourceEvidenceError, match="allowlist"):
        evidence.build_pandas_source_evidence(root, changed, public_scenario_root=public)


def test_describe_production_allowlist_matches_only_its_explicit_public_paths():
    root = evidence.PUBLIC_SCENARIO_ROOT / evidence.SCENARIO_ID
    issue = (root / "public/coding_tasks/large-test-describe.md").read_text()
    import re
    paths = {p.removeprefix("/testbed/") for p in re.findall(r"(?m)^Path:\s*`([^`]+)`", issue)}
    assert paths == set(evidence.SOURCE_PRODUCTION_PATHS["large-test-describe"])
    assert len(paths) == 11
    symbols = evidence._public_interface_symbols(issue, tuple(paths))
    assert "GroupBy.describe" in symbols
    assert "consensus_name_attr" in symbols
