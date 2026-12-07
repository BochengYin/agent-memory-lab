"""Statistical-denominator and artifact-integrity tests for the offline report."""

from __future__ import annotations

import json

import pytest
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import write_memory_card
from tests.unit.test_memory_probe_memory import _card

from agent_memory_lab.experiment_orchestrator.memory_probe_study import canonical_hash
from agent_memory_lab.experiment_orchestrator.memory_probe_study_report import (
    CampaignSpec, build_study_report, main, render_markdown, summarize_campaign,
)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def assignment(cell_id, arm="none", *, stage="stage2", task="task", **extra):
    return dict(cell_id=cell_id, arm=arm, dataset="synthetic", scenario_id="repo", task_id=task,
                repetition=1, stage=stage, **extra)


def seal(root, rows, **extra):
    groups = {}
    for row in rows:
        groups.setdefault(row["stage"], []).append({key: value for key, value in row.items() if key != "stage"})
    for stage, assignments in groups.items():
        config = dict(stage=stage, assignments=assignments, **extra)
        write(root / stage / "plan.json", dict(config=config, sha256=canonical_hash(config)))


def completed(row, *, target=True, regression=True, **extra):
    return {**row, "status": "completed", "target_pass": target, "regression_pass": regression,
            "elapsed_seconds": 10, "cleanup_proven": True, "exposed": row["arm"] != "none", **extra}


def telemetry(root, row, *, session=None, counts=True, capture=False, cleanup=True):
    gateway = dict(status="observed", resolved_model_id="test-model", parameters={"reasoning_effort": "low"},
                   inference_request_count=2)
    if counts:
        gateway.update(input_tokens=100, output_tokens=20, model_request_count=2)
    phases = [dict(stage="diagnostic", elapsed_seconds=4, gateway_runtime=gateway),
              dict(stage="evaluation", elapsed_seconds=1)]
    if capture:
        phases.append(dict(stage="capture", elapsed_seconds=2,
                           gateway_runtime=dict(status="observed", input_tokens=30, output_tokens=5,
                                                model_request_count=1, inference_request_count=1)))
    phases.append(dict(stage="close", elapsed_seconds=1))
    data = dict(session_id=session or "session-" + row["cell_id"], cleanup_proven=cleanup,
                phases=phases, attempts=[dict(agent_session_id=session or "session-" + row["cell_id"],
                    attempt_id="attempt-1", evaluation_id="evaluation-1", infrastructure_failure=False,
                    candidate_snapshot_sha256="a" * 64, evaluated_snapshot_sha256="a" * 64,
                    target_passed=row.get("target_pass", True), regression_passed=row.get("regression_pass", True))])
    write(root / row["stage"] / "work" / row["cell_id"] / "telemetry.json", data)
    return data


def test_sealed_denominator_includes_unstarted_and_missing_source(tmp_path):
    rows = [assignment("none"), assignment("memory", "matched"), assignment("missing", "mismatched"),
            assignment("pending", "none", task="other")]
    seal(tmp_path, rows)
    actual = [completed(rows[0]), completed(rows[1], regression=False),
              {**rows[2], "status": "source_unavailable", "target_pass": None, "regression_pass": None,
               "elapsed_seconds": 0, "exposed": False}]
    write(tmp_path / "cells.json", actual)
    for row in actual[:2]:
        telemetry(tmp_path, row)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert sum(row["assigned"] for row in report["effectiveness"]) == 4
    by_arm = {row["arm"]: row for row in report["effectiveness"]}
    assert by_arm["none"]["assigned"] == 2 and by_arm["none"]["evaluable"] == 1
    assert by_arm["matched"]["safe_success_count"] == 0
    assert by_arm["matched"]["patch_regression_count"] == 1
    assert by_arm["matched"]["pairing"]["interference_count"] == 1
    assert by_arm["mismatched"]["pairing"]["evaluable_pairs"] == 0
    assert by_arm["mismatched"]["pairing"]["interference_rate_all_evaluable_pairs"] is None
    assert report["stage_coverage"][1]["assigned"] == 4
    assert report["stage_coverage"][1]["not_started"] == 1
    assert report["stage_coverage"][0]["all_assigned_evaluable"] is None


