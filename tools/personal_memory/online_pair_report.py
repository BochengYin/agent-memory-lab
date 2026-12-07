"""Report repaired target outcomes for a frozen card versus empty input trial."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from tools.memory_rule_search.repo_pair_results import ARMS, ROLES, _role_evidence, _score


_EMPTY = sha256(b"").hexdigest()
_ARM_LABELS = {"incumbent": "无卡", "candidate": "原卡"}
_PAIR_LABELS = {"gain": "增益", "reverse": "反转", "tie": "打平", "unknown": "未知"}
_SCORE_LABELS = {True: "通过", False: "失败", None: "未知"}


def _check_exposure(case):
    control, treatment = (case["exposure"][arm] for arm in ARMS)
    if set(control) != set(ROLES) or set(treatment) != set(ROLES):
        raise ValueError("both roles need frozen exposure for both arms")
    if any(packet["sha256"] != _EMPTY or packet["bytes"] != 0 or packet["card_source_ids"]
           or packet["card_sha256s"] for packet in control.values()):
        raise ValueError("the no-card control must have empty memory input")
    cards = set()
    for role in ROLES:
        empty, card = control[role], treatment[role]
        if (card["card_source_ids"] != [case["source_task_id"]] or len(card["card_sha256s"]) != 1
                or card["bytes"] <= 0 or card["sha256"] == _EMPTY
                or not empty["stdin_sha256"] or not card["stdin_sha256"]
                or empty["stdin_sha256"] == card["stdin_sha256"]):
            raise ValueError("both roles must contrast empty input with the frozen original card")
        cards.add(card["card_sha256s"][0])
    if len(cards) != 1:
        raise ValueError("implementation and review must receive the same original card")


def _arm(case, arm, result, registered):
    terminals = result["roles"] if result else []
    if [item["role"] for item in terminals] != list(ROLES[:len(terminals)]):
        raise ValueError("unexpected or duplicate role terminal")
    by_role = {item["role"]: item for item in terminals}
    evidence = {role: _role_evidence(case["exposure"][arm][role], by_role.get(role)) for role in ROLES}
    checks = (result.get("checks") or {}) if result else {}
    verified = all(item["closed"] and item["stop_cause"] is None for item in evidence.values())
    if checks:
        if (checks["repo_id"], checks["task_id"]) != (case["repo_id"], case["task_id"]):
            raise ValueError("formal results belong to another task")
        if (checks["status"] != "completed" or checks["provider_called"] is not False
                or not checks["lifecycle"] or not all(value is True for value in checks["lifecycle"].values())):
            verified = False
    return {
        "state": "closed" if result else "registered_unclosed" if registered else "not_started",
        "target": _score(checks, "target") if verified else None,
        "regression": _score(checks, "regression") if verified else None,
        "roles": evidence,
    }


def summarize(plan, receipt):
    cases = plan["cases"]
    if len({case["case_id"] for case in cases}) != len(cases):
        raise ValueError("duplicate planned pair")
    for case in cases:
        if len(case["arm_order"]) != 2 or set(case["arm_order"]) != set(ARMS):
            raise ValueError("a pair must plan each arm exactly once")
        _check_exposure(case)
    schedule = [(case["case_id"], arm) for case in cases for arm in case["arm_order"]]
    results = receipt["results"]
    coordinates = [(result["case_id"], result["arm"]) for result in results]
    active = receipt.get("registered_unclosed_arm")
    registered = (active["case_id"], active["arm"]) if active else None
    if (coordinates != schedule[:len(coordinates)]
            or registered is not None and schedule[len(coordinates):len(coordinates) + 1] != [registered]
            or receipt["status"] == "completed" and (coordinates != schedule or registered is not None)):
        raise ValueError("actual arms do not match the frozen schedule")
    indexed = dict(zip(coordinates, results, strict=True))
    rows = []
    for case in cases:
        arms = {arm: _arm(case, arm, indexed.get((case["case_id"], arm)),
                          registered == (case["case_id"], arm)) for arm in ARMS}
        none, card = (arms[arm]["target"] for arm in ARMS)
        if none is None or card is None:
            comparison = "unknown"
        elif none == card:
            comparison = "tie"
        else:
            comparison = "gain" if card else "reverse"
        rows.append({key: case[key] for key in ("case_id", "repo_id", "task_id", "source_task_id", "arm_order")}
                    | {"comparison": comparison, "arms": arms})
    tally = Counter(row["comparison"] for row in rows)
    totals = {}
    for arm in ARMS:
        observed = [row["arms"][arm] for row in rows]
        started = [result for result in observed if result["state"] != "not_started"]
        metrics = {}
        for metric in ("target", "regression"):
            values = Counter(result[metric] for result in started)
            metrics[metric] = {"pass": values[True], "fail": values[False], "unknown": values[None]}
        totals[arm] = {**metrics, "started": len(started), "not_started": len(observed) - len(started)}
    return {
        "schema": "personal-memory/online-card-pair-report/v1",
        "status": receipt["status"], "closure_verified": receipt.get("closure_verified"),
        "planned_pairs": len(cases), "attempted_arms": len(results) + bool(active),
        "verified_pairs": len(cases) - tally["unknown"],
        "counts": {name: tally[name] for name in _PAIR_LABELS}, "arms": totals, "rows": rows,
    }


def _scores(arm):
    if arm["state"] == "not_started":
        return "未开始"
    if arm["state"] == "registered_unclosed":
        return "已登记，未闭合"
    return "／".join(_SCORE_LABELS[arm[key]] for key in ("target", "regression"))


def _delivery(arm):
    labels = []
    for role in ROLES:
        evidence = arm["roles"][role]
        ids = evidence["card_source_ids"]
        labels.append("未证实" if ids is None else "、".join(f"`{item}`" for item in ids) or "空")
    return "／".join(labels)


def _render(summary):
    counts = summary["counts"]
    lines = ["# Codex 原卡与无卡配对", "",
             f"共计划 {summary['planned_pairs']} 对，已尝试 {summary['attempted_arms']} 个单元，"
             f"{summary['verified_pairs']} 对具备两组正式 T 和两角色输入证据。", "",
             f"修复后 T 有 **{counts['gain']} 对增益、{counts['reverse']} 对反转、"
             f"{counts['tie']} 对打平**，另有 {counts['unknown']} 对未知。R 单独观察。", "",
             "| 组别 | 已开始 | 未开始 | T 通过／失败／未知 | R 通过／失败／未知 |",
             "|---|---:|---:|---:|---:|"]
    for arm in ARMS:
        row = summary["arms"][arm]
        scores = ["／".join(str(row[metric][status]) for status in ("pass", "fail", "unknown"))
                  for metric in ("target", "regression")]
        lines.append(f"| {_ARM_LABELS[arm]} | {row['started']} | {row['not_started']} | {' | '.join(scores)} |")
    lines.extend(["", "| 仓库／后题 | 前题原卡 | 无卡 T／R | 原卡 T／R | 无卡实现／复核 | 原卡实现／复核 | 配对 T |",
                  "|---|---|---|---|---|---|---|"])
    for row in summary["rows"]:
        none, card = (row["arms"][arm] for arm in ARMS)
        lines.append(f"| {row['repo_id']}／`{row['task_id']}` | `{row['source_task_id']}` | {_scores(none)} | "
                     f"{_scores(card)} | {_delivery(none)} | {_delivery(card)} | {_PAIR_LABELS[row['comparison']]} |")
    if summary["status"] == "stopped_credit_exhausted":
        lines.extend(["", "Codex 确认额度耗尽后停止。"])
    lines.extend(["", "这轮每题每组只运行一次，结论适用于本轮选定的题与原卡。", ""])
    return "\n".join(lines)


def write_report(output: Path, plan: dict, receipt: dict):
    summary = summarize(plan, receipt)
    report, data = output / "report.zh.md", output / "summary.json"
    if any(path.exists() or path.is_symlink() for path in (report, data)):
        raise FileExistsError("a report already exists in this directory")
    body = _render(summary)
    with data.open("x", encoding="utf-8") as stream:
        json.dump(summary, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    with report.open("x", encoding="utf-8") as stream:
        stream.write(body)
    return summary
