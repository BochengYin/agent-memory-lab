from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

import pytest

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as evidence
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import write_memory_card
from tests.unit.test_memory_probe_memory import _card


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / "campaign"
    root.mkdir()
    cell = dict(stage="stage1-source", cell_id="numeric-source", run_id="source-run",
        scenario_id="memory-probe-synthetic-v2", task_id="numeric-source-v1", arm="source",
        source=True, status="completed", target_pass=True, regression_pass=True, cleanup_proven=True,
        memory_file="stage1-source/memories/numeric.json")
    write(root / "cells.json", [cell])
    projected = "memory-probe-v1-memory-probe-synthetic-v2-numeric-source-v1"
    revision = "memory-probe-v1:sha256:" + "d" * 64
    commitment = {"evaluator_id": "public-fixture", "evaluator_configuration_sha256": "c" * 64}
    config = dict(stage=cell["stage"], assignments=[{k: cell[k] for k in
        ("cell_id", "scenario_id", "task_id", "arm")}], image="sha256:" + "f" * 64,
        task_commitments={cell["scenario_id"] + "/" + cell["task_id"]:
            dict(projection_sha256="a" * 64, catalog_sha256="b" * 64)})
    seal = hashlib.sha256(evidence._canonical(config)).hexdigest()
    write(root / cell["stage"] / "plan.json", dict(config=config, sha256=seal))
    work = root / cell["stage"] / "work" / cell["cell_id"]
    snapshots = work / "private-candidate-snapshots/position-1"
    baseline = snapshots / "task-entry"
    for relative in evidence._SOURCES[(cell["scenario_id"], cell["task_id"])]:
        path = baseline / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def normalize(value):\n    return value\n")
    (baseline / "tests").mkdir()
    (baseline / "tests/test_public.py").write_text("PUBLIC_TEST_BODY_MUST_NOT_BE_EXPORTED = True\n")
    hashes = [candidate_tree_sha256(baseline)]
    attempts = []
    for number in (1, 2):
        candidate = snapshots / f"attempt-{number}"
        shutil.copytree(baseline, candidate)
        (candidate / "probe_project/numeric.py").write_text(
            f"def normalize(value):\n    return value / {number}\n")
        hashes.append(candidate_tree_sha256(candidate))
        attempts.append(dict(attempt_id=f"source-run-attempt-{number}", agent_session_id="session-one",
            candidate_snapshot_sha256=hashes[-1], evaluated_snapshot_sha256=hashes[-1],
            delta_base_tree_sha256=hashes[-2], evaluation_semantic_commitment=commitment,
            evaluation_id=f"candidate:source-run:task-1:attempt-{number}:evaluation:evidence",
            target_passed=number == 2, regression_passed=True, infrastructure_failure=False))
    shutil.copytree(snapshots / "attempt-2", snapshots / "capture-after")
    provenance = dict(scenario_id=projected, coding_task_id=cell["task_id"], source_revision=revision,
        evaluation_semantic_commitment=commitment, scenario_content_sha256="a" * 64,
        catalog_sha256="b" * 64, agent_image=config["image"])
    telemetry = dict(source=True, cleanup_proven=True, capture_candidate_unchanged=True,
        session_id="session-one", provenance=provenance, attempts=attempts)
    write(work / "telemetry.json", telemetry)
    write(work / "probe-binding.json", dict(agent_image=config["image"], catalog_sha256="b" * 64,
        run=dict(run_id="source-run", scenario_id=projected, scenario_content_sha256="a" * 64,
            positions=[dict(coding_task_id=cell["task_id"], task_position=1,
                            evaluation_semantic_commitment=commitment)])))
    issue = "Public numeric source issue: preserve the zero case.\n"
    specification = work / "coding-tasks/position-1/materialized-task/coding_task/specification.md"
    specification.parent.mkdir(parents=True)
    specification.write_text(issue)
    public = tmp_path / "public-scenarios"
    issue_path = public / cell["scenario_id"] / "public/coding_tasks" / (cell["task_id"] + ".md")
    issue_path.parent.mkdir(parents=True)
    issue_path.write_text(issue)
    monkeypatch.setattr(evidence, "PUBLIC_SCENARIO_ROOT", public)
    card = _card(memory_id="source-run-memory", source_task_id=cell["task_id"], source_revision=revision,
        failed_approach="UNVERIFIED_CARD_NARRATIVE_MUST_NOT_BE_EXPORTED")
    write_memory_card(root, cell["memory_file"], card)
    return root, cell, work, card


