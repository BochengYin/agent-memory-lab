"""Independently close and display the exact round-42 suffix."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_fourth_continuation as core
from . import mechanism_campaign_third_continuation_reporting as third

ROUND = core.ROUND
SUFFIX_REPORT = core.EPOCH / "reporting-001"
display = third.display
close = third.close
first = third.first
_require = third._require


def validate_predecessor(plan, proposal, predecessor):
    _require(plan["round_number"] == proposal["round"] == ROUND + 1
             and plan["previous_completed"] == proposal["source_previous_closed"] == predecessor.closed_ref
             and plan["previous_external_closure"] == proposal["source_previous_external_closure"] == predecessor.closure_ref
             and plan["protocols"]["incumbent"]["sha256"] == predecessor.plan["protocols"]["incumbent"]["sha256"],
             "first ordinary E4 round must follow the sealed R42 stitch and retained incumbent")


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    if number != ROUND + 1:
        return third.inspect_proposal(round_dir, plan)
    predecessor = core.verified_stitch()
    validate_predecessor(plan, core.load(plan["proposal"]), predecessor)
    return core.isolated(first.inspect_proposal, ROUND=ROUND, core=core)(round_dir, plan)


def _prior_directory(number):
    return core.absolute(core.SUFFIX) if number == ROUND + 1 else third._prior_directory(number)


def _go_checker():
    proof = core.verified_stitch()
    _, admission, original, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original)
    _require(proof.plan == original, "ordinary E4 epoch detached from its protected predecessor")
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS, predecessor_directory=_prior_directory)
    return core.isolated(close._check_go, reporting=facade, PAID_FILES=frozenset(freeze["paid_sources"]))


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    path = core.absolute(plan_path)
    round_dir, number = display.coordinates(path.parent.parent)
    core._next_number(number)
    _require(core.load(core.reference(path.relative_to(core.ROOT), plan_pin), path) == plan,
             "ordinary E4 lease does not bind the exact plan")
    inspect_proposal(round_dir, plan)
    go_path = round_dir / "launch-go.json"
    go = core.load(core.reference(go_path.relative_to(core.ROOT), go_pin), go_path)
    core.verify_recurrence_review(go["continuation_recurrence_review"])
    authority = display.authorization(plan["authorization"])
    pins = _go_checker()(round_dir, number, go_path, go_pin, path, plan, plan_pin, authority)
    archive = core.verify_round_archive(path, plan, live=True)
    archive_refs = go["source_archive_pre_dispatch_commitments"]
    _require(len(archive) == len(archive_refs) == core.SOURCE_COUNT + 1 and all(ref in archive_refs for ref in archive)
             and all(pins.get(ref["path"]) == ref["sha256"] for ref in archive)
             and all(pins.get(str(p)) == core.file_ref(p)["sha256"] for p in core.SOURCE_PATHS),
             "ordinary E4 GO must bind the index and 20 archived sources before dispatch")
    admission_ref, admission, _, _ = core.verify_admission()
    _require(go["launch_owner"] == "/root"
             and go["continuation_admission"] == admission_ref
             and go["source_pins"] == core.load(admission["source_freeze"])["paid_sources"]
             and pins.get(go["continuation_recurrence_review"]["path"]) == go["continuation_recurrence_review"]["sha256"],
             "ordinary E4 GO does not bind its new epoch and recurrence review")
    if number == ROUND + 1:
        _require(go["predecessor_seal"] == verified_stitched_report(), "ordinary R43 lacks the sealed R42 stitch")
    return pins


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    bind_core = SimpleNamespace(**{**vars(core), "_native": core.first._native,
                                   "guard_diagnostic": core.first.guard_diagnostic,
                                   "cell_identity": core.first.cell_identity})
    return core.isolated(first.close_round, core=bind_core, preflight_round_go=preflight_round_go,
                         inspect_proposal=inspect_proposal, _go_checker=_go_checker)(
        round_dir, controller_session, controller_exit, awake_session, awake_exit,
        launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)


def seal_round_report(round_dir):
    return core.isolated(third.seal_round_report, core=core, inspect_proposal=inspect_proposal)(round_dir)


def _owned_waits(*args):
    return core.isolated(core.second.verify_owned_waits, ROUND=ROUND)(*args)


def _accepted_suffix_rows(execution, controller_rows, original, threads):
    # The existing verifier explicitly uses REL at hash/roster leaves and ABS at scoring audit.
    return core.isolated(third._accepted_suffix_rows, core=core)(execution, controller_rows, original, threads)


def close_suffix(controller_session, controller_exit, awake_session, awake_exit, *, launch_go_sha256):
    return core.isolated(third.close_suffix, ROUND=ROUND, core=core, _owned_waits=_owned_waits,
                         _accepted_suffix_rows=_accepted_suffix_rows)(
        controller_session, controller_exit, awake_session, awake_exit, launch_go_sha256=launch_go_sha256)


def _row(proof):
    admission = core.load(core.file_ref(core.ADMISSION), core.ADMISSION)
    partial = admission["partial_science"]
    facade = SimpleNamespace(**{**vars(core), "ORIGINAL_INPUTS": {**core.ORIGINAL_INPUTS, "partial": partial}})
    return core.isolated(third._row, ROUND=ROUND, core=facade)(proof)


def _notes():
    return ("第 42 轮原控制器实际退出 1，前两格已评分。候选无卡格在评分前被源码守卫拒绝，T/R 永久未知。"
            "原外层清理字段保留，额外证据只验证记录中已知的精确资源。"
            "原末格只能通过新独占执行独立闭合。候选比较缺测，规则采纳未定，R 只观察。")


def seal_suffix_report():
    return core.isolated(third.prior.seal_suffix_report, core=core, _row=_row, _notes=_notes, ROUND=ROUND,
                         SUFFIX_REPORT=SUFFIX_REPORT)()


def verified_stitched_report(proof=None):
    return core.isolated(third.prior.verified_stitched_report, core=core, _row=_row, ROUND=ROUND,
                         SUFFIX_REPORT=SUFFIX_REPORT)(proof)


def _read_stopped_prefix(*args):
    return core.isolated(third._verify_stopped_suffix_prefix, core=core, _owned_waits=_owned_waits,
                         _accepted_suffix_rows=_accepted_suffix_rows)(*args)


def partial_suffix_display(original):
    count = core.isolated(third.prior.partial_counts, core=core)
    return core.isolated(third.prior.partial_suffix_display, core=core, partial_counts=count,
                         _reading_verified_prefix=_read_stopped_prefix)(original)


def aggregate():
    """Carry the immutable earlier stitches and report incomplete R42 without scoring its hole."""
    original, before = core.protected_original()
    first_ref = first.verified_stitched_report()
    second_proof = core.second.verified_stitch()
    second_ref = third.prior.verified_stitched_report(second_proof)
    third_proof = core.third.verified_stitch()
    third_ref = third.verified_stitched_report(third_proof)
    _require(first_ref == core.second.ORIGINAL_INPUTS["old_display"]
             and second_ref == core.third.ORIGINAL_INPUTS["old_display"]
             and third_ref == core.ORIGINAL_INPUTS["old_display"], "historical stitched display changed")
    protected_rows = {
        19: {**first._stitched_row(), "report_receipt_sha256": first_ref["sha256"]},
        23: {**third.prior._row(second_proof), "report_receipt_sha256": second_ref["sha256"]},
        24: {**third._row(third_proof), "report_receipt_sha256": third_ref["sha256"]},
    }
    proof = None if core._directory_unstarted(core.STITCH) else core.verified_stitch()
    partial = None if proof is not None else partial_suffix_display(original)
    if proof is not None:
        receipt = verified_stitched_report(proof)
        protected_rows[ROUND] = {**_row(proof), "report_receipt_sha256": receipt["sha256"]}

    def row_for(round_dir, number):
        if number in protected_rows:
            return protected_rows[number]
        row = display._round_row(round_dir, number)
        if number != ROUND:
            if row["status"] == "four_cells_closed":
                archived = core.verify_historical_ordinary(Path(round_dir).relative_to(core.ROOT), number)
                _require(archived.closed_ref["sha256"] == row["closed_sha256"]
                         and archived.closure_ref["sha256"] == row["controller_closure_sha256"],
                         "ordinary display detached from its epoch")
            return row
        proposal = core.load(original["proposal"])
        cells = [*[third.prior._cell(item) for item in before], *((partial or {}).get("cells", []))]
        row.update(rule_id=proposal["rule_id"], dimension=proposal["dimension"], protocol_adoption="inconclusive",
                   memory_benefit="unknown", T={c["cell_id"]: c["target"] for c in cells},
                   R={c["cell_id"]: c["regression"] for c in cells}, cells=cells, report_receipt_sha256=None,
                   original_stopped=core.ORIGINAL_INPUTS["closed"], original_partial_owned=core.ORIGINAL_INPUTS["owned"],
                   partial_suffix=partial)
        if partial is not None and partial["status"] == "reported_stopped_suffix":
            row.update(controller_status=partial["controller_status"], credit=partial["credit"],
                       active_or_partial_cell=partial.get("active_or_partial_cell"),
                       active_or_partial_cleanup_unverified=partial["active_cleanup_unverified"])
        return row

    def classify(rows, previous_closed, previous_proof, incumbent, tested):
        eligible = [{**row, "status": "four_cells_closed"} if row["round"] in protected_rows else row for row in rows]
        status, verified, stopped, adopted = display._classify(eligible, previous_closed, previous_proof, incumbent, tested)
        return status, [rows[row["round"] - 1] for row in verified], stopped, adopted

    summary = json.loads(core.isolated(display.aggregate, _round_row=row_for, _classify=classify)()["report.json"])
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
        extra_started, extra_roles = core.isolated(third._ordinary_partial_counts, core=core)(settled_count + 1)
        started += extra_started
        roles += extra_roles
    _require(started <= 400 and roles <= 800 and roles <= 2 * started, "authorized physical budget exceeded")
    summary.update(physical_started_cells_from_requests=started, actual_native_roles_with_bound_retained_terminal=roles,
                   native_roles_without_retained_terminal_not_inferred=True,
                   permanent_unscored_guard_slots=[{"round": 19, "cell_id": core.ORDER[1]},
                                                   {"round": 23, "cell_id": core.ORDER[0]},
                                                   {"round": 24, "cell_id": core.ORDER[2]},
                                                   {"round": ROUND, "cell_id": core.HOLE}],
                   formal_scored_cells=summary["formal_scored_cells"] + partial_scored,
                   formal_scored_cells_in_verified_stopped_suffix_prefix=partial_scored,
                   round_24_original_stop_retained=core.third.ORIGINAL_INPUTS["closed"], round_24_partial_suffix=None,
                   round_42_original_stop_retained=core.ORIGINAL_INPUTS["closed"], round_42_partial_suffix=partial)
    files = display._render(rows, summary)
    files["report.zh.md"] += f"\n{first._notes()}\n\n{third.prior._notes()}\n\n{third._notes()}\n\n{_notes()}\n"
    files["report.json"] = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    return files


def main(argv=None):
    return core.isolated(third.main, seal_suffix_report=seal_suffix_report, seal_round_report=seal_round_report,
                         close_suffix=close_suffix, close_round=close_round)(argv)


if __name__ == "__main__":
    raise SystemExit(main())
