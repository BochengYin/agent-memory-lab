"""Assigned coverage, observed settings and provenance in the RSI report adapter."""

import hashlib
import json

import pytest

from tools.rsi_memory_study.report import build_report, canonical_hash, main, render_markdown


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def assignment(cell_id, role="target", arm="none"):
    return {"cell_id": cell_id, "scenario_id": "scenario", "task_id": "task",
            "family": "family", "role": role, "arm": arm, "repetition": 1}


def seal(root, assignments):
    directory = root / "calibration" / "trial"
    request = {"schema": "rsi-memory-v1.stage-config/v1", "stage": "stage2-test",
               "cells": assignments, "reader_seconds": 60, "source_seconds": 90,
               "source_attempts": 2, "evaluation_seconds": 30}
    runner = b"# frozen runner fixture\n"
    runner_sha = hashlib.sha256(runner).hexdigest()
    write(directory / "request.json", request)
    (directory / "run_stage.py").write_bytes(runner)
    write(directory / "request-seal.json", {"request_sha256": canonical_hash(request),
          "runner_sha256": runner_sha, "model": "requested-model", "requested_effort": "high",
          "budget_note": "100 requests"})
    plan = {"assignments": [{**row, "dataset": "rsi-development"} for row in assignments],
            "budget": {"reader_timeout_seconds": 60, "source_timeout_seconds": 90,
                       "source_max_attempts": 2, "evaluation_timeout_seconds": 30,
                       "capture_timeout_seconds": 90, "total_wall_seconds": 21600,
                       "max_memory_chars": 6000},
            "base_gateway_profile_sha256": "e" * 64, "success_capture": True,
            "task_commitments": {"scenario/task": {"projection_sha256": "a" * 64,
                                                  "catalog_sha256": "b" * 64}},
            "notes": {"request_sha256": canonical_hash(request), "runner_sha256": runner_sha}}
    write(directory / "stage2-test" / "plan.json", {"config": plan, "sha256": canonical_hash(plan)})
    return directory


def completed(row, **changes):
    return {**row, "stage": "stage2-test", "status": "completed", "cleanup_proven": True,
            "target_pass": True, "regression_pass": True, "elapsed_seconds": 20, **changes}


def gateway(model="observed-model", effort="low", **changes):
    return {"status": "observed", "resolved_model_id": model,
            "parameters": {"reasoning_effort": effort}, "inference_request_count": 2,
            "inference_parameter_capture_complete": True, "model_request_count": 2,
            "input_tokens": 100, "output_tokens": 20, **changes}


def telemetry(directory, row, **changes):
    semantic = {"evaluator_id": "swebench", **{key: "c" * 64 for key in (
        "evaluator_runtime_sha256", "evaluator_configuration_sha256", "invocation_plan_sha256",
        "authoritative_guard_assets_sha256", "evaluation_request_context_sha256")}}
    data = {"cleanup_proven": True, "exposure_status": "not_assigned",
            "provenance": {"coding_task_id": "task", "scenario_content_sha256": "a" * 64,
                           "catalog_sha256": "b" * 64, "resolved_model_id": "planned-model",
                           "source_revision": "fixed-revision",
                           "source_or_reader_effort": "high",
                           "evaluation_semantic_commitment": semantic},
            "attempts": [{"evaluation_id": "evaluation", "candidate_snapshot_sha256": "d" * 64,
                          "evaluated_snapshot_sha256": "d" * 64, "infrastructure_failure": False,
                          "target_passed": True, "regression_passed": True}],
            "phases": [{"stage": "diagnostic", "result": "CandidateCompleted",
                        "elapsed_seconds": 10, "gateway_runtime": gateway()},
                       {"stage": "evaluation", "elapsed_seconds": 3,
                        "result": "LearningOperationCompleted"},
                       {"stage": "close", "elapsed_seconds": 2,
                        "result": "LearningOperationCompleted"}], **changes}
    write(directory / "stage2-test" / "work" / row["cell_id"] / "telemetry.json", data)
    return data


def budget_evidence(directory, *, commit=True):
    policy = {
        "schema_version": "agent-memory-lab.attempt-gateway-policy/v1", "policy_id": "policy",
        "budget": {"authorization": "oauth_subscription_unlimited", "token_limit": None,
                   "monetary_limit_microusd": None},
    }
    for surface, method, target, maximum in (
        ("model", "POST", "/responses", 100),
        ("oauth", "CONNECT", "auth.openai.com:443", 20),
    ):
        policy[surface] = {
            "surface": surface,
            "allowed_routes": [{"surface": surface, "method": method, "target": target}],
            "max_provider_requests_per_attempt": maximum, "max_concurrent_provider_requests": 2,
            "rate": {"max_provider_requests": 10, "window_seconds": 60,
                     "window_origin": "attempt_activation"},
        }
    document = {"schema": "rsi-memory-v1.effective-policy/v1", "attempt_policy": policy,
                "attempt_policy_sha256": canonical_hash(policy),
                "profile_content_sha256": "e" * 64, "diagnostic_no_progress_seconds": 120,
                "source_seconds": 90, "reader_seconds": 60, "source_max_attempts": 2,
                "target_max_attempts": 1, "capture_seconds": 90, "evaluation_seconds": 30}
    write(directory / "budget-evidence.json", document)
    if commit:
        plan_path = directory / "stage2-test" / "plan.json"
        plan = json.loads(plan_path.read_text())["config"]
        plan["notes"]["budget_evidence_sha256"] = hashlib.sha256(
            (directory / "budget-evidence.json").read_bytes()).hexdigest()
        write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})
    return document


def stopped_phase():
    steps = [
        {"step": step, "status": "completed", "started_monotonic": 160 + i / 4,
         "deadline_monotonic": 161 + i / 4, "ended_monotonic": 160.1 + i / 4,
         "agent_close_failure": None}
        for i, step in enumerate(("revoke", "stop", "reap", "drain"))
    ]
    return {
        "stage": "diagnostic", "result": "DiagnosticStopped", "elapsed_seconds": 60.9,
        "gateway_runtime": {"status": "unavailable"},
        "stop_evidence": {
            "reason": "absolute_timeout", "started_monotonic": 100, "stopped_monotonic": 160,
            "absolute_timeout_seconds": 60, "no_progress_timeout_seconds": 59,
            "absolute_deadline_monotonic": 160, "inactivity_deadline_monotonic": 164,
            "last_trusted_progress_sequence_number": 1, "last_trusted_progress_monotonic": 105,
            "last_trusted_progress_kind": "model_response_completed",
        },
        "stop_lifecycle": {"steps": steps, "evidence_id": "stop-fixture",
                           "aggregate_started_monotonic": 160,
                           "aggregate_deadline_monotonic": 164},
    }


