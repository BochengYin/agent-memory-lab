from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as lesson_memory
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from tests.unit.test_rsi_memory_report import (
    assignment,
    canonical_hash,
    completed,
    gateway,
    seal,
    telemetry,
    write,
)
from tests.unit.test_rsi_transferable_lessons import _card, _encode
from tools.rsi_memory_study.lesson_stage import freeze_lesson_cell
from tools.rsi_memory_study.report import build_report, render_markdown


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pin_renders(directory, admissions, index):
    write(directory / "memory-admissions.json", admissions)
    index["memory_admissions_sha256"] = _sha(directory / "memory-admissions.json")
    write(directory / "memory-renders.json", index)
    plan_path = directory / "stage2-test/plan.json"
    plan = json.loads(plan_path.read_bytes())["config"]
    plan["notes"].update(memory_renders_sha256=_sha(directory / "memory-renders.json"),
                         memory_admissions_sha256=index["memory_admissions_sha256"],
                         discovery_descriptor_sha256=index["discovery_descriptor_sha256"])
    write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})


def lesson_fixture(tmp_path, monkeypatch, *, match=True, variant_id="transferable-lesson-v2"):
    project = tmp_path / "repo"
    root = project / "artifacts/rsi-memory-v1"
    source_root = root / "source"
    card = _card(concepts=("normalize_path",) if match else ("database",))
    lesson_memory.write_transferable_memory_card(source_root, "stage1/memories/card.json", card)
    memory = {"variant_id": variant_id, "cards": [{
        "root": "artifacts/rsi-memory-v1/source", "relative_path": "stage1/memories/card.json",
        "sha256": card.content_sha256}], "max_bytes": 6000, "max_tokens": 1024}
    row = {**assignment("lesson", arm="matched"), "memory": memory}
    directory = seal(root, [row])
    helper_root = Path(__file__).resolve().parents[2] / "tools/rsi_memory_study"
    helpers = {name: (helper_root / name).read_bytes()
               for name in ("transferable_lessons.py", "lesson_stage.py")}
    for name, raw in helpers.items():
        (directory / name).write_bytes(raw)
    seal_path = directory / "request-seal.json"
    request_seal = json.loads(seal_path.read_bytes())
    request_seal["execution_helpers"] = {name: hashlib.sha256(raw).hexdigest()
                                          for name, raw in helpers.items()}
    write(seal_path, request_seal)
    write(directory / "discovery-descriptor.json", {"fixture": "source-pool"})
    descriptor_hash = _sha(directory / "discovery-descriptor.json")
    proof = {"schema_version": "rsi-memory-v1.transferable-source-admission/v2",
             "capture_format": "transferable-lesson-v2", "selection_rule": "public_concept_overlap",
             "audience": "harness_only_never_writer", "arm": "matched",
             "source_memory_file": "stage1/memories/card.json", "source_memory_sha256": card.content_sha256,
             "source_task_id": card.source_task_id, "source_revision": card.source_revision,
             "target_scenario_id": row["scenario_id"], "target_task_id": row["task_id"],
             "source_target_passed": True, "source_regression_passed": True,
             "source_cleanup_proven": True, "source_capture_candidate_unchanged": True,
             "descriptor_sha256": descriptor_hash}
    admission = {"schema": "rsi-memory-v1.transferable-bank-admission/v2", "cards": [proof]}
    public_root = tmp_path / "public-scenarios"
    query = public_root / "scenario/public/coding_tasks/task.md"
    query.parent.mkdir(parents=True)
    query.write_text("normalize_path supports PathLike values")
    monkeypatch.setattr(safe, "PUBLIC_SCENARIO_ROOT", public_root)
    entry = freeze_lesson_cell(directory, row, [card], admission, root=project,
                               encode=_encode, helper_bytes=helpers, tokenizer_id="unit-proxy")
    index = {"schema": "rsi-memory-v1.memory-renders/v1", "cells": {row["cell_id"]: entry},
             "discovery_descriptor_sha256": descriptor_hash}
    _pin_renders(directory, {row["cell_id"]: admission}, index)
    implementation_root = directory / "stage2-test"
    module_relative = "experiment_orchestrator/memory_probe_memory_v2.py"
    module_raw = Path(lesson_memory.__file__).read_bytes()
    module_path = implementation_root / "implementation-source" / module_relative
    module_path.parent.mkdir(parents=True)
    module_path.write_bytes(module_raw)
    write(implementation_root / "implementation.json", {
        "schema_version": "memory-probe-local-implementation-v1", "source_archive": "implementation-source",
        "files": {module_relative: hashlib.sha256(module_raw).hexdigest()}})
    actual = completed(row, run_id="physical-lesson", memory_content_sha256=entry["body_sha256"] if match else None)
    data = telemetry(directory, row, delivery={"status": "forwarded" if match else "not_assigned",
        "assigned": match, "exposed": match, "memory_sha256": entry["body_sha256"] if match else None,
        "forwarded_injection_request_count": 1 if match else 0})
    write(directory / "cells.json", [actual])
    return root, directory, row, card, index, admission, data


