"""Render public task and lineage metadata from a closed continuity campaign."""

from __future__ import annotations

import json
from pathlib import Path


_ROLES = ("implementation", "review")
_LABELS = {"pass": "通过", "fail": "失败", "unknown": "未知"}


def _identity(row):
    return row["repo_id"], row["task_id"], row["position"]


def _verdict(value):
    if value is True:
        return "pass"
    if value is False:
        return "fail"
    if value is not None:
        raise ValueError("T and R must use exact Boolean values or null")
    return "unknown"


def _format_counts(counts):
    return "/".join(str(counts[key]) for key in ("pass", "fail", "unknown"))


def _summarize(rows):
    attempted = [row for row in rows if row["state"] != "not_started"]
    closed = [row for row in attempted if row["state"] == "closed"]
    return {
        "planned": len(rows), "attempted": len(attempted), "closed": len(closed),
        "not_started": len(rows) - len(attempted),
        "open_at_stop": len(attempted) - len(closed),
        "empty_bank": sum(row["selection_state"] == "empty_bank" for row in closed),
        "abstained_with_bank": sum(row["selection_state"] == "abstained" for row in closed),
        "selected": sum(row["selection_state"] == "selected" for row in closed),
        "written": sum(row["card_written"] for row in closed),
        "later_tasks_with_both_roles_receipt": sum(row["learned_card_both_roles"] for row in closed),
        **{metric: {status: sum(row[metric] == status for row in attempted) for status in _LABELS}
           for metric in ("target", "regression")},
    }


def _closed_row(case, observed, earlier_writes):
    selection = observed["selected"]
    if len(selection) > 1:
        raise ValueError("the continuity campaign allows at most one selected card")
    before = observed["bank_before"]
    if case["position"] == 1 and before:
        raise ValueError("a repository must start with an empty bank")
    selected = selection[0] if selection else None
    source = selected["source_task_id"] if selected else None
    if selected:
        prior = earlier_writes.get((case["repo_id"], source))
        if prior is None or any(selected[key] != prior[key] for key in ("memory_id", "card_sha256")
                                if key in selected):
            raise ValueError("selected memory does not trace to an earlier write in this run")
    exact = {role: observed["delivered"].get(role) is True for role in _ROLES}
    role_receipts = {}
    for role in _ROLES:
        terminal = observed["roles"].get(role)
        if exact[role] and terminal is None:
            raise ValueError("verified delivery must have its own terminal observation")
        role_receipts[role] = ({"verified": True, "source_task_id": source} if exact[role]
                               else {"verified": False, "role_observed": terminal is not None})
    writeback = observed["writeback"] or {}
    written = writeback.get("status") in {"admitted", "written"}
    checks = observed["checks"] or {}
    target, regression = (_verdict(checks.get(metric)) for metric in ("target", "regression"))
    if written:
        if (writeback.get("source_task_id") != case["task_id"] or not writeback.get("memory_id")
                or not writeback.get("card_sha256") or (target, regression) != ("pass", "pass")):
            raise ValueError("recorded write lacks lineage or dual-PASS evidence")
        earlier_writes[(case["repo_id"], case["task_id"])] = writeback
    return {**case, "state": "closed", "bank_before_count": len(before),
            "ranked_count": len(observed["ranked"]),
            "selection_state": "selected" if selected else "abstained" if before else "empty_bank",
            "source_task_id": source, "role_receipts": role_receipts,
            "target": target, "regression": regression, "card_written": written,
            "writeback": writeback or None,
            "learned_card_both_roles": selected is not None and all(exact.values())}


def _receipt_text(row, role):
    evidence = row["role_receipts"][role]
    if evidence["verified"]:
        source = evidence["source_task_id"]
        return f"`{source}`" if source else "空"
    return "未证实" if evidence["role_observed"] else "未运行"


