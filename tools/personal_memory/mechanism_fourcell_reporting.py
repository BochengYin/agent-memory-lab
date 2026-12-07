"""Render the verified Xarray four-cell trial from local metadata only."""

from __future__ import annotations

import csv
import io
import json
import re
from hashlib import sha256
from pathlib import Path

CELL_ORDER = ("incumbent_none", "candidate_memory", "candidate_none", "incumbent_memory")
_ROLES = ("implementation", "review")
_EXECUTION = re.compile(r"execution-[0-9]{3}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_REPO_ROOT = Path(__file__).resolve().parents[2]
_MAX_METADATA_BYTES = 32 * 1024 * 1024
_SCHEMA = "personal-memory/four-cell-protocol/v1"
_CASE = "xarray/codex/rel-7220"
_EMPTY_SHA256 = sha256(b"").hexdigest()
_EVIDENCE_FILES = {
    "request.json", "result.json", "implementation.json", "review.json",
    "independent-audit.json", "validation/implementation-validation.json", "validation/review-validation.json",
    "evaluation/request.json", "evaluation/result.json", "evaluation/diagnostics.json",
    "evaluation/diagnostics-receipt.json",
}
_ARM_LABEL = {
    "incumbent_none": "现行协议 · NONE",
    "candidate_memory": "候选协议 · MEMORY",
    "candidate_none": "候选协议 · NONE",
    "incumbent_memory": "现行协议 · MEMORY",
}


def decide(target_by_cell: dict[str, bool | None], *, closure_verified: bool) -> dict:
    """Summarize the two approved comparisons from independently verified T values."""
    if set(target_by_cell) != set(CELL_ORDER) or any(
        value is not None and type(value) is not bool for value in target_by_cell.values()
    ):
        raise ValueError("decision requires exactly four typed target outcomes")
    old_none, new_memory, new_none, old_memory = (target_by_cell[key] for key in CELL_ORDER)
    all_target_known = all(type(value) is bool for value in target_by_cell.values())
    none_reverse = None if old_none is None or new_none is None else old_none is True and new_none is False
    memory_gain = None if old_memory is None or new_memory is None else old_memory is False and new_memory is True
    protocol = "inconclusive"
    if closure_verified and all_target_known:
        protocol = "meets_development_adoption_rule" if memory_gain and not none_reverse else "does_not_meet_rule"
    card = "inconclusive"
    if closure_verified and type(new_memory) is type(new_none) is bool:
        card = {
            (True, False): "candidate_card_gain",
            (False, True): "candidate_card_reverse",
            (True, True): "both_pass",
            (False, False): "both_fail",
        }[(new_memory, new_none)]
    return {
        "all_target_known": all_target_known,
        "candidate_vs_incumbent_memory_gain": memory_gain,
        "candidate_vs_incumbent_none_reverse": none_reverse,
        "protocol_development_decision": protocol,
        "candidate_memory_vs_none": card,
    }


_PROTOCOL_DECISION = {
    "meets_development_adoption_rule": "满足本次开发范围的协议采纳条件",
    "does_not_meet_rule": "未达到协议采纳条件，保留现行协议",
    "inconclusive": "正式 T 证据尚不齐全，协议采纳结论待定",
}
_CARD_DECISION = {
    "candidate_card_gain": "候选协议下，有卡 T 通过、无卡 T 失败，观察到一对卡片特异增益",
    "candidate_card_reverse": "候选协议下，有卡 T 失败、无卡 T 通过，观察到一对反转",
    "both_pass": "候选协议下，两格 T 都通过，本次配对未观察到卡片特异增益",
    "both_fail": "候选协议下，两格 T 都失败，本次配对未观察到卡片特异增益",
    "inconclusive": "候选协议下的有卡和无卡 T 尚无完整的已核验配对",
}
_CELL_STATE = {
    "pending": "未见启动登记",
    "registered_unverified": "已登记，正式结果待核验",
    "scored": "正式评分已核验",
    "closed_unscored": "已停止，正式评分未知",
}


def _token(value) -> str:
    return str(value).replace("\n", " ").replace("\r", " ").replace("|", "\\|")[:240]


def _bytes(path: Path) -> bytes | None:
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"metadata is outside its ordinary coordinate: {path.name}")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"metadata must be an ordinary file: {path.name}")
    with path.open("rb") as handle:
        raw = handle.read(_MAX_METADATA_BYTES + 1)
    if len(raw) > _MAX_METADATA_BYTES:
        raise ValueError(f"metadata exceeds the reporting byte limit: {path.name}")
    return raw