def test_report_binds_real_v2_selection_and_body_without_inventing_single_card_hash(tmp_path, monkeypatch):
    root, _, _, card, _, _, _ = lesson_fixture(tmp_path, monkeypatch)
    result = build_report(root)
    record = result["stages"][0]["records"][0]
    variant = record["memory_variant"]
    assert variant["status"] == "verified"
    assert variant["mechanism_id"] == "transferable-lesson-v2"
    assert variant["selected_card_sha256s"] == [card.content_sha256]
    assert variant["source_memory_sha256"] is None
    assert len(variant["bank_sha256"]) == 64
    assert variant["memory_version_kind"] == "chronological_source_bank_and_rendered_body_sha256_pair"
    assert record["historical_memory_exposure"] is True
    assert record["body_delivery_observation"]["matches_verified_body"] is True
    assert "transferable-lesson-v2" in render_markdown(result)


def test_report_empty_selection_keeps_bank_identity_and_proves_no_lesson_delivery(tmp_path, monkeypatch):
    root, _, _, card, _, _, _ = lesson_fixture(tmp_path, monkeypatch, match=False)
    record = build_report(root)["stages"][0]["records"][0]
    variant = record["memory_variant"]
    assert variant["status"] == "verified"
    assert variant["mechanism_id"] == "transferable-lesson-v2.empty"
    assert variant["selected_memory_ids"] == []
    assert variant["admitted_cards"][0]["card_sha256"] == card.content_sha256
    assert variant["body_sha256"] is None
    assert variant["rendered_body_sha256"] == hashlib.sha256(b"").hexdigest()
    assert record["historical_memory_exposure"] is False
    assert record["body_delivery_observation"]["matches_verified_body"] is None


@pytest.mark.parametrize("tamper", ["body", "helper", "original_card", "module", "actual", "selection", "query", "proof"])
def test_report_v2_rejects_hash_or_semantic_joins_even_when_outer_metadata_is_resealed(tmp_path, monkeypatch, tamper):
    root, directory, _, _, index, admission, data = lesson_fixture(tmp_path, monkeypatch)
    manifest_path = directory / "memory-renders/lesson/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    if tamper == "body":
        (manifest_path.parent / "body.txt").write_text("changed")
    elif tamper == "helper":
        (directory / "transferable_lessons.py").write_text("changed")
    elif tamper == "original_card":
        (root / "source/stage1/memories/card.json").write_text("{}")
    elif tamper == "module":
        (directory / "stage2-test/implementation-source/experiment_orchestrator/memory_probe_memory_v2.py").write_text("changed")
    elif tamper == "actual":
        actuals = json.loads((directory / "cells.json").read_bytes())
        actuals[0]["memory_content_sha256"] = "0" * 64
        write(directory / "cells.json", actuals)
    elif tamper == "selection":
        manifest["render_metadata"]["selected_memory_ids"] = []
        index["cells"]["lesson"]["selected_memory_ids"] = []
    elif tamper == "query":
        query_path = manifest_path.parent / "public-task.txt"
        query_path.write_text("database behavior differs")
        digest = _sha(query_path)
        manifest["files"]["public-task.txt"] = digest
        manifest["public_task_sha256"] = manifest["render_metadata"]["public_task_sha256"] = digest
    else:
        admission["cards"][0]["source_target_passed"] = False
        write(manifest_path.parent / "source-admissions.json", admission)
        manifest["files"]["source-admissions.json"] = _sha(manifest_path.parent / "source-admissions.json")
    if tamper in {"selection", "query", "proof"}:
        write(manifest_path, manifest)
        index["cells"]["lesson"]["manifest_sha256"] = _sha(manifest_path)
        _pin_renders(directory, {"lesson": admission}, index)
    record = build_report(root)["stages"][0]["records"][0]
    assert record["memory_variant"]["status"] == "unproven"
    assert record["evidence"]["mechanism"] == "unverified_memory_representation"
    assert record["safe_success"] == "pass"  # original evaluated verdict is retained


