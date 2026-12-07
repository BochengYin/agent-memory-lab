"""Observed research usage, independent of coding scores and mechanism selection.

Read only harness JSON and public report metadata. Count terminal executions by
physical runtime run ID, with each recorded phase once. Missing usage is never
zero. This is an instrumented subtotal, not a bill or a complete project cost.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path

from tools.rsi_memory_study.report import _cell, _metric, _object, build_report, canonical_hash
from tools.rsi_memory_study.writer_report import _file, build_writer_report

SCHEMA = "rsi-memory-v1.research-usage/v1"
_USAGE = ("model_request_count", "inference_request_count", "input_tokens", "output_tokens")
_TERMINAL = {"finished", "stopped"}
_TERMINAL_RUN = {"completed", "infrastructure_failed", "timeout", "budget_exhausted"}


def _coverage(values: list) -> dict:
    return {**_metric(values), "total": sum(values) if values and all(value is not None for value in values) else None,
            "unit_count": len(values),
            "coverage": sum(value is not None for value in values) / len(values) if values else None}


def _coding_assignments(report: dict, root: Path) -> tuple[list[dict], list[dict]]:
    assignments, campaigns = [], []
    for stage in report["stages"]:
        directory = Path(stage["request_path"]).parent
        campaign = directory.relative_to(root).as_posix()
        campaigns.append({"campaign": campaign, "kind": "coding",
            "terminal_status": stage["terminal_status"],
            "elapsed_seconds": stage["stage_elapsed_seconds"],
            "terminal_artifact": _file(directory / "terminal.json", root)})
        by_run = defaultdict(list)
        for phase in stage["phase_usage"]:
            by_run[phase["run_id"]].append(phase)
        for record in stage["records"]:
            evidence = record["evidence"]
            telemetry = directory / stage["stage"] / "work" / record["cell_id"] / "telemetry.json"
            assignments.append({"assignment_id": evidence["run_id"], "campaign": campaign,
                "kind": "coding", "role": record["role"], "status": record["status"],
                "campaign_status": stage["terminal_status"],
                "runtime_run_id": record["runtime_run_id"],
                "run_elapsed_seconds": evidence["duration_seconds"],
                "raw_validity": evidence["validity"], "task_id": evidence["task_id"],
                "task_origin": record["task_origin"].get("kind"),
                "telemetry": _file(telemetry, root),
                "identity_artifact": _file(directory / "cells.json", root),
                "phase_usage": by_run[evidence["run_id"]]})
    return assignments, campaigns


def _writer_assignments(report: dict) -> tuple[list[dict], list[dict]]:
    assignments, campaigns = [], []
    for campaign in report["campaigns"]:
        campaigns.append({"campaign": campaign["campaign"], "kind": "independent_writer",
            "terminal_status": campaign["terminal_status"],
            "elapsed_seconds": campaign["campaign_elapsed_seconds"]})
        for record in campaign["records"]:
            assignments.append({"assignment_id": campaign["campaign"] + "/" + record["variant"],
                "campaign": campaign["campaign"], "kind": "independent_writer",
                "role": "independent_writer", "status": record["runtime_status"] or
                    ("not_started" if not record["telemetry"] else "unknown"),
                "campaign_status": campaign["terminal_status"],
                "runtime_run_id": record["runtime_run_id"],
                "run_elapsed_seconds": record["elapsed_seconds"],
                "format_status": record["format_status"],
                "telemetry": record["telemetry"], "identity_artifact": record["runtime_binding"],
                "phase_usage": record["phase_usage"]})
    return assignments, campaigns


def _phase_fingerprint(assignment: dict) -> str:
    # Report assignment IDs differ for exact copied evidence. They are not the
    # physical execution identity and must not defeat deduplication.
    phases = [{key: value for key, value in phase.items() if key != "run_id"}
              for phase in assignment["phase_usage"]]
    return canonical_hash({"kind": assignment["kind"], "role": assignment["role"],
        "status": assignment["status"], "phases": phases,
        "run_elapsed_seconds": assignment["run_elapsed_seconds"],
        "telemetry_sha256": _object(assignment["telemetry"]).get("sha256")})


def _missing_phase(run_id: str, role: str) -> dict:
    return {"run_id": run_id, "phase_index": None, "stage": "unrecorded",
        "role": role + "_unrecorded", "result": None, "elapsed_seconds": None,
        "model_usage_applicable": True, "model": "unknown", "observed_effort": None,
        "usage": {key: None for key in _USAGE}, "phase_evidence": "missing_or_conflicting"}


def aggregate_assignments(assignments: list[dict], campaigns: list[dict]) -> dict:
    """Deduplicate physical executions; preserve unstarted and conflicting evidence.

    Input comes from the read-only adapters above. Run validity affects efficacy,
    not spending: terminal infrastructure failures and rejected writer bodies
    retain their observed resource usage.
    """
    pending, terminal = [], defaultdict(list)
    for assignment in assignments:
        reason = ("campaign_not_terminal" if assignment["campaign_status"] not in _TERMINAL else
                  "not_started" if assignment["status"] == "not_started" else
                  "run_not_terminal" if assignment["status"] not in _TERMINAL_RUN else
                  "physical_run_identity_unknown" if not assignment["runtime_run_id"] else None)
        if reason:
            pending.append({**{key: value for key, value in assignment.items() if key != "phase_usage"},
                "exclusion_reason": reason, "realized_usage": None,
                "interpretation": "Excluded from terminal subtotal; no zero-cost inference."})
        else:
            terminal[assignment["runtime_run_id"]].append(assignment)
    runs, phases, issues = [], [], []
    for run_id, aliases in sorted(terminal.items()):
        first = aliases[0]
        conflict = len({_phase_fingerprint(row) for row in aliases}) != 1
        role = first["role"] if len({row["role"] for row in aliases}) == 1 else "unknown"
        recorded = not conflict and first["telemetry"] is not None and bool(first["phase_usage"])
        selected = first["phase_usage"] if recorded else [_missing_phase(run_id, role)]
        if conflict:
            issues.append({"code": "physical_run_evidence_conflict", "runtime_run_id": run_id})
        run = {"runtime_run_id": run_id, "assignment_ids": [row["assignment_id"] for row in aliases],
            "campaigns": sorted({row["campaign"] for row in aliases}),
            "kind": first["kind"] if not conflict else "unknown", "role": role,
            "task_id": first.get("task_id") if not conflict else None,
            "task_origin": first.get("task_origin") if not conflict else None,
            "evidence_status": "conflicting" if conflict else "recorded" if recorded else "missing",
            "status": first["status"] if not conflict else "unknown",
            "raw_validity": first.get("raw_validity"), "format_status": first.get("format_status"),
            "run_elapsed_seconds": first["run_elapsed_seconds"] if not conflict else None,
            "telemetry_artifacts": [row["telemetry"] for row in aliases],
            "identity_artifacts": [row["identity_artifact"] for row in aliases],
            "recorded_phase_count": len(first["phase_usage"]) if recorded else 0}
        runs.append(run)
        for phase in selected:
            model_phase = phase["model_usage_applicable"]
            phases.append({"runtime_run_id": run_id, "phase_index": phase["phase_index"],
                "stage": phase["stage"], "role": phase["role"], "result": phase["result"],
                "elapsed_seconds": phase["elapsed_seconds"],
                "model_usage_applicable": model_phase,
                "model": phase["model"] if model_phase else "not_applicable",
                "observed_effort": phase["observed_effort"] if model_phase else None,
                "all_request_parameters_observed": phase.get("all_diagnostic_request_parameters_observed"),
                "usage": {key: phase["usage"].get(key) if model_phase else None for key in _USAGE},
                "phase_evidence": phase.get("phase_evidence", "recorded")})
    grouped = defaultdict(list)
    for phase in phases:
        grouped[(phase["role"], phase["model"], phase["observed_effort"])].append(phase)
    groups = [{"role": role, "actual_model": model, "actual_effort": effort,
        "unique_run_count": len({row["runtime_run_id"] for row in rows}),
        "phase_units": len(rows), "recorded_phases": sum(row["phase_evidence"] == "recorded" for row in rows),
        "phase_wall_seconds": _coverage([row["elapsed_seconds"] for row in rows]),
        "usage": {key: _coverage([row["usage"][key] for row in rows if row["model_usage_applicable"]])
                  for key in _USAGE}}
        for (role, model, effort), rows in sorted(grouped.items(), key=lambda item: repr(item[0]))]
    model_phases = [row for row in phases if row["model_usage_applicable"]]
    usage = {key: _coverage([row["usage"][key] for row in model_phases]) for key in _USAGE}
    complete = not pending and all(row["evidence_status"] == "recorded" for row in runs)
    campaigns_by_id = defaultdict(list)
    for campaign in campaigns:
        campaigns_by_id[campaign["campaign"]].append(campaign)
    campaign_rows = []
    for campaign_id, aliases in sorted(campaigns_by_id.items()):
        conflict = len({canonical_hash(row) for row in aliases}) > 1
        row = aliases[0]
        campaign_rows.append({**row, "elapsed_seconds": row["elapsed_seconds"]
            if not conflict and row["terminal_status"] in _TERMINAL else None,
            "evidence_conflict": conflict})
    return {"assigned_records": len(assignments), "unique_terminal_runtime_runs": len(runs),
        "duplicate_assignment_aliases": sum(len(rows) - 1 for rows in terminal.values()),
        "terminal_evidence_status_counts": dict(Counter(row["evidence_status"] for row in runs)),
        "excluded_assignment_count": len(pending), "excluded_assignments": pending,
        "terminal_run_status_counts": dict(Counter(row["status"] for row in runs)),
        "terminal_phase_subtotal": {"phase_wall_seconds": _coverage([row["elapsed_seconds"] for row in phases]),
            "usage": usage},
        "all_assigned_usage_complete": complete and all(row["total"] is not None for row in usage.values()),
        "all_assigned_usage_total": {key: row["total"] if complete else None for key, row in usage.items()},
        "by_actual_model_effort_role": groups, "runs": runs, "phases": phases,
        "campaigns": campaign_rows,
        "campaign_wall_seconds": _coverage([row["elapsed_seconds"] for row in campaign_rows]),
        "issues": issues}


def build_cost_report(root: Path) -> dict:
    root = root.resolve()
    coding = build_report(root)
    writers = build_writer_report(root)
    coding_rows, coding_campaigns = _coding_assignments(coding, root)
    writer_rows, writer_campaigns = _writer_assignments(writers)
    historical = _file(root / "reports/historical/history.json", root)
    return {"schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root), **aggregate_assignments(coding_rows + writer_rows, coding_campaigns + writer_campaigns),
        "scope": {"included": "terminal source/target runs, source capture, independent writers, "
                "recorded evaluation and cleanup phases; failures and format rejections retained",
            "deduplication": "physical runtime_run_id; conflicting evidence becomes unknown; "
                "source/capture counted once, never allocated again to readers",
            "usage": "observed gateway model/inference request counts and input/output tokens; "
                "no price conversion or dollar estimate",
            "wall": "recorded phase elapsed seconds; campaign wall is separate and may overlap; "
                "neither sum is calendar makespan or provider billed compute",
            "unknown": "missing/timeout telemetry is unknown, not zero; pending/unstarted "
                "assignments do not enter terminal subtotal and keep all-assignment total unknown",
            "not_included": "unrecorded setup, authored task construction/qualification, manual analysis, "
                "future outer proposer usage and historical campaigns; no complete project-cost claim"},
        "historical_context_separate": historical,
        "upstream_report_issues": {"coding": coding["issues"],
            "coding_stage_issues": [{"stage": stage["stage"], "issues": stage["issues"]}
                for stage in coding["stages"] if stage["issues"]],
            "writer_campaigns": [{"campaign": row["campaign"], "issues": row["issues"]}
                for row in writers["campaigns"] if row["issues"]]}}


def _amount(metric: dict) -> str:
    value = metric["total"]
    known = f"{metric['known_sum']:.2f}" if isinstance(metric["known_sum"], float) else str(metric["known_sum"])
    return (f"{value:.2f}" if isinstance(value, float) else str(value)) if value is not None else "未知；已知小计 " + known


def render_cost_markdown(report: dict) -> str:
    subtotal = report["terminal_phase_subtotal"]
    lines = ["**研究用量账本（已终止执行的可观测小计）**", "",
        f"分配记录 {report['assigned_records']}；去重后已终止 runtime run {report['unique_terminal_runtime_runs']}；"
        f"重复记录别名 {report['duplicate_assignment_aliases']}；未纳入终止小计 {report['excluded_assignment_count']}。", "",
        "按 actual runtime run ID 去重；source/capture 只计一次，不重复摊给每个 reader。"
        "失败、infra-invalid 与被拒绝的 writer 仍保留已观测消耗。"
        "未知、未执行和进行中不计为零；不计算美元。", "",
        f"终止执行请求：{_amount(subtotal['usage']['model_request_count'])}；"
        f"输入 token：{_amount(subtotal['usage']['input_tokens'])}；"
        f"输出 token：{_amount(subtotal['usage']['output_tokens'])}。", "",
        "用量仅覆盖已记录的模型阶段。表中覆盖为已知值/模型阶段单位；CPU 阶段用量不适用。"
        "缺失整份 phase 记录的已终止 run 保留一个 unknown 单位，不假定只有一次模型调用。", "",
        "| 阶段角色 | 实测模型 / effort | 去重 run / phase 单位 | 请求（覆盖） | 输入 token（覆盖） | 输出 token（覆盖） | phase wall 秒（覆盖） |",
        "|---|---|---:|---|---|---|---|"]
    in_progress = [row["campaign"] for row in report["campaigns"] if row["terminal_status"] == "running"]
    if in_progress:
        lines[2:2] = ["**进度快照：存在进行中 campaign，其执行不纳入终止小计。**", ""]
    for row in report["by_actual_model_effort_role"]:
        def value(metric):
            return (_amount(metric) + f"（{metric['known_count']}/{metric['unit_count']}）"
                    if metric["unit_count"] else "不适用")
        metrics = [row["usage"][key] for key in ("model_request_count", "input_tokens", "output_tokens")]
        cells = [row["role"], row["actual_model"] + " / " + (row["actual_effort"] or "未知/不适用"),
            f"{row['unique_run_count']} / {row['phase_units']}", *[value(item) for item in metrics],
            value(row["phase_wall_seconds"])]
        lines.append("| " + " | ".join(_cell(item) for item in cells) + " |")
    lines.extend(["", f"记录的 phase wall：{_amount(subtotal['phase_wall_seconds'])} 秒；"
        f"campaign wall 单列：{_amount(report['campaign_wall_seconds'])} 秒。"
        "两者包含不同范围且可能重叠，均不代表日历总耗时或模型计费计算量。", "",
        "全分配用量是否完整：" + ("是" if report["all_assigned_usage_complete"] else "否，完整总量未知") + "。"
        "历史 Pandas 见[独立历史账本](../historical/history.zh.md)，不跨时间、provider 或预算合并。"
        "未记录的准备/人工分析/curriculum 构造和未来 outer proposer 不在本小计中。", ""])
    if report["excluded_assignments"]:
        lines.extend(["未纳入终止小计的分配：", ""])
        lines.extend(f"- `{row['assignment_id']}`：{row['exclusion_reason']}，用量未知。"
                     for row in report["excluded_assignments"])
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("artifacts/rsi-memory-v1"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = build_cost_report(args.root)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "research-usage.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    (args.output / "research-usage.zh.md").write_text(render_cost_markdown(report))
    print(json.dumps({key: report[key] for key in ("assigned_records", "unique_terminal_runtime_runs",
        "excluded_assignment_count", "all_assigned_usage_complete")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