def _read(path: Path, *, live: bool = False) -> tuple[dict | None, str | None]:
    raw = _bytes(path)
    if raw is None:
        return None, None
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        if live:
            return None, None
        raise
    if type(document) is not dict:
        raise ValueError(f"metadata must be a JSON object: {path.name}")
    return document, sha256(raw).hexdigest()


def _pin_matches(raw: bytes | None, expected: str) -> bool:
    return (isinstance(expected, str) and _SHA256.fullmatch(expected) is not None
            and raw is not None and sha256(raw).hexdigest() == expected)


def _check_evidence(directory: Path, evidence: dict) -> dict[str, str]:
    checked = {}
    for name, expected in evidence.items():
        if not isinstance(name, str):
            raise ValueError("cell evidence filename must be a string")
        recorded = Path(name)
        if recorded.as_posix() in _EVIDENCE_FILES:
            relative = recorded.as_posix()
        else:
            recorded = _REPO_ROOT / recorded
            try:
                relative = recorded.relative_to(directory).as_posix()
            except ValueError:
                raise ValueError("cell evidence pin escapes its cell directory") from None
        if relative not in _EVIDENCE_FILES or relative in checked:
            raise ValueError("cell evidence pin refers to unapproved or repeated metadata")
        if not _pin_matches(_bytes(directory / relative), expected):
            raise ValueError("cell evidence digest mismatch")
        checked[relative] = expected
    return checked


def _check_controller(plan_pin, request, closed, closed_pin, final_closure):
    if request is not None and (request.get("schema") != _SCHEMA or request.get("plan_sha256") != plan_pin):
        raise ValueError("controller registration differs from the frozen plan")
    if closed is not None and (request is None or closed.get("schema") != _SCHEMA
                               or closed.get("plan_sha256") != plan_pin):
        raise ValueError("controller close differs from its registered plan")
    if final_closure is None:
        return False
    if (closed is None or final_closure.get("plan_sha256") != plan_pin
            or final_closure.get("closed_sha256") != closed_pin
            or type(final_closure.get("controller_os_exit")) is not int
            or type(request.get("os_pid")) is not int or request["os_pid"] <= 0
            or final_closure.get("controller_pid") != request["os_pid"]
            or final_closure.get("independent_pid_query_empty") is not True
            or final_closure.get("owned_absence_verified") is not True):
        raise ValueError("independent close does not verify this controller and registered resources")
    return True


def _closed_cell_index(closed: dict | None) -> dict:
    indexed = {}
    rows = closed.get("cells", []) if closed is not None else []
    if not isinstance(rows, list):
        raise ValueError("controller close cells must be a list")
    for expected, row in zip(CELL_ORDER, rows):
        if not isinstance(row, dict) or row.get("cell_id") != expected:
            raise ValueError("controller close does not list the expected started prefix")
        indexed[expected] = row
    if len(indexed) != len(rows):
        raise ValueError("controller close has unexpected additional cells")
    return indexed


def _typed_bool(value):
    return value if type(value) is bool else None


def _plan_cells(plan: dict) -> dict[str, dict]:
    if plan.get("schema") != _SCHEMA or [cell["cell_id"] for cell in plan["cells"]] != list(CELL_ORDER):
        raise ValueError("frozen plan differs from the approved four-cell roster")
    cells = {cell["cell_id"]: cell for cell in plan["cells"]}
    card = plan["original_card"]
    for name, cell in cells.items():
        protocol, arm = name.split("_", 1)
        native, case = cell["native_plan"], cell["case"]
        if (cell["protocol"] != protocol or cell["arm"] != arm or case["case_id"] != _CASE
                or case["repo_id"] != "xarray" or case["task_id"] != "rel-7220"
                or native["model"] != plan["model"] or native["evaluation_seconds"] != plan["evaluation_seconds"]
                or not _SHA256.fullmatch(cell["protocol_sha256"])
                or (cell["protocol_sha256"] == _EMPTY_SHA256) != (protocol == "incumbent")):
            raise ValueError("frozen arm identity, condition, model or evaluator differs")
        exposure = case["exposure"][arm]
        if set(exposure) != set(_ROLES):
            raise ValueError("frozen packet must bind implementation and independent review")
        for role in exposure.values():
            expected_ids = [card["source_task_id"]] if arm == "memory" else []
            expected_hashes = [card["card_content_sha256"]] if arm == "memory" else []
            if (role["card_source_ids"] != expected_ids or role["card_sha256s"] != expected_hashes
                    or not _SHA256.fullmatch(role["stdin_sha256"]) or not _SHA256.fullmatch(role["sha256"])
                    or (role["sha256"] == _EMPTY_SHA256) != (arm == "none")):
                raise ValueError("frozen role packet does not match the approved arm and card")
    if cells["candidate_memory"]["protocol_sha256"] != cells["candidate_none"]["protocol_sha256"]:
        raise ValueError("candidate prompts do not share one verification protocol")
    for arm in ("none", "memory"):
        incumbent, candidate = (cells[f"{protocol}_{arm}"]["case"]["exposure"][arm]
                                for protocol in ("incumbent", "candidate"))
        for role in _ROLES:
            if (incumbent[role]["sha256"] != candidate[role]["sha256"]
                    or incumbent[role]["stdin_sha256"] == candidate[role]["stdin_sha256"]):
                raise ValueError("protocol comparison changed the memory packet or reused its old stdin")
    return cells