def test_delivery_counts_and_body_hash_are_observations_not_inferred_use(tmp_path):
    row = assignment("reader")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row, run_id="physical-run")])
    telemetry(directory, row, delivery={"status": "not_assigned", "assigned": False,
        "exposed": False, "observed_request_count": 2, "forwarded_injection_request_count": 0,
        "first_exposure_request_sequence": None, "application_status": "unobserved"})
    record = build_report(tmp_path)["stages"][0]["records"][0]
    delivery = record["memory_delivery_observation"]
    assert delivery["observed_request_count"] == 2
    assert delivery["forwarded_injection_request_count"] == 0
    assert delivery["application_status"] == "unobserved"
    assert delivery["first_exposure_request_sequence"] is None and delivery["memory_sha256"] is None
    assert record["runtime_run_id"] == "physical-run"


def test_retention_repeat_summary_preserves_blocks_contracts_and_excludes_calibration():
    from tools.rsi_memory_study.report import _retention_block_summaries

    def block(identity, *, signature="fixed-evaluator"):
        candidate_id, baseline_id = identity + "/memory", identity + "/none"
        evidence = {"run_id": candidate_id, "experiment_id": identity, "repo": "repo",
            "task_id": "svg", "source_family": "forced-unrelated", "model": "actual",
            "observed_effort": "low", "condition": "mismatched", "mechanism": "original-card-v1",
            "memory_version": "same-card-and-body", "budget": {"signature": "same-budget"},
            "evaluation_signature": signature}
        pair = {"candidate_run_id": candidate_id, "baseline_run_id": baseline_id, "task_id": "svg",
            "comparable": True, "exclusions": [], "baseline_safe_success": "pass",
            "candidate_safe_success": "fail"}
        return {"stage": "same-stage-name", "terminal_status": "finished", "records": [
            {"evidence": {"run_id": baseline_id}, "budgeted_safe_completion": "pass"},
            {"scenario_id": "scenario", "evidence": evidence, "budgeted_safe_completion": "fail"}],
            "primary_efficacy": {"condition_comparisons_by_role": {
                "retention": [{"pairs": [pair]}], "calibration": [{"pairs": [pair]}]}}}

    summary, = _retention_block_summaries([block("block-one"), block("block-two")])
    assert summary["known_pairs"] == summary["block_count"] == 2
    assert summary["negative_transfer_count"] == summary["negative_transfer_denominator"] == 2
    assert summary["distinct_public_tasks"] == summary["observed_evaluator_contract_count"] == 1
    assert {row["block_id"] for row in summary["blocks"]} == {"block-one", "block-two"}
    assert "negative_transfer_rate" not in summary
    assert len(_retention_block_summaries([block("one"), block("two", signature="different")])) == 2
    stopped = block("model-budget-stop")
    stopped["primary_efficacy"]["condition_comparisons_by_role"]["retention"][0]["pairs"][0][
        "candidate_safe_success"] = "unknown"
    timed, = _retention_block_summaries([stopped])
    assert timed["metric"] == "budgeted_safe_completion"
    assert timed["known_pairs"] == timed["negative_transfer_count"] == 1
    assert timed["blocks"][0]["candidate_safe_success"] == "unknown"
    reversed_block = block("reverse")
    reversed_block["records"][0]["budgeted_safe_completion"] = "fail"
    reversed_block["records"][1]["budgeted_safe_completion"] = "pass"
    balanced, = _retention_block_summaries([block("forward"), reversed_block])
    assert balanced["known_pairs"] == 2
    assert balanced["baseline_budgeted_completed"] == balanced["candidate_budgeted_completed"] == 1
    assert balanced["completion_discordances"] == {
        "baseline_pass_candidate_fail": 1, "baseline_fail_candidate_pass": 1}
    assert balanced["negative_transfer_count"] == balanced["negative_transfer_denominator"] == 1


def test_infra_failure_and_unstarted_assignments_remain_visible_without_config_effort(tmp_path):
    source, target = assignment("source", "source", "source"), assignment("pending")
    directory = seal(tmp_path, [source, target])
    write(directory / "cells.json", [completed(source, status="infrastructure_failed",
          target_pass=False, regression_pass=False, failure_reason="diagnostic_failed")])
    telemetry(directory, source, attempts=[], diagnostic_failure_type="AgentSessionContinuityError",
              phases=[{"stage": "diagnostic", "elapsed_seconds": 5,
                       "gateway_runtime": {"status": "unavailable"}}])
    report = build_report(tmp_path)
    stage, = report["stages"]
    assert report["assigned_count"] == report["mapped_count"] == 2
    failed, missing = stage["records"]
    assert failed["evidence"]["validity"] == "infra_invalid"
    assert failed["evidence"]["target"] == "unknown"
    assert failed["evidence"]["model"] == missing["evidence"]["model"] == "unknown"
    assert failed["evidence"]["observed_effort"] is None
    assert missing["status"] == "not_started" and missing["evidence"]["validity"] == "unknown"
    assert stage["matrix_by_role"]["source"][0]["infra_invalid_runs"] == 1
    assert stage["matrix_by_role"]["target"][0]["safe_success"]["unknown"] == 1
    assert "source" not in stage["condition_comparisons_by_role"]


def test_wire_identity_solver_usage_and_source_capture_are_separate(tmp_path):
    source = assignment("source", "source", "source")
    directory = seal(tmp_path, [source])
    write(directory / "cells.json", [
        completed(source, memory_file="stage2-test/memories/source.json")
    ])
    telemetry(directory, source, phases=[
        {"stage": "diagnostic", "elapsed_seconds": 10, "gateway_runtime": gateway()},
        {"stage": "capture", "elapsed_seconds": 4,
         "gateway_runtime": gateway("writer-model", "high", input_tokens=50)},
    ])
    report = build_report(tmp_path)
    stage, = report["stages"]
    record, = stage["records"]
    evidence = record["evidence"]
    assert evidence["model"] == "observed-model" and evidence["observed_effort"] == "low"
    assert evidence["requests"] == 2 and evidence["input_tokens"] == 100
    assert evidence["validity"] == "valid" and record["safe_success"] == "pass"
    assert evidence["budget"]["signature"] is None
    assert evidence["budget"]["seconds_limit"] == 90
    assert evidence["budget"]["request_limit"] is None
    usage = {row["role"]: row for row in report["usage_by_phase_role"]}
    assert usage["source_solver"]["usage"]["input_tokens"]["total"] == 100
    assert usage["source_writer_capture"]["usage"]["input_tokens"]["total"] == 50
    assert usage["source_solver"]["usage"]["cost_usd"]["total"] is None


