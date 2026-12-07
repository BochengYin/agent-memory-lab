"""Close and display the two-segment round using independent exact ownership evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_continuation as core
from . import mechanism_campaign_reporting as display
from . import prompt_campaign_close as close


SUFFIX_REPORT = core.EPOCH / "reporting-001"
ROUND = core.ROUND
_require = core.require


def _prior_directory(number):
    if number == ROUND + 1:
        return core.absolute(core.SUFFIX)
    return display.predecessor_directory(number)


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    if number != ROUND + 1:
        return display.inspect_proposal(round_dir, plan)
    display.authorization(plan["authorization"])
    predecessor = core.verified_stitch()
    path, revision = display._proposal_source(round_dir, plan["proposal"])
    proposal = core.load(plan["proposal"], path)
    _require(proposal["round"] == plan["round_number"] == number
             and type(proposal.get("revision", 1)) is int and proposal.get("revision", 1) == revision
             and proposal["protocols"] == plan["protocols"]
             and set(plan["protocols"]) == {"incumbent", "candidate"}
             and plan["previous_completed"] == proposal["source_previous_closed"] == predecessor.closed_ref
             and plan["previous_external_closure"] == proposal["source_previous_external_closure"] == predecessor.closure_ref,
             "round 20 did not bind the verified two-segment predecessor and retained incumbent")
    old_proposal, _ = display._proposal_source(core.absolute(core.ROUND_DIR), predecessor.plan["proposal"])
    old_incumbent = core._verify(predecessor.plan["protocols"]["incumbent"], old_proposal.with_name("incumbent.txt"))
    protocols = {}
    for side, ref in plan["protocols"].items():
        filename = path.with_name(f"{side}.txt")
        core._verify(ref, filename)
        raw = core._read(filename)
        _require(len(raw) <= 16 * 1024 and core.file_ref(filename) == ref, "bound protocol content differs")
        protocols[side] = raw.decode("utf-8")
    _require(plan["protocols"]["incumbent"]["sha256"] == predecessor.plan["protocols"]["incumbent"]["sha256"]
             and protocols["incumbent"].encode() == core._read(old_incumbent),
             "round 20 changed the incumbent bytes")
    _require(protocols["candidate"].strip() and protocols["incumbent"] != protocols["candidate"],
             "candidate must be a new nonempty rule")
    return {
        "round": number, "global_round": number + display.PRIOR_ROUNDS,
        "proposal_sha256": plan["proposal"]["sha256"], "proposal_path": plan["proposal"]["path"],
        "proposal_revision": revision, "rule_id": proposal["rule_id"], "dimension": proposal["dimension"],
        "rationale": proposal["rationale_zh"], "prediction": proposal["falsifiable_prediction_zh"],
        "protocol_sha256": {side: ref["sha256"] for side, ref in plan["protocols"].items()},
        "previous_closed_sha256": predecessor.closed_ref["sha256"],
        "previous_controller_closure_sha256": predecessor.closure_ref["sha256"],
        "previous_closure_scope": "verified_two_segment_round",
    }, protocols


def _paid_files():
    _, admission, original_plan, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original_plan)
    return frozenset(freeze["paid_sources"])


def _go_checker():
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS, predecessor_directory=_prior_directory)
    return core.isolated(close._check_go, reporting=facade, PAID_FILES=_paid_files())


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    plan_path = core.absolute(plan_path)
    round_dir, number = display.coordinates(plan_path.parent.parent)
    core._next_number(number)
    inspect_proposal(round_dir, plan)
    go_path = round_dir / "launch-go.json"
    authority = display.authorization(plan["authorization"])
    pins = _go_checker()(round_dir, number, go_path, go_pin, plan_path, plan, plan_pin, authority)
    _require(all(pins.get(str(path)) == core.file_ref(path)["sha256"] for path in core.SOURCE_PATHS),
             "ordinary continuation GO lacks an exact new operational source pin")
    if number == ROUND + 1:
        verified_stitched_report()
    return pins


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    round_dir, number = display.coordinates(round_dir)
    core._next_number(number)
    request = core.load(core.file_ref(round_dir / "execution-001/request.json"))
    path = core.absolute(request["plan_path"])
    plan = core.load(core.reference(path.relative_to(core.ROOT), request["plan_sha256"]), path)
    _require(core.absolute(launch_go_path) == round_dir / "launch-go.json", "wrong normal-round GO location")
    preflight_round_go(path, request["plan_sha256"], launch_go_sha256, plan)
    campaign = core._native()
    _, admission, original_plan, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original_plan)
    history, _, _ = core.native_epoch(campaign, freeze)
    proposal = campaign._pinned(plan["proposal"])
    facade = SimpleNamespace(coordinates=display.coordinates, authorization=display.authorization,
                             inspect_proposal=inspect_proposal, PRIOR_ROUNDS=display.PRIOR_ROUNDS,
                             ROUND_LIMIT=display.ROUND_LIMIT)
    freeze_round = core.isolated(close._freeze, PAID_FILES=frozenset(freeze["paid_sources"]))
    adapted = core.isolated(close.close_round, reporting=facade, _freeze=freeze_round, _check_go=_go_checker(),
                            _history=lambda _: history(proposal)[1])
    execution = round_dir / "execution-001"
    terminal_ref = core.file_ref(execution / "closed.json")
    terminal = core.load(terminal_ref)
    active = next((cell for cell in plan["cells"] if cell["cell_id"] == terminal["active_or_partial_cell"]), None)
    record, diagnostic_status = core.guard_diagnostic(
        execution / "source-guard-stop.json", error_type=terminal["error_type"],
        controller_status=terminal["status"], identity=core.cell_identity(plan, active) if active else None,
        guard_pin=freeze["auxiliary_sources"][str(core.GUARD_SOURCE)])
    result = adapted(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                     launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)
    if terminal["status"] != "completed" and diagnostic_status != "not_observed":
        try:
            core.write_new(execution / "source-guard-stopped-audit.json",
                           {"schema": "personal-memory/prompt-rsi-protected-source-guard-stop/v1",
                            "controller_closed": terminal_ref, "source_guard_diagnostic": record,
                            "source_guard_diagnostic_status": diagnostic_status,
                            "stopped_round_audit": core.file_ref(execution / "stopped-round-audit.json"),
                            "separate_reauthorization_required": True, "automatic_retry_or_admission": False})
        except (OSError, ValueError):
            result = {**result, "source_guard_stop_auxiliary_write_failed": True}
    return result


def seal_round_report(round_dir):
    core._next_number(display.coordinates(round_dir)[1])
    inspect = core.isolated(display.build_round_report, inspect_proposal=inspect_proposal)
    return core.isolated(display.seal_round_report, build_round_report=inspect)(round_dir)


def _true_suffix_waits(execution, wait_args, go_ref, admission, request, request_ref):
    waits = close._waits(*wait_args)
    launch_ref = core.file_ref(execution / "launch.json")
    launch = core.load(launch_ref)
    awake_start_ref = core.file_ref(execution / "owned-awake-request.json")
    awake_start = core.load(awake_start_ref)
    awake_ref = core.file_ref(execution / "owned-awake-closed.json")
    awake = core.load(awake_ref)
    pid = request["os_pid"]
    _require(launch["schema"] == "prompt-rsi-native-launch/v1" and launch["round"] == ROUND
             and launch["global_round"] == ROUND + display.PRIOR_ROUNDS and launch["launch_owner"] == "/root"
             and launch["plan_path"] == admission["plan"]["path"] and launch["plan_sha256"] == admission["plan"]["sha256"]
             and launch["launch_go_sha256"] == go_ref["sha256"]
             and launch["controller_exec_session"] == waits["controller_exec_session"]
             and launch["owned_awake_exec_session"] == waits["awake_exec_session"]
             and type(pid) is int and pid > 1 and pid == launch["controller_pid"] == awake["controller_pid"]
             and launch["request_sha256"] == awake["controller_request_sha256"] == request_ref["sha256"]
             and awake["controller_plan_sha256"] == admission["plan"]["sha256"]
             and launch["owned_awake"] == awake_start and all(awake[key] == value for key, value in awake_start.items())
             and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", str(pid)]
             and type(awake["caffeinate_os_exit"]) is int, "suffix launch has no exact Root registration and OS waits")
    top = {"controller": pid, "awake_helper": awake["helper_pid"], "caffeinate": awake["caffeinate_pid"]}
    return waits, launch_ref, awake_start_ref, awake_ref, awake["caffeinate_os_exit"], top


def close_suffix(controller_session, controller_exit, awake_session, awake_exit, *, launch_go_sha256):
    """Require caller-observed waits before querying any exact resource."""
    admission_ref, admission, original_plan, original_rows = core.verify_admission()
    go_ref = core.verify_go(launch_go_sha256, admission_ref, admission)
    execution = core.absolute(core.SUFFIX)
    request_ref = core.file_ref(execution / "request.json")
    request = core.load(request_ref)
    closed_ref = core.file_ref(execution / "closed.json")
    closed = core.load(closed_ref)
    _require(request["schema"] == core.SCHEMA and request["plan_path"] == admission["plan"]["path"]
             and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == go_ref,
             "suffix controller differs from its new registration")
    waits, launch_ref, awake_start_ref, awake_ref, caffeinate_exit, top = _true_suffix_waits(
        execution, (controller_session, controller_exit, awake_session, awake_exit), go_ref, admission,
        request, request_ref)
    complete = closed["status"] == "completed"
    _require((complete and controller_exit == awake_exit == caffeinate_exit == 0)
             or (not complete and controller_exit != 0), "suffix controller record disagrees with OS wait")
    terminal = core._suffix_results(closed, admission, allow_stopped=not complete)
    names = ("controller-closure.json", "independent-owned-closure.json", "stopped-suffix-audit.json")
    _require(all(core._directory_unstarted(execution / name) for name in names),
             "exclusive suffix close already exists")
    freeze = core.verify_freeze(admission["source_freeze"], original_plan)
    active = next((cell for cell in original_plan["cells"] if cell["cell_id"] == closed["active_or_partial_cell"]), None)
    source_diagnostic, diagnostic_status = core.guard_diagnostic(
        execution / "source-guard-stop.json", error_type=closed["error_type"], controller_status=closed["status"],
        identity=core.cell_identity(original_plan, active) if active else None,
        guard_pin=freeze["auxiliary_sources"][str(core.GUARD_SOURCE)])
    if source_diagnostic != closed["source_guard_diagnostic"]:
        source_diagnostic, diagnostic_status = None, "capture_failed_or_mismatched"
    original_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    frozen = close._freeze(original_path, original_plan, original_path.parent.parent)
    _, protocols = display.inspect_proposal(original_path.parent.parent, original_plan)
    campaign = core._native()
    threads = core._with_fresh(core.prefix_threads(campaign, original_plan), original_rows)
    previous_count = len(threads)
    children, containers, accepted = [], [], []
    by_id = {row["cell_id"]: row for row in terminal}
    for cell in original_plan["cells"][2:]:
        row = by_id.get(cell["cell_id"])
        if row is None or row["credit_stop"] or row["status"] not in {"scored", "budget_unknown"}:
            continue
        directory = core.absolute(row["directory"])
        _require(directory == execution / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
                 and core.load(core.file_ref(directory / "independent-audit.json")) == row,
                 "suffix result has no matching independent cell audit")
        for path, pin in row["evidence_pins"].items():
            filename = core.absolute(path)
            _require(filename.is_relative_to(directory) and core.file_ref(filename)["sha256"] == pin,
                     "suffix cell evidence pin differs")
        child, owned = close.previous._audit_cell(execution, cell, row, original_path, original_plan,
                                                 protocols[cell["protocol"]], threads)
        children.extend(child)
        containers.extend(owned)
        accepted.append(row)
    _require(not complete or len(accepted) == 2, "complete suffix lacks both independent formal audits")
    decision = core._no_adoption([*original_rows, *accepted], campaign.prior.decide)
    _require(not complete or decision == closed["decision"], "suffix combined formal decision differs")
    absent, top_queries = close._query_owned(top, children, containers)
    now = datetime.now(timezone.utc).isoformat()
    absence = {"schema": "personal-memory/prompt-round-exact-owned-closure/v1", "observed_at_utc": now,
               "verified": absent, "closed_sha256": closed_ref["sha256"], "request_sha256": request_ref["sha256"],
               "actual_waits": waits, "top_pid_queries": top_queries, "checker_queries": children,
               "evaluator_queries": containers, "global_resource_enumeration": False,
               "permission_denied_counted_as_absent": False, "live_processes_terminated": False}
    if not complete or not absent:
        stop = {"schema": core.SCHEMAS["suffix-closure"], "status": "blocked_stopped_or_unverified_suffix",
                "round": ROUND, "suffix_closed": closed_ref, "suffix_request": request_ref,
                "source_guard_diagnostic": source_diagnostic, "partial_or_unverified_cell": closed["active_or_partial_cell"],
                "source_guard_diagnostic_status": diagnostic_status,
                "score_claim_made": False, "registered_prefix_observations": absence,
                "active_cleanup_unverified": closed["active_or_partial_cell"] is not None or len(accepted) < len(terminal),
                "credit": close._stop_credit(execution, closed["status"])}
        core.write_new(execution / names[2], stop)
        return stop

    core.write_new(execution / names[1], absence)
    proof = {"schema": core.SCHEMAS["suffix-closure"], "status": "verified_closed_suffix", "observed_at_utc": now,
             "admission": admission_ref, "plan": admission["plan"], "launch_go": go_ref, "launch": launch_ref,
             "owned_awake_request": awake_start_ref, "owned_awake_closed": awake_ref,
             "suffix_closed": closed_ref, "suffix_request": request_ref, "controller_pid": top["controller"], **waits,
             "caffeinate_os_exit": caffeinate_exit, "owned_absence_verified": True,
             "previous_threads_checked": previous_count, "new_threads_checked": len(threads) - previous_count,
             "frozen_original_inputs": frozen, "formal_scored_cells": sum(row["status"] == "scored" for row in accepted),
             "independent_owned_closure": core.file_ref(execution / names[1])}
    core.write_new(execution / names[0], proof)
    stitch = {"schema": core.SCHEMAS["stitch"], "status": "verified_two_segment_round",
              "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "admission": admission_ref,
              "original_closed": core.ORIGINAL_INPUTS["closed"], "original_stopped_audit": core.ORIGINAL_INPUTS["stop"],
              "unscored_original_cell": core.ORDER[1], "suffix_closure": core.file_ref(execution / names[0]),
              "decision": decision}
    core.write_new(core.STITCH, stitch)
    core.verified_stitch()
    return stitch


def _display_role(role, memory):
    return {"stdin_submitted": role["stdin_submitted"],
            "original_card_sent": memory and bool(role["packet"]["memory_ids"])}


def _stitched_row():
    predecessor = core.verified_stitch()
    proposal = core.load(predecessor.plan["proposal"])
    ratings = predecessor.closed["cells"]
    cells, submissions, verification = [], Counter(), Counter()
    for raw in ratings:
        memory = raw["arm"] == "memory"
        roles = {key: _display_role(row, memory) for key, row in raw["roles"].items()}
        submissions.update("memory" if row["original_card_sent"] else "empty"
                           for row in roles.values() if row["stdin_submitted"])
        if raw["status"] != core.UNSCORED:
            for checked in raw["validation"].values():
                verification.update(checked["trusted_verification"]["summary"])
        cells.append({"cell_id": raw["cell_id"], "state": raw["status"], "target": raw["target"],
                      "regression": raw["regression"], "roles": roles})
    pin = predecessor.plan
    decisions = predecessor.closed["decision"]
    return {
        "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "status": "two_segment_cells_closed",
        "rule_id": proposal["rule_id"], "dimension": proposal["dimension"],
        "T": {row["cell_id"]: row["target"] for row in cells},
        "R": {row["cell_id"]: row["regression"] for row in cells},
        "cells": cells, "formal_target_known": False, "protocol_adoption": decisions["protocol_adoption"],
        "memory_benefit": decisions["memory_benefit"],
        "formal_scored_cells": sum(row["state"] == "scored" for row in cells),
        "verified_role_submissions": dict(submissions), "registered_validation": dict(verification),
        "partial_candidate_memory_checker_runs": 11,
        "protocol_sha256": {side: ref["sha256"] for side, ref in pin["protocols"].items()},
        "previous_closed_sha256": pin["previous_completed"]["sha256"],
        "previous_controller_closure_sha256": pin["previous_external_closure"]["sha256"],
        "closed_sha256": predecessor.closed_ref["sha256"],
        "controller_closure_sha256": predecessor.closure_ref["sha256"],
        "original_scored_and_stopped": core.ORIGINAL_INPUTS["closed"], "original_os_exit": 1,
        "exact_native_numeric_PID_of_original_partial_independently_available": False,
        "unscored_is_not_clean_budget": True, "cause": "unknown",
    }


def _notes():
    return ("第 19 轮原控制器实际退出 1。现行无卡的 T 失败、R 通过保留。候选有卡已实际发送原卡给两角色，"
            "两角色均有完成回执。评分请求未发出，T 和 R 永久未知，具体守卫触发原因未知。"
            "原控制器登记的进程、检查进程组和两个精确临时工作区路径已有定向查验。"
            "两个部分阶段原生角色的数字 PID 未留存，清理由各自终态证明。"
            "另一次独立闭合只运行原候选无卡和原现行有卡。两段证据均保留，规则采纳为不确定，R 只观察。"
            "第 19 轮的注册验证汇总按可独立审计的评估格统计。候选有卡部分的 11 次检查另外登记。"
            "原卡送达凭证用于确认输入，模型如何使用原卡仍未知。")


def seal_suffix_report():
    row = _stitched_row()
    proof = core.verified_stitch()
    placeholder = {**row, "report_receipt_sha256": None}
    summary = {"status": "VERIFIED_TWO_SEGMENT_ROUND", "independently_closed_rounds": 1,
               "all_four_T_known_rounds": 0, "formal_scored_cells": row["formal_scored_cells"],
               "paired_T": display._pair_counts([row]), "stopped_round": None,
               "verified_role_submissions": row["verified_role_submissions"],
               "registered_validation": row["registered_validation"]}
    files = display._render([placeholder], summary)
    files["report.zh.md"] += f"\n{_notes()}\n"
    directory = core.absolute(SUFFIX_REPORT)
    directory.mkdir(exist_ok=False)
    for name, body in files.items():
        with (directory / name).open("x", encoding="utf-8") as stream:
            stream.write(body)
    report = {"schema": "personal-memory/prompt-rsi-protected-suffix-display/v1",
              "status": "verified_read_only_two_segment_display", "round": ROUND, "stitch": proof.closed_ref,
              "suffix_closure": proof.closure_ref, "original_inputs": core.ORIGINAL_INPUTS,
              "outputs": {name: core.file_ref(SUFFIX_REPORT / name) for name in files}}
    core.write_new(SUFFIX_REPORT / "receipt.json", report)
    return core.file_ref(SUFFIX_REPORT / "receipt.json")


def verified_stitched_report():
    receipt_ref = core.file_ref(SUFFIX_REPORT / "receipt.json")
    receipt = core.load(receipt_ref)
    proof = core.verified_stitch()
    _require(receipt["schema"] == "personal-memory/prompt-rsi-protected-suffix-display/v1"
             and receipt["status"] == "verified_read_only_two_segment_display" and receipt["round"] == ROUND
             and receipt["stitch"] == proof.closed_ref and receipt["suffix_closure"] == proof.closure_ref
             and receipt["original_inputs"] == core.ORIGINAL_INPUTS
             and set(receipt["outputs"]) == {"cells.csv", "report.zh.md", "report.json"},
             "sealed suffix reporting does not match the two verified segments")
    for name, ref in receipt["outputs"].items():
        core._verify(ref, SUFFIX_REPORT / name)
    raw = core.load(receipt["outputs"]["report.json"])
    expected = {**_stitched_row(), "report_receipt_sha256": None}
    _require(raw["rounds"] == [expected], "sealed stitched report scores or role delivery differ")
    return receipt_ref


def _partial_suffix_display():
    if core._directory_unstarted(core.SUFFIX / "request.json"):
        return None
    admission_ref, admission, original_plan, _ = core.verify_admission()
    request_ref = core.file_ref(core.SUFFIX / "request.json")
    request = core.load(request_ref)
    _require(request["plan_path"] == admission["plan"]["path"] and request["plan_sha256"] == admission["plan"]["sha256"]
             and request["launch_go"] == core.verify_go(request["launch_go"]["sha256"], admission_ref, admission),
             "partial suffix has no exact preparation and registration")
    result = {"request": request_ref, "status": "registered_incomplete", "verified_typed_RSI_slots_before_suffix": 74,
              "original_formally_scored_cells_before_suffix": 73, "actual_native_roles_before_suffix": 148,
              "suffix_cells_registered": [], "suffix_confirmed_native_terminal_roles": None,
              "suffix_new_formal_cells_in_aggregate": 0, "credit": None}
    for cell in original_plan["cells"][2:]:
        directory = core.SUFFIX / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
        if not core._directory_unstarted(directory / "request.json"):
            ref = core.file_ref(directory / "request.json")
            raw = core.load(ref)
            case = cell["case"]
            arm = cell["arm"]
            _require(raw == {"case_id": case["case_id"], "arm": arm, "base_tree_sha256": case["base_tree_sha256"],
                             "exposure": case["exposure"][arm], "policy_sha256": cell["native_plan"]["policy_sha256s"][arm]},
                     "partial suffix changed an original cell request")
            result["suffix_cells_registered"].append({"cell_id": cell["cell_id"], "request": ref, "T": None, "R": None})
    _require(tuple(row["cell_id"] for row in result["suffix_cells_registered"])
             == core.ORDER[2:2 + len(result["suffix_cells_registered"])], "partial suffix registered cells out of order")
    if not core._directory_unstarted(core.SUFFIX / "closed.json"):
        ref = core.file_ref(core.SUFFIX / "closed.json")
        terminal = core.load(ref)
        core._suffix_results(terminal, admission, allow_stopped=terminal["status"] != "completed")
        result["controller_closed"] = ref
        result["controller_status"] = terminal["status"]
        result["error_type"] = terminal["error_type"]
        result["active_or_partial_cell"] = terminal["active_or_partial_cell"]
        result["status"] = "terminal_metadata_awaiting_independent_close_or_stitch"
        known_roles = 0
        for row in result["suffix_cells_registered"]:
            pinned = next(cell for cell in original_plan["cells"] if cell["cell_id"] == row["cell_id"])
            directory = core.SUFFIX / "cells" / row["cell_id"] / "xarray" / pinned["arm"]
            for role in core.ROLES:
                path = directory / f"{role}.json"
                if core._directory_unstarted(path):
                    continue
                actual = core.load(core.file_ref(path))
                exposure = pinned["case"]["exposure"][pinned["arm"]][role]
                _require(actual["role"] == role and actual["provider"] == "codex"
                         and actual["stdin_sha256"] == exposure["stdin_sha256"]
                         and actual["memory_sha256"] == exposure["sha256"], "partial terminal did not bind its role")
                known_roles += 1
        result["suffix_confirmed_native_terminal_roles"] = known_roles
        stop_path = core.SUFFIX / "stopped-suffix-audit.json"
        if not core._directory_unstarted(stop_path):
            stop_ref = core.file_ref(stop_path)
            stop = core.load(stop_ref)
            _require(stop["schema"] == core.SCHEMAS["suffix-closure"] and stop["suffix_closed"] == ref
                     and stop["suffix_request"] == request_ref and stop["score_claim_made"] is False,
                     "partial display lacks matching independent stopped evidence")
            result["status"] = "reported_stopped_suffix"
            result["stopped_suffix_audit"] = stop_ref
            result["credit"] = stop["credit"]
            result["actual_stopped_waits"] = stop["registered_prefix_observations"]["actual_waits"]
    return result


def aggregate():
    if not core.absolute(core.STITCH).exists():
        result = display.aggregate()
        suffix = _partial_suffix_display()
        if suffix is not None:
            report = json.loads(result["report.json"])
            report["partial_suffix"] = suffix
            report["rounds"][ROUND - 1]["partial_suffix"] = suffix
            result["report.json"] = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            roles = suffix["suffix_confirmed_native_terminal_roles"]
            observed = "未知" if roles is None else str(roles)
            result["report.zh.md"] += (
                f"\n第 19 轮续接状态 `{suffix['status']}`。续接已登记 {len(suffix['suffix_cells_registered'])} 格，"
                f"保留的终态角色数为 {observed}。在独立闭合前，续接正式分数未计入汇总。"
                "原 74 个已开始格、148 个已执行角色和 73 个正式评分格仍保留。\n")
        return result
    receipt = verified_stitched_report()

    def row_for(round_dir, number):
        if number == ROUND:
            return {**_stitched_row(), "report_receipt_sha256": receipt["sha256"]}
        return display._round_row(round_dir, number)

    def classify(rows, previous_closed, previous_proof, incumbent, tested):
        # Use the original accounting/stop policy. The one verified two-segment
        # row counts toward the cap but retains its public status and unknown T.
        eligible = [{**row, "status": "four_cells_closed"} if row["round"] == ROUND
                    and row["status"] == "two_segment_cells_closed" else row for row in rows]
        status, verified, stopped, adopted = display._classify(eligible, previous_closed, previous_proof, incumbent, tested)
        return status, [rows[row["round"] - 1] for row in verified], stopped, adopted

    result = core.isolated(display.aggregate, _round_row=row_for, _classify=classify)()
    result["report.zh.md"] += f"\n{_notes()}\n"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    suffix = sub.add_parser("close-suffix")
    normal = sub.add_parser("close-round")
    normal.add_argument("--round-dir", required=True, type=Path)
    normal.add_argument("--launch-go", required=True, type=Path)
    for command in (suffix, normal):
        command.add_argument("--controller-session", required=True, type=int)
        command.add_argument("--controller-exit", required=True, type=int)
        command.add_argument("--awake-session", required=True, type=int)
        command.add_argument("--awake-exit", required=True, type=int)
        command.add_argument("--launch-go-sha256", required=True)
    sub.add_parser("seal-suffix-report")
    report = sub.add_parser("seal-round-report")
    report.add_argument("--round-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == "seal-suffix-report":
        seal_suffix_report()
        return 0
    if args.command == "seal-round-report":
        seal_round_report(args.round_dir)
        return 0
    waits = (args.controller_session, args.controller_exit, args.awake_session, args.awake_exit)
    if args.command == "close-suffix":
        result = close_suffix(*waits, launch_go_sha256=args.launch_go_sha256)
        return int(result["status"] != "verified_two_segment_round")
    result = close_round(args.round_dir, *waits, launch_go_path=args.launch_go,
                         launch_go_sha256=args.launch_go_sha256)
    return int(result["status"] != "verified_closed_round")


if __name__ == "__main__":
    raise SystemExit(main())