def _method(plan: dict) -> dict:
    model = plan["model"]
    card = plan["original_card"]
    method = {
        "case_id": _CASE, "original_source_task_id": card["source_task_id"],
        "model": model["model"], "effort": model["effort"],
        "capture_new_cards": plan["capture_new_cards"], "development_only": plan["development_only"],
    }
    if method["capture_new_cards"] is not False or method["development_only"] is not True:
        raise ValueError("frozen method differs from the approved development confirmation")
    for key in ("solver_seconds", "review_reserve_seconds", "evaluation_seconds"):
        value = plan[key]
        if type(value) is not int or value <= 0:
            raise ValueError("frozen method has an invalid time budget")
        method[key] = value
    return method


def _role(directory, name, role, evidence, validation_row, exposure, *, candidate, expected_ids):
    terminal, terminal_pin = _read(directory / f"{name}.json")
    if (terminal_pin is None or terminal_pin != evidence.get(f"{name}.json")
            or terminal_pin != role.get("receipt_sha256") or terminal.get("role") != name
            or terminal.get("stdin_sha256") != exposure["stdin_sha256"]
            or terminal.get("memory_sha256") != exposure["sha256"]
            or role.get("stdin_submitted") is not terminal.get("stdin_submitted")):
        raise ValueError("role terminal differs from its exact exposure and independent audit")
    submitted = _typed_bool(role.get("stdin_submitted"))
    packet = role.get("packet")
    expected_packet = {"memory_ids": expected_ids, "content_sha256": exposure["sha256"]} if submitted is True else None
    if type(submitted) is not bool or packet != expected_packet:
        raise ValueError("role terminal did not bind its approved memory packet")
    validation_file = f"validation/{name}-validation.json"
    validation, pin = _read(directory / validation_file)
    if (pin is None or pin != evidence.get(validation_file) or pin != validation_row.get("sha256")
            or pin != terminal.get("validation_receipt_sha256")
            or validation.get("scope") != "local_research_only" or validation.get("role") != name
            or validation.get("semantic_use_inferred") is not False
            or validation.get("stdin_sha256") != exposure["stdin_sha256"]
            or validation.get("memory_sha256") != exposure["sha256"]
            or any(validation.get(key) != validation_row.get(key) for key in ("status", "command_count", "truncated"))):
        raise ValueError("role validation differs from the sealed exposure projection")
    commands = validation_row.get("command_count")
    if commands is not None and (type(commands) is not int or commands < 0):
        raise ValueError("invalid command count in role metadata")
    observed_message = None
    if validation.get("stdout_jsonl_valid") is True and validation_row.get("status") != "projection_failed":
        message = validation.get("final_agent_message")
        observed_message = isinstance(message, str) and bool(message.strip())
    return {
        "stdin_submitted": submitted,
        "original_card_sent": bool(expected_ids) if submitted is True else False,
        "candidate_protocol_sent": candidate and submitted,
        "final_message_observed": observed_message,
        "summary_present": False if candidate and observed_message is False else None,
        "commands_observed": commands,
        "validation_projection": validation_row["status"],
        "validation_sha256": pin,
    }


