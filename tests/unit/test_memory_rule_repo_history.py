"""Synthetic regressions for the read-only historical acquisition boundary."""
from copy import deepcopy
import hashlib
import json

import pytest

from tools.memory_rule_search import repo_history as history


def _record(task, position, *, admitted=True):
    identity = "source-" + task
    return {
        **{name: True for name in history._TRUE_FIELDS},
        "memory_admitted": admitted,
        "assignment": {"provider": "codex", "repo_id": "pylint", "task_id": task,
            "cell_id": f"p{position:02d}-memory-{task}", "position": position,
            "scenario_id": "swe-context-pylint-online10-v1", "arm": "memory", "role": "source"},
        "source_epoch": "a" * 64,
        "produced_cards": [{"card_id": identity,
            "source_assignment_key": f"codex/pylint/p{position:02d}-memory-{task}", "source_epoch": "a" * 64}],
        "bank_before_card_ids": [],
    }


def _records():
    first = _record("seq-5859", 1)
    second = _record("seq-6386", 2)
    second["bank_before_card_ids"] = ["source-seq-5859"]
    target = _record("seq-6506", 3, admitted=False)
    target["bank_before_card_ids"] = ["source-seq-5859", "source-seq-6386"]
    return [first, second, target]


def test_eligibility_orders_only_earlier_own_sources():
    rows = _records()
    # A later admitted source can exist in the final report. It must not be
    # acquired just because the final report contains it.
    rows.append(_record("seq-6528", 4))
    _, sources = history._earlier_sources(list(reversed(rows)), "pylint", "seq-6506")
    assert [row["assignment"]["task_id"] for row in sources] == ["seq-5859", "seq-6386"]


@pytest.mark.parametrize("mutation", ["same_task", "future", "reversed", "foreign_provider", "foreign_repo",
    "unscored", "capture_missing", "cleanup_missing", "integer_pass", "wrong_assignment", "duplicate_target"])
def test_leakage_or_incomplete_provenance_is_rejected(mutation):
    rows = _records()
    if mutation == "same_task":
        rows[2]["bank_before_card_ids"].append("source-seq-6506")
    elif mutation == "future":
        rows.append(_record("seq-6528", 4))
        rows[2]["bank_before_card_ids"].append("source-seq-6528")
    elif mutation == "reversed":
        rows[2]["bank_before_card_ids"].reverse()
    elif mutation == "foreign_provider":
        rows[0]["assignment"]["provider"] = "claude"
    elif mutation == "foreign_repo":
        rows[0]["assignment"]["repo_id"] = "astropy"
    elif mutation == "unscored":
        rows[0]["target_pass"] = None
    elif mutation == "capture_missing":
        rows[0]["capture_proven"] = False
    elif mutation == "cleanup_missing":
        rows[0]["cleanup_proven"] = False
    elif mutation == "integer_pass":
        rows[0]["regression_pass"] = 1
    elif mutation == "wrong_assignment":
        rows[0]["produced_cards"][0]["source_assignment_key"] = "codex/astropy/p01-memory-seq-5859"
    else:
        rows.append(deepcopy(rows[2]))
    with pytest.raises(ValueError):
        history._earlier_sources(rows, "pylint", "seq-6506")


def test_unrelated_catalog_entries_are_not_reads_or_global_path_constraints(tmp_path):
    path = history.STUDY + "/synthetic/cells.json"
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    raw = b"[]\n"
    file.write_bytes(raw)
    reader = history._Reader(tmp_path, {})
    reader.catalog({path: hashlib.sha256(raw).hexdigest(), "src/unrelated.py": "a" * 64})
    assert reader.document(path) == []
    assert reader.used == {path: hashlib.sha256(raw).hexdigest()}
    with pytest.raises(ValueError, match="outside sealed study"):
        reader.raw("src/unrelated.py")
    reader.unchanged()


def test_conflicting_selected_pin_and_changed_bytes_fail_closed(tmp_path):
    path = history.STUDY + "/synthetic/cells.json"
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    raw = b"[]\n"
    file.write_bytes(raw)
    pin = hashlib.sha256(raw).hexdigest()
    reader = history._Reader(tmp_path, {path: pin})
    assert reader.raw(path) == raw
    file.write_bytes(b"{}\n")
    with pytest.raises(ValueError, match="digest differs"):
        reader.unchanged()
    reader.catalog({path: "b" * 64})
    with pytest.raises(ValueError, match="contradictory"):
        reader.raw(path)


@pytest.mark.parametrize("where", ["leaf", "parent"])
def test_history_symlink_is_rejected(tmp_path, where):
    path = history.STUDY + "/synthetic/cells.json"
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    raw = b"[]\n"
    if where == "leaf":
        target = tmp_path / "outside.json"
        target.write_bytes(raw)
        file.symlink_to(target)
    else:
        directory = file.parent
        directory.rmdir()
        target = tmp_path / "other"
        target.mkdir()
        (target / "cells.json").write_bytes(raw)
        directory.symlink_to(target, target_is_directory=True)
    reader = history._Reader(tmp_path, {path: hashlib.sha256(raw).hexdigest()})
    with pytest.raises(OSError):
        reader.raw(path)


def test_duplicate_or_nonfinite_metadata_is_not_accepted():
    for raw in (b'{"x":1,"x":2}', b'{"x":NaN}'):
        with pytest.raises(ValueError):
            history._json(raw)


def test_typed_card_keeps_semantic_and_blob_hashes_distinct():
    payload = {"schema": history.MEMORY_SCHEMA_V2, "memory_id": "synthetic-memory", "source_task_id": "seq-5859",
        "source_revision": "synthetic-revision", "invariant": "Keep the typed boundary stable.",
        "concepts": ["boundary"], "affected_surfaces": ["public entry point"], "trigger": "a boundary changes",
        "verification_contexts": ["empty input", "nested input"], "change_summary": "preserve the contract",
        "preserve": "existing behavior", "do_not_apply_when": "the contract is unrelated",
        "source_target_passed": True, "source_regression_passed": True, "source_outcome": "first_try_success"}
    content = history._digest(payload)
    wrapper = {"schema": history.MEMORY_SCHEMA_V2, "content_sha256": content, "card": payload}
    raw = (json.dumps(wrapper, indent=2) + "\n").encode()
    card = history._card(raw)
    assert card.content_sha256 == content != hashlib.sha256(raw).hexdigest()
    wrapper["card"]["invariant"] = "altered synthetic content"
    with pytest.raises(ValueError):
        history._card(json.dumps(wrapper).encode())
