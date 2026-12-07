"""Render the post-ten-round prompt RSI continuation from sealed local metadata."""

from collections import Counter
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re

from . import mechanism_environment_reporting as display
from . import mechanism_ten_reporting as ten


ROOT = ten._ROOT
ARTIFACTS = ROOT / "artifacts/memory-rule-search"
CAMPAIGN = ARTIFACTS / "mechanism-rsi-until-tgain-or-100-20261128-001"
FIRST_CAMPAIGN = ARTIFACTS / "mechanism-rsi-ten-rounds-20261127-001"
AUTHORIZATION_SHA256 = "c206a0445b167de34da4f3f4d5e70019d380be270711260e5c067d1b909ec670"
ROUND_LIMIT = 100
PRIOR_ROUNDS = 10
CELL_ORDER = ten._CELL_ORDER
_require = display._require


def coordinates(round_dir):
    round_dir = Path(round_dir).absolute()
    name = ten._ROUND.fullmatch(round_dir.name)
    _require(round_dir.parent == CAMPAIGN / "rounds" and round_dir.resolve() == round_dir and name is not None
             and 1 <= int(name[1]) <= ROUND_LIMIT, "expected a fixed continuation rounds/round-NNN directory")
    return round_dir, int(name[1])


def predecessor_directory(number):
    if number == 1:
        return FIRST_CAMPAIGN / "rounds/round-010/execution-001"
    return CAMPAIGN / "rounds" / f"round-{number - 1:03d}" / "execution-001"


def authorization(ref):
    auth, pin = ten._read_ref(ref, CAMPAIGN / "authorization.json")
    _require(pin == AUTHORIZATION_SHA256
             and auth["schema"] == "personal-memory/prompt-rsi-extended-authorization/v1"
             and auth["approved"] is True and auth["provider"] == "codex"
             and auth["round_limit"] == ROUND_LIMIT and auth["cells_per_round"] == 4
             and auth["stop_benefit"] == {"all_four_formal_T_known": True, "candidate_memory_T": True,
                                         "incumbent_memory_T": False, "independent_closed_round_required": True,
                                         "no_NONE_regression": True}, "continuation authority does not match the decided scope")
    for field, path in (("completed_predecessor_report", "final-reporting-002/receipt.json"),
                        ("completed_predecessor_seal", "delivery-seal-001.json")):
        ten._read_ref(auth[field], FIRST_CAMPAIGN / path)
    return auth


def _proposal_source(round_dir, ref):
    base = CAMPAIGN / "proposals" / round_dir.name
    path = ROOT / ref["path"]
    _require(path.name == "proposal.json" and ".." not in path.parts, "proposal reference is not canonical")
    if path.parent == base:
        return path, 1
    revision = re.fullmatch(r"revision-([0-9]{3})", path.parent.name)
    _require(path.parent.parent == base and revision is not None and 2 <= int(revision[1]) <= 999,
             "proposal is outside the fixed same-round revision directory")
    return path, int(revision[1])