def _load_cell(execution, plan_cell, closed_cell, *, execution_closed, original):
    cell, protocol, arm = (plan_cell[key] for key in ("cell_id", "protocol", "arm"))
    directory = execution / "cells" / cell / "xarray" / arm
    request, request_pin = _read(directory / "request.json", live=not execution_closed)
    audit, audit_pin = _read(directory / "independent-audit.json", live=not execution_closed)
    if closed_cell is not None and closed_cell != audit:
        raise ValueError("controller close cell differs from its independent audit")
    state = "pending" if request is None else "closed_unscored" if execution_closed else "registered_unverified"
    row = {
        "cell_id": cell, "protocol": protocol, "arm": arm, "state": state,
        "target": None, "regression": None, "roles": {},
        "independent_audit_sha256": audit_pin, "formal_evaluation_sha256": None,
        "diagnostics_receipt_sha256": None,
    }
    if audit is None:
        return row
    if (request is None or audit.get("request_sha256") != request_pin
            or audit.get("cell_id") != cell or audit.get("protocol") != protocol
            or audit.get("case_id") != _CASE or audit.get("arm") != arm
            or audit.get("directory") != str(directory.relative_to(_REPO_ROOT))
            or audit.get("owned_absence_verified") is not True):
        raise ValueError("independent cell audit is not bound to this registered cell")
    evidence = _check_evidence(directory, audit["evidence_pins"])
    if evidence.get("request.json") != request_pin:
        raise ValueError("independent cell audit omitted its exact registration")
    roles, validation = audit["roles"], audit["validation"]
    if not set(roles) <= set(_ROLES) or roles.keys() != validation.keys():
        raise ValueError("independent cell audit and validation record different roles")
    expected_ids = [original["memory_id"]] if arm == "memory" else []
    expected_selection = [{"memory_id": original["memory_id"], "source_task_id": original["source_task_id"],
                           "content_sha256": original["card_content_sha256"]}] if arm == "memory" else []
    if audit.get("selected") != expected_selection:
        raise ValueError("audit selection differs from the authorized original card")
    row["roles"] = {name: _role(directory, name, roles[name], evidence, validation[name],
                                plan_cell["case"]["exposure"][arm][name],
                                candidate=protocol == "candidate", expected_ids=expected_ids) for name in roles}
    if audit.get("diagnostic_receipt_sha256") is not None:
        receipt, diagnostic_pin = _read(directory / "evaluation/diagnostics-receipt.json")
        if (diagnostic_pin is None or diagnostic_pin != evidence.get("evaluation/diagnostics-receipt.json")
                or diagnostic_pin != audit["diagnostic_receipt_sha256"]
                or receipt.get("schema") != "local-evaluator-failure-diagnostics/v1"
                or receipt.get("scope") != "local_research_only"
                or receipt.get("diagnostics_sha256") != evidence.get("evaluation/diagnostics.json")
                or receipt.get("score_receipt_sha256") != audit.get("evaluation_receipt_sha256")
                or receipt.get("target") is not audit.get("target")
                or receipt.get("regression") is not audit.get("regression")):
            raise ValueError("diagnostics receipt differs from the independent cell audit")
        row["diagnostics_receipt_sha256"] = diagnostic_pin
    if audit.get("status") != "scored":
        row["state"] = "closed_unscored"
        return row
    evaluation_pin = evidence.get("evaluation/result.json")
    evaluation, observed_pin = _read(directory / "evaluation/result.json")
    if (evaluation_pin is None or evaluation_pin != observed_pin or evaluation_pin != audit.get("evaluation_receipt_sha256")
            or row["diagnostics_receipt_sha256"] is None
            or evaluation.get("target") is not audit.get("target")
            or evaluation.get("regression") is not audit.get("regression")
            or set(row["roles"]) != set(_ROLES) or type(audit.get("target")) is not bool
            or (audit.get("regression") is not None and type(audit["regression"]) is not bool)
            or audit.get("credit_stop") is not False):
        raise ValueError("formal cell score lacks matching evaluation and independent role receipts")
    for role in row["roles"].values():
        if role["stdin_submitted"] is not True or role["original_card_sent"] is not bool(expected_ids):
            raise ValueError("scored cell role did not receive its approved packet")
    row.update(state="scored", target=audit["target"], regression=audit.get("regression"),
               formal_evaluation_sha256=evaluation_pin)
    return row


def _decisions(rows, *, closure_verified, controller_status):
    decision = decide({row["cell_id"]: row["target"] if row["state"] == "scored" else None for row in rows},
                      closure_verified=closure_verified)
    if controller_status != "completed":
        decision["protocol_development_decision"] = "inconclusive"
    return decision


