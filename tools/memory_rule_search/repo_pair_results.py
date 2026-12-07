"""Evaluate a Codex selector comparison on proven role inputs and local target scores."""

from __future__ import annotations

from collections import Counter
import csv
import json
from pathlib import Path


ARMS = ("incumbent", "candidate")
ROLES = ("implementation", "review")
COMPARISONS = ("gain", "reverse", "tie", "unknown", "unchanged")


def _score(checks, metric):
    value = checks.get(metric)
    if value is not None and type(value) is not bool:
        raise ValueError("a test outcome must be Boolean or unknown")
    return value


def _role_evidence(expected, actual):
    sha256 = expected["sha256"]
    card_sha256s = expected["card_sha256s"]
    card_source_ids = expected["card_source_ids"]
    if len(card_sha256s) != len(card_source_ids) or len(card_sha256s) > 1:
        raise ValueError("the declared role exposure must identify at most one card")
    submitted = bool(actual
                     and actual.get("stdin_submitted") is True
                     and actual.get("memory_sha256") == sha256
                     and ("stdin_sha256" not in expected
                          or actual.get("stdin_sha256") == expected["stdin_sha256"]))
    closed = bool(submitted and actual.get("completed") is True
                  and actual.get("owned_process_group_absent") is True)
    return {
        "expected_memory_sha256": sha256,
        "expected_memory_bytes": expected["bytes"],
        "submitted": submitted,
        "closed": closed,
        "card_source_ids": list(card_source_ids) if submitted else None,
        "card_sha256s": list(card_sha256s) if submitted else None,
        "actual_memory_sha256": sha256 if submitted else None,
        "stop_cause": actual.get("stop_cause") if actual else None,
    }


def _row(case, baseline, indexed):
    arms = {}
    for arm in ARMS:
        result = indexed.get(arm)
        roles = result["roles"] if result else []
        by_role = {role["role"]: role for role in roles}
        if len(roles) != len(by_role) or not set(by_role) <= set(ROLES):
            raise ValueError("duplicate or unexpected role")
        checks = (result.get("checks") or {}) if result else {}
        arms[arm] = {
            "started": result is not None,
            "target": _score(checks, "target"),
            "regression": _score(checks, "regression"),
            "roles": {role: _role_evidence(case["exposure"][arm][role], by_role.get(role))
                      for role in ROLES},
        }
    baseline_target = _score(baseline, "target")
    baseline_regression = _score(baseline, "regression")
    incumbent = arms["incumbent"]
    candidate = arms["candidate"]
    changed_roles = [role for role in ROLES if incumbent["roles"][role]["expected_memory_sha256"]
                     != candidate["roles"][role]["expected_memory_sha256"]]
    verified = all(arm["target"] is not None and all(role["closed"] for role in arm["roles"].values())
                   for arm in arms.values())
    if not changed_roles:
        comparison = "unchanged"
    elif baseline_target is not False or not verified:
        comparison = "unknown"
    elif candidate["target"] == incumbent["target"]:
        comparison = "tie"
    elif candidate["target"]:
        comparison = "gain"
    else:
        comparison = "reverse"
    return {
        "case_id": case["case_id"],
        "repo_id": case["repo_id"],
        "task_id": case["task_id"],
        "provider": case["provider"],
        "baseline_target": baseline_target,
        "baseline_regression": baseline_regression,
        "changed_roles": changed_roles,
        "comparison": comparison,
        "arms": arms,
    }


def summarize(cases, baselines, results, *, status):
    """Compare repaired T only when both roles actually received the paired input."""
    indexed = {case["case_id"]: {} for case in cases}
    if len(indexed) != len(cases):
        raise ValueError("duplicate planned pair")
    for result in results:
        pair = indexed.get(result["case_id"])
        arm = result["arm"]
        if pair is None or arm not in ARMS or arm in pair:
            raise ValueError("unexpected or duplicate result coordinate")
        pair[arm] = result
    rows = [_row(case, baselines.get(case["case_id"], {}), indexed[case["case_id"]])
            for case in cases]
    counts = Counter(row["comparison"] for row in rows)
    if status != "completed" or counts["unknown"]:
        decision = "inconclusive"
    elif counts["gain"] > counts["reverse"]:
        decision = "promote"
    else:
        decision = "retain"
    return {
        "decision": decision,
        "decision_metric": "repaired_target_on_verified_exposure_contrasts",
        "regression_decision_weight": "observation_only",
        "status": status,
        "planned_pairs": len(rows),
        "planned_changed_pairs": sum(bool(row["changed_roles"]) for row in rows),
        "verified_changed_pairs": sum(counts[name] for name in ("gain", "reverse", "tie")),
        "attempted_arms": len(results),
        "graded_arms": sum(arm["target"] is not None for row in rows for arm in row["arms"].values()),
        "counts": {name: counts[name] for name in COMPARISONS},
        "rows": rows,
    }


_OUTCOMES = {True: "通过", False: "失败", None: "未知"}
_COMPARISONS_ZH = {
    "gain": "增益", "reverse": "反转", "tie": "打平",
    "unknown": "对照证据未知", "unchanged": "输入相同",
}
_DECISIONS_ZH = {
    "promote": "采纳候选规则",
    "retain": "保留基线规则",
    "inconclusive": "证据不足，暂不采纳候选规则",
}
_ARMS_ZH = {"incumbent": "基线", "candidate": "候选"}
_ROLES_ZH = {"implementation": "实现", "review": "复核"}


