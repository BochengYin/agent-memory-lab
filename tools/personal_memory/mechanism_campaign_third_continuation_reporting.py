"""Verify and display the one-slot round-24 suffix and ordinary continuations."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_continuation_reporting as first
from . import mechanism_campaign_reporting as display
from . import mechanism_campaign_second_continuation as prior_core
from . import mechanism_campaign_second_continuation_reporting as prior
from . import mechanism_campaign_third_continuation as core
from . import prompt_campaign_close as close

ROUND = core.ROUND
SUFFIX_REPORT = core.EPOCH / "reporting-001"
_require = core.require


def validate_predecessor(plan, proposal, predecessor):
    _require(plan["round_number"] == proposal["round"] == ROUND + 1
             and plan["previous_completed"] == proposal["source_previous_closed"] == predecessor.closed_ref
             and plan["previous_external_closure"] == proposal["source_previous_external_closure"] == predecessor.closure_ref
             and plan["protocols"]["incumbent"]["sha256"] == predecessor.plan["protocols"]["incumbent"]["sha256"],
             "first ordinary round must bind the actual verified round-24 stitch and retained incumbent")


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    if number != ROUND + 1:
        return display.inspect_proposal(round_dir, plan)
    predecessor = core.verified_stitch()
    proposal = core.load(plan["proposal"])
    validate_predecessor(plan, proposal, predecessor)
    return core.isolated(first.inspect_proposal, ROUND=ROUND, core=core)(round_dir, plan)


def _prior_directory(number):
    return core.absolute(core.SUFFIX) if number == ROUND + 1 else display.predecessor_directory(number)


def _go_checker():
    proof = core.verified_stitch()
    _, admission, original, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original)
    _require(proof.plan == original, "ordinary epoch detached from protected round 24")
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS, predecessor_directory=_prior_directory)
    return core.isolated(close._check_go, reporting=facade, PAID_FILES=frozenset(freeze["paid_sources"]))


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    path = core.absolute(plan_path)
    round_dir, number = display.coordinates(path.parent.parent)
    core._next_number(number)
    _require(core.load(core.reference(path.relative_to(core.ROOT), plan_pin), path) == plan,
             "ordinary lease does not bind the exact prepared plan")
    inspect_proposal(round_dir, plan)
    go_path = round_dir / "launch-go.json"
    go = core.load(core.reference(go_path.relative_to(core.ROOT), go_pin), go_path)
    core.verify_recurrence_review(go["continuation_recurrence_review"])
    authority = display.authorization(plan["authorization"])
    pins = _go_checker()(round_dir, number, go_path, go_pin, path, plan, plan_pin, authority)
    archive = core.verify_round_archive(path, plan, live=True)
    archive_refs = go["source_archive_pre_dispatch_commitments"]
    _require(len(archive) == len(archive_refs) == 19 and all(ref in archive_refs for ref in archive)
             and all(pins.get(ref["path"]) == ref["sha256"] for ref in archive)
             and all(pins.get(str(p)) == core.file_ref(p)["sha256"] for p in core.SOURCE_PATHS),
             "ordinary GO must anchor its own 18-source archives and bridge sources")
    admission_ref, admission, _, _ = core.verify_admission()
    _require(go["launch_owner"] == "/root"
             and go["continuation_admission"] == admission_ref and go["source_pins"] == core.load(admission["source_freeze"])["paid_sources"]
             and pins.get(go["continuation_recurrence_review"]["path"]) == go["continuation_recurrence_review"]["sha256"],
             "ordinary GO does not bind the new epoch and explicit recurrence review")
    if number == ROUND + 1:
        _require(go["predecessor_seal"] == verified_stitched_report(), "ordinary round lacks the sealed round-24 stitch")
    return pins


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    bind_core = SimpleNamespace(**{**vars(core), "_native": core.first._native, "guard_diagnostic": core.first.guard_diagnostic,
                                   "cell_identity": core.first.cell_identity})
    return core.isolated(first.close_round, core=bind_core, preflight_round_go=preflight_round_go,
                         inspect_proposal=inspect_proposal, _go_checker=_go_checker)(
        round_dir, controller_session, controller_exit, awake_session, awake_exit,
        launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)


def seal_round_report(round_dir):
    core._next_number(display.coordinates(round_dir)[1])
    build = core.isolated(display.build_round_report, inspect_proposal=inspect_proposal)
    return core.isolated(display.seal_round_report, build_round_report=build)(round_dir)


def _owned_waits(*args):
    return core.isolated(prior_core.verify_owned_waits, ROUND=ROUND)(*args)


def _accepted_suffix_rows(execution, controller_rows, original, threads):
    relative, exact = core.execution_coordinates(execution, core.SUFFIX)
    original_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    _, protocols = prior.inspect_proposal(original_path.parent.parent, original)
    children, containers, accepted = [], [], []
    for cell, row in zip(core.suffix_cells(original), controller_rows):
        if not core._settled_row(row):
            continue
        core.first._verify_scored_binding(relative, row)
        child, owned = close.previous._audit_cell(exact, cell, row, original_path, original, protocols[cell["protocol"]], threads)
        children.extend(child)
        containers.extend(owned)
        accepted.append(row)
    return children, containers, accepted


def close_suffix(controller_session, controller_exit, awake_session, awake_exit, *, launch_go_sha256):
    """Only the Root's actually observed previous waits permit the bounded queries."""
    admission_ref, admission, original, before = core.verify_admission()
    go_ref = core.verify_go(launch_go_sha256, admission_ref, admission)
    relative, exact = core.execution_coordinates(core.SUFFIX, core.SUFFIX)
    request_ref, closed_ref = (core.file_ref(relative / name) for name in ("request.json", "closed.json"))
    request, closed = core.load(request_ref), core.load(closed_ref)
    _require(request["schema"] == core.SCHEMA and request["plan_path"] == admission["plan"]["path"]
             and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == go_ref,
             "suffix close has no actual registered request for the exact GO")
    waits, launch_ref, awake_start_ref, awake_ref, caffeinate_exit, top = core.isolated(
        first._true_suffix_waits, ROUND=ROUND)(exact, (controller_session, controller_exit, awake_session, awake_exit),
                                             go_ref, admission, request, request_ref)
    complete = closed["status"] == "completed"
    _require((complete and controller_exit == awake_exit == caffeinate_exit == 0)
             or (not complete and controller_exit != 0), "actual OS waits disagree with controller status")
    if complete:
        _require(core._directory_unstarted(relative / "credit-stop.json"), "credit marker blocks settled publication")
    rows = core.suffix_results(closed, admission, allow_stopped=not complete)
    core._require_no_forbidden_suffix_paths()
    absence_path, proof_path, stopped_path = (relative / name for name in (
        "independent-owned-closure.json", "controller-closure.json", "stopped-suffix-audit.json"))
    _require(all(core._directory_unstarted(path) for path in (absence_path, proof_path, stopped_path, core.STITCH)),
             "suffix close must be exclusive")

    freeze = core.verify_freeze(admission["source_freeze"], original)
    original_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    frozen = core.isolated(close._freeze, PAID_FILES=frozenset(original["source_pins"]))(
        original_path, original, original_path.parent.parent)
    active = next((cell for cell in core.suffix_cells(original) if cell["cell_id"] == closed["active_or_partial_cell"]), None)
    observed, diagnostic_status = core.first.guard_diagnostic(
        exact / "source-guard-stop.json", error_type=closed["error_type"], controller_status=closed["status"],
        identity=core.first.cell_identity(original, active) if active else None,
        guard_pin=freeze["auxiliary_sources"][str(core.GUARD_SOURCE)])
    if observed != closed["source_guard_diagnostic"]:
        observed, diagnostic_status = None, "capture_failed_or_mismatched"
    threads = core.prefix_threads()
    earlier = len(threads)
    children, containers, accepted = _accepted_suffix_rows(exact, rows, original, threads)
    if complete:
        _require(len(accepted) == 1, "complete suffix needs the one exact accepted condition")
        core.validate_roster(original["cells"], before[:2], before[2], accepted)
        close.display.previous._check_closed_decision(closed, [
            {"cell_id": row["cell_id"], "state": row["status"], "target": row["target"]}
            for row in (*before, *accepted)])
    absent, top_queries = close._query_owned(top, children, containers)
    now = datetime.now(timezone.utc).isoformat()
    absence = {"schema": "personal-memory/prompt-round-exact-owned-closure/v1", "observed_at_utc": now,
               "verified": absent, "closed_sha256": closed_ref["sha256"], "request_sha256": request_ref["sha256"],
               "actual_waits": waits, "top_pid_queries": top_queries, "checker_queries": children, "evaluator_queries": containers,
               "global_resource_enumeration": False, "permission_denied_counted_as_absent": False, "live_processes_terminated": False}
    if not complete or not absent:
        stopped = {"schema": core.SCHEMAS["suffix-closure"], "status": "blocked_stopped_or_unverified_suffix",
                   "round": ROUND, "suffix_closed": closed_ref, "suffix_request": request_ref,
                   "controller_status": closed["status"], "source_guard_diagnostic": observed,
                   "source_guard_diagnostic_status": diagnostic_status,
                   "partial_or_unverified_cell": closed["active_or_partial_cell"],
                   "active_cleanup_unverified": closed["active_or_partial_cell"] is not None or len(accepted) < len(rows),
                   "independently_observed_registered_prefix": [row["cell_id"] for row in accepted] if absent else [],
                   "registered_prefix_observations": absence, "score_claim_made": False,
                   "credit": close._stop_credit(exact, closed["status"])}
        core.write_new(stopped_path, stopped)
        return stopped

    _owned_waits(absence, {"suffix_closed": closed_ref, "suffix_request": request_ref, "launch_go": go_ref,
                           "plan": admission["plan"], **waits}, request, core.load(launch_ref),
                 core.load(awake_start_ref), core.load(awake_ref))
    core.first._verify_owned_rosters(relative, accepted, absence, original)
    core.write_new(absence_path, absence)
    proof = {"schema": core.SCHEMAS["suffix-closure"], "status": "verified_closed_suffix", "observed_at_utc": now,
             "admission": admission_ref, "plan": admission["plan"], "launch_go": go_ref, "launch": launch_ref,
             "owned_awake_request": awake_start_ref, "owned_awake_closed": awake_ref,
             "suffix_closed": closed_ref, "suffix_request": request_ref, "controller_pid": top["controller"], **waits,
             "caffeinate_os_exit": caffeinate_exit, "owned_absence_verified": True,
             "previous_threads_checked": earlier, "new_threads_checked": len(threads) - earlier,
             "frozen_original_inputs": frozen, "formal_scored_cells": sum(row["status"] == "scored" for row in accepted),
             "independent_owned_closure": core.file_ref(absence_path)}
    core.write_new(proof_path, proof)
    stitch = {"schema": core.SCHEMAS["stitch"], "status": "verified_two_segment_round", "round": ROUND,
              "global_round": ROUND + display.PRIOR_ROUNDS, "admission": admission_ref,
              "original_closed": core.ORIGINAL_INPUTS["closed"], "original_stopped_audit": core.ORIGINAL_INPUTS["stop"],
              "original_partial_owned": core.ORIGINAL_INPUTS["owned"], "unscored_original_cell": core.HOLE,
              "suffix_closure": core.file_ref(proof_path), "decision": closed["decision"]}
    core.write_new(core.STITCH, stitch)
    core.verified_stitch()
    return stitch


