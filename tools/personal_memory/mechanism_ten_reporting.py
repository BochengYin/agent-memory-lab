"""Read-only per-round and ten-round reporting for the frozen Xarray RSI trial."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from pathlib import Path

from . import mechanism_environment_reporting as base

ROUND_LIMIT = 10
_ROOT = base._ROOT
_ORIGIN = _ROOT / "artifacts/memory-rule-search/mechanism-boundary-env-fourcell-20261127-001"
_ROUND = re.compile(r"round-([0-9]{3})\Z")
_FILES = {"report.zh.md", "results.csv", "report.json", "methods.zh.md"}
_CELL_ORDER = base.previous.CELL_ORDER
_DIGEST = base.previous._SHA256
_require = base._require


def _same_ref(ref, path):
    _require(type(ref) is dict and set(ref) == {"path", "sha256"}
             and ref["path"] in (str(path), str(path.relative_to(_ROOT)))
             and isinstance(ref["sha256"], str) and _DIGEST.fullmatch(ref["sha256"]),
             "frozen report reference does not match its fixed metadata coordinate")


def _read_ref(ref, path):
    _same_ref(ref, path)
    document, pin = base._read(path)
    _require(pin == ref["sha256"], "frozen report reference digest changed")
    return document, pin


def _coordinates(round_dir):
    name = _ROUND.fullmatch(round_dir.name)
    _require(name is not None and 1 <= int(name[1]) <= ROUND_LIMIT and round_dir.parent.name == "rounds",
             "expected a fixed rounds/round-NNN directory within the ten-round campaign")
    return round_dir.parent.parent, int(name[1])


def _environment(round_dir, plan):
    local, local_pin = base._campaign_ref(round_dir, plan["environment"], "environment/manifest.json")
    original, origin_pin = base._campaign_ref(_ORIGIN, plan["environment_origin"], "environment/manifest.json")
    _require(local == original and local_pin == origin_pin,
             "round environment did not preserve the shared origin manifest bytes")
    environment = base._environment(_ORIGIN, {"environment": plan["environment_origin"]})
    return {**environment, "origin_manifest_sha256": origin_pin}


def _plan_cells(plan):
    protocols = plan["protocols"]
    _require(set(protocols) == {"incumbent", "candidate"}, "four-cell round lacks the two frozen protocols")
    pins = {side: ref["sha256"] for side, ref in protocols.items()}
    _require(pins["incumbent"] != pins["candidate"] and all(_DIGEST.fullmatch(pin) for pin in pins.values())
             and all(cell["protocol_sha256"] == pins[cell["protocol"]] for cell in plan["cells"]),
             "round arms do not bind the frozen incumbent and candidate")
    # The existing reporter's remaining plan invariants apply to a nonempty incumbent
    # too. Use an isolated view only for its old empty-incumbent assumption.
    compatible_cells = [{**cell, "protocol_sha256": base.previous._EMPTY_SHA256}
                        if cell["protocol"] == "incumbent" else cell for cell in plan["cells"]]
    base._compatible(base.previous._plan_cells, _SCHEMA=base.SCHEMA)({**plan, "cells": compatible_cells})
    return {cell["cell_id"]: cell for cell in plan["cells"]}


def _compatibility(function, **changes):
    if function is base.previous._plan_cells:
        return _plan_cells
    return base._compatible(function, **changes)


def _proposal(round_dir, plan):
    campaign, number = _coordinates(round_dir)
    _require(plan["round_number"] == number, "round plan number differs from its directory")
    source = campaign / "proposals" / round_dir.name
    proposal, proposal_pin = _read_ref(plan["proposal"], source / "proposal.json")
    _require(proposal["round"] == number and proposal["protocols"] == plan["protocols"],
             "round proposal disagrees with the bound protocols")
    for side, ref in plan["protocols"].items():
        path = source / f"{side}.txt"
        _same_ref(ref, path)
        _require(base._digest(path) == ref["sha256"], "frozen protocol content differs")
    preceding = _ORIGIN if number == 1 else round_dir.parent / f"round-{number-1:03d}"
    previous_close, previous_pin = _read_ref(plan["previous_completed"], preceding / "execution-001/closed.json")
    proof, proof_pin = _read_ref(plan["previous_external_closure"], preceding / "execution-001/controller-closure.json")
    _require(proposal["source_previous_closed"] == plan["previous_completed"]
             and proposal["source_previous_external_closure"] == plan["previous_external_closure"]
             and previous_close["status"] == "completed" and proof["closed_sha256"] == previous_pin
             and proof["controller_os_exit"] == 0 and proof["independent_pid_query_empty"] is True
             and proof["owned_absence_verified"] is True, "round predecessor lacks valid real closure")
    return {"round": number, "proposal_sha256": proposal_pin,
            "rule_id": base.previous._token(proposal["rule_id"]),
            "dimension": base.previous._token(proposal["dimension"]),
            "rationale": base.previous._token(proposal["rationale_zh"]),
            "prediction": base.previous._token(proposal["falsifiable_prediction_zh"]),
            "protocol_sha256": {side: ref["sha256"] for side, ref in plan["protocols"].items()},
            "previous_closed_sha256": previous_pin, "previous_controller_closure_sha256": proof_pin}


def build_round_report(round_dir: Path, execution: str = "execution-001", *, final_closure: dict | None = None,
                       expected_plan_sha256: str | None = None) -> dict[str, str]:
    """Return four display strings based on exact round artifacts. No output is written."""
    round_dir = Path(round_dir).resolve(strict=True)
    _coordinates(round_dir)
    _require(execution == "execution-001", "only the canonical execution is eligible for round display")
    request, _ = base._read(round_dir / execution / "request.json", optional=True, live=final_closure is None)
    _, plan, plan_pin = base._plan_for_report(round_dir, request, expected_plan_sha256)
    proposal = _proposal(round_dir, plan)
    proof_pin = None
    if final_closure is not None:
        actual, proof_pin = base._read(round_dir / execution / "controller-closure.json")
        _require(actual == final_closure, "passed controller closure differs from the fixed raw closure")
    render = base._compatible(base.build_report, _environment=_environment,
                              _preflight=lambda _: base._preflight(_ORIGIN), _compatible=_compatibility)
    output = render(round_dir, execution, final_closure=final_closure, expected_plan_sha256=plan_pin)
    report = json.loads(output["report.json"])
    report.update(schema="personal-memory/ten-round-fourcell-display/v1", iteration=proposal,
                  controller_closure_sha256=proof_pin, frozen_plan_sha256=plan_pin,
                  closed_sha256=final_closure["closed_sha256"] if final_closure is not None else None)
    output["report.json"] = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    title = f"# Xarray RSI 第 {proposal['round']} 轮 · 四格对照"
    md = output["report.zh.md"].replace("# Xarray · 公共执行环境修复后的四格对照", title, 1)
    md = md.replace("候选协议在 MEMORY 和 NONE 的实现与新复核提示中加入相同的边界验证指引。MEMORY 使用冻结的历史原卡。",
                    "每种协议分别运行有卡和无卡。实现与独立复核共享该格协议，MEMORY 使用同一份冻结历史原卡。", 1)
    output["report.zh.md"] = (md + f"\n## 本轮提案\n\n- `{proposal['rule_id']}`，维度 `{proposal['dimension']}`。"
                              f"\n- 提议依据。{proposal['rationale']}\n- 事前预测。{proposal['prediction']}\n")
    return output


def _pending(round_dir, number):
    execution = round_dir / "execution-001"
    if (execution / "closed.json").is_file():
        status = "awaiting_sealed_report"
    elif (execution / "request.json").is_file():
        status = "running_or_unclosed"
    elif (round_dir / "prepare-001/plan.json").is_file():
        status = "prepared_not_started"
    else:
        status = "not_started"
    return {"round": number, "status": status, "T": {}, "R": {}, "formal_target_known": False}


def _comparison(before, after):
    if before is None or after is None:
        return "unknown"
    return "tie" if before is after else "gain" if after else "reverse"


def _round_summary(round_dir, number):
    directory = round_dir / "reporting-001"
    receipt, receipt_pin = base._read(directory / "receipt.json", optional=True)
    if receipt is None:
        return _pending(round_dir, number)
    outputs = receipt.get("output_sha256", {})
    _require(receipt.get("status") == "verified_read_only_display" and set(outputs) == _FILES
             and all(base._digest(directory / key) == pin for key, pin in outputs.items()),
             "round reporting receipt does not match this display")
    report, report_pin = base._read(directory / "report.json")
    iteration = report["iteration"]
    _require(iteration["round"] == number and report["schema"] == "personal-memory/ten-round-fourcell-display/v1"
             and report["execution"] == "execution-001" and report["controller_closure_verified"] is True,
             "sealed display is not an independent closure of this round")
    execution = round_dir / "execution-001"
    closed, closed_pin = base._read(execution / "closed.json")
    closure, proof_pin = base._read(execution / "controller-closure.json")
    _require(report["closed_sha256"] == closed_pin == closure["closed_sha256"]
             and report["controller_closure_sha256"] == proof_pin
             and report["frozen_plan_sha256"] == closed["plan_sha256"] == closure["plan_sha256"]
             and closure["owned_absence_verified"] is True and closure["independent_pid_query_empty"] is True
             and type(closure["controller_os_exit"]) is int and closed["status"] == report["controller_status"],
             "sealed display is detached from its exact controller and OS closure")
    cells = report["cells"]
    _require([row["cell_id"] for row in cells] == list(_CELL_ORDER), "sealed round has an altered logical roster")
    raw = base.previous._closed_cell_index(closed)
    run_ids = {checks["run_id"] for checks in raw.values()}
    _require(len(run_ids) == len(raw) and all(isinstance(run_id, str) and run_id for run_id in run_ids)
             and all(checks["owned_absence_verified"] is True for checks in raw.values()),
             "sealed round did not close distinct, owned physical arms")
    for row in cells:
        visible = row["cell_id"] in raw and raw[row["cell_id"]]["status"] == "scored"
        checks = raw.get(row["cell_id"], {})
        _require((row["state"] == "scored") == visible
                 and row["target"] is (checks.get("target") if visible else None)
                 and row["regression"] is (checks.get("regression") if visible else None)
                 and (not visible or set(row["roles"]) == set(base._ROLES)),
                 "sealed display scores differ from the fixed round close")
    base.previous._check_closed_decision(closed, cells)
    official = base.previous._decisions(cells, closure_verified=True, controller_status=closed["status"])
    _require(report["decision"] == official, "sealed display changed the T-only policy or memory decision")
    deliveries, validation = Counter(), Counter()
    for row in cells:
        closed_roles = raw.get(row["cell_id"], {}).get("roles", {})
        _require(set(row["roles"]) == set(closed_roles), "sealed display changes actual role roster")
        for name, role in row["roles"].items():
            observed = closed_roles[name]
            packet = observed["packet"]
            _require(role["stdin_submitted"] is observed["stdin_submitted"]
                     and role["original_card_sent"] is bool(packet and packet["memory_ids"]),
                     "sealed role delivery differs from its actual receipt")
            if role["stdin_submitted"] is True:
                deliveries["memory" if role["original_card_sent"] else "empty"] += 1
            journal = role["trusted_verification"]
            _require(journal["scope"] == "registered_validation_only"
                     and journal["coverage_of_unmediated_shell"] == "unknown", "journal scope is overstated")
            summary = journal["summary"]
            pairs = journal["pairs"]
            expected = {"registered_checks": len(journal["checks"]), "runs": len(journal["runs"]),
                        "proven_pairs": sum(p["status"] == "proven" for p in pairs),
                        "unknown_pairs": sum(p["status"] == "unknown" for p in pairs)}
            _require(summary == expected and len(pairs) == expected["registered_checks"],
                     "sealed journal pairing counters differ from its actual roster")
            validation.update(summary)
            validation["red_to_green_pairs"] += sum(p["status"] == "proven" and p["before_exit"] != 0
                                                     and p["after_exit"] == 0 for p in pairs)
    if "validation_totals" in closure:
        expected = {"scripts": validation["registered_checks"], "runs": validation["runs"],
                    "proven_pairs": validation["proven_pairs"], "unknown_pairs": validation["unknown_pairs"]}
        _require(closure["validation_totals"] == expected, "external validation counts differ from the sealed report")
    targets = {row["cell_id"]: row["target"] for row in cells}
    regressions = {row["cell_id"]: row["regression"] for row in cells}
    finished = closure["controller_os_exit"] == 0 and closed["status"] == "completed" and len(raw) == len(_CELL_ORDER)
    return {**iteration, "status": "four_cells_closed" if finished else "stopped_or_partial",
            "closed_sha256": closed_pin, "controller_closure_sha256": proof_pin,
            "formal_target_known": official["all_target_known"], "formal_scored_cells": sum(r["state"] == "scored" for r in cells),
            "independently_closed_cells": len(raw), "T": targets, "R": regressions,
            "policy_effect_on_memory": _comparison(targets["incumbent_memory"], targets["candidate_memory"]),
            "policy_effect_on_none": _comparison(targets["incumbent_none"], targets["candidate_none"]),
            "memory_effect_under_candidate": _comparison(targets["candidate_none"], targets["candidate_memory"]),
            "protocol_adoption": closed["decision"]["protocol_adoption"], "verified_role_submissions": dict(deliveries),
            "registered_validation": dict(validation), "report_receipt_sha256": receipt_pin, "report_json_sha256": report_pin}


def _chain(rows):
    proposals, prior = set(), None
    for row in rows:
        if "closed_sha256" not in row:
            prior = None
            continue
        pins = row["protocol_sha256"]
        _require(pins["candidate"] not in proposals and pins["candidate"] != pins["incumbent"],
                 "reported candidate was previously tested or equals the incumbent")
        proposals.add(pins["candidate"])
        if row["round"] == 1:
            origin = _ORIGIN / "execution-001"
            _require(row["previous_closed_sha256"] == base._digest(origin / "closed.json")
                     and row["previous_controller_closure_sha256"] == base._digest(origin / "controller-closure.json")
                     and pins["incumbent"] == base.previous._EMPTY_SHA256,
                     "round one does not follow the sealed environment origin")
            row["chain_verified"] = True
        elif prior is not None:
            previous_side = "candidate" if prior["protocol_adoption"] == "adopt_development_candidate" else "incumbent"
            _require(prior["status"] == "four_cells_closed" and row["previous_closed_sha256"] == prior["closed_sha256"]
                     and row["previous_controller_closure_sha256"] == prior["controller_closure_sha256"]
                     and pins["incumbent"] == prior["protocol_sha256"][previous_side],
                     "round chain contradicts its immediate predecessor or T-based incumbent")
            row["chain_verified"] = prior["chain_verified"]
        else:
            row["chain_verified"] = False
        prior = row


_STATUS_ZH = {"four_cells_closed": "四格已独立关闭", "stopped_or_partial": "停止或部分完成",
              "awaiting_sealed_report": "待封报告", "running_or_unclosed": "尚无独立关闭",
              "prepared_not_started": "已准备，未见启动", "not_started": "未见启动"}
_EFFECT_ZH = {"gain": "增益", "reverse": "反转", "tie": "打平", "unknown": "未知"}


def _show(value):
    return "P" if value is True else "F" if value is False else "U"


def _render_aggregate(rows, summary):
    lines = ["# Xarray RSI · 十轮四格对照", "",
             f"**{summary['status']}**。已核验连续完成 {summary['four_cell_rounds_verified']} / {ROUND_LIMIT} 轮，"
             f"其中 {summary['fully_scored_rounds']} 轮四格 T 均已知。合计 {summary['scored_cells']} 个正式评分单元。", "",
             "| 轮次 | 规则 | 状态 | 现行 N T/R | 候选 M T/R | 候选 N T/R | 现行 M T/R | 新旧 M | 候选 M/N | 采纳 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    stream = io.StringIO(newline="")
    header = ["round", "state", "rule_id", "dimension", "chain_verified", "independently_closed_cells", "formal_scored_cells",
              *(f"{cell}_{metric}" for cell in _CELL_ORDER for metric in ("T", "R")),
              "policy_effect_on_memory", "policy_effect_on_none", "memory_effect_under_candidate", "protocol_adoption",
              "sent_memory_roles", "sent_empty_roles", "registered_checks", "runs", "proven_pairs", "unknown_pairs",
              "red_to_green_pairs", "receipt_sha256"]
    writer = csv.DictWriter(stream, fieldnames=header, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        label = row.get("rule_id", "—")
        scores = [f"{_show(row['T'][cell])}/{_show(row['R'][cell])}" if cell in row["T"] else "—" for cell in _CELL_ORDER]
        effects = [_EFFECT_ZH.get(row.get(key), "—") for key in ("policy_effect_on_memory", "memory_effect_under_candidate")]
        adoption = {"adopt_development_candidate": "开发采纳", "retain_incumbent": "保留现行", "inconclusive": "未定"}
        lines.append("| " + " | ".join([str(row["round"]), label, _STATUS_ZH[row["status"]], *scores, *effects,
                                         adoption.get(row.get("protocol_adoption"), "—")]) + " |")
        record = {"round": row["round"], "state": row["status"], "receipt_sha256": row.get("report_receipt_sha256")}
        record.update({key: row.get(key) for key in ("rule_id", "dimension", "chain_verified", "independently_closed_cells",
                       "formal_scored_cells", "policy_effect_on_memory", "policy_effect_on_none", "memory_effect_under_candidate",
                       "protocol_adoption")})
        record.update({f"{cell}_{metric}": _show(row[metric][cell]) for metric in ("T", "R") for cell in row[metric]})
        delivery = row.get("verified_role_submissions", {})
        record.update(sent_memory_roles=delivery.get("memory"), sent_empty_roles=delivery.get("empty"),
                      **row.get("registered_validation", {}))
        writer.writerow(record)
    lines += ["", "新旧 M 比较候选协议与现行协议在有卡下的正式 T。候选 M/N 比较候选协议内有卡与无卡的正式 T。"
              "协议采纳还要求四格 T 已知及 NONE 无反转。R 单独观察。U 为未评分或未知，— 为尚无封存结果。", "",
              "## 各轮改动与证据", ""]
    for row in rows:
        if "rule_id" in row:
            number = row["round"]
            links = f"[本轮报告](../rounds/round-{number:03d}/reporting-001/report.zh.md)"
            lines += [f"- 第 {number} 轮 `{row['rule_id']}`。{row['rationale']} {links}"]
    lines += ["", "## 送卡与公开检查", "",
              "送卡统计使用已核验的实现和复核提交。注册公开检查按可信脚本前后配对计数。"
              "过程记录、自由终端事件和替身检查无法确认模型是否在推理中使用卡片。"]
    delivery = summary["verified_role_submissions"]
    validation = summary["registered_validation"]
    if delivery or validation:
        lines += ["", f"原卡提交 {delivery.get('memory', 0)} 次，空包提交 {delivery.get('empty', 0)} 次。"
                  f"注册检查 {validation.get('registered_checks', 0)} 项，运行 {validation.get('runs', 0)} 次，"
                  f"可信前后配对 {validation.get('proven_pairs', 0)} 项，未知 {validation.get('unknown_pairs', 0)} 项。"]
    lines += ["", "同一已查看的 Xarray 后题和历史原卡跨轮复用。每轮四格是新运行。结果描述本次有限提案、任务和环境。"]
    return {"report.zh.md": "\n".join(lines) + "\n", "results.csv": stream.getvalue(),
            "report.json": json.dumps({**summary, "rounds": rows}, ensure_ascii=False, indent=2) + "\n"}


def aggregate(campaign: Path) -> dict[str, str]:
    """Read independently sealed rounds and return the ten-round aggregate, without writing."""
    campaign = Path(campaign).resolve(strict=True)
    rows = [_round_summary(campaign / "rounds" / f"round-{number:03d}", number)
            for number in range(1, ROUND_LIMIT + 1)]
    _chain(rows)
    verified = sum(row["status"] == "four_cells_closed" and row.get("chain_verified", False) for row in rows)
    scored = sum(row["status"] == "four_cells_closed" and row.get("chain_verified", False)
                 and row["formal_target_known"] for row in rows)
    deliveries, journals = Counter(), Counter()
    for row in rows:
        deliveries.update(row.get("verified_role_submissions", {}))
        journals.update(row.get("registered_validation", {}))
    summary = {"schema": "personal-memory/ten-round-aggregate-display/v1", "round_limit": ROUND_LIMIT,
               "status": "COMPLETE" if verified == ROUND_LIMIT else "INCOMPLETE", "four_cell_rounds_verified": verified,
               "fully_scored_rounds": scored, "scored_cells": sum(row.get("formal_scored_cells", 0) for row in rows),
               "verified_role_submissions": dict(deliveries), "registered_validation": dict(journals),
               "regression_used_for_adoption": False, "production_promoted": False}
    return _render_aggregate(rows, summary)