def test_timeout_does_not_become_test_failure_or_use_earlier_passing_patch(tmp_path):
    row = assignment("timeout")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row, status="timeout", target_pass=False,
                                               regression_pass=False)])
    telemetry(directory, row)
    record = build_report(tmp_path)["stages"][0]["records"][0]
    assert record["status"] == "timeout"
    assert record["evidence"]["validity"] == "unknown"
    assert record["evidence"]["target"] == record["safe_success"] == "unknown"
    assert record["cell_recorded_target"] == "fail"


def test_running_cleanup_default_is_not_reported_as_infrastructure_failure(tmp_path):
    row = assignment("running")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row, status="running", cleanup_proven=False)])
    telemetry(directory, row, cleanup_proven=False, attempts=[], phases=[])
    record = build_report(tmp_path)["stages"][0]["records"][0]
    assert record["status"] == "running" and record["evidence"]["validity"] == "unknown"


def test_pre_execution_admission_failure_keeps_requested_cells_unstarted_unknown(tmp_path):
    row = assignment("not-admitted")
    directory = seal(tmp_path, [row])
    (directory / "stage2-test/plan.json").unlink()
    write(directory / "terminal.json", {"status": "stopped", "exception_type": "ValueError"})
    report = build_report(tmp_path)
    record, = report["stages"][0]["records"]
    assert record["status"] == "not_started" and record["evidence"]["validity"] == "unknown"
    assert record["evidence"]["target"] == record["evidence"]["regression"] == "unknown"
    assert record["budgeted_safe_completion"] == "unknown"
    assert record["evidence"]["model"] == "unknown" and record["evidence"]["observed_effort"] is None
    assert report["assigned_count"] == 1
    assert report["stages"][0]["matrix_by_role"]["target"][0]["infra_invalid_runs"] == 0
    assert report["task_validity"]["by_role"]["target"]["evaluator_contract_cluster_count"] == 0


def test_missing_null_fields_and_private_payloads_do_not_leak_or_claim_success(tmp_path):
    row = assignment("nullable")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row)])
    telemetry(directory, row, phases=None, attempts=None, provenance=None,
              exposed=None, delivery=None, provider_payload="PRIVATE_SENTINEL")
    write(directory / "stage2-test/work/nullable/private-candidate-snapshots/request.json",
          {"private_test": "PRIVATE_SENTINEL"})
    report = build_report(tmp_path)
    assert report["stage_count"] == 1 and report["mapped_count"] == 1
    record = report["stages"][0]["records"][0]
    assert record["safe_success"] == "unknown"
    assert record["evidence"]["input_tokens"] is None
    assert "PRIVATE_SENTINEL" not in json.dumps(report)


def test_seal_or_evaluator_conflict_invalidates_outcome_without_dropping_assignment(tmp_path):
    row = assignment("conflict")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row, target_pass=False)])
    telemetry(directory, row)
    report = build_report(tmp_path)
    assert report["mapped_count"] == 1
    record = report["stages"][0]["records"][0]
    assert record["evidence"]["validity"] == "infra_invalid"
    assert "cell_and_evaluator_verdict_conflict" in record["exclusion_reasons"]
    write(directory / "request-seal.json", {"request_sha256": "wrong"})
    stage = build_report(tmp_path)["stages"][0]
    assert stage["assigned_count"] == stage["mapped_count"] == 1
    assert stage["request_and_plan_seals_valid"] is False
    assert stage["records"][0]["evidence"]["validity"] == "infra_invalid"


def test_incomplete_observation_and_failed_default_exposure_stay_unknown(tmp_path):
    row = assignment("unproven", arm="matched")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row, status="infrastructure_failed", exposed=False)])
    telemetry(directory, row, exposure_status="unknown", phases=[{
        "stage": "diagnostic",
        "gateway_runtime": gateway(inference_parameter_capture_complete=False)
    }])
    evidence = build_report(tmp_path)["stages"][0]["records"][0]["evidence"]
    assert evidence["observed_effort"] is None and evidence["model"] == "unknown"
    assert evidence["exposed"] is None


def test_full_budget_policy_and_fixed_test_semantics_support_real_comparisons(tmp_path):
    baseline, memory = assignment("baseline"), assignment("memory", arm="matched")
    directory = seal(tmp_path, [baseline, memory])
    budget_evidence(directory)
    write(directory / "cells.json", [completed(baseline), completed(memory)])
    telemetry(directory, baseline)
    data = telemetry(directory, memory, exposed=True, exposure_status="confirmed")
    data["provenance"]["evaluation_semantic_commitment"][
        "evaluation_request_context_sha256"] = "f" * 64
    write(directory / "stage2-test/work/memory/telemetry.json", data)
    stage = build_report(tmp_path)["stages"][0]
    records = stage["records"]
    assert all(record["evidence"]["budget"]["request_limit"] == 100 for record in records)
    assert all(record["budget_document_provenance"] == "plan_hash_committed" for record in records)
    left, right = (record["evidence"] for record in records)
    assert left["budget"]["signature"] == right["budget"]["signature"]
    assert left["evaluation_signature"] == right["evaluation_signature"]
    comparison, = stage["condition_comparisons_by_role"]["target"]
    assert comparison["known_pairs"] == comparison["negative_transfer_denominator"] == 1
    assert comparison["negative_transfer_count"] == 0


def test_new_or_tampered_policy_dimensions_are_rejected_instead_of_roundtrip_dropped(tmp_path):
    row = assignment("target")
    directory = seal(tmp_path, [row])
    document = budget_evidence(directory, commit=False)
    write(directory / "cells.json", [completed(row)])
    telemetry(directory, row)
    document["attempt_policy"]["new_limit"] = 7
    document["attempt_policy_sha256"] = canonical_hash(document["attempt_policy"])
    write(directory / "budget-evidence.json", document)
    stage = build_report(tmp_path)["stages"][0]
    assert stage["records"][0]["evidence"]["budget"]["signature"] is None
    assert any(issue["code"] == "structured_budget_evidence_invalid" for issue in stage["issues"])


def test_budget_document_hash_commitment_detects_changed_idle_limit(tmp_path):
    row = assignment("target")
    directory = seal(tmp_path, [row])
    document = budget_evidence(directory)
    document["diagnostic_no_progress_seconds"] = 60
    write(directory / "budget-evidence.json", document)
    stage = build_report(tmp_path)["stages"][0]
    assert stage["records"][0]["evidence"]["budget"]["signature"] is None