def _row(proof):
    plan, decided = proof.plan, proof.closed["decision"]
    proposal = core.load(plan["proposal"])
    rows = proof.closed["cells"]
    cells = [prior._cell(row) for row in rows]
    checks = Counter()
    for row in rows:
        if row["cell_id"] != core.HOLE:
            for item in row["validation"].values():
                checks.update(item["trusted_verification"]["summary"])
    delivery = Counter("memory" if role["original_card_sent"] else "empty" for cell in cells
                       for role in cell["roles"].values() if role["stdin_submitted"])
    return {"round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "status": "two_segment_cells_closed",
            "rule_id": proposal["rule_id"], "dimension": proposal["dimension"],
            "T": {c["cell_id"]: c["target"] for c in cells}, "R": {c["cell_id"]: c["regression"] for c in cells},
            "cells": cells, "formal_target_known": False, "protocol_adoption": decided["protocol_adoption"],
            "memory_benefit": decided["memory_benefit"], "formal_scored_cells": sum(c["state"] == "scored" for c in cells),
            "verified_role_submissions": dict(delivery), "registered_validation": dict(checks),
            "partial_candidate_none_registered_validation": core.load(core.ORIGINAL_INPUTS["partial"])["publication_registered_validation"],
            "protocol_sha256": {key: ref["sha256"] for key, ref in plan["protocols"].items()},
            "previous_closed_sha256": plan["previous_completed"]["sha256"],
            "previous_controller_closure_sha256": plan["previous_external_closure"]["sha256"],
            "closed_sha256": proof.closed_ref["sha256"], "controller_closure_sha256": proof.closure_ref["sha256"],
            "original_stopped": core.ORIGINAL_INPUTS["closed"], "original_os_exit": 1,
            "original_partial_owned": core.ORIGINAL_INPUTS["owned"], "unscored_original_cell": core.HOLE,
            "source_guard_reason": "LINK_OR_SPECIAL_ENTRY", "entry_subtype_path_actor_cause": "unknown",
            "exact_native_numeric_PID_of_original_partial_independently_available": False,
            "unscored_is_not_clean_budget": True}