def _check_closed_decision(closed, rows):
    decisions = _decisions(rows, closure_verified=True, controller_status=closed["status"])
    protocol = {"meets_development_adoption_rule": "adopt_development_candidate",
                "does_not_meet_rule": "retain_incumbent", "inconclusive": "inconclusive"}
    card = {"candidate_card_gain": "gain", "candidate_card_reverse": "reverse",
            "both_pass": "tie", "both_fail": "tie", "inconclusive": "unknown"}
    expected = {"protocol_adoption": protocol[decisions["protocol_development_decision"]],
                "memory_benefit": card[decisions["candidate_memory_vs_none"]],
                "targets": {row["cell_id"]: row["target"] for row in rows},
                "all_four_T_known": decisions["all_target_known"],
                "regression_used_for_adoption": False, "production_promoted": False}
    if (closed.get("decision") != expected or closed.get("production_promoted") is not False
            or type(closed.get("new_cards_written")) is not int or closed["new_cards_written"] != 0):
        raise ValueError("controller decision or writeback differs from the audited formal results")


def build_report(campaign: Path, execution_name: str, *, final_closure: dict | None = None) -> dict[str, str]:
    """Return the Chinese Markdown, machine-readable JSON, and CSV, without writing artifacts."""
    if not isinstance(execution_name, str) or not _EXECUTION.fullmatch(execution_name):
        raise ValueError("expected execution-NNN directory name")
    campaign = Path(campaign).resolve(strict=True)
    execution = campaign / execution_name
    plan, plan_pin = _read(campaign / "prepare-001" / "plan.json")
    if plan is None:
        raise ValueError("four-cell plan has not been frozen")
    request, _ = _read(execution / "request.json", live=final_closure is None)
    closed, closed_pin = _read(execution / "closed.json", live=final_closure is None)
    closure_verified = _check_controller(plan_pin, request, closed, closed_pin, final_closure)
    method = _method(plan)
    cell_plan = _plan_cells(plan)
    indexed = _closed_cell_index(closed)
    rows = [_load_cell(execution, cell_plan[key], indexed.get(key), execution_closed=closed is not None,
                       original=plan["original_card"]) for key in CELL_ORDER]
    if closed is not None:
        if {row["cell_id"] for row in rows if row["state"] == "scored"} - indexed.keys():
            raise ValueError("verified score was omitted from the controller close")
        _check_closed_decision(closed, rows)
    status = closed.get("status") if closed is not None else None
    if closure_verified:
        description = f"已核验控制器实际退出码 {final_closure['controller_os_exit']} 与登记资源清理。终态为 `{_token(status)}`。"
    elif closed is not None:
        description = "控制器已写出终止记录。独立 OS 退出与资源清理凭证待核验。"
    else:
        description = "目前只有阶段性记录。结论待正式评分及独立关闭凭证。"
    provenance = {"冻结计划": plan_pin}
    if closed_pin is not None:
        provenance["控制器终止记录"] = closed_pin
    provenance["候选协议"] = cell_plan["candidate_memory"]["protocol_sha256"]
    return _render({"schema": "personal-memory/fourcell-report/v1", "execution": execution_name,
                    "controller_closure_verified": closure_verified, "controller_status": status,
                    "closure_description": description, "method": method, "provenance": provenance, "cells": rows})


def _formal(value, status: str) -> str:
    if status == "pending":
        return "—"
    return "P" if value is True else "F" if value is False else "U"


def _observed(value) -> str:
    return "已核验" if value is True else "无" if value is False else "未知"


def _summary(role, *, requested: bool) -> str:
    if not requested:
        return "无新增摘要要求"
    if role.get("summary_present") is False:
        return "摘要缺失（未见最终消息）"
    if role.get("final_message_observed") is True:
        return "已观察到最终消息，摘要完整性未核验"
    return "摘要未知"


def _role_note(role, *, candidate: bool) -> str:
    if not role:
        return "无独立角色回执"
    sent = role.get("stdin_submitted")
    card = role.get("original_card_sent")
    count = role.get("commands_observed")
    commands = "命令记录未知" if count is None else f"观察到 {count} 条命令记录"
    return (f"输入提交 {_observed(sent)} · 原卡 {_observed(card)}"
            f" · 候选提示 {_observed(role.get('candidate_protocol_sent'))}"
            f" · {_summary(role, requested=candidate)} · {commands}")


