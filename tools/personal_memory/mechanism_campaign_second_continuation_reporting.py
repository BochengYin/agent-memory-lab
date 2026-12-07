"""Verify and display round 23's two actual segments and later ordinary rounds."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_continuation_reporting as older
from . import mechanism_campaign_reporting as display
from . import mechanism_campaign_second_continuation as core
from . import prompt_campaign_close as close

ROUND = core.ROUND
SUFFIX_REPORT = core.EPOCH / "reporting-001"
_require = core.require


def _prior_directory(number):
    return core.absolute(core.SUFFIX) if number == ROUND + 1 else display.predecessor_directory(number)


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    if number != ROUND + 1:
        return display.inspect_proposal(round_dir, plan)
    # The sealed predecessor is a stitch, not a replacement old controller close.
    return core.isolated(older.inspect_proposal, ROUND=ROUND, core=core)(round_dir, plan)


def _go_checker():
    verified = core.verified_stitch()
    _, admission, original, _ = core.verify_admission()
    frozen = core.verify_freeze(admission["source_freeze"], original)
    _require(verified.plan == original, "ordinary epoch does not bind protected R23")
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS, predecessor_directory=_prior_directory)
    return core.isolated(close._check_go, reporting=facade, PAID_FILES=frozenset(frozen["paid_sources"]))


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    plan_path = core.absolute(plan_path)
    round_dir, number = display.coordinates(plan_path.parent.parent)
    core._next_number(number)
    _require(core.load(core.reference(plan_path.relative_to(core.ROOT), plan_pin), plan_path) == plan,
             "ordinary lease does not bind the exact prepared plan")
    inspect_proposal(round_dir, plan)
    go_path = round_dir / "launch-go.json"
    authority = display.authorization(plan["authorization"])
    pins = _go_checker()(round_dir, number, go_path, go_pin, plan_path, plan, plan_pin, authority)
    go = core.load(core.reference(go_path.relative_to(core.ROOT), go_pin), go_path)
    archive = core.verify_round_archive(plan_path, plan, live=True)
    archive_paths = {ref["path"]: ref["sha256"] for ref in archive}
    refs = go["source_archive_pre_dispatch_commitments"]
    _require(len(archive) == len(refs) == 17 and all(ref in refs for ref in archive)
             and all(pins.get(path) == digest for path, digest in archive_paths.items())
             and all(pins.get(str(path)) == core.file_ref(path)["sha256"] for path in core.SOURCE_PATHS),
             "GO must bind both E2 bridge sources and all 16 ordinary-round archive files")
    _, admission, _, _ = core.verify_admission()
    _require(go["continuation_admission"] == core.file_ref(core.ADMISSION)
             and go["source_pins"] == core.load(admission["source_freeze"])["paid_sources"],
             "GO belongs to a different continuation epoch")
    if number == ROUND + 1:
        _require(go["predecessor_seal"] == verified_stitched_report(), "round 24 lacks the sealed R23 display")
    return pins


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    namespace = {**vars(core), "_native": core.first._native, "guard_diagnostic": core.first.guard_diagnostic,
                 "cell_identity": core.first.cell_identity}
    adapter = core.isolated(older.close_round, core=SimpleNamespace(**namespace),
                            preflight_round_go=preflight_round_go, inspect_proposal=inspect_proposal,
                            _go_checker=_go_checker)
    return adapter(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                   launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)


def seal_round_report(round_dir):
    core._next_number(display.coordinates(round_dir)[1])
    inspect = core.isolated(display.build_round_report, inspect_proposal=inspect_proposal)
    return core.isolated(display.seal_round_report, build_round_report=inspect)(round_dir)


def _accepted_suffix_rows(execution, controller_rows, original, threads):
    original_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    _, protocols = display.inspect_proposal(original_path.parent.parent, original)
    children, containers, accepted = [], [], []
    for cell, row in zip(core.suffix_cells(original), controller_rows):
        if row["credit_stop"] or row["status"] not in {"scored", "budget_unknown"}:
            continue
        core.first._verify_scored_binding(execution, row)
        child, owned = close.previous._audit_cell(execution, cell, row, original_path, original,
                                                 protocols[cell["protocol"]], threads)
        children.extend(child)
        containers.extend(owned)
        accepted.append(row)
    return children, containers, accepted


def close_suffix(controller_session, controller_exit, awake_session, awake_exit, *, launch_go_sha256):
    """Require both actual tool waits before any exact owned resource query."""
    admission_ref, admission, original, before = core.verify_admission()
    go_ref = core.verify_go(launch_go_sha256, admission_ref, admission)
    execution = core.absolute(core.SUFFIX)
    request_ref = core.file_ref(execution / "request.json")
    request = core.load(request_ref)
    closed_ref = core.file_ref(execution / "closed.json")
    closed = core.load(closed_ref)
    _require(request["schema"] == core.SCHEMA and request["plan_path"] == admission["plan"]["path"]
             and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == go_ref,
             "suffix close lacks its actual registered plan and GO")
    waits, launch_ref, awake_start_ref, awake_ref, caffeinate_exit, top = core.isolated(
        older._true_suffix_waits, ROUND=ROUND)(execution, (controller_session, controller_exit, awake_session, awake_exit),
                                               go_ref, admission, request, request_ref)
    complete = closed["status"] == "completed"
    _require((complete and controller_exit == awake_exit == caffeinate_exit == 0)
             or (not complete and controller_exit != 0), "actual OS wait disagrees with controller status")
    if complete:
        _require(core._directory_unstarted(core.SUFFIX / "credit-stop.json"), "credit marker blocks a settled suffix")
    rows = core.suffix_results(closed, admission, allow_stopped=not complete)
    core._require_no_forbidden_suffix_paths()
    names = ("controller-closure.json", "independent-owned-closure.json", "stopped-suffix-audit.json")
    _require(all(core._directory_unstarted(execution / name) for name in names)
             and core._directory_unstarted(core.STITCH), "exclusive suffix close already exists")

    freeze = core.verify_freeze(admission["source_freeze"], original)
    old_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    frozen = core.isolated(close._freeze, PAID_FILES=frozenset(original["source_pins"]))(
        old_path, original, old_path.parent.parent)
    core.verify_round_archive(old_path, original, live=True)
    active = next((cell for cell in core.suffix_cells(original) if cell["cell_id"] == closed["active_or_partial_cell"]), None)
    observed, diagnostic_status = core.first.guard_diagnostic(
        execution / "source-guard-stop.json", error_type=closed["error_type"], controller_status=closed["status"],
        identity=core.first.cell_identity(original, active) if active else None,
        guard_pin=freeze["auxiliary_sources"][str(core.GUARD_SOURCE)])
    if observed != closed["source_guard_diagnostic"]:
        observed, diagnostic_status = None, "capture_failed_or_mismatched"

    threads = core.prefix_threads()
    earlier = len(threads)
    children, containers, accepted = _accepted_suffix_rows(execution, rows, original, threads)
    if complete:
        _require(len(accepted) == len(core.SUFFIX_ORDER), "complete suffix lacks its three audits")
        close.display.previous._check_closed_decision(closed, [
            {"cell_id": row["cell_id"], "state": row["status"], "target": row["target"]}
            for row in (*before, *accepted)
        ])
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
                "controller_status": closed["status"], "source_guard_diagnostic": observed,
                "source_guard_diagnostic_status": diagnostic_status,
                "partial_or_unverified_cell": closed["active_or_partial_cell"],
                "active_cleanup_unverified": closed["active_or_partial_cell"] is not None or len(accepted) < len(rows),
                "independently_observed_registered_prefix": [row["cell_id"] for row in accepted] if absent else [],
                "registered_prefix_observations": absence, "score_claim_made": False,
                "credit": close._stop_credit(execution, closed["status"])}
        core.write_new(execution / names[2], stop)
        return stop

    core.verify_owned_waits(absence, {"suffix_closed": closed_ref, "suffix_request": request_ref,
                                    "launch_go": go_ref, "plan": admission["plan"], **waits},
                           request, core.load(launch_ref), core.load(awake_start_ref), core.load(awake_ref))
    core.first._verify_owned_rosters(execution, accepted, absence, original)
    core.write_new(execution / names[1], absence)
    proof = {"schema": core.SCHEMAS["suffix-closure"], "status": "verified_closed_suffix", "observed_at_utc": now,
             "admission": admission_ref, "plan": admission["plan"], "launch_go": go_ref, "launch": launch_ref,
             "owned_awake_request": awake_start_ref, "owned_awake_closed": awake_ref,
             "suffix_closed": closed_ref, "suffix_request": request_ref, "controller_pid": top["controller"], **waits,
             "caffeinate_os_exit": caffeinate_exit, "owned_absence_verified": True,
             "previous_threads_checked": earlier, "new_threads_checked": len(threads) - earlier,
             "frozen_original_inputs": frozen, "formal_scored_cells": sum(row["status"] == "scored" for row in accepted),
             "independent_owned_closure": core.file_ref(execution / names[1])}
    core.write_new(execution / names[0], proof)
    stitch = {"schema": core.SCHEMAS["stitch"], "status": "verified_two_segment_round",
              "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "admission": admission_ref,
              "original_closed": core.ORIGINAL_INPUTS["closed"], "original_stopped_audit": core.ORIGINAL_INPUTS["stop"],
              "original_partial_owned": core.ORIGINAL_INPUTS["owned"], "unscored_original_cell": core.ORDER[0],
              "suffix_closure": core.file_ref(execution / names[0]), "decision": closed["decision"]}
    core.write_new(core.STITCH, stitch)
    core.verified_stitch()
    return stitch


def _cell(row):
    roles = {key: {"stdin_submitted": proof["stdin_submitted"],
                   "original_card_sent": bool(proof["packet"]["memory_ids"])}
             for key, proof in row["roles"].items()}
    return {"cell_id": row["cell_id"], "state": row["status"], "target": row["target"],
            "regression": row["regression"], "roles": roles}


def _row(proof):
    plan = proof.plan
    proposal = core.load(plan["proposal"])
    decided = proof.closed["decision"]
    cells = [_cell(raw) for raw in proof.closed["cells"]]
    submissions = Counter("memory" if role["original_card_sent"] else "empty" for cell in cells
                          for role in cell["roles"].values() if role["stdin_submitted"])
    validation = Counter()
    for row in proof.closed["cells"][1:]:
        for item in row["validation"].values():
            validation.update(item["trusted_verification"]["summary"])
    return {
        "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "status": "two_segment_cells_closed",
        "rule_id": proposal["rule_id"], "dimension": proposal["dimension"],
        "T": {cell["cell_id"]: cell["target"] for cell in cells},
        "R": {cell["cell_id"]: cell["regression"] for cell in cells},
        "cells": cells, "formal_target_known": False, "protocol_adoption": decided["protocol_adoption"],
        "memory_benefit": decided["memory_benefit"],
        "formal_scored_cells": sum(cell["state"] == "scored" for cell in cells),
        "verified_role_submissions": dict(submissions), "registered_validation": dict(validation),
        "partial_incumbent_none_registered_validation": core.load(core.ORIGINAL_INPUTS["partial"])["registered_public_validation_totals"],
        "protocol_sha256": {side: ref["sha256"] for side, ref in plan["protocols"].items()},
        "previous_closed_sha256": plan["previous_completed"]["sha256"],
        "previous_controller_closure_sha256": plan["previous_external_closure"]["sha256"],
        "closed_sha256": proof.closed_ref["sha256"], "controller_closure_sha256": proof.closure_ref["sha256"],
        "original_stopped": core.ORIGINAL_INPUTS["closed"], "original_os_exit": 1,
        "original_partial_owned": core.ORIGINAL_INPUTS["owned"], "unscored_original_cell": core.ORDER[0],
        "exact_native_numeric_PID_of_original_partial_independently_available": False,
        "unscored_is_not_clean_budget": True, "source_guard_reason": "LINK_OR_SPECIAL_ENTRY",
        "entry_subtype_path_actor_cause": "unknown",
    }


def _notes():
    return ("第 23 轮首格现行无卡实际提交了两次空包。两角色结束后，原源码守卫拒绝了链接或特殊条目。"
            "具体条目、类型、来源和操作者未知。该格未进入正式评分，T/R 永久未知。原退出码 1 与停审状态保留。"
            "续接仅允许末尾三格。分别核验独立收尾、正式 T/R 和实际卡包后才入账。缺失的现行无卡 T 阻止整轮采纳，"
            "候选有卡与无卡实际均有正式 T 时仍可列配对结果。R 只观察。"
            "首格五次已登记公开检查另列，不计入正式分数。两段冻结源码、角色、临时路径和资源证据各按原范围保留。")


def seal_suffix_report():
    proof = core.verified_stitch()
    row = _row(proof)
    summary = {"status": "VERIFIED_TWO_SEGMENT_ROUND", "independently_closed_rounds": 1, "all_four_T_known_rounds": 0,
               "formal_scored_cells": row["formal_scored_cells"], "paired_T": display._pair_counts([row]),
               "stopped_round": None, "verified_role_submissions": row["verified_role_submissions"],
               "registered_validation": row["registered_validation"]}
    files = display._render([{**row, "report_receipt_sha256": None}], summary)
    files["report.zh.md"] += f"\n{_notes()}\n"
    directory = core.absolute(SUFFIX_REPORT)
    directory.mkdir(exist_ok=False)
    for name, body in files.items():
        with (directory / name).open("x", encoding="utf-8") as stream:
            stream.write(body)
    report = {"schema": core.SCHEMAS["suffix-display"], "status": "verified_read_only_two_segment_display",
              "round": ROUND, "stitch": proof.closed_ref, "suffix_closure": proof.closure_ref,
              "original_inputs": core.ORIGINAL_INPUTS,
              "outputs": {name: core.file_ref(SUFFIX_REPORT / name) for name in files}}
    core.write_new(SUFFIX_REPORT / "receipt.json", report)
    return core.file_ref(SUFFIX_REPORT / "receipt.json")


def verified_stitched_report(proof=None):
    proof = core.verified_stitch() if proof is None else proof
    receipt_ref = core.file_ref(SUFFIX_REPORT / "receipt.json")
    receipt = core.load(receipt_ref)
    _require(receipt["schema"] == core.SCHEMAS["suffix-display"]
             and receipt["status"] == "verified_read_only_two_segment_display" and receipt["round"] == ROUND
             and receipt["stitch"] == proof.closed_ref and receipt["suffix_closure"] == proof.closure_ref
             and receipt["original_inputs"] == core.ORIGINAL_INPUTS and set(receipt["outputs"]) == {
                 "cells.csv", "report.zh.md", "report.json"}, "sealed display does not bind the two actual segments")
    for name, ref in receipt["outputs"].items():
        core._verify(ref, SUFFIX_REPORT / name)
    actual = core.load(receipt["outputs"]["report.json"])
    _require(actual["rounds"] == [{**_row(proof), "report_receipt_sha256": None}],
             "sealed stitched report differs from actual scores or delivery")
    return receipt_ref


def partial_counts(cells):
    ids = tuple(row["cell_id"] for row in cells)
    _require(ids == core.SUFFIX_ORDER[:len(ids)], "partial suffix cells are not a contiguous original prefix")
    roles = 0
    for row in cells:
        _require(set(row["roles"]) <= set(core.ROLES), "unexpected partial role identity")
        roles += sum(item["stdin_submitted"] is True for item in row["roles"].values())
    return len(cells), roles


def _reading_verified_prefix(stop, terminal, rows, admission, original, request, request_ref, closed_ref):
    observations = stop["registered_prefix_observations"]
    ids = stop["independently_observed_registered_prefix"]
    if observations["verified"] is not True:
        _require(ids == [], "unchecked owned resources cannot support prefix scoring")
        return []
    accepted = [r for r in rows if not r["credit_stop"] and r["status"] in {"scored", "budget_unknown"}]
    _require(ids == [r["cell_id"] for r in accepted], "stopped suffix audit changed its verified prefix")
    if not accepted:
        return []
    waits = observations["actual_waits"]
    _require(type(waits["controller_os_exit"]) is int
             and ((terminal["status"] == "completed" and waits["controller_os_exit"] == 0)
                  or (terminal["status"] != "completed" and waits["controller_os_exit"] != 0)),
             "stopped suffix prefix lacks its actual wait")
    ex = core.absolute(core.SUFFIX)
    launch_ref, start_ref, awake_ref = (core.file_ref(ex / name) for name in
                                       ("launch.json", "owned-awake-request.json", "owned-awake-closed.json"))
    core.verify_owned_waits(observations, {"suffix_closed": closed_ref, "suffix_request": request_ref,
                                         "launch_go": request["launch_go"], "plan": admission["plan"], **waits},
                           request, core.load(launch_ref), core.load(start_ref), core.load(awake_ref))
    core.first._verify_owned_rosters(ex, accepted, observations, original)
    threads = core.prefix_threads()
    _accepted_suffix_rows(ex, accepted, original, threads)
    return accepted


def partial_suffix_display(original):
    if core._directory_unstarted(core.SUFFIX):
        return None
    if core._directory_unstarted(core.SUFFIX / "request.json"):
        return {"status": "exclusive_directory_created_without_request", "cells": [], "terminal_roles": 0}
    admission_ref, admission, actual, _ = core.verify_admission()
    _require(actual == original, "partial suffix changed its original frozen plan")
    request_ref = core.file_ref(core.SUFFIX / "request.json")
    request = core.load(request_ref)
    _require(request["schema"] == core.SCHEMA and request["plan_path"] == admission["plan"]["path"]
             and request["plan_sha256"] == admission["plan"]["sha256"]
             and request["launch_go"] == core.verify_go(request["launch_go"]["sha256"], admission_ref, admission),
             "partial suffix lacks its actual request and GO")
    core._require_no_forbidden_suffix_paths()
    rows = []
    threads = core.prefix_threads()
    for cell in core.suffix_cells(original):
        directory = core.SUFFIX / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
        if core._directory_unstarted(directory / "request.json"):
            continue
        ref = core.file_ref(directory / "request.json")
        _require(core.load(ref) == core.expected_cell_request(cell), "partial suffix changed a frozen cell request")
        roles = {}
        for role in core.ROLES:
            path = directory / f"{role}.json"
            if core._directory_unstarted(path):
                continue
            term = core.file_ref(path)
            raw = core.load(term)
            role_input = cell["case"]["exposure"][cell["arm"]][role]
            _require(raw["role"] == role and raw["provider"] == "codex" and type(raw["stdin_submitted"]) is bool
                     and raw["stdin_sha256"] == role_input["stdin_sha256"] and raw["memory_sha256"] == role_input["sha256"],
                     "partial native terminal does not bind its actual requested input")
            for thread in raw["thread_sha256s"]:
                _require(core.first.HASH.fullmatch(thread) and thread not in threads, "partial suffix reused a native thread")
                threads.add(thread)
            roles[role] = {"stdin_submitted": raw["stdin_submitted"],
                           "original_card_sent": raw["stdin_submitted"] and cell["arm"] == "memory", "terminal": term}
        rows.append({"cell_id": cell["cell_id"], "request": ref, "state": "registered_suffix_unverified",
                     "target": None, "regression": None, "roles": roles})
    _, known_roles = partial_counts(rows)
    result = {"status": "registered_incomplete_suffix", "request": request_ref, "cells": rows,
              "terminal_roles": known_roles, "formal_cells_added": 0}
    path = core.SUFFIX / "closed.json"
    if not core._directory_unstarted(path):
        ref = core.file_ref(path)
        terminal = core.load(ref)
        terminal_rows = core.suffix_results(terminal, admission, allow_stopped=terminal["status"] != "completed")
        result.update(status="terminal_suffix_awaiting_independent_closure", controller_status=terminal["status"],
                      controller_closed=ref, error_type=terminal["error_type"],
                      active_or_partial_cell=terminal["active_or_partial_cell"])
        stopped = core.SUFFIX / "stopped-suffix-audit.json"
        if not core._directory_unstarted(stopped):
            stop_ref = core.file_ref(stopped)
            stop = core.load(stop_ref)
            _require(stop["schema"] == core.SCHEMAS["suffix-closure"] and stop["suffix_closed"] == ref
                     and stop["suffix_request"] == request_ref and stop["score_claim_made"] is False,
                     "stopped suffix lacks clean chain to the actual controller")
            accepted = _reading_verified_prefix(stop, terminal, terminal_rows, admission, original,
                                                request, request_ref, ref)
            accepted_by_id = {row["cell_id"]: _cell(row) for row in accepted}
            result["cells"] = [{**row, **accepted_by_id.get(row["cell_id"], {})} for row in rows]
            result["formal_cells_added"] = sum(row["state"] == "scored" for row in accepted_by_id.values())
            result.update(status="reported_stopped_suffix", stopped_suffix_audit=stop_ref, credit=stop["credit"],
                          controller_status=stop["controller_status"],
                          active_or_partial_cleanup_unverified=stop["active_cleanup_unverified"])
    return result


def aggregate():
    old_seal = older.verified_stitched_report()
    _require(old_seal == core.ORIGINAL_INPUTS["old_display"], "old R19 published display bytes differ")
    first_stitch = older._stitched_row()
    second = None if core._directory_unstarted(core.STITCH) else core.verified_stitch()
    second_seal = verified_stitched_report(second) if second else None
    original, before = (second.plan, second.closed["cells"][:1]) if second else core.protected_original()
    partial = None if second else partial_suffix_display(original)

    def row_for(round_dir, number):
        if number == core.first.ROUND:
            return {**first_stitch, "report_receipt_sha256": old_seal["sha256"]}
        if number == ROUND and second is not None:
            return {**_row(second), "report_receipt_sha256": second_seal["sha256"]}
        row = display._round_row(round_dir, number)
        if number != ROUND:
            return row
        proposal = core.load(original["proposal"])
        cells = [_cell(before[0]), *((partial or {}).get("cells", []))]
        targets = {cell["cell_id"]: cell["target"] for cell in cells}
        regressions = {cell["cell_id"]: cell["regression"] for cell in cells}
        decisions = close.display.previous.decide({name: targets.get(name) for name in core.ORDER}, closure_verified=True)
        benefit = {"candidate_card_gain": "gain", "candidate_card_reverse": "reverse",
                   "both_pass": "tie", "both_fail": "tie", "inconclusive": "unknown"}
        row.update(rule_id=proposal["rule_id"], dimension=proposal["dimension"], protocol_adoption="inconclusive",
                   memory_benefit=benefit[decisions["candidate_memory_vs_none"]], T=targets,
                   R=regressions, cells=cells,
                   report_receipt_sha256=None, original_stopped=core.ORIGINAL_INPUTS["closed"],
                   original_partial_owned=core.ORIGINAL_INPUTS["owned"], partial_suffix=partial)
        if partial is not None and partial["status"] == "reported_stopped_suffix":
            row.update(controller_status=partial["controller_status"], credit=partial["credit"],
                       active_or_partial_cell=partial.get("active_or_partial_cell"),
                       active_or_partial_cleanup_unverified=partial["active_or_partial_cleanup_unverified"])
        return row

    def classify(rows, previous_closed, previous_proof, incumbent, tested):
        eligible = [{**row, "status": "four_cells_closed"} if row["round"] in (core.first.ROUND, ROUND)
                    and row["status"] == "two_segment_cells_closed" else row for row in rows]
        status, verified, stopped, adopted = display._classify(eligible, previous_closed, previous_proof, incumbent, tested)
        return status, [rows[row["round"] - 1] for row in verified], stopped, adopted

    rendered = core.isolated(display.aggregate, _round_row=row_for, _classify=classify)()
    summary = json.loads(rendered["report.json"])
    rows = summary["rounds"]
    settled = summary["independently_closed_rounds"]
    settled_rows = rows[:settled]
    native_roles = sum(sum(row["verified_role_submissions"].values()) for row in settled_rows)
    registered_slots = sum(len(row["cells"]) for row in settled_rows)
    if not second:
        native_roles += 2 + ((partial or {}).get("terminal_roles") or 0)
        registered_slots += 1 + len((partial or {}).get("cells", []))
    elif settled < core.LIMIT:
        # For a later unresolved ordinary round, charge each actual registered slot and retained terminal.
        n = settled + 1
        unresolved = core.CAMPAIGN / "rounds" / f"round-{n:03d}" / "execution-001"
        if not core._directory_unstarted(unresolved / "request.json"):
            request = core.load(core.file_ref(unresolved / "request.json"))
            plan = core.load(core.reference(Path(request["plan_path"]), request["plan_sha256"]))
            _require(plan["round_number"] == n and core.first._cell_ids(plan["cells"]) == core.ORDER,
                     "unresolved ordinary round has an unexpected registration")
            for cell in plan["cells"]:
                path = unresolved / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
                if not core._directory_unstarted(path / "request.json"):
                    _require(core.load(core.file_ref(path / "request.json")) == core.expected_cell_request(cell),
                             "unresolved ordinary round changed the physical cell request")
                    registered_slots += 1
                    for role in core.ROLES:
                        term = path / f"{role}.json"
                        if not core._directory_unstarted(term):
                            actual = core.load(core.file_ref(term))
                            exposure = cell["case"]["exposure"][cell["arm"]][role]
                            _require(actual["role"] == role and actual["stdin_sha256"] == exposure["stdin_sha256"]
                                     and actual["memory_sha256"] == exposure["sha256"], "unresolved terminal differs")
                            native_roles += int(actual["stdin_submitted"] is True)
    _require(registered_slots <= 400 and native_roles <= 800, "physical campaign budget exceeded")
    summary["physical_started_cells_from_requests"] = registered_slots
    summary["actual_native_roles_with_bound_retained_terminal"] = native_roles
    summary["native_roles_without_retained_terminal_not_inferred"] = True
    summary["permanent_unscored_guard_slots"] = [{"round": core.first.ROUND, "cell_id": core.first.ORDER[1]},
                                                {"round": ROUND, "cell_id": core.ORDER[0]}]
    summary["formal_scored_cells_in_verified_stopped_suffix_prefix"] = (partial or {}).get("formal_cells_added", 0)
    summary["formal_scored_cells"] += summary["formal_scored_cells_in_verified_stopped_suffix_prefix"]
    summary["round_23_stopped_suffix_candidate_card_contrast"] = rows[ROUND - 1]["memory_benefit"] if partial else None
    summary["round_23_original_stop_retained"] = core.ORIGINAL_INPUTS["closed"]
    summary["round_23_partial_suffix"] = partial
    rendered = display._render(rows, summary)
    rendered["report.json"] = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    rendered["report.zh.md"] += f"\n{older._notes()}\n\n{_notes()}\n"
    if partial is not None:
        rendered["report.zh.md"] += f"\n第 23 轮续接状态 `{partial['status']}`。未独立闭合的格保留为空或未知。\n"
        if summary["round_23_stopped_suffix_candidate_card_contrast"] in {"gain", "reverse", "tie"}:
            rendered["report.zh.md"] += (
                "第 23 轮停止前，候选有卡和无卡的正式 T 已独立核验。"
                f"该配对结果为 `{summary['round_23_stopped_suffix_candidate_card_contrast']}`，"
                "在完整闭合轮的汇总之外单独列示。\n")
    return rendered


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    suffix = sub.add_parser("close-suffix")
    ordinary = sub.add_parser("close-round")
    ordinary.add_argument("--round-dir", required=True, type=Path)
    ordinary.add_argument("--launch-go", required=True, type=Path)
    for command in (suffix, ordinary):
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
    result = close_round(args.round_dir, *waits, launch_go_path=args.launch_go, launch_go_sha256=args.launch_go_sha256)
    return int(result["status"] != "verified_closed_round")


if __name__ == "__main__":
    raise SystemExit(main())
