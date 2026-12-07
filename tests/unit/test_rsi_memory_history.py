"""Historical scoring and runtime evidence retain their separate denominators."""

import hashlib
import json

from tools.rsi_memory_study.history import build_history, render_markdown


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def run(root, directory, *, condition="none", status="completed", observed=True,
        regression=True, quota=False):
    path = root / directory
    run_id = directory.replace("/", "-")
    body = "MEMORY_PROSE_SENTINEL" if condition != "none" else None
    write(path / "plan.json", {"task": "describe", "projection_sha256": "a" * 64,
          "plan": {"reader_effort": "high"}, "memory_body": body,
          "memory_body_sha256": hashlib.sha256(body.encode()).hexdigest() if body else None})
    write(path / "result.json", {"run_id": run_id, "task": "describe", "status": status,
          "cleanup_proven": True, "goal": {"max_total_seconds": 1800, "max_model_requests": 300,
          "max_outer_turns": 1, "budget": {"forwarded_model_requests": 10}}})
    gateway = {"status": "observed", "resolved_model_id": "observed-model",
               "parameters": {"reasoning_effort": "low"}, "inference_request_count": 10,
               "inference_parameter_capture_complete": True
               } if observed else {"status": "unavailable"}
    final = {"evaluation_id": "evaluation", "candidate_snapshot_sha256": "b" * 64,
             "evaluated_snapshot_sha256": "b" * 64, "infrastructure_failure": False,
             "target_passed": False, "regression_passed": regression}
    write(path / "work/telemetry.json", {
        "provenance": {"requested_model_id": "configured-model", "coding_task_id": "describe",
                       "source_or_reader_effort": "high", "scenario_content_sha256": "a" * 64},
        "phases": [{"stage": "diagnostic", "gateway_runtime": gateway}],
        "attempts": [final] if status == "completed" else [],
        "provider_payload": "PRIVATE_PAYLOAD_SENTINEL",
    })
    score = {"mode": "formal_candidate" if status == "completed" else "predeclared_cutoff_patch",
             "target_pass": False, "regression_pass": regression, "total_budget_respected": True}
    if status != "completed":
        score["cutoff_evaluation"] = {
            "partition_statuses": {
                "target": "fail", "regression": "pass" if regression else "fail"},
            "target_passed": False, "regression_passed": regression,
            "infrastructure_failure_reason": None,
            **dict.fromkeys(("guard_assets_verified", "evaluator_containers_removed",
                             "evaluator_quiescent", "snapshot_unchanged", "network_none"), True),
        }
    write(path / "code-at-stop.json", score)
    return {"directory": directory, "run_id": run_id, "condition": condition,
            "repetition": 1, "target_pass": False, "regression_pass": regression,
            "total_seconds": 100, "requests": 10,
            "provider_quota_interrupted": quota, "transport_interrupted": quota,
            "memory_exposure": "unknown" if status != "completed" else
                               "not_assigned" if condition == "none" else "confirmed"}


def summary(root, rows):
    prefix = root / "artifacts/pandas-accumulation-v5"
    write(prefix / "analysis-summary.json", {"rows": rows, "unique_executions": len(rows),
          "independent_target_tasks": 1})
    write(prefix / "plan.json", {"solver_effort": "high"})
    write(prefix / "context-aliases.json", {"maintained": "append"})


def test_cutoff_patch_and_quota_invalid_pipeline_are_independent_and_effort_not_guessed(tmp_path):
    row = run(tmp_path, "artifacts/pandas-accumulation-v5/runs/r1-append",
              condition="append", status="infrastructure_failed", observed=False, quota=True)
    summary(tmp_path, [row])
    report = build_history(tmp_path)
    record, = report["records"]
    assert record["actual_model"] is None and record["actual_effort"] is None
    assert record["configured_effort"] == "high"
    assert record["evidence"]["validity"] == "infra_invalid"
    assert record["evidence"]["target"] == "unknown"
    assert record["verified_patch"]["evaluable"] is True
    assert record["verified_patch"]["target"] == "fail"
    condition, = report["conditions"]
    assert condition["provider_quota_interruptions"] == 1
    assert condition["interpretation"] == "infrastructure_interrupted_not_a_clean_memory_test"
    assert "PRIVATE_PAYLOAD_SENTINEL" not in json.dumps(report)
    assert "MEMORY_PROSE_SENTINEL" not in json.dumps(report)


def test_aliases_count_one_execution_and_file_hashes_identify_exact_evidence(tmp_path):
    row = run(tmp_path, "artifacts/pandas-accumulation-v5/runs/r1-append", condition="append")
    summary(tmp_path, [row, {**row, "condition": "maintained"}])
    report = build_history(tmp_path)
    assert report["imported_unique_executions"] == report["independent_pandas_target_tasks"] == 1
    assert report["datasets"][0]["aliases_not_extra_executions"] == {"maintained": "append"}
    assert any(issue["code"] == "duplicate_or_aliased_execution_not_recounted"
               for issue in report["issues"])
    for ref in report["source_artifacts"]:
        assert ref["sha256"] == hashlib.sha256((tmp_path / ref["path"]).read_bytes()).hexdigest()


def test_recovery_date_cohort_is_not_pooled_with_shared_controls(tmp_path):
    control = run(tmp_path, "artifacts/pandas-accumulation-v3/runs/r1-none")
    recovery = run(tmp_path, "artifacts/pandas-accumulation-v5-recovery-20261009/runs/r1-append",
                   condition="append_recovery")
    summary(tmp_path, [control, recovery])
    report = build_history(tmp_path)
    assert report["imported_unique_executions"] == 2
    assert report["independent_pandas_target_tasks"] == 1
    assert len(report["conditions"]) == 2 and len(report["pipeline_matrix"]) == 2
    assert "comparisons" not in report


def test_unproven_cutoff_scoring_remains_unknown_and_regression_is_visible(tmp_path):
    bad = run(tmp_path, "artifacts/pandas-accumulation-v5/runs/r1-append",
              condition="append", status="infrastructure_failed", observed=False)
    score_path = tmp_path / bad["directory"] / "code-at-stop.json"
    score = json.loads(score_path.read_bytes())
    score["cutoff_evaluation"]["guard_assets_verified"] = False
    write(score_path, score)
    regression = run(tmp_path, "artifacts/pandas-accumulation-v4/runs/r1-fixed",
                     condition="fixed", regression=False)
    summary(tmp_path, [bad, regression])
    report = build_history(tmp_path)
    by_condition = {row["condition"]: row for row in report["conditions"]}
    assert by_condition["append"]["patch_unknown"] == 1
    assert by_condition["fixed"]["patch_regressions"] == 1
    assert "观察到 1 次回归失败" in render_markdown(report)
