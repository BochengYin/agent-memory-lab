import pytest

from tools.rsi_memory_study import legacy_source as legacy
from tools.rsi_memory_study.source_evidence import SourceEvidenceError


def provenance():
    return {"root": legacy.PILOT_ROOT, "relative_path": legacy.PILOT_MEMORY,
            "sha256": legacy.PILOT_MEMORY_SHA256, "legacy_pilot": True}


def admit(root, value=None, **target):
    return legacy.admit_legacy_pilot_memory(root, provenance() if value is None else value,
        **{"target_scenario_id": "swe-context-sympy-10", "target_task_id": "rel-19484",
           "arm": "matched", **target})


@pytest.mark.parametrize("field,value", [
    ("root", "artifacts/rsi-memory-v1/copied-legacy-source"),
    ("root", "../20260918-pilot-001"),
    ("relative_path", "memories/copied.json"),
    ("relative_path", "../memories/d9ac53ab170db9ef.json"),
    ("sha256", "a" * 64),
    ("legacy_pilot", 1),
    ("legacy_pilot", False),
])
def test_legacy_bridge_rejects_relabelled_or_ambiguous_provenance_before_reading(
    tmp_path, monkeypatch, field, value,
):
    monkeypatch.setattr(legacy.safe, "_path", lambda *a, **kw: pytest.fail("must reject before IO"))
    with pytest.raises(SourceEvidenceError, match="provenance"):
        admit(tmp_path, {**provenance(), field: value})


def test_legacy_bridge_rejects_extra_provenance_fields(tmp_path):
    with pytest.raises(SourceEvidenceError, match="provenance"):
        admit(tmp_path, {**provenance(), "stage": "invented-modern-stage"})


@pytest.mark.parametrize("target", [
    {"target_scenario_id": "swe-context-django-16"},
    {"target_task_id": "exp-19487"},
    {"target_task_id": "rel-other"},
    {"arm": "mismatched"},
    {"arm": "none"},
])
def test_legacy_bridge_is_limited_to_its_original_development_edge(tmp_path, monkeypatch, target):
    monkeypatch.setattr(legacy.safe, "_path", lambda *a, **kw: pytest.fail("must reject before IO"))
    with pytest.raises(SourceEvidenceError, match="development edge"):
        admit(tmp_path, **target)


def test_legacy_bridge_fails_closed_on_edited_original_metadata(tmp_path):
    root = tmp_path / legacy.PILOT_ROOT
    root.mkdir(parents=True)
    (root / "plan.json").write_text('{"seal": "self-resealed-plan"}')
    with pytest.raises(SourceEvidenceError, match="original bytes"):
        admit(tmp_path)


def test_legacy_bridge_rejects_a_linked_pilot_root(tmp_path):
    original = tmp_path / "alternate"
    original.mkdir()
    expected = tmp_path / legacy.PILOT_ROOT
    expected.parent.mkdir(parents=True)
    expected.symlink_to(original, target_is_directory=True)
    with pytest.raises(SourceEvidenceError):
        admit(tmp_path)


@pytest.fixture
def snapshot_trees(tmp_path):
    base = tmp_path / legacy._PREFIX / "private-candidate-snapshots/position-1"
    for name, body in (("task-entry", "before"), ("attempt-1", "after"), ("capture-after", "after")):
        tree = base / name
        tree.mkdir(parents=True)
        (tree / "production.py").write_text(body)
    return tmp_path, base


def test_legacy_snapshot_witness_hashes_all_three_trees_independently(snapshot_trees):
    root, base = snapshot_trees
    initial = legacy.safe._tree_hash(base / "task-entry")
    candidate = legacy.safe._tree_hash(base / "attempt-1")
    assert initial != candidate
    assert legacy._verify_snapshot_hashes(root, initial, candidate) == {
        "task-entry": initial, "attempt-1": candidate, "capture-after": candidate}


@pytest.mark.parametrize("name", ("task-entry", "attempt-1", "capture-after"))
def test_legacy_snapshot_witness_rejects_any_changed_tree(snapshot_trees, name):
    root, base = snapshot_trees
    initial = legacy.safe._tree_hash(base / "task-entry")
    candidate = legacy.safe._tree_hash(base / "attempt-1")
    (base / name / "production.py").write_text("tampered")
    with pytest.raises(SourceEvidenceError, match="snapshot hash"):
        legacy._verify_snapshot_hashes(root, initial, candidate)


def test_legacy_snapshot_witness_rejects_capture_tree_alias(snapshot_trees):
    root, base = snapshot_trees
    initial = legacy.safe._tree_hash(base / "task-entry")
    candidate = legacy.safe._tree_hash(base / "attempt-1")
    (base / "capture-after/production.py").unlink()
    (base / "capture-after").rmdir()
    (base / "capture-after").symlink_to(base / "attempt-1", target_is_directory=True)
    with pytest.raises(legacy.safe.WriterSourceEvidenceError):
        legacy._verify_snapshot_hashes(root, initial, candidate)