def test_source_history_is_stable_bounded_and_excludes_card_prose_and_tests(source):
    root, cell, work, card = source
    value = evidence.build_writer_source_evidence(root, cell)
    encoded = evidence.canonical_writer_source_evidence_bytes(value)
    assert encoded == evidence.canonical_writer_source_evidence_bytes(evidence.build_writer_source_evidence(root, cell))
    assert value["source_memory_sha256"] == card.content_sha256
    assert value["evidence_kind"] == evidence.EVIDENCE_KIND
    assert [item["target_passed"] for item in value["attempts"]] == [False, True]
    assert all(item["production_changes_from_task_entry"][0]["path"] == "probe_project/numeric.py"
               for item in value["attempts"])
    assert b"UNVERIFIED_CARD_NARRATIVE" not in encoded
    assert b"PUBLIC_TEST_BODY" not in encoded
    assert b"return value / 1" in encoded and b"return value / 2" in encoded
    assert value["public_issue"]["sha256"] == hashlib.sha256(value["public_issue"]["text"].encode()).hexdigest()


@pytest.mark.parametrize("change", ["session", "verdict", "evaluation_hash", "delta", "last_failure", "capture"])
def test_rejects_unproven_source_session_and_evaluation(source, change):
    root, cell, work, card = source
    path = work / "telemetry.json"
    data = json.loads(path.read_text())
    if change == "session": data["attempts"][1]["agent_session_id"] = "other-session"
    if change == "verdict": data["attempts"][0]["regression_passed"] = None
    if change == "evaluation_hash": data["attempts"][1]["evaluated_snapshot_sha256"] = "0" * 64
    if change == "delta": data["attempts"][1]["delta_base_tree_sha256"] = "0" * 64
    if change == "last_failure": data["attempts"][1]["target_passed"] = False
    if change == "capture": data["capture_candidate_unchanged"] = False
    write(path, data)
    with pytest.raises(evidence.WriterSourceEvidenceError): evidence.build_writer_source_evidence(root, cell)


def test_rejects_candidate_tampering(source):
    root, cell, work, card = source
    (work / "private-candidate-snapshots/position-1/attempt-1/probe_project/numeric.py").write_text("changed = True\n")
    with pytest.raises(evidence.WriterSourceEvidenceError, match="snapshot hash"):
        evidence.build_writer_source_evidence(root, cell)


@pytest.mark.parametrize("relative", ["telemetry.json", "private-candidate-snapshots/position-1/attempt-1/probe_project/numeric.py"])
def test_rejects_symlinked_evidence(source, relative):
    root, cell, work, card = source
    path = work / relative
    replacement = work / "other-data"
    replacement.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(replacement)
    with pytest.raises(evidence.WriterSourceEvidenceError): evidence.build_writer_source_evidence(root, cell)


def test_rejects_source_or_assignment_substitution(source):
    root, cell, work, card = source
    with pytest.raises(evidence.WriterSourceEvidenceError):
        evidence.build_writer_source_evidence(root, {**cell, "task_id": "numeric-related-v1"})
    with pytest.raises(evidence.WriterSourceEvidenceError):
        evidence.build_writer_source_evidence(root, {**cell, "stage": "../stage1-source"})
    with pytest.raises(evidence.WriterSourceEvidenceError):
        evidence.build_writer_source_evidence(root, {**cell, "run_id": "another-run"})


def test_rejects_changed_issue_and_size_overflow(source, monkeypatch):
    root, cell, work, card = source
    monkeypatch.setattr(evidence, "MAX_FILE_BYTES", 8)
    with pytest.raises(evidence.WriterSourceEvidenceError, match="limit"):
        evidence.build_writer_source_evidence(root, cell)
    monkeypatch.setattr(evidence, "MAX_FILE_BYTES", 1024 * 1024)
    (work / "coding-tasks/position-1/materialized-task/coding_task/specification.md").write_text("different issue")
    with pytest.raises(evidence.WriterSourceEvidenceError, match="specification"):
        evidence.build_writer_source_evidence(root, cell)