def _cards_label(role):
    if not role["submitted"]:
        return "送达未知"
    if not role["card_source_ids"]:
        return "空输入"
    return "、".join(role["card_source_ids"])


def _display_value(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _markdown(plan, receipt):
    summary = receipt["summary"]
    counts = summary["counts"]
    proposal = plan["proposal"]
    change = proposal["changes"][0]
    dimension = change["field"]
    before, after = change["from"], change["to"]
    why = proposal.get("why", proposal.get("rationale", proposal.get("reason")))
    decision = _DECISIONS_ZH[summary["decision"]]
    lines = ["# 九仓库记忆规则配对 · Codex", ""]
    if dimension is not None:
        lines.extend([f"规则改动为 `{dimension}`，由 `{_display_value(before)}` 改为 "
                      f"`{_display_value(after)}`。每题最多一张卡。", ""])
    if why:
        lines.extend([f"提出理由为 {_display_value(why)}", ""])
    if after == "transferable-lesson-paths-v1":
        lines.extend(["新指引要求先从公开契约推导结构不同的用例及其预期行为，再检查可能绕过修复的分派或提前返回路径。", ""])
    if summary["status"] == "stopped_credit_exhausted":
        lines.extend(["Codex 报告额度耗尽，本轮已停止。", ""])
    if unclosed := receipt.get("registered_unclosed_arm"):
        lines.extend([f"运行异常时已登记但未闭合的单元为 `{unclosed['case_id']}` 的 {_ARMS_ZH[unclosed['arm']]}。", ""])
    lines.extend([
        f"**{decision}。** 计划 {summary['planned_pairs']} 对，预检 "
        f"{summary['planned_changed_pairs']} 对会改变角色输入。实际尝试 "
        f"{summary['attempted_arms']} 格，取得 {summary['graded_arms']} 格目标测试评分。",
        "",
        f"修复后 T 有 {counts['gain']} 对增益、{counts['reverse']} 对反转、{counts['tie']} 对打平。"
        f"另有 {counts['unknown']} 对证据未知和 {counts['unchanged']} 对输入相同。"
        f"具备正式 T 和双方送达证据的有差异对照共 {summary['verified_changed_pairs']} 对。",
        "",
        "采纳依据是有差异的配对中修复后 T 的净增。R 单独观察。",
        "",
        "| 仓库／公开任务 | 未修复 T／R | 基线修复后 T／R | 候选修复后 T／R |"
        " 基线实现／复核送达 | 候选实现／复核送达 | 配对 T |",
        "|---|---|---|---|---|---|---|",
    ])
    for row in summary["rows"]:
        cells = [
            f"{row['repo_id']} ／ `{row['task_id']}`",
            f"{_OUTCOMES[row['baseline_target']]}／{_OUTCOMES[row['baseline_regression']]}",
        ]
        for arm in ARMS:
            result = row["arms"][arm]
            cells.append(f"{_OUTCOMES[result['target']]}／{_OUTCOMES[result['regression']]}")
        for arm in ARMS:
            roles = row["arms"][arm]["roles"]
            cells.append("／".join(_cards_label(roles[role]) for role in ROLES))
        cells.append(_COMPARISONS_ZH[row["comparison"]])
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
    lines.extend(["", "送达指与冻结哈希匹配的完整 CLI 输入。模型是否使用卡片，仍未观测。", ""])
    return "\n".join(lines)


def _csv(handle, rows):
    header = ["仓库", "公开任务", "提供方", "未修复T", "未修复R", "配对T"]
    for arm in ARMS:
        prefix = _ARMS_ZH[arm]
        header.extend([f"{prefix}修复后T", f"{prefix}修复后R"])
        for role in ROLES:
            label = prefix + _ROLES_ZH[role]
            header.extend([f"{label}送达", f"{label}实际卡来源", f"{label}实际卡SHA256",
                           f"{label}实际记忆输入SHA256", f"{label}停止原因"])
    writer = csv.writer(handle)
    writer.writerow(header)
    for row in rows:
        values = [row["repo_id"], row["task_id"], row["provider"], _OUTCOMES[row["baseline_target"]],
                  _OUTCOMES[row["baseline_regression"]], _COMPARISONS_ZH[row["comparison"]]]
        for arm in ARMS:
            result = row["arms"][arm]
            values.extend([_OUTCOMES[result["target"]], _OUTCOMES[result["regression"]]])
            for role in ROLES:
                entry = result["roles"][role]
                values.extend(["已验证" if entry["submitted"] else "未知",
                               " ".join(entry["card_source_ids"] or []),
                               " ".join(entry["card_sha256s"] or []),
                               entry["actual_memory_sha256"] or "", entry["stop_cause"] or ""])
        writer.writerow(values)


def render(output, plan, receipt):
    """Write a Chinese Markdown report and per-task CSV to an existing output directory."""
    output = Path(output)
    markdown = output / "report.zh.md"
    csv_path = output / "results.csv"
    if any(path.exists() or path.is_symlink() for path in (markdown, csv_path)):
        raise FileExistsError("a report already exists for this receipt")
    body = _markdown(plan, receipt)
    with markdown.open("x", encoding="utf-8") as handle:
        handle.write(body)
    with csv_path.open("x", encoding="utf-8", newline="") as handle:
        _csv(handle, receipt["summary"]["rows"])
    return {"report": markdown, "csv": csv_path}
