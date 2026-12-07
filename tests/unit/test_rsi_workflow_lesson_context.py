import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tests.unit.test_rsi_source_evidence import source  # noqa: F401
from tests.unit.test_rsi_transferable_source_admission import v2source  # noqa: F401
from tools.rsi_memory_study import workflow_lesson_context as stage


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def setup_context(v2source, tmp_path, monkeypatch):
    original, cell, _, card = v2source
    project = tmp_path / "project"
    source_root = project / "artifacts/rsi-memory-v1/source"
    shutil.copytree(original, source_root)
    public = stage.source_evidence.PUBLIC_SCENARIO_ROOT
    monkeypatch.setattr(stage.safe, "PUBLIC_SCENARIO_ROOT", public)
    target = public / cell["scenario_id"] / "public/coding_tasks/rel-222.md"
    target.write_text("Make normalize_path idempotent for nested paths.")
    row = dict(cell_id="context-r1", scenario_id=cell["scenario_id"], task_id="rel-222",
               role="calibration", arm="none")
    spec = {"mode": "lesson", "variant_id": "transferable-lesson-v2", "max_bytes": 6000,
        "max_tokens": 2048, "cards": [{"root": "artifacts/rsi-memory-v1/source",
            "relative_path": cell["memory_file"], "sha256": card.content_sha256}]}
    output = project / "output"
    output.mkdir()
    arguments = dict(project_root=project, declared_edges_path=source_root / "discovery.json",
        expected_descriptor_sha256=sha(source_root / "discovery.json"),
        encode=lambda text: list(range(len(text.split()))), tokenizer_id="test-proxy")
    def freeze(assignment=None):
        return stage.freeze_workflow_lesson_context(output, row, spec if assignment is None else assignment,
                                                   **arguments)
    def require(ref, assignment=None):
        return stage.require_workflow_lesson_context(output, row, spec if assignment is None else assignment,
                                                     ref, **arguments)
    return output, row, spec, target, source_root, freeze, require, arguments


def test_real_source_admission_and_default_render_round_trip_without_legacy_memory(setup_context):
    output, row, spec, _, source_root, freeze, require, _ = setup_context
    original = copy.deepcopy((row, spec))
    context, ref = freeze()
    assert context == require(ref)
    assert context.selection_status == "selected" and context.body
    assert "normalize_path" in context.frame_text
    assert (row, spec) == original and "memory" not in row
    manifest = json.loads((output / ref["path"]).read_bytes())
    assert manifest["actual_arm"] == "none"
    assert manifest["source_admission"]["selection_label_scope"] == "source-selection-only-not-experiment-arm"
    admission = json.loads((output / ref["path"]).with_name("source-admissions.json").read_bytes())
    proof = admission["cards"][0]
    assert proof["source_target_passed"] is proof["source_regression_passed"] is True
    assert proof["capture_format"] == "transferable-lesson-v2"
    assert manifest["files"]["card-0.json"] == sha(source_root / spec["cards"][0]["relative_path"])
    assert manifest["files"]["card-0.json"] != spec["cards"][0]["sha256"]


def test_none_does_not_admit_source_or_create_a_memory_protocol(setup_context, monkeypatch):
    output, _, _, _, _, freeze, require, _ = setup_context
    def forbidden(*args, **kwargs):
        raise AssertionError("NONE must not retrieve source memory")
    monkeypatch.setattr(stage.source_evidence, "admit_transferable_source_memory", forbidden)
    value, ref = freeze({"mode": "none"})
    assert require(ref, {"mode": "none"}) == value
    assert value.frame_text == "" and value.metadata()["assigned"] is False
    manifest = json.loads((output / ref["path"]).read_bytes())
    assert set(manifest["files"]) == {"public-task.txt"}
    assert manifest["source_admission"] is manifest["render"] is None


def test_zero_concept_overlap_keeps_assigned_bank_but_no_context_frame(setup_context):
    _, _, _, target, _, freeze, require, _ = setup_context
    target.write_text("Change the calendar display color.")
    value, ref = freeze()
    assert require(ref) == value
    assert value.selection_status == "abstained" and value.body is None and value.frame_text == ""
    assert value.bank_sha256 and value.source_admission_sha256
    assert value.selected_memory_ids == () and value.metadata()["assigned"] is True


@pytest.mark.parametrize("name", ["body.txt", "render.json", "source-admissions.json", "card-0.json", "public-task.txt"])
def test_frozen_archive_tampering_is_rejected(setup_context, name):
    output, _, _, _, _, freeze, require, _ = setup_context
    _, ref = freeze()
    p = (output / ref["path"]).with_name(name)
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError, match="archive changed"):
        require(ref)