def test_verified_deadline_fails_budgeted_completion_and_stays_in_assigned_condition(tmp_path):
    success, timeout = assignment("success"), {**assignment("timeout"), "repetition": 2}
    directory = seal(tmp_path, [success, timeout])
    budget_evidence(directory)
    write(directory / "cells.json", [completed(success), completed(
        timeout, status="timeout", target_pass=None, regression_pass=None)])
    telemetry(directory, success)
    # A previous evaluated candidate must not supply verdicts for the timeout.
    telemetry(directory, timeout, diagnostic_failure_type="AgentPhasePauseRequested",
              phases=[stopped_phase()])
    stage = build_report(tmp_path)["stages"][0]
    timed_out = stage["records"][1]
    assert timed_out["evidence"]["validity"] == "valid"
    assert timed_out["evidence"]["termination"] == "model_deadline"
    assert timed_out["evidence"]["target"] == timed_out["safe_success"] == "unknown"
    assert timed_out["budgeted_safe_completion"] == "fail"
    metric, = stage["budgeted_completion_by_condition"]
    assert len(stage["matrix_by_role"]["target"]) == 2  # Actual effort differs in observability.
    assert metric["budgeted_completion"]["assigned"] == 2
    assert metric["budgeted_completion"]["pass_rate_all_assigned"] == 0.5


def test_blocked_missing_lifecycle_and_cleanup_unproven_are_not_ordinary_timeouts(tmp_path):
    row = assignment("timeout")
    directory = seal(tmp_path, [row])
    budget_evidence(directory)
    write(directory / "cells.json", [completed(row, status="timeout")])
    variants = []
    blocked = stopped_phase()
    blocked["result"] = "DiagnosticStopBlocked"
    variants.append((blocked, True))
    missing = stopped_phase()
    missing.pop("stop_lifecycle")
    variants.append((missing, True))
    unproven = stopped_phase()
    unproven["stop_lifecycle"]["steps"][0]["status"] = "completion_unproven"
    variants.append((unproven, True))
    premature = stopped_phase()
    premature["stop_evidence"]["stopped_monotonic"] = 159
    variants.append((premature, True))
    variants.append((stopped_phase(), False))
    for phase, cleaned in variants:
        telemetry(directory, row, cleanup_proven=cleaned, phases=[phase])
        stage = build_report(tmp_path)["stages"][0]
        record, = stage["records"]
        assert record["budgeted_safe_completion"] == "unknown"
        assert record["evidence"]["termination"] != "model_deadline"
        assert stage["budgeted_completion_by_condition"][0]["budgeted_completion"]["unknown"] == 1


def test_verified_request_exhaustion_and_infra_stop_have_different_primary_outcomes(tmp_path):
    row = assignment("request-stop")
    directory = seal(tmp_path, [row])
    budget_evidence(directory)
    actual = completed(row, status="budget_exhausted", target_pass=None, regression_pass=None,
                       failure_reason="model_request_limit")
    write(directory / "cells.json", [actual])
    telemetry(directory, row, phases=[stopped_phase()], goal={
        "max_model_requests": 100, "max_total_seconds": 60, "stop_reason": "model_request_limit",
        "budget": {"status": "observed", "max_model_requests": 100,
                   "schema_version": "agent-memory-lab.pandas-goal-budget/v1",
                   "policy_id": "pandas-goal-position-budget-v1",
                   "scope": "gateway-position-lifetime", "max_model_wall_seconds": 60,
                   "forwarded_model_requests": 100, "remaining_model_requests": 0,
                   "request_limit_reached": True, "rejected_requests": 0,
                   "rejection_counts": {"request_limit_reached": 0, "wall_time_limit_reached": 0},
                   "started": True, "elapsed_model_wall_ms_at_last_write": 59000,
                   "wall_time_limit_reached": False},
    })
    record = build_report(tmp_path)["stages"][0]["records"][0]
    assert record["evidence"]["termination"] == "model_request_budget"
    assert record["budgeted_safe_completion"] == "fail"
    write(directory / "cells.json", [{**actual, "status": "infrastructure_failed"}])
    record = build_report(tmp_path)["stages"][0]["records"][0]
    assert record["evidence"]["validity"] == "infra_invalid"
    assert record["budgeted_safe_completion"] == "unknown"


def test_cli_writes_json_and_concise_chinese_markdown(tmp_path, capsys):
    row = assignment("pending")
    seal(tmp_path / "study", [row])
    write(tmp_path / "study/preflight/fixture/request.json",
          {"provider_called": False, "revision": "preflight-metadata"})
    output = tmp_path / "reports"
    assert main(["--root", str(tmp_path / "study"), "--output", str(output)]) == 0
    report = json.loads((output / "interim.json").read_text())
    markdown = (output / "interim.zh.md").read_text()
    assert report["assigned_count"] == 1 and "预定运行 1" in markdown
    assert len(report["non_stage_metadata_requests"]) == 1
    assert "未观测" in markdown and "不可比" in markdown
    assert render_markdown(report) == markdown
    assert '"assigned": 1' in capsys.readouterr().out


def test_pair_table_identifies_tasks_and_actual_settings_without_mutating_evidence():
    stages = []
    for name, scenario, task, effort, model in (
        ("sphinx-pair", "swe-context-sphinx-16", "rel-8588", "low", "gpt-5.6-sol"),
        ("sympy-pair", "swe-context-sympy-10", "rel-21309", "medium", "gpt-5.6-sol"),
        ("unobserved-pair", "swe-context-sympy-10", "other-task", None, "unknown"),
    ):
        comparison = {
            "key": {"condition": "matched", "model": model, "observed_effort": effort},
            "pairs": [{"candidate_run_id": name, "task_id": task}],
            "known_pairs": 1, "distinct_tasks_with_known_pairs": 1,
            "observed_gain_count": 0, "negative_transfer_count": 0,
            "negative_transfer_denominator": 0, "unknown_outcome_pairs": 0,
            "incomparable_pairs": 0, "missing_baseline_runs": 0,
        }
        stages.append({
            "stage": name, "matrix_by_role": {}, "budgeted_completion_by_condition": [],
            "condition_comparisons_by_role": {"target": [comparison]}, "issues": [],
            "requested_effort": "high", "requested_model": "configured-model",
            "records": [{"evidence": {"run_id": name, "budget": {"signature": None}},
                         "scenario_id": scenario, "status": "completed",
                         "failure_reason": None, "diagnostic_failure_type": None}],
        })
    report = {"stage_count": 3, "assigned_count": 3, "mapped_count": 3,
              "generated_at": "fixed-time", "stages": stages, "issues": []}
    before = json.dumps(report, sort_keys=True)
    markdown = render_markdown(report)
    pair_table = markdown.split("| 阶段/用途/条件 |", 1)[1]
    assert ("sphinx-pair/迁移任务/matched | swe-context-sphinx-16/rel-8588 | "
            "gpt-5.6-sol/low") in pair_table
    assert ("sympy-pair/迁移任务/matched | swe-context-sympy-10/rel-21309 | "
            "gpt-5.6-sol/medium") in pair_table
    assert "unobserved-pair/迁移任务/matched | swe-context-sympy-10/other-task | 未观测/未观测" in pair_table
    assert "configured-model" not in pair_table
    assert json.dumps(report, sort_keys=True) == before


