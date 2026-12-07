"""Bind the separately admitted Claude reader to its already sealed render."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import (
    ClaudeLessonInputWrapper, require_config,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import ClaudeLessonDelivery


def _canonical(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def build_cell_components(config, row, *, output, diagnostic_wrapper, body, admission, render_index):
    """No retrieval or body mutation here: require_frozen_memory_renders ran first."""
    require_config(config)
    if row not in config["cells"] and {k: v for k, v in row.items() if k != "dataset"} not in config["cells"]:
        raise ValueError("Claude lesson row is not in its finite request")
    output = Path(output)
    metadata = None
    admission_hash = None
    if row.get("memory") is not None:
        entry = render_index["cells"][row["cell_id"]]
        expected = f"memory-renders/{row['cell_id']}/manifest.json"
        if entry.get("manifest_path") != expected or admission is None:
            raise ValueError("Claude lesson render or strict source admission missing")
        raw = safe._read(output, expected, safe.MAX_JSON_BYTES)
        if hashlib.sha256(raw).hexdigest() != entry["manifest_sha256"]:
            raise ValueError("Claude lesson manifest changed")
        manifest = json.loads(raw)
        metadata = manifest["render_metadata"]
        expected_body = f"memory-renders/{row['cell_id']}/body.txt"
        if entry.get("body_path") != expected_body:
            raise ValueError("Claude lesson body path differs")
        rendered = safe._read(output, expected_body, 6000)
        if (manifest["mechanism_id"] != "transferable-lesson-v2"
                or manifest["cell_id"] != row["cell_id"]
                or manifest["render_config"] != row["memory"]
                or type(manifest["exposed"]) is not bool
                or manifest["exposed"] != entry.get("exposed")
                or (not manifest["exposed"] and rendered != b"")
                or hashlib.sha256(rendered).hexdigest() != entry["body_sha256"]
                or (rendered.decode() if manifest["exposed"] else None) != body):
            raise ValueError("Claude lesson body differs from frozen selection")
        admission_hash = _canonical(admission)
    elif body is not None or admission is not None:
        raise ValueError("Claude NONE cannot consume source memory")
    wrapper = ClaudeLessonInputWrapper(diagnostic_wrapper,
        receipt_path=(output / config["stage"] / "claude-lesson-input-receipts" / (row["cell_id"] + ".json")).resolve(),
        body=body, render_metadata=metadata, source_admission_sha256=admission_hash)
    return wrapper, ClaudeLessonDelivery(body)