def _render(snapshot: dict) -> dict[str, str]:
    """Serialize an exact normalized metadata snapshot; this function performs no I/O."""
    rows = snapshot["cells"]
    if [row["cell_id"] for row in rows] != list(CELL_ORDER):
        raise ValueError("report cell roster differs from the approved execution order")
    decision = _decisions(rows, closure_verified=snapshot["controller_closure_verified"],
                          controller_status=snapshot["controller_status"])
    lines = ["# Xarray 验证协议 · 四格对照", "", snapshot["closure_description"], "",
             "候选协议在 MEMORY 和 NONE 的实现与新复核提示中加入相同的边界验证指引。MEMORY 使用冻结的历史原卡。", "",
             "| 测试格 | 状态 | 修复后 T | R |", "| --- | --- | --- | --- |"]
    for row in rows:
        cell, state = row["cell_id"], row["state"]
        t = _formal(row["target"], state)
        r = _formal(row["regression"], state)
        lines.append(f"| {_ARM_LABEL[cell]} | {_CELL_STATE[state]} | {t} | {r} |")
    lines += ["", f"**候选协议**。{_PROTOCOL_DECISION[decision['protocol_development_decision']]}。",
              f"**候选协议内的卡片对照**。{_CARD_DECISION[decision['candidate_memory_vs_none']]}。", "",
              "协议采纳要求四格 T 已知、候选 MEMORY 相对现行 MEMORY 从失败变通过，并且 NONE 没有从通过变失败。R 独立观察。", "",
              "## 输入与执行证据", "",
              "| 测试格 | 实现回执 | 新复核回执 | 本地评估诊断凭证 |", "| --- | --- | --- | --- |"]
    for row in rows:
        cell = row["cell_id"]
        notes = [_role_note(row["roles"].get(role), candidate=cell.startswith("candidate_")) for role in _ROLES]
        diagnostics = "已核验" if row["diagnostics_receipt_sha256"] else "无已核验凭证"
        lines.append(f"| {_ARM_LABEL[cell]} | {' | '.join(notes)} | {diagnostics} |")
    lines += ["", "提交凭证表明内容进入相应角色的标准输入。最终消息、命令计数和本地诊断只记录已观察的过程。卡片是否参与实际推理未测量。T/R 来自正式本机评估。", "",
              "## 方法", ""]
    method = snapshot["method"]
    lines += [f"- 任务 `{_token(method['case_id'])}`，原卡来源 `{_token(method['original_source_task_id'])}`。"
              f"Codex `{_token(method['model'])}`，effort `{_token(method['effort'])}`。",
              f"- 实现和新复核共用 {method['solver_seconds']} 秒，独立复核保留 {method['review_reserve_seconds']} 秒。"
              f"正式本机评估限时 {method['evaluation_seconds']} 秒。",
              "- 单题开发确认，研究侧曾观察失败与历史卡。结论限于这次四格。生产规则的修改需要另行验证。",
              "- P 表示通过，F 表示失败，U 表示未知，— 表示未见该格启动登记。"]
    if snapshot.get("provenance"):
        lines.extend(f"- {_token(key)} SHA-256 `{_token(pin)}`。" for key, pin in snapshot["provenance"].items())

    csv_buffer = io.StringIO(newline="")
    writer = csv.writer(csv_buffer, lineterminator="\n")
    role_fields = ("stdin_submitted", "original_card_sent", "candidate_protocol_sent",
                   "final_message_observed", "summary_present", "commands_observed")
    writer.writerow(["cell", "state", "T", "R", "diagnostics_receipt_sha256",
                     *(f"{role}_{key}" for role in _ROLES for key in role_fields)])
    for row in rows:
        state = row["state"]
        t = _formal(row["target"], state)
        r = _formal(row["regression"], state)
        values = (row["roles"].get(role, {}).get(key) for role in _ROLES for key in role_fields)
        fields = (str(value).lower() if type(value) is bool else value for value in values)
        writer.writerow([row["cell_id"], state, "" if t == "—" else t, "" if r == "—" else r,
                         row["diagnostics_receipt_sha256"], *fields])

    return {
        "report.zh.md": "\n".join(lines) + "\n",
        "results.csv": csv_buffer.getvalue(),
        "report.json": json.dumps({**snapshot, "decision": decision}, ensure_ascii=False, indent=2) + "\n",
    }