def inspect_proposal(round_dir, plan):
    round_dir, number = coordinates(round_dir)
    _require(plan["round_number"] == number, "plan round does not match its fixed directory")
    authorization(plan["authorization"])
    path, revision = _proposal_source(round_dir, plan["proposal"])
    proposal, proposal_pin = ten._read_ref(plan["proposal"], path)
    proposed_revision = proposal.get("revision", 1)
    _require(proposal["round"] == number and proposal["protocols"] == plan["protocols"]
             and type(proposed_revision) is int and proposed_revision == revision,
             "proposal does not agree with the bound round and protocols")
    protocols = {}
    for side, ref in plan["protocols"].items():
        text = path.parent / f"{side}.txt"
        ten._same_ref(ref, text)
        raw = display.previous._bytes(text)
        _require(raw is not None and len(raw) <= 16 * 1024 and sha256(raw).hexdigest() == ref["sha256"],
                 "frozen protocol bytes differ")
        protocols[side] = raw.decode("utf-8")
    _require(protocols["candidate"].strip() and protocols["candidate"] != protocols["incumbent"],
             "candidate must be a new nonempty rule")
    older = predecessor_directory(number)
    previous_close, previous_pin = ten._read_ref(plan["previous_completed"], older / "closed.json")
    proof, proof_pin = ten._read_ref(plan["previous_external_closure"], older / "controller-closure.json")
    _require(proposal["source_previous_closed"] == plan["previous_completed"]
             and proposal["source_previous_external_closure"] == plan["previous_external_closure"]
             and previous_close["status"] == "completed" and proof["closed_sha256"] == previous_pin
             and proof["controller_os_exit"] == proof["awake_helper_os_exit"] == proof["caffeinate_os_exit"] == 0
             and proof["independent_pid_query_empty"] is True and proof["owned_absence_verified"] is True
             and previous_close["decision"]["protocol_adoption"] != "adopt_development_candidate",
             "predecessor lacks a valid close or already met the stop condition")
    previous_plan_path, previous_plan, previous_plan_pin = display._plan_for_report(
        older.parent, display._read(older / "request.json")[0], proof["plan_sha256"])
    _require(previous_plan_path.parent.parent == older.parent and previous_plan_pin == previous_close["plan_sha256"]
             and plan["protocols"]["incumbent"]["sha256"] == previous_plan["protocols"]["incumbent"]["sha256"],
             "continuation did not retain the exact prior incumbent")
    iteration = {"round": number, "global_round": number + PRIOR_ROUNDS, "proposal_sha256": proposal_pin,
                 "proposal_path": str(path.relative_to(ROOT)), "proposal_revision": revision,
                 "rule_id": proposal["rule_id"], "dimension": proposal["dimension"],
                 "rationale": proposal["rationale_zh"], "prediction": proposal["falsifiable_prediction_zh"],
                 "protocol_sha256": {side: ref["sha256"] for side, ref in plan["protocols"].items()},
                 "previous_closed_sha256": previous_pin, "previous_controller_closure_sha256": proof_pin}
    return iteration, protocols


def build_round_report(round_dir, execution="execution-001", *, final_closure=None, expected_plan_sha256=None):
    """Read only a fixed new round, retaining whole proposal rationale and prediction."""
    round_dir, _ = coordinates(round_dir)
    _require(execution == "execution-001", "expected the single authorized execution directory")
    request, _ = display._read(round_dir / execution / "request.json", optional=True, live=final_closure is None)
    _, plan, plan_pin = display._plan_for_report(round_dir, request, expected_plan_sha256)
    iteration, _ = inspect_proposal(round_dir, plan)
    proof_pin = None
    if final_closure is not None:
        actual, proof_pin = display._read(round_dir / execution / "controller-closure.json")
        _require(actual == final_closure and actual["controller_os_exit"] == actual["awake_helper_os_exit"]
                 == actual["caffeinate_os_exit"] == 0 and actual["source_and_input_pins_verified"] is True,
                 "this round lacks the exact completed independent closure")
        ref = {"path": actual["independent_owned_closure_path"], "sha256": actual["independent_owned_closure_sha256"]}
        absence, _ = ten._read_ref(ref, round_dir / execution / "independent-owned-closure.json")
        _require(absence["verified"] is True and absence["closed_sha256"] == actual["closed_sha256"],
                 "owned absence is not verified for the same close record")
    # Reuse the audited renderer with an isolated call context, without changing
    # any old module globals, old scopes or artifacts.
    render = display._compatible(display.build_report, _environment=ten._environment,
                                 _preflight=lambda _: display._preflight(ten._ORIGIN), _compatible=ten._compatibility)
    output = render(round_dir, execution, final_closure=final_closure, expected_plan_sha256=plan_pin)
    report = json.loads(output["report.json"])
    report.update(schema="personal-memory/ten-round-fourcell-display/v1",
                  continuation_schema="personal-memory/prompt-rsi-extended-fourcell-display/v1",
                  iteration=iteration, controller_closure_sha256=proof_pin, frozen_plan_sha256=plan_pin,
                  closed_sha256=final_closure["closed_sha256"] if final_closure is not None else None)
    output["report.json"] = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    title = f"# Xarray RSI 新增第 {iteration['round']} 轮（总第 {iteration['global_round']} 轮）"
    md = output["report.zh.md"].replace("# Xarray · 公共执行环境修复后的四格对照", title, 1)
    md = md.replace("候选协议在 MEMORY 和 NONE 的实现与新复核提示中加入相同的边界验证指引。MEMORY 使用冻结的历史原卡。",
                    "每种协议各运行有卡和无卡。每格的实现与新复核共享该协议，MEMORY 使用同一份冻结历史原卡。", 1)
    proposal = ROOT / iteration["proposal_path"]
    md += (f"\n## 本轮候选\n\n- 规则 `{iteration['rule_id']}`，维度 `{iteration['dimension']}`。"
           f"\n- 提议依据。{iteration['rationale']}\n- 事前预测。{iteration['prediction']}\n"
           f"\n[冻结提案](<{proposal}>)\n")
    output["report.zh.md"] = md
    return output


