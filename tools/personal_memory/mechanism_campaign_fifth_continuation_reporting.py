"""Close and display the exact stopped-prefix and three-slot round-50 settlement."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_fifth_continuation as core
from . import mechanism_campaign_fourth_continuation_reporting as fourth
from . import mechanism_campaign_second_continuation_reporting as second
from . import mechanism_campaign_third_continuation_reporting as third

ROUND = core.ROUND
SUFFIX_REPORT = core.EPOCH / "reporting-001"
display, close, first = fourth.display, fourth.close, fourth.first
_require = core.require


def validate_predecessor(plan, proposal, predecessor):
    return core.isolated(fourth.validate_predecessor, ROUND=ROUND)(plan, proposal, predecessor)


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    if number != ROUND + 1:
        return fourth.inspect_proposal(round_dir, plan)
    predecessor = core.verified_stitch()
    validate_predecessor(plan, core.load(plan["proposal"]), predecessor)
    return core.isolated(first.inspect_proposal, ROUND=ROUND, core=core)(round_dir, plan)


def _prior_directory(number):
    return core.absolute(core.SUFFIX) if number == ROUND + 1 else fourth._prior_directory(number)


def _go_checker():
    proof = core.verified_stitch()
    _, admission, original, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original)
    _require(proof.plan == original, "ordinary E5 epoch detached from its protected predecessor")
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS, predecessor_directory=_prior_directory)
    return core.isolated(close._check_go, reporting=facade, PAID_FILES=frozenset(freeze["paid_sources"]))


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    # The common ordinary validator derives the archive size from the active epoch.
    return core.isolated(fourth.preflight_round_go, ROUND=ROUND, core=core, inspect_proposal=inspect_proposal,
                         _go_checker=_go_checker, verified_stitched_report=verified_stitched_report)(
        plan_path, plan_pin, go_pin, plan)


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    _, number = display.coordinates(round_dir)
    core._next_number(number)
    return core.isolated(fourth.close_round, core=core, preflight_round_go=preflight_round_go,
                         inspect_proposal=inspect_proposal, _go_checker=_go_checker)(
        round_dir, controller_session, controller_exit, awake_session, awake_exit,
        launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)


def seal_round_report(round_dir):
    _, number = display.coordinates(round_dir)
    core._next_number(number)
    return core.isolated(third.seal_round_report, core=core, inspect_proposal=inspect_proposal)(round_dir)


def _owned_waits(*args):
    return core.verify_owned_waits(*args)


def _accepted_suffix_rows(execution, controller_rows, original, threads):
    relative, exact = core.execution_coordinates(execution, core.SUFFIX)
    original_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    _, protocols = display.inspect_proposal(original_path.parent.parent, original)
    children, containers, accepted = [], [], []
    for cell, row in zip(core.suffix_cells(original)[:len(controller_rows)], controller_rows, strict=True):
        _require(row["cell_id"] == cell["cell_id"], "suffix audit is not at its original declared position")
        if not core._settled_row(row):
            break
        core.first._verify_scored_binding(relative, row)
        child, owned = close.previous._audit_cell(exact, cell, row, original_path, original,
                                                 protocols[cell["protocol"]], threads)
        children.extend(child)
        containers.extend(owned)
        accepted.append(row)
    return children, containers, accepted


def close_suffix(controller_session, controller_exit, awake_session, awake_exit, *, launch_go_sha256):
    """Use the established multi-cell close and emit only a STOP audit on incomplete evidence."""
    def verify_owned_rosters(execution, rows, absence, plan):
        relative, _ = core.execution_coordinates(execution, core.SUFFIX)
        return core.first._verify_owned_rosters(relative, rows, absence, plan)

    bound_first = SimpleNamespace(**{**vars(core.first), "_verify_owned_rosters": verify_owned_rosters})
    bound_core = SimpleNamespace(**{**vars(core), "first": bound_first})
    return core.isolated(second.close_suffix, ROUND=ROUND, core=bound_core, _accepted_suffix_rows=_accepted_suffix_rows)(
        controller_session, controller_exit, awake_session, awake_exit, launch_go_sha256=launch_go_sha256)


def _row(proof):
    plan = proof.plan
    proposal = core.load(plan["proposal"])
    decided = proof.closed["decision"]
    cells = [second._cell(raw) for raw in proof.closed["cells"]]
    _require(tuple(cell["cell_id"] for cell in cells) == core.ORDER and cells[0]["state"] == core.UNSCORED
             and cells[0]["target"] is cells[0]["regression"] is None
             and decided["protocol_adoption"] == "inconclusive" and decided["all_four_T_known"] is False,
             "R50 report must retain the original first slot and its permanent unknowns")
    submissions = Counter("memory" if role["original_card_sent"] else "empty" for cell in cells
                          for role in cell["roles"].values() if role["stdin_submitted"])
    validation = Counter()
    for raw in proof.closed["cells"][1:]:
        for role in raw["validation"].values():
            validation.update(role["trusted_verification"]["summary"])
    partial = core.load(core.ORIGINAL_INPUTS["partial"])
    _require(partial["publication_registered_validation"] == core.PUBLIC_COUNTS, "original partial science counts changed")
    return {
        "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "status": "two_segment_cells_closed",
        "rule_id": proposal["rule_id"], "dimension": proposal["dimension"], "cells": cells,
        "T": {cell["cell_id"]: cell["target"] for cell in cells},
        "R": {cell["cell_id"]: cell["regression"] for cell in cells},
        "formal_target_known": False, "protocol_adoption": decided["protocol_adoption"],
        "memory_benefit": decided["memory_benefit"], "formal_scored_cells": sum(cell["state"] == "scored" for cell in cells),
        "verified_role_submissions": dict(submissions), "registered_validation": dict(validation),
        "partial_incumbent_none_registered_validation": partial["publication_registered_validation"],
        "protocol_sha256": {side: ref["sha256"] for side, ref in plan["protocols"].items()},
        "previous_closed_sha256": plan["previous_completed"]["sha256"],
        "previous_controller_closure_sha256": plan["previous_external_closure"]["sha256"],
        "closed_sha256": proof.closed_ref["sha256"], "controller_closure_sha256": proof.closure_ref["sha256"],
        "original_stopped": core.ORIGINAL_INPUTS["closed"], "original_os_exit": 1,
        "original_partial_owned": core.ORIGINAL_INPUTS["owned"], "original_outer_flags_unchanged": core.OUTER_FLAGS,
        "unscored_original_cell": core.HOLE, "exact_native_numeric_PID_of_original_partial_independently_available": False,
        "unscored_is_not_clean_budget": True, "source_guard_reason": "LINK_OR_SPECIAL_ENTRY",
        "entry_subtype_path_actor_cause": "unknown",
    }


def _notes():
    return ("第 50 轮原控制器实际退出 1。现行无卡格已提交两个空包，源码守卫在评分前拒绝，T/R 永久未知。"
            "原清理标记保留。既有独立证据仅覆盖三个顶层 PID、七组已登记检查器及两个临时路径。"
            "仅在余下三个原始条件独立闭合后拼接本轮。有卡对无卡比较保留实际候选 T，规则采纳仍未定，R 仅观察。")


def seal_suffix_report():
    return core.isolated(second.seal_suffix_report, core=core, _row=_row, _notes=_notes,
                         ROUND=ROUND, SUFFIX_REPORT=SUFFIX_REPORT)()


def verified_stitched_report(proof=None):
    return core.isolated(second.verified_stitched_report, core=core, _row=_row, ROUND=ROUND,
                         SUFFIX_REPORT=SUFFIX_REPORT)(proof)


def _read_stopped_prefix(*args):
    return core.isolated(third._verify_stopped_suffix_prefix, core=core, _owned_waits=_owned_waits,
                         _accepted_suffix_rows=_accepted_suffix_rows)(*args)


def partial_suffix_display(original):
    count = core.isolated(second.partial_counts, core=core)
    return core.isolated(second.partial_suffix_display, core=core, partial_counts=count,
                         _reading_verified_prefix=_read_stopped_prefix)(original)


def _classify_with_stitches(rows, previous_closed, previous_proof, incumbent, tested, stitched_rounds):
    eligible = [{**row, "status": "four_cells_closed"} if row["round"] in stitched_rounds else row for row in rows]
    status, verified, stopped, adopted = display._classify(eligible, previous_closed, previous_proof, incumbent, tested)
    return status, [rows[row["round"] - 1] for row in verified], stopped, adopted


def _partial_candidate_benefit(targets):
    observed = (targets.get("candidate_memory"), targets.get("candidate_none"))
    if any(type(value) is not bool for value in observed):
        return "unknown"
    return {(True, False): "gain", (False, True): "reverse", (False, False): "tie", (True, True): "tie"}[observed]


def _original_stopped_row(result, original, before, partial):
    proposal = core.load(original["proposal"])
    cells = [*[second._cell(raw) for raw in before], *((partial or {}).get("cells", []))]
    targets = {cell["cell_id"]: cell["target"] for cell in cells}
    result.update(rule_id=proposal["rule_id"], dimension=proposal["dimension"], protocol_adoption="inconclusive",
                  memory_benefit=_partial_candidate_benefit(targets), T=targets,
                  R={cell["cell_id"]: cell["regression"] for cell in cells}, cells=cells, report_receipt_sha256=None,
                  original_stopped=core.ORIGINAL_INPUTS["closed"], original_partial_owned=core.ORIGINAL_INPUTS["owned"],
                  original_outer_flags_unchanged=core.OUTER_FLAGS, partial_suffix=partial)
    if partial is not None and partial["status"] == "reported_stopped_suffix":
        result.update(controller_status=partial["controller_status"], credit=partial["credit"],
                      active_or_partial_cell=partial["active_or_partial_cell"],
                      active_or_partial_cleanup_unverified=partial["active_or_partial_cleanup_unverified"])
    return result


def _historical_stitches():
    first_receipt = first.verified_stitched_report()
    _require(first_receipt == core.second.ORIGINAL_INPUTS["old_display"], "R19 protected display changed")
    rows = {core.first.ROUND: {**first._stitched_row(), "report_receipt_sha256": first_receipt["sha256"]}}
    routes = ((core.second, second, core.third.ORIGINAL_INPUTS["old_display"]),
              (core.third, third, core.fourth.ORIGINAL_INPUTS["old_display"]),
              (core.fourth, fourth, None))
    for epoch, reporter, expected in routes:
        proof = epoch.verified_stitch()
        receipt = reporter.verified_stitched_report(proof)
        if expected is not None:
            _require(receipt == expected, "historical protected display changed")
        else:
            _require(proof.closed_ref == core.ORIGINAL_INPUTS["old_stitch"], "R42 protected stitch changed")
        rows[epoch.ROUND] = {**reporter._row(proof), "report_receipt_sha256": receipt["sha256"]}
    return rows


def aggregate():
    original, before = core.protected_original()
    stitched_rows = _historical_stitches()
    proof = None if core._directory_unstarted(core.STITCH) else core.verified_stitch()
    partial = None if proof is not None else partial_suffix_display(original)
    sealed = None
    if proof is not None:
        sealed = {**_row(proof), "report_receipt_sha256": verified_stitched_report(proof)["sha256"]}

    def row_for(round_dir, number):
        if number in stitched_rows:
            return stitched_rows[number]
        if number == ROUND and sealed is not None:
            return sealed
        result = display._round_row(round_dir, number)
        if number != ROUND:
            if result["status"] == "four_cells_closed":
                observed = core.verify_historical_ordinary(Path(round_dir).relative_to(core.ROOT), number)
                _require(observed.closed_ref["sha256"] == result["closed_sha256"]
                         and observed.closure_ref["sha256"] == result["controller_closure_sha256"],
                         "ordinary display detached from its actual epoch")
            return result
        return _original_stopped_row(result, original, before, partial)

    stitched = set(stitched_rows)
    if sealed is not None:
        stitched.add(ROUND)

    def classify(rows, previous_closed, previous_proof, incumbent, tested):
        return _classify_with_stitches(rows, previous_closed, previous_proof, incumbent, tested, stitched)

    summary = json.loads(core.isolated(display.aggregate, _round_row=row_for, _classify=classify)()["report.json"])
    rows = summary["rounds"]
    settled_count = summary["independently_closed_rounds"]
    settled = rows[:settled_count]
    started = sum(len(row["cells"]) for row in settled)
    roles = sum(len(cell["roles"]) for row in settled for cell in row["cells"])
    partial_scored = 0
    if proof is None:
        started += len(before) + len((partial or {}).get("cells", []))
        roles += sum(len(row["roles"]) for row in before) + sum(len(row["roles"]) for row in (partial or {}).get("cells", []))
        partial_scored = (partial or {}).get("formal_cells_added") or 0
    elif settled_count < core.LIMIT:
        extra_started, extra_roles = core.isolated(third._ordinary_partial_counts, core=core)(settled_count + 1)
        started += extra_started
        roles += extra_roles
    _require(started <= 400 and roles <= 800 and roles <= 2 * started, "authorized physical budget exceeded")
    summary.update(physical_started_cells_from_requests=started, actual_native_roles_with_bound_retained_terminal=roles,
                   native_roles_without_retained_terminal_not_inferred=True,
                   permanent_unscored_guard_slots=core.PERMANENT_HOLES,
                   formal_scored_cells=summary["formal_scored_cells"] + partial_scored,
                   formal_scored_cells_in_verified_stopped_suffix_prefix=partial_scored,
                   round_24_original_stop_retained=core.third.ORIGINAL_INPUTS["closed"], round_24_partial_suffix=None,
                   round_42_original_stop_retained=core.fourth.ORIGINAL_INPUTS["closed"], round_42_partial_suffix=None,
                   round_50_original_stop_retained=core.ORIGINAL_INPUTS["closed"], round_50_partial_suffix=partial)
    files = display._render(rows, summary)
    notes = (first._notes(), second._notes(), third._notes(), fourth._notes(), _notes())
    files["report.zh.md"] += "\n" + "\n\n".join(notes) + "\n"
    files["report.json"] = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    return files


def main(argv=None):
    return core.isolated(second.main, close_suffix=close_suffix, close_round=close_round,
                         seal_suffix_report=seal_suffix_report, seal_round_report=seal_round_report)(argv)


if __name__ == "__main__":
    raise SystemExit(main())
