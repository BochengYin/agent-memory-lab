import copy
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import (
    CLIENT_ID, PROFILE_ID, SOLVER_LOCK_PATH, SOLVER_LOCK_SHA256,
)
from tests.unit.test_rsi_transferable_lessons import _card, _encode
from tools.rsi_memory_study.claude_lessons_stage import build_cell_components
from tools.rsi_memory_study.transferable_lessons import render_transferable_lessons
from tools.rsi_memory_study.run_stage import validate_config


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _config(row):
    return {"schema": "rsi-memory-v1.stage-config/v1", "stage": "stage2-claude-lessons-unit",
        "output": "artifacts/rsi-memory-v1/claude-lessons-unit", "source_seconds": 900,
        "reader_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 120, "source_attempts": 2,
        "profile_id": PROFILE_ID, "native_client": CLIENT_ID,
        "native_client_solver_lock": {"path": SOLVER_LOCK_PATH, "sha256": SOLVER_LOCK_SHA256},
        "purpose": "new reader wiring unit", "cells": [row]}


@pytest.fixture
def prepared(tmp_path):
    row = {"cell_id": "positive-r1", "scenario_id": "memory-probe-synthetic-v2",
        "task_id": "numeric-related-v1", "family": "numeric", "role": "target", "arm": "matched", "repetition": 1,
        "memory": {"variant_id": "transferable-lesson-v2", "cards": [{
            "root": "artifacts/rsi-memory-v1/unit-source", "relative_path": "stage1/memories/source.json",
            "sha256": "a" * 64}], "max_bytes": 6000, "max_tokens": 2048}}
    card = _card(source_task_id="numeric-source-v1")
    admission = {"schema": "rsi-memory-v1.transferable-bank-admission/v2", "cards": [{
        "source_memory_sha256": card.content_sha256}]}

    def make(*, empty=False):
        result = render_transferable_lessons((card,), "unrelated display" if empty else "normalize_path",
            encode=_encode, tokenizer_id="unit-proxy", max_bytes=6000, max_tokens=2048)
        metadata = result.to_dict(); metadata.pop("body")
        manifest = {"mechanism_id": "transferable-lesson-v2", "cell_id": row["cell_id"],
            "render_config": row["memory"], "render_metadata": metadata, "exposed": result.exposed}
        folder = tmp_path / "memory-renders" / row["cell_id"]; folder.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(manifest).encode(); (folder / "manifest.json").write_bytes(raw)
        (folder / "body.txt").write_text(result.body)
        entry = {"manifest_path": str((folder / "manifest.json").relative_to(tmp_path)),
            "manifest_sha256": _hash(raw), "body_path": str((folder / "body.txt").relative_to(tmp_path)),
            "body_sha256": _hash(result.body.encode()), "exposed": result.exposed}
        return result, {"cells": {row["cell_id"]: entry}}

    return tmp_path, row, admission, make


@pytest.mark.parametrize("empty", [False, True])
def test_stage_binds_positive_or_true_empty_without_losing_bank(prepared, empty):
    output, row, admission, make = prepared
    rendered, index = make(empty=empty)
    wrapper, delivery = build_cell_components(_config(row), row, output=output,
        diagnostic_wrapper=lambda agent: agent, body=None if empty else rendered.body,
        admission=admission, render_index=index)
    assert wrapper.body == delivery.spec.body == (None if empty else rendered.body)
    assert wrapper.bank_sha256 == rendered.bank_sha256
    assert wrapper.selected_memory_ids == rendered.selected_memory_ids
    assert wrapper.variant_id == "transferable-lesson-v2" + (".empty" if empty else "")
    assert wrapper.source_admission_sha256 is not None


@pytest.mark.parametrize("tamper", ["manifest", "body", "body_path", "foreign_row", "missing_admission"])
def test_stage_rejects_changed_render_before_native_execution(prepared, tamper):
    output, row, admission, make = prepared
    rendered, index = make(); entry = index["cells"][row["cell_id"]]
    config = _config(copy.deepcopy(row))
    if tamper == "manifest":
        (output / entry["manifest_path"]).write_text("{}")
    elif tamper == "body":
        (output / entry["body_path"]).write_text("changed")
    elif tamper == "body_path":
        entry["body_path"] = "../outside.txt"
    elif tamper == "foreign_row":
        row = {**row, "cell_id": "different"}
    else:
        admission = None
    with pytest.raises(ValueError):
        build_cell_components(config, row, output=output, diagnostic_wrapper=lambda a: a,
            body=rendered.body, admission=admission, render_index=index)


def test_none_rejects_hidden_source_inputs_and_new_profile_requires_client(tmp_path):
    row = {"cell_id": "none-r1", "scenario_id": "memory-probe-synthetic-v2",
        "task_id": "numeric-related-v1", "family": "numeric", "role": "target", "arm": "none", "repetition": 1}
    config = _config(row)
    wrapper, delivery = build_cell_components(config, row, output=tmp_path,
        diagnostic_wrapper=lambda a: a, body=None, admission=None, render_index={"cells": {}})
    assert wrapper.variant_id == "none" and delivery.spec.body is None
    with pytest.raises(ValueError, match="NONE"):
        build_cell_components(config, row, output=tmp_path, diagnostic_wrapper=lambda a: a,
            body=None, admission={"unexpected": True}, render_index={"cells": {}})
    validate_config(config)
    config.pop("native_client")
    with pytest.raises(ValueError):
        validate_config(config)