def seal_round_report(round_dir):
    """Write one exclusive display version, after a completed independent round closure."""
    round_dir, number = coordinates(round_dir)
    execution = round_dir / "execution-001"
    closure, closure_pin = display._read(execution / "controller-closure.json")
    documents = build_round_report(round_dir, final_closure=closure)
    report = json.loads(documents["report.json"])
    _require(report["controller_status"] == "completed" and report["controller_closure_verified"] is True,
             "only independently completed rounds enter the sealed score display")
    directory = round_dir / "reporting-001"
    inputs = {str((execution / "controller-closure.json").relative_to(ROOT)): closure_pin,
              str((execution / "closed.json").relative_to(ROOT)): closure["closed_sha256"],
              str((execution / "request.json").relative_to(ROOT)): closure["request_sha256"],
              closure["plan_path"]: closure["plan_sha256"],
              closure["independent_owned_closure_path"]: closure["independent_owned_closure_sha256"],
              closure["metadata_audit_path"]: closure["metadata_audit_sha256"],
              str((CAMPAIGN / "authorization.json").relative_to(ROOT)): AUTHORIZATION_SHA256,
              report["iteration"]["proposal_path"]: report["iteration"]["proposal_sha256"]}
    outputs = {name: sha256(body.encode()).hexdigest() for name, body in documents.items()}
    _require(set(outputs) == ten._FILES and all(display._digest(ROOT / path) == pin for path, pin in inputs.items()),
             "display input or output roster differs from the round close")
    receipt = {"schema": "personal-memory/prompt-extended-round-display-receipt/v1",
               "status": "verified_read_only_display", "round": number, "global_round": number + PRIOR_ROUNDS,
               "input_sha256": inputs, "output_sha256": outputs}
    directory.mkdir(exist_ok=False)
    for name, text in documents.items():
        with (directory / name).open("x", encoding="utf-8") as stream:
            stream.write(text)
    _require(all(display._digest(directory / file) == pin for file, pin in outputs.items()),
             "written display bytes differ")
    path = directory / "receipt.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
    return {"path": str(path.relative_to(ROOT)), "sha256": display._digest(path)}


