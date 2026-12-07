"""Hash-bound historical context, without pooling historical experiments.

Imports the final Pandas v5/v6 execution lists and checks their scorer/runtime
metadata. The old five-stage report remains an aggregate citation, rather than
newly imported raw trials. No providers, private tests, snapshots or tool traces
are opened, and no original experiment artifacts are changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.rsi_memory_metrics import RunEvidence, summarize_runs
from tools.rsi_memory_study.report import (
    _final_evaluation,
    _gateway_identity,
    _number,
    _object,
    _objects,
    _text,
    _verdict,
)

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "rsi-memory-v1.historical-context/v1"
_DATASETS = ("pandas-accumulation-v5", "pandas-accumulation-v6")
_RUN_ROOTS = {
    "pandas-accumulation-v3", "pandas-accumulation-v4", "pandas-accumulation-v5",
    "pandas-accumulation-v5-recovery-20261009", "pandas-accumulation-v6",
}


class ArtifactReader:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.refs: dict[str, dict] = {}
        self.issues: list[dict] = []

    def read(self, relative: str, *, required: bool = True):
        path = self.root / relative
        if (Path(relative).is_absolute() or ".." in Path(relative).parts or path.is_symlink()
                or not path.resolve().is_relative_to(self.root)):
            raise ValueError("historical artifact path escapes its workspace")
        if not path.is_file():
            if required:
                self.issues.append({"code": "artifact_missing", "path": relative})
            return None
        raw = path.read_bytes()
        self.refs[relative] = {"path": relative, "sha256": hashlib.sha256(raw).hexdigest(),
                               "bytes": len(raw)}
        try:
            return json.loads(raw)
        except ValueError:
            self.issues.append({"code": "artifact_unreadable", "path": relative})
            return None


def _run_directory(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("summary row has no run directory")
    parts = Path(value).parts
    if (len(parts) != 4 or parts[0] != "artifacts" or parts[1] not in _RUN_ROOTS
            or parts[2] != "runs" or "/" in parts[3] or ".." in parts):
        raise ValueError("summary names an unexpected historical run directory")
    return value


def _patch_evidence(score: dict, telemetry: dict) -> tuple[bool, list[str]]:
    reasons = []
    if score.get("total_budget_respected") is not True:
        reasons.append("scorer_budget_unproven")
    if not all(type(score.get(key)) is bool for key in ("target_pass", "regression_pass")):
        reasons.append("scorer_partition_unknown")
    if score.get("mode") == "formal_candidate":
        final, final_reasons = _final_evaluation(telemetry)
        reasons.extend(final_reasons)
        if any(score.get(key) != final.get(final_key) for key, final_key in (
            ("target_pass", "target_passed"), ("regression_pass", "regression_passed")
        )):
            reasons.append("scorer_final_candidate_conflict")
    elif score.get("mode") == "predeclared_cutoff_patch":
        evaluation = _object(score.get("cutoff_evaluation"))
        for key in ("guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent",
                    "snapshot_unchanged", "network_none"):
            if evaluation.get(key) is not True:
                reasons.append("cutoff_" + key + "_unproven")
        if not evaluation or evaluation.get("infrastructure_failure_reason") is not None:
            reasons.append("cutoff_evaluator_infrastructure_unproven")
        if any(score.get(key) != evaluation.get(final_key) for key, final_key in (
            ("target_pass", "target_passed"), ("regression_pass", "regression_passed")
        )):
            reasons.append("scorer_cutoff_evaluation_conflict")
        partitions = _object(evaluation.get("partition_statuses"))
        if any(partitions.get(partition) != _verdict(score.get(key))
               for partition, key in (
                   ("target", "target_pass"), ("regression", "regression_pass")
               )):
            reasons.append("cutoff_partition_conflict")
    else:
        reasons.append("scoring_mode_unknown")
    return not reasons, reasons


def _map_run(reader: ArtifactReader, row: dict, dataset: str, campaign_plan: dict) -> dict:
    directory = _run_directory(row.get("directory"))
    paths = {name: directory + "/" + filename for name, filename in (
        ("plan", "plan.json"), ("result", "result.json"),
        ("score", "code-at-stop.json"), ("telemetry", "work/telemetry.json"),
    )}
    docs = {name: _object(reader.read(path)) for name, path in paths.items()}
    plan, result, score, telemetry = (
        docs[name] for name in ("plan", "result", "score", "telemetry")
    )
    provenance = _object(telemetry.get("provenance"))
    gateways = [_object(phase.get("gateway_runtime")) for phase in _objects(telemetry.get("phases"))
                if phase.get("stage") == "diagnostic"]
    observed_model, observed_effort, observed = _gateway_identity(gateways)
    configured_model = (_text(provenance.get("requested_model_id"))
                        or _text(campaign_plan.get("model")))
    configured_effort = (_text(campaign_plan.get("cli_effort"))
                         or _text(_object(plan.get("plan")).get("reader_effort")))
    run_id = _text(result.get("run_id")) or _text(row.get("run_id")) or directory
    condition = _text(row.get("condition")) or "unknown"
    task = _text(plan.get("task")) or "unknown"
    identity_ok = (
        bool(_text(result.get("run_id"))) and row.get("run_id") == result["run_id"]
        and task != "unknown"
        and task == result.get("task") == provenance.get("coding_task_id")
        and plan.get("projection_sha256") == provenance.get("scenario_content_sha256")
        and bool(plan.get("projection_sha256"))
    )
    patch_valid, patch_issues = _patch_evidence(score, telemetry)
    if not identity_ok:
        patch_valid = False
        patch_issues.append("task_or_execution_identity_unproven")
    if any(row.get(key) != score.get(key) for key in ("target_pass", "regression_pass")):
        patch_valid = False
        patch_issues.append("final_summary_scorer_conflict")
    quota = row.get("provider_quota_interrupted") is True
    transport = row.get("transport_interrupted") is True
    status = _text(result.get("status")) or "unknown"
    final, final_issues = _final_evaluation(telemetry)
    validity = ("infra_invalid" if status == "infrastructure_failed" or quota or transport else
                "valid" if status == "completed" and identity_ok and not final_issues
                and result.get("cleanup_proven") is True else "unknown")
    memory_body = plan.get("memory_body")
    memory_hash = _text(plan.get("memory_body_sha256"))
    body_valid = (
        memory_body is None and memory_hash is None
        or isinstance(memory_body, str)
        and hashlib.sha256(memory_body.encode()).hexdigest() == memory_hash
    )
    if not body_valid:
        reader.issues.append({"code": "memory_input_hash_mismatch", "directory": directory})
        validity, patch_valid = "infra_invalid", False
    cohort = Path(directory).parts[1]
    goal = _object(result.get("goal"))
    budget = _object(goal.get("budget"))
    requests = _number(budget.get("forwarded_model_requests"), integer=True)
    if requests is not None and _number(row.get("requests"), integer=True) != requests:
        reader.issues.append({"code": "summary_request_count_conflict", "directory": directory})
    exposed = {"confirmed": True, "not_assigned": False}.get(row.get("memory_exposure"))
    evidence = RunEvidence(
        run_id=run_id, experiment_id=cohort, repo="pandas-dev/pandas", task_id=task,
        source_family="pandas-groupby-historical-implementations", model=observed_model,
        observed_effort=observed_effort, condition=condition, mechanism=condition,
        memory_version=memory_hash, repetition=row.get("repetition", 1),
        validity=validity,
        target=_verdict(final.get("target_passed")) if validity == "valid" else "unknown",
        regression=_verdict(final.get("regression_passed")) if validity == "valid" else "unknown",
        exposed=exposed, duration_seconds=_number(row.get("total_seconds")), requests=requests,
        artifact_refs=tuple(paths.values()),
    )
    return {
        "dataset": dataset, "cohort": cohort, "directory": directory,
        "configured_model": configured_model, "configured_effort": configured_effort,
        "actual_model": observed_model if observed_model != "unknown" else None,
        "actual_effort": observed_effort, **observed,
        "evidence": asdict(evidence), "pipeline_status": status,
        "pipeline_infrastructure_invalid": validity == "infra_invalid",
        "provider_quota_interrupted": quota, "transport_interrupted": transport,
        "verified_patch": {"evaluable": patch_valid, "mode": score.get("mode"),
                           "target": _verdict(score.get("target_pass"))
                           if patch_valid else "unknown",
                           "regression": _verdict(score.get("regression_pass"))
                           if patch_valid else "unknown",
                           "safe_success": _verdict(score.get("target_pass")
                                                    and score.get("regression_pass"))
                           if patch_valid else "unknown", "exclusions": patch_issues},
        "task_projection_sha256": plan.get("projection_sha256"),
        "memory_input_sha256": memory_hash, "memory_input_hash_verified": body_valid,
        "budget_observations": {
            "position_max_requests": _number(goal.get("max_model_requests"), integer=True),
            "position_max_seconds": _number(goal.get("max_total_seconds")),
            "max_outer_turns": _number(goal.get("max_outer_turns"), integer=True),
            "position_request_limit_reached": budget.get("request_limit_reached"),
            "complete_effective_budget_signature": None,
        },
        "source_refs": list(paths.values()),
    }


def _condition_summaries(records: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for record in records:
        evidence = record["evidence"]
        groups[(record["cohort"], evidence["condition"], record["configured_model"],
                record["configured_effort"])].append(record)
    result = []
    ordered = sorted(groups.items(), key=lambda item: str(item[0]))
    for (cohort, condition, model, effort), rows in ordered:
        known = [row for row in rows if row["verified_patch"]["evaluable"]]
        safe = sum(row["verified_patch"]["safe_success"] == "pass" for row in known)
        settings = Counter(
            f"{row['actual_model'] or 'unknown'}/{row['actual_effort'] or 'unknown'}"
            for row in rows
        )
        result.append({
            "cohort": cohort, "repo": "pandas-dev/pandas", "condition": condition,
            "configured_model": model, "configured_effort": effort,
            "observed_settings_counts": dict(settings), "assigned_executions": len(rows),
            "independent_target_tasks": len({identity for row in rows
                                               if (identity := _task_identity(row)) is not None}),
            "patch_evaluable": len(known), "patch_unknown": len(rows) - len(known),
            "safe_patch_successes": safe,
            "target_passes": sum(row["verified_patch"]["target"] == "pass" for row in known),
            "patch_regressions": sum(
                row["verified_patch"]["regression"] == "fail" for row in known),
            "pipeline_infra_invalid": sum(row["pipeline_infrastructure_invalid"] for row in rows),
            "provider_quota_interruptions": sum(row["provider_quota_interrupted"] for row in rows),
            "formal_candidates": sum(
                row["verified_patch"]["mode"] == "formal_candidate" for row in rows),
            "cutoff_patches": sum(
                row["verified_patch"]["mode"] == "predeclared_cutoff_patch" for row in rows),
            "interpretation": "infrastructure_interrupted_not_a_clean_memory_test"
                if any(row["provider_quota_interrupted"] for row in rows) else
                "no_success_observed_in_this_single_target_setting" if known and safe == 0 else
                "insufficient_evidence_for_memory_benefit",
            "run_ids": [row["evidence"]["run_id"] for row in rows],
        })
    return result


def _task_identity(record: dict) -> tuple[str, str] | None:
    task, projection = record["evidence"]["task_id"], record["task_projection_sha256"]
    if (task == "unknown" or not isinstance(projection, str) or len(projection) != 64
            or any(character not in "0123456789abcdef" for character in projection)):
        return None
    return task, projection


def _five_stage_citation(reader: ArtifactReader) -> dict | None:
    path = "artifacts/memory-probe-v2/reports/final-001/study-summary.json"
    report = _object(reader.read(path, required=False))
    if not report:
        return None
    citations = []
    for campaign in _objects(report.get("campaigns")):
        records = _objects(campaign.get("records"))
        groups = []
        for group in _objects(campaign.get("effectiveness")):
            matching = [row for row in records if all(row.get(key) == group.get(key)
                        for key in ("stage", "dataset", "arm"))
                        and bool(row.get("checkpoint")) == bool(group.get("checkpoint"))]
            settings = Counter(
                f"{usage.get('model') or 'unknown'}/{usage.get('effort') or 'unknown'}"
                for row in matching for usage in _objects(row.get("model_usage"))
                if usage.get("phase") == "diagnostic" and usage.get("gateway_status") == "observed"
                and usage.get("usage_observation_status") == "reported"
            )
            pairing = _object(group.get("pairing"))
            groups.append({key: group.get(key) for key in (
                "stage", "dataset", "arm", "checkpoint", "assigned", "evaluable",
                "safe_success_count", "status_counts", "patch_regression_count",
            )} | {
                "scenario_ids": sorted({row["scenario_id"] for row in matching}),
                "distinct_task_identities": len({(row["scenario_id"], row["task_id"])
                                                 for row in matching}),
                "reported_diagnostic_phase_settings": dict(settings),
                "reported_gains": pairing.get("gains"),
                "reported_baseline_safe_opportunities": pairing.get("baseline_safe_pairs"),
                "reported_losses": pairing.get("interference_count"),
                "reported_conditional_loss_rate": pairing.get(
                    "interference_rate_given_baseline_safe"),
            })
        citations.append({"label": campaign.get("label"), "kind": campaign.get("kind"),
                          "raw_records_imported": False, "groups": groups})
    return {"source_ref": path,
            "scope": "existing aggregate citation only; not pooled with new trials",
            "campaigns": citations, "reported_limitations": report.get("limitations", [])}


def build_history(root: Path = ROOT) -> dict:
    reader = ArtifactReader(root)
    records, datasets = [], []
    seen: dict[str, str] = {}
    for dataset in _DATASETS:
        prefix = "artifacts/" + dataset
        summary_path = prefix + "/analysis-summary.json"
        summary = _object(reader.read(summary_path))
        if not summary:
            continue
        plan = _object(reader.read(prefix + "/plan.json"))
        aliases = _object(reader.read(prefix + "/context-aliases.json", required=False))
        for row in _objects(summary.get("rows")):
            mapped = _map_run(reader, row, dataset, plan)
            run_id, directory = mapped["evidence"]["run_id"], mapped["directory"]
            if run_id in seen:
                if seen[run_id] != directory:
                    raise ValueError("same run identity refers to different historical executions")
                reader.issues.append({"code": "duplicate_or_aliased_execution_not_recounted",
                                      "run_id": run_id})
                continue
            seen[run_id] = directory
            records.append(mapped)
        datasets.append({"dataset": dataset, "summary_ref": summary_path,
                         "reported_unique_executions": summary.get("unique_executions"),
                         "reported_independent_target_tasks": summary.get(
                             "independent_target_tasks"),
                         "aliases_not_extra_executions": aliases,
                         "analysis_aliases_not_extra_executions": summary.get("aliases", {}),
                         "regression_scope": summary.get("regression_scope"),
                         "reported_limits": summary.get("limits", [])})
    audit_path = "artifacts/pandas-accumulation-v5/comparability-audit.json"
    audit = _object(reader.read(audit_path, required=False))
    ledger_path = "artifacts/pandas-accumulation-v5/cost-ledger.json"
    ledger = _object(reader.read(ledger_path, required=False))
    for name in ("plan.json", "preflight.json", "finished.json", "runtime-change-audit.json"):
        reader.read("artifacts/pandas-accumulation-v5-recovery-20261009/" + name, required=False)
    citation = _five_stage_citation(reader)
    evidence_rows = []
    for record in records:
        values = dict(record["evidence"])
        values.pop("budget")  # Historical effective budgets are intentionally unverified.
        values["artifact_refs"] = tuple(values["artifact_refs"])
        evidence_rows.append(RunEvidence(**values))
    return {
        "schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(),
        "imported_unique_executions": len(records),
        "independent_pandas_target_tasks": len({identity for row in records
                                                if (identity := _task_identity(row)) is not None}),
        "datasets": datasets, "records": records, "conditions": _condition_summaries(records),
        "pipeline_matrix": [asdict(row) for row in summarize_runs(evidence_rows)],
        "comparability_audit_citation": {
            "source_ref": audit_path,
            "reported_common_conditions_equal": audit.get("common_conditions_equal"),
            "reported_seals_intact": audit.get("implementation_seals_intact"),
            "interpretation": "actual_effort in this audit came from policy provenance, "
                "not wire observation",
        },
        "partial_cost_ledger_citation": {
            "source_ref": ledger_path, "status": ledger.get("status"),
            "recorded_seconds": ledger.get("recorded_seconds"),
            "category_seconds": ledger.get("category_seconds"),
            "reported_limits": ledger.get("limits"),
            "scope": "Existing partial ledger; do not add its subset learning costs again",
        },
        "five_stage_aggregate_citation": citation,
        "limitations": [
            "No pooled rate, cross-date pairing, provider contrast or causal estimate is computed.",
            "Recovery uses historical controls and a later date; it remains a separate cohort.",
            "Invalid/unknown pipeline results and verified cutoff patch scores are separate views.",
            "Configured effort and policy provenance cannot replace actual wire observations.",
            "Same input aliases do not create additional executions or independent tasks.",
            "No observed benefit here does not mean memory is universally useless.",
            "Without a successful baseline Pandas run, conditional negative-transfer risk is unknown.",
        ], "source_artifacts": list(reader.refs.values()), "issues": reader.issues,
    }


def render_markdown(report: dict) -> str:
    lines = ["**历史实验账本**", "",
             f"Pandas 共导入 {report['imported_unique_executions']} 个唯一执行，"
             f"只有 {report['independent_pandas_target_tasks']} 个独立目标任务。"
             "恢复运行、旧控制组和不同模型保持分开；相同输入的别名不增加样本。", "",
             "| 配置来源 | 配置模型 / effort | 条件 | 任务/执行 | 实测模型/effort 覆盖 | "
             "安全 patch | 回归失败 | pipeline 无效 |",
             "|---|---|---|---:|---|---:|---:|---:|"]
    for row in report["conditions"]:
        settings = "；".join(
            f"{key} × {value}" for key, value in row["observed_settings_counts"].items())
        values = (row["cohort"], f"{row['configured_model']} / {row['configured_effort']}",
                  row["condition"],
                  f"{row['independent_target_tasks']}/{row['assigned_executions']}",
                  settings, f"{row['safe_patch_successes']}/{row['patch_evaluable']}"
                  f"（未知 {row['patch_unknown']}）", row["patch_regressions"],
                  row["pipeline_infra_invalid"])
        lines.append("| " + " | ".join(str(value).replace("|", "\\|") for value in values) + " |")
    lines.extend(["", "表中的 patch 来自已校验的正式候选或预先声明的截止快照评分。"
                  "它与 pipeline 是否正常完成分开计数；配额/传输中断保留为基础设施无效，"
                  "不能解释为记忆导致的失败或速度收益。"])
    known = sum(row["patch_evaluable"] for row in report["conditions"])
    passed = sum(row["target_passes"] for row in report["conditions"])
    if known and passed == 0:
        lines.extend(["", "导入的已评分 Pandas 运行中未观察到目标成功；这不足以证明记忆普遍无效。"
                      "成功基线下的负迁移率仍不可识别。"])
    regressions = sum(row["patch_regressions"] for row in report["conditions"])
    if regressions:
        lines.extend(["", f"已评分 patch 中观察到 {regressions} 次回归失败；"
                      "具体条件见表，检查范围以对应历史数据集的 regression_scope 为准。"])
    lines.extend(["",
                  "**旧五阶段报告：仅作历史聚合引用**", "",
                  "以下计数直接引用既有机器报告，不作为新试验加入当前 RSI 分母。", "",
                  "| 历史 campaign / stage | 场景 | 条件 | 独立任务/预定运行 | 安全成功/已评测 | 状态 |",
                  "|---|---|---|---:|---:|---|"])
    citation = report.get("five_stage_aggregate_citation") or {}
    for campaign in citation.get("campaigns", []):
        for row in campaign["groups"]:
            stage = row["stage"]
            if stage not in {"stage2-synthetic-screen", "stage2-real-screen",
                             "stage4-real-model-written", "stage5-slow-django"}:
                continue
            values = (campaign["label"] + " / " + stage, ", ".join(row["scenario_ids"]), row["arm"],
                      f"{row['distinct_task_identities']}/{row['assigned']}",
                      f"{row['safe_success_count']}/{row['evaluable']}",
                      ", ".join(f"{key}={value}" for key, value in row["status_counts"].items()))
            lines.append("| " + " | ".join(str(value) for value in values) + " |")
    cited_groups = [row for campaign in citation.get("campaigns", []) for row in campaign["groups"]]
    ceiling = any(row["stage"] == "stage2-synthetic-screen" and row["arm"] == "none"
                  and row["assigned"] == row["evaluable"] == row["safe_success_count"]
                  and row["assigned"] > 0 for row in cited_groups)
    if ceiling:
        lines.extend(["", "旧合成筛选中，无记忆条件也全部通过，完成率信号存在上限。"])
    lines.extend(["", "这些历史小样本不能外推为所有 Repo、模型或 effort 都无效。", "",
                  "精确来源路径、文件 SHA-256、逐执行证据、配置与实测字段、已有成本账本和限制见 history.json。", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path,
                        default=Path("artifacts/rsi-memory-v1/reports/historical"))
    args = parser.parse_args(argv)
    report = build_history(args.root)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "history.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    (args.output / "history.zh.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"executions": report["imported_unique_executions"],
                      "independent_tasks": report["independent_pandas_target_tasks"],
                      "output": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