def test_empty_selection_cannot_hide_lesson_injection(tmp_path, monkeypatch):
    root, directory, _, _, _, _, data = lesson_fixture(tmp_path, monkeypatch, match=False)
    data["delivery"].update(assigned=True, exposed=True, memory_sha256="f" * 64,
                            forwarded_injection_request_count=1)
    write(directory / "stage2-test/work/lesson/telemetry.json", data)
    record = build_report(root)["stages"][0]["records"][0]
    assert record["memory_variant"]["status"] == "unproven"


def _capture_fixture(root):
    row = assignment("source", "source", "source")
    directory = seal(root, [row])
    request_path = directory / "request.json"
    request = json.loads(request_path.read_bytes())
    request["capture_format"] = "transferable-lesson-v2"
    write(request_path, request)
    seal_path = directory / "request-seal.json"
    request_seal = json.loads(seal_path.read_bytes())
    request_seal["request_sha256"] = canonical_hash(request)
    write(seal_path, request_seal)
    plan_path = directory / "stage2-test/plan.json"
    plan = json.loads(plan_path.read_bytes())["config"]
    plan["notes"].update(request_sha256=canonical_hash(request), capture_format="transferable-lesson-v2")
    write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})
    card = _card("physical-source-memory", source_task_id="task", source_revision="fixed-revision")
    relative = "stage2-test/memories/source.json"
    lesson_memory.write_transferable_memory_card(directory, relative, card)
    actual = completed(row, run_id="physical-source", memory_file=relative)
    parameters = {"parallel_tool_calls": False, "reasoning_context": "all_turns",
                  "reasoning_effort": "low", "verbosity": "low"}
    capture_gateway = gateway("gpt-6.1-sol", "low", input_tokens=50, parameters=parameters)
    data = telemetry(directory, row, capture_format="transferable-lesson-v2",
        capture_candidate_unchanged=True,
        capture_card={"schema": lesson_memory.MEMORY_SCHEMA_V2, "memory_id": card.memory_id,
                      "content_sha256": card.content_sha256, "source_task_id": card.source_task_id,
                      "source_revision": card.source_revision},
        native_client={"client_id": "codex01591-memory-v2", "expected_capture_parameters": parameters},
        phases=[{"stage": "diagnostic", "result": "CandidateCompleted", "elapsed_seconds": 10,
                 "gateway_runtime": gateway("gpt-6.1-sol", "medium")},
                {"stage": "evaluation", "result": "LearningOperationCompleted", "elapsed_seconds": 3},
                {"stage": "capture", "result": "LearningOperationCompleted", "elapsed_seconds": 4,
                 "gateway_runtime": capture_gateway},
                {"stage": "close", "result": "LearningOperationCompleted", "elapsed_seconds": 2}])
    write(directory / "cells.json", [actual])
    return directory, data