def test_resealed_manifest_cannot_forge_a_different_source_derived_body(setup_context):
    output, _, _, _, _, freeze, require, _ = setup_context
    _, ref = freeze()
    p = output / ref["path"]
    manifest = json.loads(p.read_bytes())
    manifest["resolved"]["body_sha256"] = "0" * 64
    p.write_text(json.dumps(manifest))
    ref["sha256"] = sha(p)
    with pytest.raises(ValueError, match="rendering or implementation changed"):
        require(ref)


@pytest.mark.parametrize("corrupt", ["query", "source_capture", "source_failure", "source_raw", "descriptor"])
def test_original_source_and_query_are_reverified_before_execution(setup_context, corrupt):
    _, _, spec, target, source_root, freeze, require, _ = setup_context
    _, ref = freeze()
    if corrupt == "query":
        target.write_text("A changed normalize_path requirement")
    elif corrupt in ("source_capture", "source_failure"):
        p = source_root / "stage1-source/work/source-new/telemetry.json"
        value = json.loads(p.read_bytes())
        if corrupt == "source_capture":
            value["capture_candidate_unchanged"] = False
        else:
            value["attempts"][-1]["regression_passed"] = False
        p.write_text(json.dumps(value))
    elif corrupt == "source_raw":
        p = source_root / spec["cards"][0]["relative_path"]
        p.write_bytes(p.read_bytes() + b" ")
    else:
        p = source_root / "discovery.json"
        p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError):
        require(ref)


def test_exclusive_freeze_and_no_follow_reads_preserve_existing_artifacts(setup_context):
    output, _, _, _, _, freeze, require, _ = setup_context
    _, ref = freeze()
    original = (output / ref["path"]).read_bytes()
    with pytest.raises(FileExistsError):
        freeze()
    assert (output / ref["path"]).read_bytes() == original
    p = (output / ref["path"]).with_name("body.txt")
    replacement = output / "replacement.txt"
    p.rename(replacement); p.symlink_to(replacement)
    with pytest.raises(ValueError):
        require(ref)


def test_forged_helper_bytes_and_unregistered_extra_files_are_rejected(setup_context):
    output, row, spec, _, _, freeze, require, arguments = setup_context
    with pytest.raises(ValueError, match="helper bytes changed"):
        stage.freeze_workflow_lesson_context(output, row, spec, helper_bytes={}, **arguments)
    _, ref = freeze()
    (output / ref["path"]).with_name("unregistered.json").write_text("{}")
    with pytest.raises(ValueError, match="unregistered files"):
        require(ref)


@pytest.mark.parametrize("mutate", [
    lambda s: s.update(body="arbitrary prompt"), lambda s: s.update(max_bytes=True),
    lambda s: s.update(max_tokens=4096), lambda s: s.update(variant_id="transferable-lesson-paths-v1"),
    lambda s: s["cards"][0].update(root="../outside"),
    lambda s: s["cards"][0].update(relative_path="/tmp/memories/x.json"),
    lambda s: s["cards"].append(s["cards"][0]),
])
def test_config_cannot_supply_free_text_or_escape_the_default_single_card_policy(setup_context, mutate):
    _, _, spec, _, _, _, _, _ = setup_context
    invalid = copy.deepcopy(spec); mutate(invalid)
    with pytest.raises(ValueError):
        stage.validate_workflow_context_config(invalid)


def test_none_config_and_actual_row_are_explicit(setup_context):
    _, row, _, _, _, freeze, _, _ = setup_context
    for spec in (None, {}, {"mode": "none", "cards": []}, {"mode": "none", "body": None}):
        with pytest.raises(ValueError):
            stage.validate_workflow_context_config(spec)
    row["memory"] = None
    with pytest.raises(ValueError, match="legacy NONE"):
        freeze({"mode": "none"})


def test_raw_envelope_hash_is_not_a_valid_source_content_commitment(setup_context):
    output, row, spec, _, source_root, _, _, arguments = setup_context
    invalid = copy.deepcopy(spec)
    invalid["cards"][0]["sha256"] = sha(source_root / spec["cards"][0]["relative_path"])
    with pytest.raises(ValueError, match="memory hash differs"):
        stage.freeze_workflow_lesson_context(output, row, invalid, **arguments)
    assert not (output / "workflow-contexts").exists()


def test_manifest_alias_or_duplicate_json_cannot_be_resealed_into_valid_evidence(setup_context):
    output, _, _, _, _, freeze, require, _ = setup_context
    _, ref = freeze()
    invalid = dict(ref, path=ref["path"].replace("context-r1", "another-cell"))
    with pytest.raises(ValueError, match="reference differs"):
        require(invalid)
    p = output / ref["path"]
    p.write_bytes(p.read_bytes().replace(b'{', b'{"schema":"forged",', 1))
    ref["sha256"] = sha(p)
    with pytest.raises(ValueError):
        require(ref)