def _notes():
    return ("第 24 轮原段两格正式 T 失败、R 通过。第三格候选无卡提交两次空包后由原源码守卫拒绝，未进入正式评分。"
            "该格 T/R 保持永久未知，原停止和清理字段保留。仅原最后一格现行有卡可在独立段续接。"
            "四格正式 T 缺一项，因此本轮协议采纳未定，候选卡对照缺测。R 只观察。")


def seal_suffix_report():
    return core.isolated(prior.seal_suffix_report, core=core, _row=_row, _notes=_notes, ROUND=ROUND,
                         SUFFIX_REPORT=SUFFIX_REPORT)()


def verified_stitched_report(proof=None):
    return core.isolated(prior.verified_stitched_report, core=core, _row=_row, ROUND=ROUND,
                         SUFFIX_REPORT=SUFFIX_REPORT)(proof)


def _verify_stopped_suffix_prefix(stop, terminal, rows, admission, original, request, request_ref, closed_ref):
    observed = stop["registered_prefix_observations"]
    accepted = [row for row in rows if core._settled_row(row)]
    if observed["verified"] is not True:
        _require(not stop["independently_observed_registered_prefix"], "unverified resources cannot support results")
        return []
    _require(stop["independently_observed_registered_prefix"] == [row["cell_id"] for row in accepted], "stopped prefix differs")
    if not accepted:
        return []
    relative, exact = core.execution_coordinates(core.SUFFIX, core.SUFFIX)
    launch, awake_start, awake = (core.load(core.file_ref(relative / name)) for name in (
        "launch.json", "owned-awake-request.json", "owned-awake-closed.json"))
    waits = observed["actual_waits"]
    _require(type(waits["controller_os_exit"]) is int
             and (waits["controller_os_exit"] == 0) == (terminal["status"] == "completed"), "stopped suffix wait differs")
    _owned_waits(observed, {"suffix_closed": closed_ref, "suffix_request": request_ref, "launch_go": request["launch_go"],
                           "plan": admission["plan"], **waits}, request, launch, awake_start, awake)
    core.first._verify_owned_rosters(relative, accepted, observed, original)
    _accepted_suffix_rows(exact, accepted, original, core.prefix_threads())
    return accepted