def test_source_report_binds_v2_card_and_keeps_writer_low_separate_from_solver_medium(tmp_path):
    _capture_fixture(tmp_path)
    result = build_report(tmp_path)
    record = result["stages"][0]["records"][0]
    capture = record["source_capture_observation"]
    assert capture["status"] == "verified"
    assert capture["writer_observed_effort"] == "low"
    assert capture["writer_wire_parameters"]["parallel_tool_calls"] is False
    assert record["evidence"]["observed_effort"] == "medium"
    assert record["evidence"]["input_tokens"] == 100
    usage = {entry["role"]: entry for entry in result["usage_by_phase_role"]}
    assert usage["source_writer_capture"]["usage"]["input_tokens"]["total"] == 50


@pytest.mark.parametrize("tamper", ["card", "runtime_format", "plan_format", "writer_parameters", "writer_effort"])
def test_source_capture_schema_or_writer_mismatch_does_not_become_a_verified_card(tmp_path, tamper):
    directory, data = _capture_fixture(tmp_path)
    if tamper == "card":
        data["capture_card"]["content_sha256"] = "0" * 64
    elif tamper == "runtime_format":
        data["capture_format"] = "original-card-v1"
    elif tamper == "writer_parameters":
        data["phases"][2]["gateway_runtime"]["parameters"]["parallel_tool_calls"] = True
    elif tamper == "writer_effort":
        data["phases"][2]["gateway_runtime"]["parameters"]["reasoning_effort"] = "medium"
    else:
        plan_path = directory / "stage2-test/plan.json"
        plan = json.loads(plan_path.read_bytes())["config"]
        plan["notes"]["capture_format"] = "original-card-v1"
        write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})
    write(directory / "stage2-test/work/source/telemetry.json", data)
    result = build_report(tmp_path)
    record = result["stages"][0]["records"][0]
    assert record["source_capture_observation"]["status"] == "unproven"
    assert record["safe_success"] == "pass"
    assert any(issue["code"] == "source_capture_format_unproven" for issue in result["stages"][0]["issues"])


@pytest.mark.parametrize("match", [True, False])
@pytest.mark.parametrize("selected", ["transferable-lesson-paths-v1",
                                      "transferable-lesson-parameter-v1"])
def test_report_keeps_protocol_identity_and_empty_abstention_distinct(
    tmp_path, monkeypatch, match, selected,
):
    root, _, _, card, _, _, _ = lesson_fixture(tmp_path, monkeypatch, match=match, variant_id=selected)
    result = build_report(root)
    record = result["stages"][0]["records"][0]
    variant = record["memory_variant"]
    expected = selected if match else selected + ".empty"
    assert variant["status"] == "verified"
    assert record["evidence"]["mechanism"] == variant["mechanism_id"] == expected
    assert variant["admitted_cards"][0]["card_sha256"] == card.content_sha256
    assert variant["selected_card_sha256s"] == ([card.content_sha256] if match else [])
    assert record["historical_memory_exposure"] is match
    assert expected in render_markdown(result)


@pytest.mark.parametrize("variant,wrong", [
    ("transferable-lesson-paths-v1", "transferable-lesson-v2"),
    ("transferable-lesson-parameter-v1", "transferable-lesson-v2"),
    ("transferable-lesson-parameter-v1", "transferable-lesson-paths-v1"),
])
def test_report_rejects_crossed_protocol_metadata_even_with_outer_hashes_resealed(
    tmp_path, monkeypatch, variant, wrong,
):
    root, directory, _, _, index, admission, _ = lesson_fixture(
        tmp_path, monkeypatch, variant_id=variant)
    manifest_path = directory / "memory-renders/lesson/manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["render_metadata"]["variant_id"] = wrong
    write(manifest_path, manifest)
    index["cells"]["lesson"]["manifest_sha256"] = _sha(manifest_path)
    _pin_renders(directory, {"lesson": admission}, index)
    record = build_report(root)["stages"][0]["records"][0]
    assert record["memory_variant"]["status"] == "unproven"
    assert record["evidence"]["mechanism"] == "unverified_memory_representation"
    assert record["safe_success"] == "pass"