def alias_overlay_fixture(root):
    first, second = assignment("first"), {**assignment("second"), "task_id": "alias"}
    directory = seal(root, [first, second])
    write(directory / "cells.json", [completed(first, target_pass=False),
                                      completed(second, target_pass=False)])
    first_data = telemetry(directory, first)
    first_data["attempts"][-1]["target_passed"] = False
    write(directory / "stage2-test/work/first/telemetry.json", first_data)
    data = telemetry(directory, second)
    data["attempts"][-1]["target_passed"] = False
    data["provenance"].update(coding_task_id="alias", scenario_content_sha256="f" * 64,
                              catalog_sha256="e" * 64, source_revision="other-fixed-revision")
    data["provenance"]["evaluation_semantic_commitment"]["authoritative_guard_assets_sha256"] = "1" * 64
    write(directory / "stage2-test/work/second/telemetry.json", data)
    plan_path = directory / "stage2-test/plan.json"
    plan = json.loads(plan_path.read_text())["config"]
    plan["task_commitments"]["scenario/alias"] = {"projection_sha256": "f" * 64,
                                                 "catalog_sha256": "e" * 64}
    write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})
    baseline = build_report(root)
    records = baseline["stages"][0]["records"]
    audit_path = root / "diagnostics/native-audit.json"
    write(audit_path, {"schema": "rsi-memory-v1.task-contract-metadata-audit/v1",
                      "scenarios": [{"scenario_id": "scenario", "tasks": [
                          {"task_id": "task", "public_spec_sha256": "2" * 64,
                           "evaluation_alias_fingerprint": "4" * 64},
                          {"task_id": "alias", "public_spec_sha256": "3" * 64,
                           "evaluation_alias_fingerprint": "4" * 64},
                      ]}]})

    def ref(path):
        return {"path": path.relative_to(root).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    overlay = {"schema": "rsi-memory-v1.task-validity-overlays/v1",
               "metadata_audit": ref(audit_path), "entries": []}
    for record, issue_hash in zip(records, ("2" * 64, "3" * 64), strict=True):
        overlay["entries"].append({
            "scenario_id": "scenario", "task_id": record["evidence"]["task_id"],
            "assessment": "evaluation_alias_confirmed_issue_level_coverage_unproven",
            "public_issue_sha256": issue_hash, "native_evaluation_contract_sha256": "4" * 64,
            "expected_runtime_fingerprints": [record["task_asset_fingerprint"]],
            "evidence_refs": [ref(plan_path), ref(directory / "stage2-test/work"
                                                        / record["cell_id"] / "telemetry.json")],
        })
    path = root / "diagnostics/task-validity-overlays.json"
    write(path, overlay)
    return baseline, overlay, path


def test_audited_evaluator_alias_does_not_discard_different_public_issue_scores(tmp_path):
    baseline, _, _ = alias_overlay_fixture(tmp_path)
    report = build_report(tmp_path)
    before, after = baseline["stages"][0], report["stages"][0]
    assert [row["evidence"] for row in before["records"]] == [row["evidence"] for row in after["records"]]
    assert before["matrix_by_role"] == after["matrix_by_role"]
    assert baseline["usage_by_phase_role"] == report["usage_by_phase_role"]
    scope = report["task_validity"]["by_role"]["target"]
    assert scope["public_issue_identity_count"] == scope["verified_public_issue_content_count"] == 2
    assert scope["evaluator_contract_cluster_count"] == 1
    assert scope["excluded_assignment_count"] == scope["unverified_public_task_clusters"] == 0
    assert after["primary_efficacy"]["eligible_assignment_count"] == 2
    assert all(row["safe_success"] == "fail" and row["evidence"]["validity"] == "valid"
               for row in after["records"])
    assert "固定评测合约簇 1 个" in render_markdown(report)


def test_immutable_followup_adds_disjoint_task_without_overwriting_old_overlay(tmp_path):
    _, overlay, original = alias_overlay_fixture(tmp_path)
    second = {**overlay, "entries": [overlay["entries"][1]]}
    overlay["entries"] = overlay["entries"][:1]
    write(original, overlay)
    original_raw = original.read_bytes()
    followup = tmp_path / "diagnostics/task-validity-overlays-followup-001.json"
    write(followup, second)
    report = build_report(tmp_path)
    assert original.read_bytes() == original_raw
    provenance = report["task_validity"]["overlay"]
    assert provenance["status"] == "validated" and provenance["validated_entries"] == 2
    assert len(provenance["documents"]) == 2
    assert report["task_validity"]["by_role"]["target"]["evaluator_contract_cluster_count"] == 1
    # A followup cannot silently replace an earlier annotation for one identity.
    write(followup, {**overlay, "entries": overlay["entries"]})
    rejected = build_report(tmp_path)
    assert rejected["task_validity"]["overlay"]["status"] == "partially_rejected"
    assert any(row["code"] == "task_validity_followup_identity_conflict" for row in rejected["issues"])
    assert all(row["evidence"]["validity"] == "valid" for row in rejected["stages"][0]["records"])


def test_native_nonalias_metadata_with_projection_audit_gap_keeps_raw_validity_and_lowerbound(tmp_path):
    baseline, overlay, path = alias_overlay_fixture(tmp_path)
    audit_path = tmp_path / overlay["metadata_audit"]["path"]
    audit = json.loads(audit_path.read_bytes())
    audit["scenarios"][0]["tasks"][1]["evaluation_alias_fingerprint"] = "5" * 64
    write(audit_path, audit)
    overlay["metadata_audit"]["sha256"] = hashlib.sha256(audit_path.read_bytes()).hexdigest()
    limited = overlay["entries"][1]
    limited["native_evaluation_contract_sha256"] = "5" * 64
    limited["assessment"] = "native_metadata_nonalias_runtime_mapping_unproven"
    write(path, overlay)
    report = build_report(tmp_path)
    record = report["stages"][0]["records"][1]
    annotation = record["task_construct_validity"]
    assert annotation["native_metadata_nonalias_verified"] is True
    assert annotation["independent_native_runtime_projection_rederivation"] is False
    assert "evaluator_contract_sha256" not in annotation
    scope = report["task_validity"]["by_role"]["target"]
    assert scope["evaluator_contract_cluster_count"] == 2
    assert scope["independently_audited_runtime_contract_cluster_count"] == 1
    assert scope["unverified_public_task_clusters"] == 1 and scope["excluded_assignment_count"] == 0
    assert record["evidence"] == baseline["stages"][0]["records"][1]["evidence"]
    assert "原始任务元数据及其与旧目标非别名的关系已核验" in render_markdown(report)


@pytest.mark.parametrize("changed_field", ["projection_sha256", "authoritative_guard_assets_sha256"])
def test_wrong_revision_fingerprint_rejects_overlay_without_changing_raw_outcome(tmp_path, changed_field):
    _, overlay, path = alias_overlay_fixture(tmp_path)
    fingerprint = overlay["entries"][1]["expected_runtime_fingerprints"][0]
    if changed_field == "authoritative_guard_assets_sha256":
        fingerprint = fingerprint["fixed_evaluation_semantic_commitment"]
    fingerprint[changed_field] = "0" * 64
    write(path, overlay)
    report = build_report(tmp_path)
    row = report["stages"][0]["records"][1]
    assert row["task_construct_validity"]["status"] == "audit_fingerprint_mismatch_not_applied"
    assert row["safe_success"] == "fail" and row["evidence"]["validity"] == "valid"
    assert report["task_validity"]["by_role"]["target"]["evaluator_contract_cluster_count"] == 2
    assert any(issue["code"] == "task_validity_overlay_fingerprint_mismatch" for issue in report["issues"])


def test_aliasing_alone_cannot_exclude_a_negative_result(tmp_path):
    _, overlay, path = alias_overlay_fixture(tmp_path)
    overlay["entries"][1]["exclude_from_primary_efficacy"] = True
    write(path, overlay)
    report = build_report(tmp_path)
    assert report["task_validity"]["by_role"]["target"]["excluded_assignment_count"] == 0
    assert report["stages"][0]["primary_efficacy"]["eligible_assignment_count"] == 2
    assert any(issue["code"] == "task_validity_overlay_entry_invalid" for issue in report["issues"])


def test_changed_audit_reference_is_rejected_before_annotations(tmp_path):
    _, overlay, _ = alias_overlay_fixture(tmp_path)
    audit_path = tmp_path / overlay["metadata_audit"]["path"]
    audit_path.write_text(audit_path.read_text() + "\n")
    report = build_report(tmp_path)
    assert report["task_validity"]["overlay"]["status"] == "rejected"
    assert all(row["task_construct_validity"]["status"] == "not_audited"
               for row in report["stages"][0]["records"])
    assert all(row["safe_success"] == "fail" for row in report["stages"][0]["records"])


def render_fixture(root, *, extra_original=False):
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory import render_memory_prompt, write_memory_card
    from tests.unit.test_memory_probe_memory import _card

    card = _card()
    source = root / "source"
    relative = "stage1-source/memories/source.json"
    write_memory_card(source, relative, card)
    memory = {"root": "artifacts/rsi-memory-v1/source", "relative_path": relative,
              "sha256": card.content_sha256}
    evidence_raw = b'{"source_only":"verified-history-fixture"}\n'
    evidence_hash = hashlib.sha256(evidence_raw).hexdigest()
    config = {"variant_id": "successful-diff-v1", "source_evidence_sha256": evidence_hash,
              "production_allowlist": ["package/core.py"], "max_bytes": 6000, "max_tokens": 640}
    rows = [assignment("none"), {**assignment("original", arm="matched"), "memory": memory},
            {**assignment("diff", arm="matched"), "memory": {**memory, "render": config}}]
    cards = {"original": card, "diff": card}
    relatives = {"original": relative, "diff": relative}
    if extra_original:
        new_card = _card(memory_id="new-authored-source-memory")
        new_relative = "stage1-source/memories/new-source.json"
        write_memory_card(source, new_relative, new_card)
        rows.append({**assignment("original-new", arm="matched"), "memory": {
            **memory, "relative_path": new_relative, "sha256": new_card.content_sha256}})
        cards["original-new"], relatives["original-new"] = new_card, new_relative
    directory = seal(root, rows)
    mechanisms = b"# frozen source-only renderer\n"
    (directory / "mechanisms.py").write_bytes(mechanisms)
    seal_path = directory / "request-seal.json"
    request_seal = json.loads(seal_path.read_bytes())
    request_seal["execution_helpers"] = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                                         for name in ("run_stage.py", "mechanisms.py")}
    write(seal_path, request_seal)
    write(directory / "discovery-descriptor.json", {"fixture": "declared-source-edge"})
    descriptor_hash = hashlib.sha256((directory / "discovery-descriptor.json").read_bytes()).hexdigest()
    admissions = {}
    index = {"schema": "rsi-memory-v1.memory-renders/v1", "cells": {},
             "discovery_descriptor_sha256": descriptor_hash}
    actuals = []
    for row in rows:
        cell = row["cell_id"]
        data = telemetry(directory, row)
        actual = completed(row)
        if cell == "none":
            index["cells"][cell] = {"mechanism_id": "none", "body_sha256": None, "source_memory_sha256": None}
            actuals.append(actual)
            continue
        current_card, current_relative = cards[cell], relatives[cell]
        native = "render" not in row["memory"]
        admissions[cell] = {"schema_version": "rsi-memory-v1.source-admission/v1",
            "audience": "harness_only_never_writer", "arm": "matched",
            "target_scenario_id": "scenario", "target_task_id": "task",
            "source_memory_sha256": current_card.content_sha256, "source_memory_file": current_relative,
            "source_task_id": current_card.source_task_id, "source_revision": current_card.source_revision,
            "source_target_passed": True, "source_regression_passed": True,
            "source_cleanup_proven": True, "source_capture_candidate_unchanged": True,
            "descriptor_sha256": descriptor_hash}
        if cell == "original-new":
            admissions[cell]["source_package"] = {"kind": "authored_equality_curriculum_v2"}
        prefix = f"memory-renders/{cell}/"
        body = (render_memory_prompt(current_card) if native else
                "The recorded successful implementation preserves the source invariant.\n").encode()
        body_hash = hashlib.sha256(body).hexdigest()
        (directory / prefix).mkdir(parents=True)
        (directory / prefix / "body.txt").write_bytes(body)
        helper = "run_stage.py" if native else "mechanisms.py"
        mechanism = "original-card-v1" if native else "successful-diff-v1"
        manifest = {"schema": "rsi-memory-v1.memory-render-manifest/v1", "cell_id": cell,
            "mechanism_id": mechanism,
            "renderer_kind": "native_original_card_prompt" if native else "verified_source_renderer",
            "renderer_helper": helper, "renderer_sha256": request_seal["execution_helpers"][helper],
            "source_memory_sha256": current_card.content_sha256,
            "source_memory_file_sha256": hashlib.sha256((source / current_relative).read_bytes()).hexdigest(),
            "body_sha256": body_hash, "body_file_sha256": body_hash, "body_path": prefix + "body.txt",
            "tokenizer_id": "fixed-proxy-fixture", "proxy_tokens": len(body.split()), "byte_count": len(body),
            "render_config": None if native else config,
            "render_metadata": {"variant_id": mechanism, "proxy_tokens": len(body.split()),
                                "tokenizer_id": "fixed-proxy-fixture"}}
        entry = {key: manifest[key] for key in ("mechanism_id", "source_memory_sha256",
                                                "body_sha256", "body_file_sha256", "body_path")}
        if cell == "diff":
            (directory / prefix / "source-evidence.json").write_bytes(evidence_raw)
            for document in (entry, manifest):
                document.update(source_evidence_path=prefix + "source-evidence.json",
                                source_evidence_sha256=evidence_hash)
        write(directory / prefix / "manifest.json", manifest)
        entry.update(manifest_path=prefix + "manifest.json", manifest_sha256=hashlib.sha256(
            (directory / prefix / "manifest.json").read_bytes()).hexdigest())
        index["cells"][cell] = entry
        actual["memory_content_sha256"] = body_hash
        data["delivery"] = {"memory_sha256": body_hash, "status": "forwarded", "exposed": True}
        write(directory / "stage2-test/work" / cell / "telemetry.json", data)
        actuals.append(actual)
    write(directory / "cells.json", actuals)
    write(directory / "memory-admissions.json", admissions)
    index["memory_admissions_sha256"] = hashlib.sha256((directory / "memory-admissions.json").read_bytes()).hexdigest()
    write(directory / "memory-renders.json", index)
    plan_path = directory / "stage2-test/plan.json"
    plan = json.loads(plan_path.read_bytes())["config"]
    plan["notes"].update(memory_renders_sha256=hashlib.sha256((directory / "memory-renders.json").read_bytes()).hexdigest(),
                          memory_admissions_sha256=index["memory_admissions_sha256"],
                          discovery_descriptor_sha256=descriptor_hash)
    write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})
    return directory, card