def partial_suffix_display(original):
    count = core.isolated(prior.partial_counts, core=core)
    return core.isolated(prior.partial_suffix_display, core=core, partial_counts=count,
                         _reading_verified_prefix=_verify_stopped_suffix_prefix)(original)


def _ordinary_partial_counts(number):
    execution = core.CAMPAIGN / "rounds" / f"round-{number:03d}" / "execution-001"
    if core._directory_unstarted(execution / "request.json"):
        return 0, 0
    request = core.load(core.file_ref(execution / "request.json"))
    path = Path(request["plan_path"])
    _require(path.parent.parent == execution.parent and path.name == "plan.json", "unresolved ordinary plan is not exact")
    plan = core.load(core.reference(path, request["plan_sha256"]))
    _require(plan["round_number"] == number and core.first._cell_ids(plan["cells"]) == core.ORDER,
             "unexpected unresolved ordinary plan")
    cells, roles = 0, 0
    for planned in plan["cells"]:
        arm = planned["arm"]
        directory = execution / "cells" / planned["cell_id"] / "xarray" / arm
        request_file = directory / "request.json"
        if core._directory_unstarted(request_file):
            continue
        _require(core.load(core.file_ref(request_file)) == core.expected_cell_request(planned), "unresolved cell input differs")
        cells += 1
        for role in core.ROLES:
            file = directory / f"{role}.json"
            if not core._directory_unstarted(file):
                terminal = core.load(core.file_ref(file))
                exposure = planned["case"]["exposure"][arm][role]
                _require(terminal["role"] == role and type(terminal["stdin_submitted"]) is bool
                         and terminal["stdin_sha256"] == exposure["stdin_sha256"] and terminal["memory_sha256"] == exposure["sha256"],
                         "unresolved role input differs")
                roles += int(terminal["stdin_submitted"])
    return cells, roles