def write_report(output: Path, plan: dict, receipt: dict):
    """Validate ordered lineage and emit metadata-only JSON and Chinese Markdown."""
    cases, observed = plan["cases"], receipt["rows"]
    ordered = [_identity(case) for case in cases]
    if len(set(ordered)) != len(ordered) or [_identity(row) for row in observed] != ordered[:len(observed)]:
        raise ValueError("terminal rows must match the ordered plan prefix")
    active = receipt.get("registered_case")
    active_identity = _identity(active) if active is not None else None
    if active_identity is not None and (len(observed) >= len(cases) or active_identity != ordered[len(observed)]):
        raise ValueError("unclosed registration must be the next planned case")
    if receipt["status"] == "completed" and (len(observed) != len(cases) or active is not None):
        raise ValueError("completed campaign must close every planned case")

    earlier_writes, rows = {}, []
    for index, planned in enumerate(cases):
        case = {key: planned[key] for key in ("repo_id", "task_id", "position")}
        if index < len(observed):
            row = _closed_row(case, observed[index], earlier_writes)
        else:
            state = "open_at_stop" if _identity(case) == active_identity else "not_started"
            row = {**case, "state": state, "target": "unknown", "regression": "unknown"}
        rows.append(row)
    repos = {repo: _summarize([row for row in rows if row["repo_id"] == repo])
             for repo in dict.fromkeys(row["repo_id"] for row in rows)}
    overall = _summarize(rows)
    summary = {"schema": "personal-memory/continuity-report/v1", "status": receipt["status"],
               "overall": overall, "repositories": repos, "rows": rows}
    lines = ["# Codex 九仓库完整记忆序列", "",
             f"计划 {overall['planned']} 道题，已闭合 {overall['closed']} 道，"
             f"登记后未闭合 {overall['open_at_stop']} 道，尚未开始 {overall['not_started']} 道。", "",
             f"共写回 {overall['written']} 张卡。后题有 {overall['later_tasks_with_both_roles_receipt']} 道"
             "确认实现和复核两个角色都收到了本轮此前写回的卡。", "",
             "T 为目标测试，R 为回归测试。下表按通过／失败／未知计数，未运行的题单列。"
             "送达证据来自两角色各自经核对的输入。", "",
             "| 仓库 | 计划 | 已闭合 | 未运行 | 新写回 | 双角色收到此前写回卡的后题 | T | R |",
             "| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |"]
    for repo, totals in repos.items():
        lines.append(f"| {repo} | {totals['planned']} | {totals['closed']} | {totals['not_started']} | "
                     f"{totals['written']} | {totals['later_tasks_with_both_roles_receipt']} | "
                     f"{_format_counts(totals['target'])} | {_format_counts(totals['regression'])} |")
    lines.extend(["", "## 逐题写回与送达", "",
                  "| 仓库／任务 | 库前／候选数 | 选卡 | 实现收到 | 复核收到 | T | R | 写回 |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"])
    for row in rows:
        label = f"{row['repo_id']}／`{row['task_id']}`"
        if row["state"] != "closed":
            status = "登记后未闭合" if row["state"] == "open_at_stop" else "未开始"
            lines.append(f"| {label} | — | {status} | — | — | — | — | — |")
            continue
        source = row["source_task_id"]
        pick = f"`{source}`" if source else "弃权" if row["selection_state"] == "abstained" else "空库"
        lines.append(f"| {label} | {row['bank_before_count']}／{row['ranked_count']} | {pick} | "
                     f"{_receipt_text(row, 'implementation')} | {_receipt_text(row, 'review')} | "
                     f"{_LABELS[row['target']]} | {_LABELS[row['regression']]} | "
                     f"{'成功' if row['card_written'] else '无'} |")
    lines.extend(["", "本轮为单臂序列。记录可核实的写回、选卡、送达和 T/R，语义使用与因果收益尚未测量。", ""])
    with (output / "summary.json").open("x", encoding="utf-8") as stream:
        json.dump(summary, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    with (output / "report.zh.md").open("x", encoding="utf-8") as stream:
        stream.write("\n".join(lines))
    return summary