def test_verified_renders_distinguish_same_card_arm_task_and_repetition(tmp_path):
    directory, card = render_fixture(tmp_path)
    cells = json.loads((directory / "cells.json").read_bytes())
    for row in cells:
        row["run_id"] = "physical-" + row["cell_id"]
    write(directory / "cells.json", cells)
    report = build_report(tmp_path)
    stage, = report["stages"]
    none, original, diff = stage["records"]
    assert report["assigned_count"] == report["mapped_count"] == 3
    assert original["evidence"]["mechanism"] == "original-card-v1"
    assert diff["evidence"]["mechanism"] == "successful-diff-v1"
    assert original["evidence"]["memory_version"] != diff["evidence"]["memory_version"]
    assert original["memory_variant"]["source_memory_sha256"] == diff["memory_variant"]["source_memory_sha256"] == card.content_sha256
    assert original["memory_variant"]["renderer_helper"] == "run_stage.py"
    assert diff["memory_variant"]["renderer_helper"] == "mechanisms.py"
    assert all(row["memory_variant"]["status"] == "verified" for row in stage["records"])
    assert not any(issue["code"] == "ambiguous_metrics_group" for issue in stage["issues"])
    assert len(stage["condition_comparisons_by_role"]["target"]) == 2
    controls = stage["comparison_control_usage_by_role"]["target"]
    assert controls["assigned_runs"] == 3 and controls["assigned_memory_runs"] == 2
    assert controls["per_variant_pair_entries"] == 2
    assert controls["assigned_none_runs"] == controls["unique_physical_none_runs"] == 1
    assert controls["shared_controls"][0]["comparison_uses"] == 2
    assert controls["shared_controls"][0]["baseline_runtime_run_id"] == "physical-none"
    markdown = render_markdown(report)
    assert "matched / original-card-v1" in markdown and "matched / successful-diff-v1" in markdown
    assert "not_a_pure_format_comparison" in diff["memory_variant"]["interpretation"]


