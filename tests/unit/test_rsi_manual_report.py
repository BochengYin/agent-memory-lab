import copy
import hashlib
import json

import pytest

from tests.unit.test_rsi_manual_stage import manual_inputs, render_inputs, verified_source, _encode
from tests.unit.test_rsi_memory_report import budget_evidence, completed, seal, telemetry, write
from tools.rsi_memory_study import run_stage
from tools.rsi_memory_study.report import build_report, canonical_hash, render_markdown


@pytest.fixture
def manual_report(manual_inputs):
    output, rows, memories, admissions, helpers, root = manual_inputs
    study = root / "artifacts/rsi-memory-v1"
    old_source = root / rows[1]["memory"]["root"]
    source = study / "source"
    source.parent.mkdir(parents=True, exist_ok=True)
    old_source.rename(source)
    directory = study / "calibration/trial"
    directory.parent.mkdir()
    output.rename(directory)
    assignments = copy.deepcopy(rows)
    for row in assignments:
        row.pop("dataset")
        if "memory" in row:
            row["memory"]["root"] = "artifacts/rsi-memory-v1/source"
    assert seal(study, assignments) == directory
    helpers["run_stage.py"] = (directory / "run_stage.py").read_bytes()
    request_seal = json.loads((directory / "request-seal.json").read_bytes())
    request_seal["execution_helpers"] = {
        name: hashlib.sha256(raw).hexdigest() for name, raw in helpers.items()}
    write(directory / "request-seal.json", request_seal)
    frozen_rows = [{**row, "dataset": "rsi-development"} for row in assignments]
    raw = run_stage.freeze_memory_renders(directory, frozen_rows, memories, admissions,
        encode=_encode, helper_bytes=helpers, tokenizer_id="unit-fixed-four-byte-proxy")
    index = json.loads(raw)
    budget_evidence(directory)
    plan = json.loads((directory / "stage2-test/plan.json").read_bytes())["config"]
    plan["task_commitments"] = {f"{row['scenario_id']}/{row['task_id']}": {
        "projection_sha256": "a" * 64, "catalog_sha256": "b" * 64} for row in assignments}
    plan["notes"].update(memory_renders_sha256=hashlib.sha256(raw).hexdigest(),
        memory_admissions_sha256=index["memory_admissions_sha256"],
        discovery_descriptor_sha256=index["discovery_descriptor_sha256"])
    write(directory / "stage2-test/plan.json", {"config": plan, "sha256": canonical_hash(plan)})
    actuals = []
    for row in assignments:
        entry = index["cells"][row["cell_id"]]
        passed = row["cell_id"] == "manual"
        actual = completed(row, target_pass=passed, run_id="physical-" + row["cell_id"])
        data = telemetry(directory, row)
        data["provenance"]["coding_task_id"] = row["task_id"]
        data["attempts"][-1]["target_passed"] = passed
        if entry["body_sha256"]:
            actual["memory_content_sha256"] = entry["body_sha256"]
            data["delivery"] = {"assigned": True, "status": "forwarded", "exposed": True,
                "memory_sha256": entry["body_sha256"], "observed_request_count": 2,
                "forwarded_injection_request_count": 2, "first_exposure_request_sequence": 1}
            if row["cell_id"] == "empty":
                data.update(exposed=False, exposure_status="not_assigned")
            else:
                data.update(exposed=True, exposure_status="confirmed")
        write(directory / "stage2-test/work" / row["cell_id"] / "telemetry.json", data)
        actuals.append(actual)
    write(directory / "cells.json", actuals)
    return study, directory


def test_report_keeps_four_conditions_and_distinguishes_procedure_delivery_from_history(manual_report):
    study, _ = manual_report
    report = build_report(study)
    stage = report["stages"][0]
    assert stage["assigned_count"] == stage["mapped_count"] == 4
    records = {row["cell_id"]: row for row in stage["records"]}
    assert [records[name]["evidence"]["condition"] for name in ("none", "original", "empty", "manual")] == [
        "none", "matched", "procedure_empty", "procedure_manual"]
    assert records["empty"]["assignment_arm"] == "none"
    assert records["empty"]["memory_variant"]["status"] == "verified"
    assert records["manual"]["memory_variant"]["status"] == "verified"
    assert records["empty"]["historical_memory_exposure"] is False
    assert records["empty"]["body_delivery_observation"]["matches_verified_body"] is True
    assert records["empty"]["body_delivery_observation"]["exposed"] is True
    assert records["empty"]["body_delivery_observation"]["forwarded_injection_request_count"] == 2
    assert len(stage["matrix_by_role"]["target"]) == 4
    assert not any(issue["code"] == "ambiguous_metrics_group" for issue in stage["issues"])
    contrasts = {row["contrast_id"]: row for row in stage["primary_efficacy"]["diagnostic_contrasts_by_role"]["target"]}
    assert set(contrasts) == {"native_vs_plain_none", "generic_procedure_vs_plain_none", "source_information_vs_procedure_empty"}
    information = contrasts["source_information_vs_procedure_empty"]
    assert information["unique_physical_baseline_runs"] == 1
    assert information["comparisons"][0]["observed_gain_count"] == 1
    assert information["comparisons"][0]["pairs"][0]["baseline_run_id"] == records["empty"]["evidence"]["run_id"]
    assert [row["key"]["condition"] for row in stage["primary_efficacy"]["condition_comparisons_by_role"]["target"]] == ["matched"]
    usage = stage["comparison_control_usage_by_role"]["target"]
    assert usage["assigned_none_runs"] == usage["unique_physical_none_runs"] == 1
    assert usage["assigned_procedure_empty_runs"] == 1
    markdown = render_markdown(report)
    assert "procedure_empty" in markdown and "source_information_vs_procedure_empty" in markdown
    assert "body 送达与历史记忆曝光分别记录" in markdown


@pytest.mark.parametrize("artifact", ["selection", "body", "evidence", "helper", "delivery"])
def test_unproven_manual_intervention_preserves_raw_result_and_assignment(manual_report, artifact):
    study, directory = manual_report
    if artifact == "delivery":
        path = directory / "stage2-test/work/manual/telemetry.json"
        data = json.loads(path.read_bytes())
        data["delivery"]["memory_sha256"] = "0" * 64
        write(path, data)
    else:
        relative = {"selection": "memory-renders/manual/selection.json", "body": "memory-renders/manual/body.txt",
                    "evidence": "memory-renders/manual/source-evidence.json", "helper": "manual_memory.py"}[artifact]
        path = directory / relative
        path.write_bytes(path.read_bytes() + b"\nCHANGED")
    stage = build_report(study)["stages"][0]
    manual = next(row for row in stage["records"] if row["cell_id"] == "manual")
    assert stage["assigned_count"] == stage["mapped_count"] == 4
    assert manual["memory_variant"]["status"] == "unproven"
    assert manual["evidence"]["condition"] == "procedure_manual"
    assert manual["evidence"]["mechanism"] == "unverified_memory_representation"
    assert manual["cell_recorded_target"] == manual["evidence"]["target"] == "pass"
    assert manual["evidence"]["run_id"] in stage["primary_efficacy"]["mechanism_unverified_run_ids"]
    assert next(row for row in stage["records"] if row["cell_id"] == "none")["evidence"]["condition"] == "none"