def _round_row(round_dir, number):
    summary = ten._round_summary(round_dir, number)
    execution = round_dir / "execution-001"
    if summary["status"] == "four_cells_closed":
        report, _ = display._read(round_dir / "reporting-001/report.json")
        closure, _ = display._read(execution / "controller-closure.json")
        receipt, _ = display._read(round_dir / "reporting-001/receipt.json")
        stop_condition = ("first_verified_formal_T_benefit" if summary["protocol_adoption"] == "adopt_development_candidate"
                          else "round_limit" if number == ROUND_LIMIT else None)
        _require(summary["global_round"] == number + PRIOR_ROUNDS
                 and report["continuation_schema"] == "personal-memory/prompt-rsi-extended-fourcell-display/v1"
                 and closure["round"] == receipt["round"] == number
                 and closure["global_round"] == receipt["global_round"] == number + PRIOR_ROUNDS
                 and closure["campaign_stop_condition"] == stop_condition
                 and closure["awake_helper_os_exit"] == closure["caffeinate_os_exit"] == 0,
                 "sealed display has incorrect continuation lineage")
        summary["cells"] = [{key: row[key] for key in ("cell_id", "state", "target", "regression", "roles")}
                            for row in report["cells"]]
        for row in summary["cells"]:
            row["roles"] = {role: {"stdin_submitted": item["stdin_submitted"],
                                    "original_card_sent": item["original_card_sent"]}
                            for role, item in row["roles"].items()}
        return summary
    stop, stop_pin = display._read(execution / "stopped-round-audit.json", optional=True)
    if stop is not None:
        closed, closed_pin = display._read(execution / "closed.json")
        _require(stop["schema"] == "personal-memory/prompt-extended-stopped-round-audit/v1"
                 and stop["round"] == number and stop["closed_sha256"] == closed_pin
                 and stop["controller_status"] == closed["status"] and closed["status"] != "completed"
                 and type(stop["actual_waits"]["controller_os_exit"]) is int
                 and stop["actual_waits"]["controller_os_exit"] != 0,
                 "stopped report lacks exact controller close and OS wait lineage")
        summary.update(status="reported_stopped", controller_status=stop["controller_status"],
                       registered_cell_prefix=stop["registered_cell_prefix"],
                       active_or_partial_cell=stop["active_or_partial_cell"], stopped_audit_sha256=stop_pin,
                       verified_registered_absence=stop["verified_registered_absence"],
                       active_or_partial_cleanup_unverified=stop["active_or_partial_cleanup_unverified"], credit=stop["credit"])
    elif summary["status"] == "not_started" and round_dir.is_dir():
        if any(path.is_file() for path in round_dir.glob("prepare-[0-9][0-9][0-9]/plan.json")):
            summary["status"] = "prepared_not_started"
    summary["global_round"] = number + PRIOR_ROUNDS
    return summary


def _pair_counts(rows):
    selectors = {"rule_memory": ("incumbent_memory", "candidate_memory"),
                 "rule_none": ("incumbent_none", "candidate_none"),
                 "card_candidate": ("candidate_none", "candidate_memory"),
                 "card_incumbent": ("incumbent_none", "incumbent_memory")}
    comparisons = {(False, True): "gain", (True, False): "reverse", (True, True): "both_pass", (False, False): "both_fail"}
    counts = {}
    for name, (before, after) in selectors.items():
        group = dict.fromkeys(("gain", "reverse", "both_pass", "both_fail", "missing"), 0)
        for row in rows:
            group[comparisons.get((row["T"][before], row["T"][after]), "missing")] += 1
        counts[name] = group
    return counts