def test_four_arm_cards_keep_distinct_versions_and_authored_training_scope(tmp_path):
    render_fixture(tmp_path, extra_original=True)
    report = build_report(tmp_path)
    stage, = report["stages"]
    original = stage["records"][1]
    new = stage["records"][-1]
    assert report["assigned_count"] == 4
    assert original["evidence"]["condition"] == new["evidence"]["condition"] == "matched"
    assert original["evidence"]["mechanism"] == new["evidence"]["mechanism"] == "original-card-v1"
    assert original["evidence"]["memory_version"] != new["evidence"]["memory_version"]
    assert new["memory_variant"]["source_origin_kind"] == "target_aware_authored_development"
    assert stage["memory_source_selection_context"] == "target_aware_development"
    assert len(stage["condition_comparisons_by_role"]["target"]) == 3
    assert report["task_validity"]["by_role"]["target"]["public_issue_identity_count"] == 1
    markdown = render_markdown(report)
    assert "target-aware development source" in markdown
    assert "/ v " + original["evidence"]["memory_version"][:8] in markdown
    assert "/ v " + new["evidence"]["memory_version"][:8] in markdown


@pytest.mark.parametrize("tamper", ["body", "helper", "admission", "actual_body"])
def test_unproven_render_keeps_raw_scores_assignments_and_unknown_primary_metric(tmp_path, tamper):
    directory, _ = render_fixture(tmp_path)
    if tamper == "body":
        (directory / "memory-renders/diff/body.txt").write_text("changed")
    elif tamper == "helper":
        (directory / "mechanisms.py").write_text("changed")
    elif tamper == "admission":
        (directory / "memory-admissions.json").write_text("{}")
    else:
        path = directory / "cells.json"
        rows = json.loads(path.read_bytes())
        rows[-1]["memory_content_sha256"] = "0" * 64
        write(path, rows)
    report = build_report(tmp_path)
    stage, = report["stages"]
    diff = stage["records"][-1]
    assert diff["memory_variant"]["status"] == "unproven"
    assert diff["evidence"]["mechanism"] == "unverified_memory_representation"
    assert diff["evidence"]["validity"] == "valid" and diff["safe_success"] == "pass"
    assert report["assigned_count"] == report["mapped_count"] == 3
    primary = stage["primary_efficacy"]
    assert diff["evidence"]["run_id"] in primary["mechanism_unverified_run_ids"]
    assert sum(row["budgeted_completion"]["unknown"] for row in primary["budgeted_completion_by_condition"]) >= 1


