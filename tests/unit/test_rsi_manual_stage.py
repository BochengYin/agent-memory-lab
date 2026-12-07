import copy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from tests.unit.test_rsi_memory_stage import render_inputs, verified_source
from tools.rsi_memory_study import manual_memory, manual_stage, run_stage
from tools.rsi_memory_study.source_evidence import build_source_evidence


def _encode(text):
    return list(range((len(text.encode("utf-8")) + 3) // 4))


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def manual_inputs(render_inputs):
    output, rows, memories, admissions, helpers, source_root = render_inputs
    root = source_root.parent
    source_cell = json.loads((source_root / "cells.json").read_bytes())[0]
    card = memories["original"]
    evidence = build_source_evidence(source_root, source_cell, production_allowlist=("package/core.py",))
    pin = _sha(run_stage.source_safe.canonical_writer_source_evidence_bytes(evidence))
    text = evidence["attempts"][-1]["production_changes_from_task_entry"][0]["diff"]
    selection = dict(schema=manual_memory.SELECTION_SCHEMA,
        source_memory_sha256=card.content_sha256, source_evidence_sha256=pin,
        applicability_prefix=True, excerpts=[dict(
            path="/attempts/1/production_changes_from_task_entry/0/diff", field_sha256=_sha(text.encode()),
            start_line=1, end_line=len(text.splitlines()), excerpt_sha256=_sha(text.encode()))])
    selection_path = "artifacts/rsi-memory-v1/source-evidence/selected.json"
    path = root / selection_path
    path.parent.mkdir(parents=True)
    selection_raw = (json.dumps(selection, indent=2) + "\n").encode()
    path.write_bytes(selection_raw)
    manual = copy.deepcopy(rows[1])
    manual["cell_id"] = "manual"
    manual["memory"]["manual"] = dict(selection={"path": selection_path, "sha256": _sha(selection_raw)},
        production_allowlist=["package/core.py"], max_bytes=6000, max_tokens=1024,
        source_evidence_sha256=pin)
    empty = dict(rows[0], cell_id="empty", memory_control={
        "variant_id": "manual-selected-source-v1.empty", "applicability_prefix": True})
    rows = [copy.deepcopy(rows[0]), rows[1], empty, manual]
    memories = {"original": card, "manual": card}
    admissions = {name: copy.deepcopy(admissions["original"]) for name in memories}
    (output / "memory-admissions.json").write_text(json.dumps(admissions))
    for name in ("manual_stage.py", "manual_memory.py", "source_tools_evidence.py"):
        helpers[name] = Path(manual_stage.__file__).with_name(name).read_bytes()
        (output / name).write_bytes(helpers[name])
    return output, rows, memories, admissions, helpers, root


def _freeze(inputs):
    output, rows, memories, admissions, helpers, _ = inputs
    return run_stage.freeze_memory_renders(output, rows, memories, admissions,
        encode=_encode, helper_bytes=helpers, tokenizer_id="unit-fixed-four-byte-proxy")


def test_manual_and_empty_remain_distinct_from_plain_none_and_preserve_lineage(manual_inputs):
    output, rows, memories, _, _, _ = manual_inputs
    original = copy.deepcopy(rows)
    raw = _freeze(manual_inputs)
    bodies = run_stage.require_frozen_memory_renders(output, raw, rows, encode=_encode)
    index = json.loads(raw)["cells"]
    assert rows == original
    assert bodies["none"] is None
    assert bodies["empty"].startswith(manual_memory.APPLICABILITY_PREFIX)
    assert bodies["manual"].startswith(manual_memory.APPLICABILITY_PREFIX)
    assert "return value / 2" in bodies["manual"] and "return value / 1" not in bodies["manual"]
    assert index["empty"]["mechanism_id"] == "manual-selected-source-v1.empty"
    assert index["none"] == {"mechanism_id": "none", "body_sha256": None, "source_memory_sha256": None}
    assert index["empty"]["source_memory_sha256"] is None
    assert "source_evidence_sha256" not in index["empty"]
    entry = index["manual"]
    manifest = json.loads((output / entry["manifest_path"]).read_bytes())
    assert entry["source_memory_sha256"] == memories["manual"].content_sha256
    assert entry["source_evidence_sha256"] == rows[3]["memory"]["manual"]["source_evidence_sha256"]
    assert manifest["render_metadata"]["citations"][0]["path"].endswith("/diff")
    assert manifest["source_memory_file_sha256"] == _sha((output / "memory-renders/manual/original-card.json").read_bytes())
    assert manifest["procedure_sha256"] == _sha(manual_memory.APPLICABILITY_PREFIX.encode())


@pytest.mark.parametrize("change", ["body", "selection", "evidence", "card", "helper", "original_selection"])
def test_sealed_inputs_reject_tampering_before_cell_admission(manual_inputs, change):
    output, rows, _, _, _, root = manual_inputs
    raw = _freeze(manual_inputs)
    paths = {"body": output / "memory-renders/manual/body.txt",
             "selection": output / "memory-renders/manual/selection.json",
             "evidence": output / "memory-renders/manual/source-evidence.json",
             "card": output / "memory-renders/manual/original-card.json",
             "helper": output / "manual_memory.py",
             "original_selection": root / rows[3]["memory"]["manual"]["selection"]["path"]}
    path = paths[change]
    path.write_bytes(path.read_bytes() + b"\nCHANGED_INPUT")
    with pytest.raises(ValueError):
        run_stage.require_frozen_memory_renders(output, raw, rows, encode=_encode)


@pytest.mark.parametrize("field", ["source_memory_file", "source_stage_plan_sha256", "source_evaluated_snapshot_sha256"])
def test_manual_cannot_replace_original_admission_with_a_different_lineage(manual_inputs, field):
    output, rows, _, admissions, _, _ = manual_inputs
    admissions["manual"][field] = "0" * 64
    (output / "memory-admissions.json").write_text(json.dumps(admissions))
    with pytest.raises(ValueError, match="original (source )?admission"):
        _freeze(manual_inputs)


def test_empty_cannot_carry_history_or_be_relabelled_as_plain_none(manual_inputs):
    output, rows, _, admissions, _, root = manual_inputs
    empty = rows[2]
    with pytest.raises(ValueError, match="cannot carry source"):
        manual_stage.validate_manual({**empty, "memory": rows[3]["memory"]})
    raw = _freeze(manual_inputs)
    entry = json.loads(raw)["cells"]["empty"]
    with pytest.raises(ValueError, match="assigned condition"):
        manual_stage.require_manual_cell(output, entry, rows[0], None, root=root, encode=_encode)
    changed = dict(entry, mechanism_id="none")
    with pytest.raises(ValueError, match="exact reconstructed"):
        manual_stage.require_manual_cell(output, changed, empty, None, root=root, encode=_encode)
    with pytest.raises(ValueError, match="source admission"):
        manual_stage.require_manual_cell(output, entry, empty, admissions["manual"], root=root, encode=_encode)


def test_stage_delivers_empty_without_card_and_manual_with_admitted_card_offline(manual_inputs, monkeypatch):
    output, rows, memories, _, _, root = manual_inputs
    source_root = root / rows[1]["memory"]["root"]
    moved = root / "artifacts/rsi-memory-v1/source"
    moved.parent.mkdir(parents=True, exist_ok=True)
    source_root.rename(moved)
    descriptor = root / "artifacts/rsi-memory-v1/discovery/task-candidates.json"
    descriptor.parent.mkdir()
    descriptor.write_bytes((output / "discovery-descriptor.json").read_bytes())
    assignments = copy.deepcopy(rows)
    for row in assignments:
        del row["dataset"]
        if "memory" in row:
            row["memory"]["root"] = moved.relative_to(root).as_posix()
    config = dict(schema="rsi-memory-v1.stage-config/v1", stage="stage2-manual-offline",
        output="artifacts/rsi-memory-v1/manual-reader", source_seconds=600, reader_seconds=450,
        source_attempts=2, evaluation_seconds=120, profile_id="codex-astra-low", cells=assignments,
        purpose="Offline delivery and immutable input admission contract only")
    config_path = root / "manual-reader.json"
    config_path.write_text(json.dumps(config))
    profile = SimpleNamespace(profile_content_sha256="1" * 64,
        attempt_gateway_policy=SimpleNamespace(canonical_bytes=b"{}", canonical_sha256="2" * 64))
    resolution = SimpleNamespace(gateway_profile=profile, metadata=lambda: {"offline_test": True})
    monkeypatch.setattr(run_stage, "build_rsi_profile", lambda *a, **kw: resolution)
    implementation = {"offline_test": "implementation-commitment"}
    monkeypatch.setattr(run_stage, "_implementation_manifest", lambda: implementation)
    delivered = []

    @dataclass
    class Plan:
        source_effort: str = "low"
        capture_timeout_seconds: int = 90
        total_wall_seconds: int = 21600

    class OfflineStudy:
        def __init__(self, directory, **kwargs):
            self.output, self.started, self.encode, self.plan = directory, time.monotonic(), _encode, Plan()
            self.backend = SimpleNamespace(profile=kwargs["profile_transform"](profile))

        def freeze_stage(self, stage, assignments, *, notes):
            directory = self.output / stage
            directory.mkdir()
            (directory / "implementation.json").write_text(json.dumps(implementation))

        def execute(self, stage, row, *, source, card, body, delivery):
            assert source is False and delivery.spec.memory_text == body
            delivered.append((row["cell_id"], card, body))
            (self.output / "cells.json").write_text(json.dumps([{"cell_id": item[0]} for item in delivered]))
            return {}, None

    monkeypatch.setattr(run_stage, "Study", OfflineStudy)
    terminal = run_stage.run_stage(config_path)
    assert terminal["status"] == "finished" and terminal["completed_cells"] == 4
    by_id = {item[0]: item[1:] for item in delivered}
    assert by_id["none"] == (None, None)
    assert by_id["empty"][0] is None and by_id["empty"][1].startswith(manual_memory.APPLICABILITY_PREFIX)
    assert by_id["manual"][0] == memories["manual"]
    assert "return value / 2" in by_id["manual"][1]