def _classify(rows, previous_closed, previous_proof, incumbent, tested):
    verified, pending, stop, adopted = [], False, None, None
    for row in rows:
        if row["status"] == "four_cells_closed":
            candidate = row["protocol_sha256"]["candidate"]
            _require(not pending and stop is None and adopted is None and candidate not in tested
                     and candidate != incumbent and row["previous_closed_sha256"] == previous_closed
                     and row["previous_controller_closure_sha256"] == previous_proof
                     and row["protocol_sha256"]["incumbent"] == incumbent,
                     "sealed continuation breaks predecessor, novelty or stop policy")
            verified.append(row)
            tested.add(candidate)
            previous_closed, previous_proof = row["closed_sha256"], row["controller_closure_sha256"]
            if row["protocol_adoption"] == "adopt_development_candidate":
                adopted = row["round"]
        elif row["status"] == "reported_stopped":
            _require(not pending and stop is None and adopted is None, "stop record does not follow the closed prefix")
            stop = row
            pending = True
        else:
            if adopted is not None or stop is not None:
                _require(row["status"] == "not_started", "activity appears after the authorized stop condition")
            pending = True
    if adopted is not None:
        status = "STOPPED_FIRST_VERIFIED_T_PROTOCOL_GAIN"
    elif stop is not None:
        status = "STOPPED_CREDIT" if stop["controller_status"] == "stopped_credit_exhausted" else "STOPPED_INFRASTRUCTURE"
    elif len(verified) == ROUND_LIMIT:
        status = "COMPLETE_100_ADDITIONAL_ROUNDS"
    else:
        status = "INCOMPLETE"
    return status, verified, stop, adopted


def aggregate(campaign=CAMPAIGN):
    """Aggregate 0–100 added rounds without inventing measurements for idle slots."""
    _require(Path(campaign).absolute() == CAMPAIGN and CAMPAIGN.resolve() == CAMPAIGN,
             "expected the exact continuation campaign")
    auth = authorization({"path": str(CAMPAIGN / "authorization.json"), "sha256": AUTHORIZATION_SHA256})
    rows = [_round_row(CAMPAIGN / "rounds" / f"round-{number:03d}", number)
            for number in range(1, ROUND_LIMIT + 1)]
    old = predecessor_directory(1)
    previous_closed = display._digest(old / "closed.json")
    previous_proof = display._digest(old / "controller-closure.json")
    old_plan = display._plan_for_report(old.parent, display._read(old / "request.json")[0], None)[1]
    incumbent = old_plan["protocols"]["incumbent"]["sha256"]
    old_candidates = set()
    for number in range(1, PRIOR_ROUNDS + 1):
        proposal, _ = display._read(FIRST_CAMPAIGN / "proposals" / f"round-{number:03d}" / "proposal.json")
        old_candidates.add(proposal["protocols"]["candidate"]["sha256"])
    _require(len(old_candidates) == PRIOR_ROUNDS, "prior candidate identity roster differs")
    origin_plan, _ = display._read(ten._ORIGIN / "prepare-002/plan.json")
    tested = {cell["protocol_sha256"] for cell in origin_plan["cells"]} | old_candidates
    _require(len(tested) == PRIOR_ROUNDS + 2, "frozen origin and prior candidate identity roster differs")
    status, verified, stop, adopted = _classify(rows, previous_closed, previous_proof, incumbent, tested)
    submissions, checks = Counter(), Counter()
    for row in verified:
        submissions.update(row["verified_role_submissions"])
        checks.update(row["registered_validation"])
    summary = {"status": status, "scope": auth["target_case"], "additional_round_limit": ROUND_LIMIT,
               "prior_rounds_excluded": PRIOR_ROUNDS, "independently_closed_rounds": len(verified),
               "all_four_T_known_rounds": sum(row["formal_target_known"] for row in verified),
               "formal_scored_cells": sum(row["formal_scored_cells"] for row in verified),
               "first_verified_formal_T_adoption_round": adopted, "stopped_round": stop["round"] if stop else None,
               "round_stop_status": stop["controller_status"] if stop else None,
               "paired_T": _pair_counts(verified) if verified else None, "verified_role_submissions": dict(submissions),
               "registered_validation": dict(checks), "R_observation_only": True, "production_promoted": False}
    return _render(rows, summary)