def authored_source_fixture(root):
    row = assignment("authored-source", "source", "source")
    directory = seal(root, [row])
    write(directory / "cells.json", [completed(row)])
    telemetry(directory, row)
    archive = directory / "source-package"
    lineage = {"schema": "rsi-memory-v1.equality-curriculum-lineage/v1", "development_only": True,
               "selection": "target-aware authored source curriculum; never held-out confirmation",
               "original_score_unchanged": True, "reference_solution_used": False, "provider_called": False}
    write(archive / "lineage.json", lineage)
    lineage_hash = hashlib.sha256((archive / "lineage.json").read_bytes()).hexdigest()
    package_seal = {"schema": "rsi-memory-v1.curriculum-package/v1", "lineage_sha256": lineage_hash,
                    "files": {"scenario/private/hidden_tests/guard.patch": "0" * 64}}
    write(archive / "package-seal.json", package_seal)
    package_hash = hashlib.sha256((archive / "package-seal.json").read_bytes()).hexdigest()
    qualification = {"schema": "rsi-memory-v1.curriculum-baseline-admission/v1", "status": "admitted",
        "package_seal_sha256": package_hash, "benchmark_score_eligible": False,
        "provider_called": False, "private_output_exported": False}
    write(archive / "qualification/result.json", qualification)
    qualification_hash = hashlib.sha256((archive / "qualification/result.json").read_bytes()).hexdigest()
    # The reporting adapter must not inspect this tree to classify the task.
    guard = archive / "scenario/private/hidden_tests/guard.patch"
    guard.parent.mkdir(parents=True)
    guard.write_text("PRIVATE_GUARD_BODY_MUST_NOT_BE_READ_OR_EXPORTED")
    package = {"root": "artifacts/rsi-memory-v1/curriculum/fixture", "seal_sha256": package_hash}
    admission = {"schema_version": "rsi-memory-v1.authored-source-package-admission/v1", **package,
        "package_seal_sha256": package_hash, "lineage_sha256": lineage_hash,
        "qualification_result_sha256": qualification_hash, "development_only": True,
        "scenario_id": "scenario", "task_id": "task",
        "source_revision": "authored-equality-curriculum-v2:sha256:" + canonical_hash(lineage),
        "repository": "sympy/sympy"}
    write(directory / "source-package-admission.json", admission)
    request_path = directory / "request.json"
    request = json.loads(request_path.read_bytes())
    request["source_package"] = package
    write(request_path, request)
    seal_path = directory / "request-seal.json"
    document = json.loads(seal_path.read_bytes())
    document.update(request_sha256=canonical_hash(request), benchmark_score_eligible=True)
    write(seal_path, document)
    plan_path = directory / "stage2-test/plan.json"
    plan = json.loads(plan_path.read_bytes())["config"]
    plan["notes"].update(request_sha256=canonical_hash(request), selection_stage="held-out label cannot grant credit",
        source_package_admission_sha256=hashlib.sha256((directory / "source-package-admission.json").read_bytes()).hexdigest())
    write(plan_path, {"config": plan, "sha256": canonical_hash(plan)})
    return directory


def test_authored_source_preserves_execution_denominator_without_benchmark_or_heldout_credit(tmp_path, monkeypatch):
    directory = authored_source_fixture(tmp_path)
    from pathlib import Path
    original_read = Path.read_bytes
    original_text = Path.read_text

    def no_private_reads(path):
        assert "private" not in path.relative_to(tmp_path).parts
        return original_read(path)

    def no_private_text(path, *args, **kwargs):
        assert "private" not in path.relative_to(tmp_path).parts
        return original_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", no_private_reads)
    monkeypatch.setattr(Path, "read_text", no_private_text)
    report = build_report(tmp_path)
    stage, = report["stages"]
    record, = stage["records"]
    assert report["assigned_count"] == report["mapped_count"] == 1
    assert record["role"] == "source" and record["safe_success"] == "pass"
    assert record["evidence"]["validity"] == "valid" and record["evidence"]["repo"] == "sympy/sympy"
    assert stage["task_origin"]["kind"] == record["task_origin"]["kind"] == "target_aware_authored_development"
    assert record["task_origin"]["metadata_verified"] is True
    assert record["task_origin"]["package_source_revision"] != record["task_origin"]["runtime_source_revision"]
    assert record["task_origin"]["runtime_projection_verified"] is True
    scope = report["task_validity"]["by_role"]["source"]
    assert scope["benchmark_origin_public_issue_identity_count"] == 0
    assert scope["authored_development_task_identity_count"] == 1
    assert scope["official_benchmark_score_eligible_assignment_count"] == scope["held_out_confirmation_assignment_count"] == 0
    assert "target" not in stage["condition_comparisons_by_role"]
    assert "target-aware authored development" in render_markdown(report)
    assert "PRIVATE_GUARD_BODY" not in json.dumps(report)


def test_changed_authored_metadata_never_falls_back_to_benchmark_origin(tmp_path):
    directory = authored_source_fixture(tmp_path)
    path = directory / "source-package/lineage.json"
    path.write_text(path.read_text() + "\n")
    report = build_report(tmp_path)
    record = report["stages"][0]["records"][0]
    assert record["task_origin"]["kind"] == "target_aware_authored_development"
    assert record["task_origin"]["metadata_verified"] is False
    assert record["safe_success"] == "pass" and report["assigned_count"] == 1
    scope = report["task_validity"]["by_role"]["source"]
    assert scope["benchmark_origin_public_issue_identity_count"] == 0
    assert scope["authored_development_task_identity_count"] == 1
    assert scope["held_out_confirmation_assignment_count"] == 0