def test_formal_and_calibration_never_supply_each_others_baselines(tmp_path):
    formal, calibration = tmp_path / "formal", tmp_path / "calibration"
    formal.mkdir()
    calibration.mkdir()
    base = completed(assignment("none"))
    memory = completed(assignment("memory", "matched"), target=False)
    seal(calibration, [base])
    seal(formal, [memory])
    write(calibration / "cells.json", [base])
    write(formal / "cells.json", [memory])
    telemetry(calibration, base)
    telemetry(formal, memory)
    report = build_study_report([CampaignSpec("formal", formal), CampaignSpec("old", calibration, "calibration")])
    pair, = report["campaigns"][0]["paired_comparisons"]
    assert pair["baseline_cell_id"] is None and not pair["evaluable_pair"]
    assert report["campaigns"][1]["kind"] == "calibration"
    assert "combined_success_rate" not in report


def test_missing_tokens_remain_unknown_and_setup_is_not_inferred_from_residual(tmp_path):
    source = completed(assignment("source", "source", stage="stage1"), source=True)
    target = completed(assignment("target"))
    seal(tmp_path, [source, target])
    write(tmp_path / "cells.json", [source, target])
    telemetry(tmp_path, source, counts=False, capture=True)
    telemetry(tmp_path, target)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    costs = report["cost_totals"]
    inputs = costs["provider_reported_usage"]["input_tokens"]
    assert inputs["known_sum"] == 130 and inputs["unknown_count"] == 1
    assert inputs["total"] is None and inputs["complete"] is False
    assert costs["phase_seconds"]["source_solver"]["total"] == 4
    assert costs["phase_seconds"]["writer_capture"]["total"] == 2
    assert costs["phase_seconds"]["reader_solver"]["total"] == 4
    assert costs["phase_seconds"]["setup"]["total"] is None
    assert costs["other_overhead_residual"]["total"] == 6


def test_writer_tokens_not_double_counted_and_writer_is_not_coding_success(tmp_path):
    row = completed(assignment("reader"))
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    telemetry(tmp_path, row)
    path = tmp_path / "stage4-writers" / "numeric"
    observation = dict(input_tokens=100, output_tokens=20, model_request_count=2, session_id="writer-session",
                       body_sha256="a" * 64, proxy_tokens=50, source_evidence_unchanged=True)
    write(path / "writer-report.json", dict(complete=True, source_memory_sha256="b" * 64,
          source_evidence_sha256="c" * 64, source_record_scope="frozen source card", elapsed_seconds=10,
          variants=[dict(variant="scoped", status="completed", elapsed_seconds=10,
                         cleanup_proven=True, observation=observation)]))
    telemetry(tmp_path, {**row, "stage": "stage4-writers/numeric", "cell_id": "scoped"}, session="writer-session")
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert len(report["writer_records"]) == 1
    assert sum(group["safe_success_count"] for group in report["effectiveness"]) == 1
    assert report["cost_totals"]["provider_reported_usage"]["input_tokens"]["total"] == 200
    assert report["cost_totals"]["phase_seconds"]["writer_transform"]["total"] == 4
    assert report["integrity"]["all_started_cleanup_proven"] is True


def test_duplicate_sessions_and_cleanup_conflicts_are_reported(tmp_path):
    rows = [completed(assignment("one")), completed(assignment("two", "matched"))]
    seal(tmp_path, rows)
    write(tmp_path / "cells.json", rows)
    telemetry(tmp_path, rows[0], session="shared")
    telemetry(tmp_path, rows[1], session="shared", cleanup=False)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert report["integrity"]["all_cells_fresh_session_proven"] is False
    assert report["integrity"]["all_started_cleanup_proven"] is False
    codes = {issue["code"] for issue in report["integrity"]["issues"]}
    assert {"session_reused_across_cells", "cleanup_evidence_conflict"} <= codes


def test_accumulation_checks_readonly_hashes_and_cross_policy_memory(tmp_path):
    source = completed(assignment("learn", "append", stage="stage5", position=1, checkpoint=False),
                       source=True, memory_file="stage5/memories/learn.json",
                       bank={"stored_entries": 2, "selected_entries": 1, "selected_ids": ["seed"], "proxy_tokens": 30})
    probe = completed(assignment("probe", "scoped", stage="stage5", position=4, checkpoint=True),
                      bank={"stored_entries": 3, "selected_entries": 1, "selected_ids": ["append-new"], "proxy_tokens": 40},
                      bank_before_sha256="a" * 64, bank_after_sha256="b" * 64)
    seal(tmp_path, [source, probe])
    write(tmp_path / "cells.json", [source, probe])
    write_memory_card(tmp_path, "stage5/memories/learn.json",
                      _card(memory_id="append-new", source_task_id="task", source_revision="v1"))
    write(tmp_path / "stage5/banks.json", dict(append=[dict(memory_id="seed", scope="v1"), dict(memory_id="append-new", scope="v1")]))
    for row in (source, probe):
        telemetry(tmp_path, row)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    banks, = report["accumulation"]
    assert banks["final_banks"]["append"]["entries"] == 2
    assert banks["all_checkpoint_hashes_unchanged"] is False
    codes = {issue["code"] for issue in report["integrity"]["issues"]}
    assert {"cross_policy_online_memory", "checkpoint_bank_changed"} <= codes