def _render(rows, summary):
    stream = io.StringIO(newline="")
    fields = ["round", "global_round", "rule_id", "dimension", "cell_id", "status", "T", "R",
              "implementation_sent", "review_sent", "protocol_adoption", "report_receipt_sha256"]
    csv_writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    csv_writer.writeheader()
    lines = ["# Xarray RSI · 续跑结果", "",
             f"状态 `{summary['status']}`。本次新增独立闭合 {summary['independently_closed_rounds']} 轮，"
             f"其中 {summary['all_four_T_known_rounds']} 轮四格的正式 T 都已知。正式评分 {summary['formal_scored_cells']} 格。",
             "", "这是同一道公开开发后题的连续规则搜索。每轮有四个独立求解单元。R 单独观察。"
             "实际包提交由两个角色各自的凭证核验，模型是否在推理中采用卡片未观测。", "",
             "| 新增轮 | 总轮 | 规则或当前状态 | 现行 N T/R | 候选 M T/R | 候选 N T/R | 现行 M T/R | 采纳 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in rows:
        if row["status"] == "not_started":
            continue
        scores = [f"{ten._show(row['T'][cell])}/{ten._show(row['R'][cell])}" if cell in row["T"] else "—"
                  for cell in CELL_ORDER]
        label = row.get("rule_id", row["status"])
        lines.append("| " + " | ".join([str(row["round"]), str(row["global_round"]), label, *scores,
                                         row.get("protocol_adoption", "—")]) + " |")
        for cell in row.get("cells", []):
            delivery = {}
            for role in ("implementation", "review"):
                receipt = cell["roles"].get(role)
                sent = "unverified"
                if receipt and receipt["stdin_submitted"] is True:
                    sent = "original_card" if receipt["original_card_sent"] else "empty"
                delivery[f"{role}_sent"] = sent
            csv_writer.writerow({**{key: row[key] for key in ("round", "global_round", "rule_id", "dimension",
                                                               "protocol_adoption", "report_receipt_sha256")},
                                 "cell_id": cell["cell_id"], "status": cell["state"],
                                 "T": ten._show(cell["target"]), "R": ten._show(cell["regression"]), **delivery})
    lines += ["", "U 表示已闭合格的正式结果未知。— 表示此轮缺少已封存结果。"
              "候选协议的有卡增益按候选 M/N 配对，规则停跑条件按新旧 M 和 NONE 反转共同判断。"]
    if summary["paired_T"] is not None:
        lines += ["", "| 正式 T 配对 | 增益 | 反转 | 双过 | 双败 | 缺测 |", "| --- | --- | --- | --- | --- | --- |"]
        labels = {"rule_memory": "新旧规则（有卡）", "rule_none": "新旧规则（无卡）",
                  "card_candidate": "候选规则（有卡对无卡）", "card_incumbent": "现行规则（有卡对无卡）"}
        for name, matches in summary["paired_T"].items():
            counts = " | ".join(str(matches[key]) for key in ("gain", "reverse", "both_pass", "both_fail", "missing"))
            lines.append(f"| {labels[name]} | {counts} |")
        deliveries = summary["verified_role_submissions"]
        checks = summary["registered_validation"]
        lines += ["", f"实际角色提交为原卡 {deliveries.get('memory', 0)} 次、空包 {deliveries.get('empty', 0)} 次。"
                  f"注册公开验证 {checks.get('registered_checks', 0)} 项、运行 {checks.get('runs', 0)} 次，"
                  f"前后可信配对 {checks.get('proven_pairs', 0)} 项、配对未知 {checks.get('unknown_pairs', 0)} 项。"]
    if summary["stopped_round"] is not None:
        stop = rows[summary["stopped_round"] - 1]
        lines += ["", f"停止发生在新增第 {stop['round']} 轮，记录的状态为 `{stop['controller_status']}`，"
                  f"执行中的格为 `{stop['active_or_partial_cell'] or '—'}`。本轮保留停止证据，未计入闭合配对。"]
        if stop["active_or_partial_cleanup_unverified"]:
            lines[-1] += "活动或未完整入账格的资源清理仍待独立核验。"
    return {"report.zh.md": "\n".join(lines) + "\n", "cells.csv": stream.getvalue(),
            "report.json": json.dumps({**summary, "rounds": rows}, ensure_ascii=False, indent=2) + "\n"}