def aggregate():
    original, before = core.protected_original()
    prior_stitch = prior_core.verified_stitch()
    prior_receipt = prior.verified_stitched_report(prior_stitch)
    _require(prior_receipt == core.ORIGINAL_INPUTS["old_display"], "past round-23 display bytes differ")
    old_seal = first.verified_stitched_report()
    _require(old_seal == prior_core.ORIGINAL_INPUTS["old_display"], "past round-19 display bytes differ")
    old_row = first._stitched_row()
    proof = None if core._directory_unstarted(core.STITCH) else core.verified_stitch()
    receipt = None if proof is None else verified_stitched_report(proof)
    partial = None if proof is not None else partial_suffix_display(original)
    protected = {core.first.ROUND, prior_core.ROUND, ROUND}

    def row_for(round_dir, number):
        if number == core.first.ROUND:
            return {**old_row, "report_receipt_sha256": old_seal["sha256"]}
        if number == prior_core.ROUND:
            return {**prior._row(prior_stitch), "report_receipt_sha256": prior_receipt["sha256"]}
        if number == ROUND and proof is not None:
            return {**_row(proof), "report_receipt_sha256": receipt["sha256"]}
        row = display._round_row(round_dir, number)
        if number != ROUND:
            if row["status"] == "four_cells_closed":
                archived = core.verify_historical_ordinary(Path(round_dir).relative_to(core.ROOT), number)
                _require(archived.closed_ref["sha256"] == row["closed_sha256"]
                         and archived.closure_ref["sha256"] == row["controller_closure_sha256"],
                         "ordinary aggregate detached from historical archived closure")
            return row
        proposal = core.load(original["proposal"])
        cells = [*[prior._cell(item) for item in before], *((partial or {}).get("cells", []))]
        row.update(rule_id=proposal["rule_id"], dimension=proposal["dimension"], protocol_adoption="inconclusive",
                   memory_benefit="unknown", T={c["cell_id"]: c["target"] for c in cells},
                   R={c["cell_id"]: c["regression"] for c in cells}, cells=cells,
                   report_receipt_sha256=None, original_stopped=core.ORIGINAL_INPUTS["closed"],
                   original_partial_owned=core.ORIGINAL_INPUTS["owned"], partial_suffix=partial)
        if partial is not None and partial["status"] == "reported_stopped_suffix":
            row.update(controller_status=partial["controller_status"], credit=partial["credit"],
                       active_or_partial_cell=partial.get("active_or_partial_cell"),
                       active_or_partial_cleanup_unverified=partial["active_cleanup_unverified"])
        return row

    def classify(rows, previous_closed, previous_proof, incumbent, tested):
        eligible = [{**row, "status": "four_cells_closed"} if row["round"] in protected
                    and row["status"] == "two_segment_cells_closed" else row for row in rows]
        status, verified, stopped, adopted = display._classify(eligible, previous_closed, previous_proof, incumbent, tested)
        return status, [rows[r["round"] - 1] for r in verified], stopped, adopted

    files = core.isolated(display.aggregate, _round_row=row_for, _classify=classify)()
    summary = json.loads(files["report.json"])
    rows = summary["rounds"]
    settled_count = summary["independently_closed_rounds"]
    settled = rows[:settled_count]
    started = sum(len(row["cells"]) for row in settled)
    roles = sum(sum(row["verified_role_submissions"].values()) for row in settled)
    partial_scored = 0
    if proof is None:
        started += len(before) + len((partial or {}).get("cells", []))
        roles += sum(len(row["roles"]) for row in before) + ((partial or {}).get("terminal_roles") or 0)
        partial_scored = len(core.PREFIX) + ((partial or {}).get("formal_cells_added") or 0)
    elif settled_count < core.LIMIT:
        extra_started, extra_roles = _ordinary_partial_counts(settled_count + 1)
        started += extra_started
        roles += extra_roles
    _require(started <= 400 and roles <= 800 and roles <= 2 * started, "authorized physical budget exceeded")
    summary.update(physical_started_cells_from_requests=started, actual_native_roles_with_bound_retained_terminal=roles,
                   native_roles_without_retained_terminal_not_inferred=True,
                   permanent_unscored_guard_slots=[{"round": core.first.ROUND, "cell_id": core.ORDER[1]},
                                                   {"round": prior_core.ROUND, "cell_id": core.ORDER[0]},
                                                   {"round": ROUND, "cell_id": core.HOLE}],
                   formal_scored_cells=summary["formal_scored_cells"] + partial_scored,
                   formal_scored_cells_in_verified_stopped_suffix_prefix=partial_scored,
                   round_24_original_stop_retained=core.ORIGINAL_INPUTS["closed"], round_24_partial_suffix=partial)
    files = display._render(rows, summary)
    files["report.zh.md"] += f"\n{first._notes()}\n\n{prior._notes()}\n\n{_notes()}\n"
    files["report.json"] = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    return files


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