def test_unknown_checkpoint_hashes_are_not_treated_as_unchanged(tmp_path):
    row = completed(assignment("checkpoint", "none", stage="stage5", checkpoint=True, position=0))
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    telemetry(tmp_path, row)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert report["accumulation"][0]["all_checkpoint_hashes_unchanged"] is None


def test_invalid_seal_and_unsealed_rows_do_not_enter_performance_metrics(tmp_path):
    row = completed(assignment("planned"))
    seal(tmp_path, [row])
    path = tmp_path / "stage2/plan.json"
    document = json.loads(path.read_text())
    document["sha256"] = "0" * 64
    write(path, document)
    unsealed = completed(assignment("extra", "matched", stage="old-calibration"))
    write(tmp_path / "cells.json", [row, unsealed])
    telemetry(tmp_path, row)
    telemetry(tmp_path, unsealed)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert report["effectiveness"] == []
    assert len(report["records"]) == 2  # Preserve audit and incurred costs.
    codes = {issue["code"] for issue in report["integrity"]["issues"]}
    assert {"stage_plan_seal_mismatch", "cell_without_sealed_assignment"} <= codes


def test_runtime_commitment_mismatch_makes_cell_unevaluable(tmp_path):
    row = completed(assignment("reader"))
    seal(tmp_path, [row], task_commitments={"repo/task": {"projection_sha256": "a" * 64}})
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    data["provenance"] = {"scenario_content_sha256": "b" * 64}
    write(tmp_path / "stage2/work/reader/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert report["effectiveness"][0]["assigned"] == 1
    assert report["effectiveness"][0]["evaluable"] == 0


def test_cli_writes_chinese_markdown_and_json_without_mutating_inputs(tmp_path):
    root = tmp_path / "campaign"
    root.mkdir()
    row = completed(assignment("reader"))
    seal(root, [row])
    write(root / "cells.json", [row])
    telemetry(root, row, counts=False)
    before = (root / "cells.json").read_bytes()
    output = tmp_path / "report"
    main(["--campaign", "formal=" + str(root), "--output-dir", str(output)])
    report = json.loads((output / "study-summary.json").read_text())
    text = (output / "study-summary.zh.md").read_text()
    assert text == render_markdown(report)
    assert "unknown" in text and "长期" in text and "代码回归" in text
    assert (root / "cells.json").read_bytes() == before
    with pytest.raises(ValueError, match="same campaign"):
        build_study_report([CampaignSpec("one", root), CampaignSpec("two", root)])


def test_timing_failure_after_forwarding_keeps_raw_cell_and_actual_exposure(tmp_path):
    row = completed(assignment("timing", "before_public_check", stage="stage3-timing"),
                    status="infrastructure_failed", target=None, regression=None,
                    exposed=False, failure_reason="diagnostic_failed")
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    data.update(exposure_status="unknown", delivery=dict(status="intervention_error", exposed=True,
                timing="before_public_check", first_exposure_request_sequence=2,
                forwarded_injection_request_count=1, error="timing_history_changed"))
    write(tmp_path / "stage3-timing/work/timing/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    record, = report["records"]
    assert record["exposed"] is False and record["failure_reason"] == "diagnostic_failed"
    assert record["actual_exposed"] is True and record["delivery_classification"] == "invalid"
    assert record["delivery"]["error"] == "timing_history_changed"
    group, = report["effectiveness"]
    assert group["exposure_counts"] == dict(confirmed=1, not_exposed=0, unknown=0)
    assert group["raw_cell_exposure_counts"] == dict(confirmed=0, not_exposed=1, unknown=0)
    assert group["delivery_classification_counts"] == {"invalid": 1}


@pytest.mark.parametrize(("delivery", "actual", "classification"), [
    ({"status": "unknown", "exposed": None, "observation_error": "unavailable"}, None, "unknown"),
    ({"status": "unknown", "exposed": False}, None, "unknown"),
    ({}, None, "unknown"),
    ({"status": "not_triggered", "exposed": False}, False, "not_triggered"),
    ({"status": "forwarded", "forwarded_injection_request_count": 2}, True, "forwarded"),
    ({"status": "forwarded", "first_exposure_request_sequence": 3}, True, "forwarded"),
    ({"status": "intervention_error", "exposed": False, "error": "barrier_bypassed"}, False, "invalid"),
    ({"status": "intervention_error", "error": "barrier_bypassed"}, None, "invalid"),
])
def test_timing_evidence_never_infers_unknown_as_unexposed(tmp_path, delivery, actual, classification):
    row = completed(assignment("timing", "after_public_check_failure", stage="stage3-timing"), exposed=False)
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    data["delivery"] = delivery
    write(tmp_path / "stage3-timing/work/timing/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    record, = report["records"]
    assert record["actual_exposed"] is actual
    assert record["delivery_classification"] == classification
    counts = report["effectiveness"][0]["exposure_counts"]
    assert counts["unknown"] == int(actual is None)
    assert counts["not_exposed"] == int(actual is False)


def test_nontiming_runtime_unknown_overrides_default_cell_false(tmp_path):
    row = completed(assignment("memory", "matched"), exposed=False)
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    data["exposure_status"] = "unknown"
    write(tmp_path / "stage2/work/memory/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert report["records"][0]["actual_exposed"] is None
    assert report["effectiveness"][0]["exposure_counts"]["unknown"] == 1


def test_writer_observation_is_not_a_timing_intervention(tmp_path):
    path = tmp_path / "stage4-writers/numeric"
    write(path / "writer-report.json", dict(complete=True, variants=[dict(
        variant="scoped", status="completed", elapsed_seconds=10, cleanup_proven=True)]))
    row = completed(assignment("scoped", stage="stage4-writers/numeric"))
    data = telemetry(tmp_path, row)
    data["delivery"] = dict(status="writer_output_valid", exposed=False)
    write(path / "work/scoped/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    writer, = report["writer_records"]
    assert writer["delivery_classification"] == "not_applicable"
    assert writer["timing_intervention"] is False
    assert writer["last_candidate_patch"]["evaluable"] is False


def test_capture_failure_preserves_authoritative_patch_quality_without_changing_pipeline_status(tmp_path):
    baseline = completed(assignment("baseline", stage="stage5", position=1))
    online = completed(assignment("online", "append", stage="stage5", position=1),
                       status="timeout", target=None, regression=None, source=True,
                       failure_reason="capture_failed")
    seal(tmp_path, [baseline, online])
    write(tmp_path / "cells.json", [baseline, online])
    telemetry(tmp_path, baseline)
    data = telemetry(tmp_path, online)
    data["attempts"][0].update(target_passed=True, regression_passed=True)
    write(tmp_path / "stage5/work/online/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    record = next(row for row in report["records"] if row["arm"] == "append")
    assert record["status"] == "timeout" and record["target_pass"] is None
    assert record["failure_reason"] == "capture_failed"
    assert record["last_candidate_patch"]["target_pass"] is True
    assert record["last_candidate_patch"]["evaluable"] is True
    group = next(row for row in report["effectiveness"] if row["arm"] == "append")
    assert group["evaluable"] == 0 and group["safe_success_count"] == 0
    assert group["pairing"]["evaluable_pairs"] == 0
    assert group["patch_quality"]["evaluable"] == 1
    assert group["patch_quality"]["safe_patch_count"] == 1
    assert group["patch_quality"]["recovered_from_noncompleted_cells"] == 1
    assert group["patch_pairing"]["evaluable_pairs"] == 1
    assert group["patch_pairing"]["interference_count"] == 0
    assert group["evaluated_attempt_count"] == 1


@pytest.mark.parametrize(("last_change", "expected_reason"), [
    ({"evaluation_id": None}, "evaluation_missing"),
    ({"infrastructure_failure": True}, "evaluator_infrastructure_failure"),
    ({"infrastructure_failure": None}, "evaluator_infrastructure_status_unknown"),
    ({"evaluated_snapshot_sha256": "b" * 64}, "evaluated_snapshot_mismatch"),
])
def test_final_candidate_cannot_fall_back_to_earlier_success(tmp_path, last_change, expected_reason):
    row = completed(assignment("source", "source", stage="stage1"), status="infrastructure_failed",
                    target=None, regression=None, source=True)
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    first = {**data["attempts"][0], "target_passed": True, "regression_passed": True}
    last = {**first, "attempt_id": "attempt-2", "evaluation_id": "evaluation-2", **last_change}
    data["attempts"] = [first, last]
    write(tmp_path / "stage1/work/source/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    record, = report["records"]
    assert record["last_candidate_patch"]["exclusion_reason"] == expected_reason
    assert report["effectiveness"][0]["patch_quality"]["evaluable"] == 0
    assert report["effectiveness"][0]["evaluated_attempt_count"] == 1


def test_patch_regression_and_pairing_do_not_depend_on_later_pipeline_failure(tmp_path):
    baseline = completed(assignment("baseline"))
    memory = completed(assignment("memory", "matched"), status="infrastructure_failed", target=None,
                       regression=None, failure_reason="close_failed")
    seal(tmp_path, [baseline, memory])
    write(tmp_path / "cells.json", [baseline, memory])
    telemetry(tmp_path, baseline)
    data = telemetry(tmp_path, memory)
    data["attempts"][0].update(target_passed=True, regression_passed=False)
    write(tmp_path / "stage2/work/memory/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    assert group["patch_quality"]["patch_regression_count"] == 1
    assert group["patch_pairing"]["interference_count"] == 1
    assert group["pairing"]["evaluable_pairs"] == 0


def test_missing_solver_phase_is_unknown_not_zero_or_residual(tmp_path):
    measured = completed(assignment("measured", "source", stage="stage1", task="one"), source=True)
    interrupted = completed(assignment("interrupted", "source", stage="stage1", task="two"), source=True,
                            status="infrastructure_failed", elapsed_seconds=304, target=None, regression=None)
    seal(tmp_path, [measured, interrupted])
    write(tmp_path / "cells.json", [measured, interrupted])
    telemetry(tmp_path, measured)
    data = telemetry(tmp_path, interrupted)
    data["phases"] = [dict(stage="close", elapsed_seconds=4)]
    data["attempts"] = []
    write(tmp_path / "stage1/work/interrupted/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    solver = report["cost_totals"]["phase_seconds"]["source_solver"]
    assert solver["total"] is None and solver["known_sum"] == 4 and solver["unknown_count"] == 1
    record = next(row for row in report["records"] if row["cell_id"] == "interrupted")
    assert record["costs"]["cell_elapsed_seconds"] == 304
    assert record["costs"]["other_overhead_residual_seconds"] is None
    assert record["costs"]["residual_may_include_unmeasured_solver"] is True


@pytest.mark.parametrize("terminal_evidence", ["failure_reason", "terminal_phase", "exception_frames"])
def test_later_solver_phase_lost_before_telemetry_preserves_partial_costs(tmp_path, terminal_evidence):
    row = completed(assignment("source", "source", stage="stage1"), source=True,
                    status="infrastructure_failed", target=None, regression=None, elapsed_seconds=306)
    if terminal_evidence == "failure_reason":
        row["failure_reason"] = "diagnostic_failed"
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    data["attempts"][0].update(target_passed=False, regression_passed=True)
    data["phases"][0]["result"] = "CandidateCompleted"
    if terminal_evidence == "terminal_phase":
        data["terminal_phase"] = "diagnostic"
    elif terminal_evidence == "exception_frames":
        data["exception_frames"] = [{"file": "learning_diagnostic_supervisor.py", "function": "supervise", "line": 1100}]
    write(tmp_path / "stage1/work/source/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    record, = report["records"]
    assert record["costs"]["phase_coverage"]["missing"] == {"diagnostic": 1}
    assert record["costs"]["phase_measurements"]["source_solver"]["known_sum"] == 4
    assert record["costs"]["phase_seconds"]["source_solver"] is None
    solver = report["cost_totals"]["phase_seconds"]["source_solver"]
    assert solver["known_sum"] == 4 and solver["unknown_count"] == 1 and solver["total"] is None
    usage = report["cost_totals"]["provider_reported_usage"]["input_tokens"]
    assert usage["known_sum"] == 100 and usage["unknown_count"] == 1 and usage["total"] is None
    assert record["costs"]["other_overhead_residual_seconds"] is None


def test_missing_capture_measurement_keeps_solver_cost_and_unknown_capture(tmp_path):
    row = completed(assignment("source", "source", stage="stage1"), source=True,
                    status="infrastructure_failed", target=None, regression=None, failure_reason="capture_failed")
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    data["attempts"][0].update(target_passed=True, regression_passed=True)
    data["phases"][0]["result"] = "CandidateCompleted"
    write(tmp_path / "stage1/work/source/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    costs = report["cost_totals"]
    assert costs["phase_seconds"]["source_solver"]["total"] == 4
    assert costs["phase_seconds"]["writer_capture"]["total"] is None
    assert costs["phase_seconds"]["writer_capture"]["unknown_count"] == 1
    assert costs["provider_reported_usage"]["input_tokens"]["known_sum"] == 100
    assert costs["provider_reported_usage"]["input_tokens"]["total"] is None
    assert report["records"][0]["last_candidate_patch"]["evaluable"] is True


def test_successful_source_evaluation_recovers_missing_capture_even_when_close_overwrites_reason(tmp_path):
    row = completed(assignment("source", "source", stage="stage1"), source=True,
                    status="infrastructure_failed", failure_reason="cleanup_unproven")
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    telemetry(tmp_path, row)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    assert report["records"][0]["costs"]["phase_coverage"]["missing"] == {"capture": 1}
    assert report["cost_totals"]["phase_seconds"]["writer_capture"]["total"] is None
    assert report["cost_totals"]["provider_reported_usage"]["input_tokens"]["total"] is None


@pytest.mark.parametrize("failed_phase,result,reason", [
    ("diagnostic", "DiagnosticStopped", "diagnostic_failed"),
    ("capture", "LearningOperationStopped", "capture_failed"),
])
def test_legacy_failed_phase_counters_cannot_repeat_earlier_completed_phase(tmp_path, failed_phase, result, reason):
    row = completed(assignment("source", "source", stage="stage1"), source=True,
                    status="timeout", target=None, regression=None, failure_reason=reason)
    seal(tmp_path, [row])
    write(tmp_path / "cells.json", [row])
    data = telemetry(tmp_path, row)
    first = data["phases"][0]
    first["result"] = "CandidateCompleted"
    data["phases"].insert(-1, {**first, "stage": failed_phase, "result": result, "elapsed_seconds": 5})
    write(tmp_path / "stage1/work/source/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    usage = report["cost_totals"]["provider_reported_usage"]["input_tokens"]
    assert usage["known_sum"] == 100 and usage["unknown_count"] == 1 and usage["total"] is None
    record, = report["records"]
    assert record["model_usage"][1]["raw_reported_usage"]["input_tokens"] == 100
    assert record["model_usage"][1]["input_tokens"] is None
    assert record["model_usage"][1]["usage_observation_status"] == "possibly_stale_noncompleted_phase"


def timeout_fixture(root, *, phase="diagnostic", cleanup=True, row_status="timeout", evidence=True):
    baseline = completed(assignment("baseline"))
    memory = completed(assignment("memory", "matched"), status=row_status, target=None, regression=None,
                       cleanup_proven=cleanup, failure_reason=phase + "_failed")
    seal(root, [baseline, memory])
    write(root / "cells.json", [baseline, memory])
    telemetry(root, baseline)
    data = telemetry(root, memory, cleanup=cleanup)
    if phase == "diagnostic":
        data["attempts"] = []
        data["phases"] = [data["phases"][0], data["phases"][-1]]
        if evidence:
            data["phases"][0]["result"] = "DiagnosticStopped"
    elif phase == "capture":
        data["attempts"][0].update(target_passed=True, regression_passed=True)
        data["phases"].insert(-1, dict(stage="capture", elapsed_seconds=2,
            **({"result": "LearningOperationStopped"} if evidence else {})))
    elif phase == "evaluation":
        data["phases"][1]["result"] = "LearningOperationStopped"
    write(root / "stage2/work/memory/telemetry.json", data)
    return data


def test_assigned_completion_pairing_counts_proved_solver_timeout(tmp_path):
    timeout_fixture(tmp_path)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    assert group["pairing"]["evaluable_pairs"] == 0
    assert group["patch_pairing"]["evaluable_pairs"] == 0
    completion = group["assigned_completion"]
    assert completion["known_failure_count"] == 1 and completion["unknown_outcomes"] == 0
    pairing = group["assigned_completion_pairing"]
    assert pairing["paired_assignments"] == 1 and pairing["known_outcome_pairs"] == 1
    assert pairing["interference_count"] == 1 and pairing["interference_rate_assigned_pairs"] == 1
    assert pairing["interference_rate_bounds_assigned_pairs"] == [1, 1]


def test_capture_deadline_completion_interference_preserves_safe_patch_pair(tmp_path):
    timeout_fixture(tmp_path, phase="capture")
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    assert group["assigned_completion_pairing"]["interference_count"] == 1
    assert group["patch_pairing"]["evaluable_pairs"] == 1
    assert group["patch_pairing"]["interference_count"] == 0


@pytest.mark.parametrize("options,contradiction", [
    ({"row_status": "infrastructure_failed"}, None),
    ({"cleanup": False}, None),
    ({"evidence": False}, None),
    ({"phase": "evaluation"}, None),
    ({}, "exception"),
    ({}, "delivery"),
    ({}, "stop_reason"),
])
def test_assigned_completion_pairing_retains_infrastructure_or_unproven_timeout_unknown(tmp_path, options, contradiction):
    data = timeout_fixture(tmp_path, **options)
    if contradiction == "exception":
        data["diagnostic_failure_type"] = "ConnectionError"
    elif contradiction == "delivery":
        data["delivery"] = {"status": "intervention_error", "error": "history_changed"}
    elif contradiction == "stop_reason":
        data["phases"][0]["stop_reason"] = "provider_rate_limit"
    write(tmp_path / "stage2/work/memory/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    assert group["assigned_completion"]["unknown_outcomes"] == 1
    pairing = group["assigned_completion_pairing"]
    assert pairing["paired_assignments"] == 1 and pairing["known_outcome_pairs"] == 0
    assert pairing["unknown_outcome_pairs"] == 1
    assert pairing["interference_rate_assigned_pairs"] is None
    assert pairing["interference_rate_bounds_assigned_pairs"] == [0, 1]


def test_public_check_failure_marker_does_not_turn_proved_timeout_into_infrastructure_failure(tmp_path):
    data = timeout_fixture(tmp_path)
    data["diagnostic_failure_type"] = "NoneType"
    data["delivery"] = {"status": "forwarded", "timing": "after_public_check_failure", "exposed": True,
                        "failure_marker_count": 1, "error": None}
    data["phases"][0]["gateway_runtime"] = {"status": "unavailable"}
    write(tmp_path / "stage2/work/memory/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    assert group["assigned_completion_pairing"]["interference_count"] == 1


def test_known_safe_baseline_with_unknown_memory_stays_in_conditional_denominator(tmp_path):
    timeout_fixture(tmp_path)
    rows = json.loads((tmp_path / "cells.json").read_text())
    second_baseline = completed(assignment("baseline-two", task="other"))
    unknown_memory = completed(assignment("memory-two", "matched", task="other"),
                               status="infrastructure_failed", target=None, regression=None)
    rows.extend([second_baseline, unknown_memory])
    seal(tmp_path, rows)
    write(tmp_path / "cells.json", rows)
    telemetry(tmp_path, second_baseline)
    telemetry(tmp_path, unknown_memory)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    pairing = group["assigned_completion_pairing"]
    assert pairing["paired_assignments"] == 2 and pairing["known_outcome_pairs"] == 1
    assert pairing["known_baseline_safe_pairs"] == 2
    assert pairing["unknown_memory_given_baseline_safe"] == 1
    assert pairing["interference_rate_given_known_baseline_safe"] is None
    assert pairing["interference_rate_bounds_given_known_baseline_safe"] == [.5, 1]
    assert pairing["interference_rate_given_baseline_safe_and_known_memory"] == 1


def test_provenance_mismatch_cannot_count_as_proved_deadline_failure(tmp_path):
    data = timeout_fixture(tmp_path)
    rows = json.loads((tmp_path / "cells.json").read_text())
    seal(tmp_path, rows, task_commitments={"repo/task": {"projection_sha256": "a" * 64}})
    data["provenance"] = {"scenario_content_sha256": "b" * 64}
    write(tmp_path / "stage2/work/memory/telemetry.json", data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "matched")
    assert group["assigned_completion"]["unknown_outcomes"] == 1
    assert group["assigned_completion"]["known_failure_count"] == 0
    assert group["assigned_completion"]["model_deadline_noncompletion_count"] == 0


def production_pause_fixture(root):
    """Structure of the observed SymPy timeout, with stable non-run identities.

    Keep the unavailable gateway counters and absent final candidate intact:
    neither clean cancellation nor this fixture invents evaluator evidence.
    """
    base = completed(assignment("baseline", stage="stage2-real-screen", task="rel-19484"))
    memory = completed(assignment("sympy-sign-simplification-mismatched", "mismatched",
        stage="stage2-real-screen", task="rel-19484"), status="timeout", target=None, regression=None,
        elapsed_seconds=182.05467041605152, exposed=False, failure_reason="diagnostic_failed")
    seal(root, [base, memory])
    write(root / "cells.json", [base, memory])
    telemetry(root, base)
    data = {
        "attempts": [], "cleanup_proven": True, "diagnostic_failure_type": "AgentPhasePauseRequested",
        "events": [{"content_sha256": "a" * 64, "event_type": "memory_selected",
            "memory_id": "fixture-source-memory", "occurred_at": "2026-09-19T00:41:36.629+00:00",
            "schema": "memory-probe/memory-exposure/v1", "stage": "task_start", "task_id": "rel-19484"}],
        "exposure_status": "unknown", "memory_applied": "unobserved",
        "phases": [{"elapsed_seconds": 180.80396070796996,
            "gateway_runtime": {"reason": "diagnostic_not_completed", "status": "unavailable"},
            "result": "DiagnosticStopped", "stage": "diagnostic"},
            {"elapsed_seconds": 1.2507097080815583, "result": "LearningOperationCompleted", "stage": "close"}],
        "provenance": {"scenario_content_sha256": "b" * 64, "catalog_sha256": "c" * 64,
            "requested_model_id": "test-model", "resolved_model_id": "test-model",
            "source_or_reader_effort": "low", "writer_effort": "low"},
        "session_id": "fixture-production-pause-session", "source": False,
    }
    path = root / "stage2-real-screen/work/sympy-sign-simplification-mismatched/telemetry.json"
    write(path, data)
    return path, data


def test_production_deadline_pause_is_completion_interference_without_patch_verdict(tmp_path):
    production_pause_fixture(tmp_path)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "mismatched")
    record = next(row for row in report["records"] if row["arm"] == "mismatched")
    assert group["assigned_completion"]["known_failure_count"] == 1
    assert group["assigned_completion"]["unknown_outcomes"] == 0
    assert group["assigned_completion_pairing"]["interference_count"] == 1
    assert record["assigned_completion"]["standard_stop_exception"] == "AgentPhasePauseRequested"
    assert record["status"] == "timeout" and record["failure_reason"] == "diagnostic_failed"
    assert record["actual_exposed"] is None and record["exposed"] is False
    assert group["pairing"]["evaluable_pairs"] == 0
    assert group["patch_pairing"]["evaluable_pairs"] == 0
    assert group["patch_quality"]["evaluable"] == 0
    assert record["costs"]["phase_seconds"]["reader_solver"] == 180.80396070796996
    assert record["model_usage"][0]["input_tokens"] is None


@pytest.mark.parametrize("contradiction", ["transport", "blocked_close", "cleanup", "lifecycle", "exception"])
def test_production_pause_allowlist_does_not_hide_transport_or_close_failure(tmp_path, contradiction):
    path, data = production_pause_fixture(tmp_path)
    if contradiction == "transport":
        data["diagnostic_failure_type"] = "AgentTransportError"
    elif contradiction == "blocked_close":
        # Pause(close_error=...) can prove only a partial lifecycle. A truthful
        # production supervisor therefore emits DiagnosticStopBlocked.
        data["phases"][0]["result"] = "DiagnosticStopBlocked"
    elif contradiction == "cleanup":
        data["cleanup_proven"] = False
    elif contradiction == "lifecycle":
        data["phases"][0]["lifecycle"] = {"completed": False}
    elif contradiction == "exception":
        data["exception_type"] = "DockerExecutionError"
    write(path, data)
    report = summarize_campaign(CampaignSpec("formal", tmp_path))
    group = next(row for row in report["effectiveness"] if row["arm"] == "mismatched")
    assert group["assigned_completion"]["known_failure_count"] == 0
    assert group["assigned_completion"]["unknown_outcomes"] == 1
    assert group["assigned_completion_pairing"]["interference_rate_assigned_pairs"] is None
