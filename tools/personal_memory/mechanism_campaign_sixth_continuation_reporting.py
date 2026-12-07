"""Close and display the three physical round-50 segments and later E6 rounds."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_fifth_continuation_reporting as prior
from . import mechanism_campaign_second_continuation_reporting as second
from . import mechanism_campaign_sixth_continuation as core
from . import mechanism_campaign_third_continuation_reporting as third

ROUND = core.ROUND
SUFFIX_REPORT = core.EPOCH / "reporting-001"
display, close, first = prior.display, prior.close, prior.first
_require = core.require


def inspect_proposal(round_dir, plan):
    round_dir, number = display.coordinates(round_dir)
    if number != ROUND + 1:
        return prior.inspect_proposal(round_dir, plan)
    predecessor = core.verified_stitch()
    prior.validate_predecessor(plan, core.load(plan["proposal"]), predecessor)
    iteration, protocols = core.isolated(first.inspect_proposal, ROUND=ROUND, core=core)(round_dir, plan)
    return {**iteration, "previous_closure_scope": "verified_three_segment_round"}, protocols


def _prior_directory(number):
    return core.absolute(core.SUFFIX) if number == ROUND + 1 else prior._prior_directory(number)


def _go_checker():
    predecessor = core.verified_stitch()
    _, admission, original, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original)
    _require(predecessor.plan == original, "ordinary E6 epoch detached from its protected predecessor")
    facade = SimpleNamespace(PRIOR_ROUNDS=display.PRIOR_ROUNDS, predecessor_directory=_prior_directory)
    return core.isolated(close._check_go, reporting=facade, PAID_FILES=frozenset(freeze["paid_sources"]))


def preflight_round_go(plan_path, plan_pin, go_pin, plan):
    path = core.absolute(plan_path)
    round_dir, number = display.coordinates(path.parent.parent)
    core._next_number(number)
    _require(core.load(core.reference(path.relative_to(core.ROOT), plan_pin), path) == plan,
             "ordinary E6 lease does not bind its exact plan")
    inspect_proposal(round_dir, plan)
    go_path = round_dir / "launch-go.json"
    go = core.load(core.reference(go_path.relative_to(core.ROOT), go_pin), go_path)
    recurrence_ref = go["continuation_recurrence_review"]
    core.verify_recurrence_review(recurrence_ref)
    authority = display.authorization(plan["authorization"])
    helpers = _go_checker()(round_dir, number, go_path, go_pin, path, plan, plan_pin, authority)
    admission_ref, admission, original, _ = core.verify_admission()
    freeze = core.verify_freeze(admission["source_freeze"], original)
    archives = core.verify_round_archive(path, plan, live=True)
    refs = go["source_archive_pre_dispatch_commitments"]
    _require(len(archives) == len(refs) == len(freeze["paid_sources"]) + 1
             and all(ref in refs and helpers.get(ref["path"]) == ref["sha256"] for ref in archives)
             and all(helpers.get(str(source)) == freeze["paid_sources"][str(source)] for source in core.SOURCE_PATHS)
             and helpers.get(recurrence_ref["path"]) == recurrence_ref["sha256"]
             and go["launch_owner"] == "/root" and go["continuation_admission"] == admission_ref
             and go["source_pins"] == plan["source_pins"] == freeze["paid_sources"]
             and go["qualified_equipment"] == core.EQUIPMENT,
             "ordinary E6 GO lacks its source archive, recurrence or qualified equipment")
    if number == ROUND + 1:
        _require(go["predecessor_seal"] == verified_stitched_report(), "ordinary R51 lacks the sealed R50 stitch")
    return helpers


def close_round(round_dir, controller_session, controller_exit, awake_session, awake_exit,
                *, launch_go_path, launch_go_sha256):
    round_dir, number = display.coordinates(round_dir)
    core._next_number(number)
    execution = round_dir / "execution-001"
    request = core.load(core.file_ref(execution / "request.json"))
    plan = core.load(core.reference(Path(request["plan_path"]), request["plan_sha256"]))
    preflight_round_go(request["plan_path"], request["plan_sha256"], launch_go_sha256, plan)
    terminal = core.load(core.file_ref(execution / "closed.json"))
    cells = {cell["cell_id"]: cell for cell in plan["cells"]}
    for row in terminal["cells"]:
        if core._settled_row(row):
            core.verify_role_equipment(execution.relative_to(core.ROOT), cells[row["cell_id"]], row,
                                       request["plan_sha256"])
    return core.isolated(prior.close_round, core=core, preflight_round_go=preflight_round_go,
                         inspect_proposal=inspect_proposal, _go_checker=_go_checker)(
        round_dir, controller_session, controller_exit, awake_session, awake_exit,
        launch_go_path=launch_go_path, launch_go_sha256=launch_go_sha256)


def seal_round_report(round_dir):
    round_dir, number = display.coordinates(round_dir)
    core._next_number(number)
    proof = core.verify_historical_ordinary(round_dir.relative_to(core.ROOT), number)
    execution = round_dir / "execution-001"
    request = core.load(core.file_ref(execution / "request.json"))
    verifier = core.isolated(display.build_round_report, inspect_proposal=inspect_proposal)

    def build(*args, **kwargs):
        output = verifier(*args, **kwargs)
        report = json.loads(output["report.json"])
        report.update(qualified_equipment=core.EQUIPMENT, role_equipment={
            row["cell_id"]: core.verify_role_equipment(execution.relative_to(core.ROOT), cell, row,
                                                       request["plan_sha256"])
            for cell, row in zip(proof.plan["cells"], proof.closed["cells"], strict=True)
        }, sdk_inner_shell_propagation="unknown", complete_unmediated_coverage="unknown")
        output["report.json"] = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        return output

    return core.isolated(display.seal_round_report, build_round_report=build)(round_dir)


def _accepted_suffix_rows(execution, rows, original, threads, plan_pin):
    relative, exact = core.execution_coordinates(execution, core.SUFFIX)
    original_path = core.absolute(core.ORIGINAL_INPUTS["plan"]["path"])
    _, protocols = display.inspect_proposal(original_path.parent.parent, original)
    children, containers, accepted, equipment = [], [], [], {}
    for cell, row in zip(core.suffix_cells(original)[:len(rows)], rows, strict=True):
        _require(row["cell_id"] == cell["cell_id"], "suffix audit is not at the original declared position")
        if not core._settled_row(row):
            break
        core.first._verify_scored_binding(relative, row)
        evidence = core.verify_role_equipment(relative, cell, row, plan_pin)
        child, owned = close.previous._audit_cell(exact, cell, row, original_path, original,
                                                 protocols[cell["protocol"]], threads)
        children.extend(child)
        containers.extend(owned)
        accepted.append(row)
        equipment[cell["cell_id"]] = evidence
    return children, containers, accepted, equipment


def close_suffix(controller_session, controller_exit, awake_session, awake_exit, *, launch_go_sha256):
    """Close only the new E6 suffix after both actual tool waits and owned queries."""
    admission_ref, admission, original, before = core.verify_admission()
    go_ref = core.verify_go(launch_go_sha256, admission_ref, admission)
    relative, exact = core.execution_coordinates(core.SUFFIX, core.SUFFIX)
    request_ref, closed_ref = (core.file_ref(relative / name) for name in ("request.json", "closed.json"))
    request, closed = core.load(request_ref), core.load(closed_ref)
    _require(request["schema"] == core.SCHEMA and request["plan_path"] == admission["plan"]["path"]
             and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == go_ref
             and request["qualified_equipment"] == core.EQUIPMENT, "E6 close lacks the actual registered GO and equipment")
    waits, launch_ref, awake_start_ref, awake_ref, caffeinate_exit, top = core.isolated(
        first._true_suffix_waits, ROUND=ROUND)(exact, (controller_session, controller_exit, awake_session, awake_exit),
                                             go_ref, admission, request, request_ref)
    complete = closed["status"] == "completed"
    _require((complete and controller_exit == awake_exit == caffeinate_exit == 0)
             or (not complete and controller_exit != 0), "actual waits disagree with E6 controller status")
    if complete:
        _require(core._directory_unstarted(relative / "credit-stop.json"), "credit marker blocks clean E6 closure")
    rows = core.suffix_results(closed, admission, allow_stopped=not complete)
    core._require_no_forbidden_suffix_paths()
    owned_path, proof_path, stopped_path = (relative / name for name in (
        "independent-owned-closure.json", "controller-closure.json", "stopped-suffix-audit.json"))
    _require(all(core._directory_unstarted(path) for path in (owned_path, proof_path, stopped_path, core.STITCH)),
             "E6 suffix close must be exclusive")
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
    prior_count = len(threads)
    children, containers, accepted, equipment = _accepted_suffix_rows(
        exact, rows, original, threads, request["plan_sha256"])
    if complete:
        _require(tuple(row["cell_id"] for row in accepted) == core.SUFFIX_ORDER,
                 "complete E6 suffix needs both exact audits")
        close.display.previous._check_closed_decision(closed, [
            {"cell_id": row["cell_id"], "state": row["status"], "target": row["target"]}
            for row in (*before, *accepted)])
    absent, top_queries = close._query_owned(top, children, containers)
    now = datetime.now(timezone.utc).isoformat()
    absence = {"schema": "personal-memory/prompt-round-exact-owned-closure/v1", "observed_at_utc": now,
               "verified": absent, "closed_sha256": closed_ref["sha256"], "request_sha256": request_ref["sha256"],
               "actual_waits": waits, "top_pid_queries": top_queries, "checker_queries": children,
               "evaluator_queries": containers, "global_resource_enumeration": False,
               "permission_denied_counted_as_absent": False, "live_processes_terminated": False}
    binding = {"suffix_closed": closed_ref, "suffix_request": request_ref, "launch_go": go_ref,
               "plan": admission["plan"], **waits}
    if not complete or not absent:
        stop = {"schema": core.SCHEMAS["suffix-closure"], "status": "blocked_stopped_or_unverified_suffix",
                "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, **binding,
                "admission": admission_ref, "controller_status": closed["status"],
                "source_guard_diagnostic": observed, "source_guard_diagnostic_status": diagnostic_status,
                "partial_or_unverified_cell": closed["active_or_partial_cell"],
                "active_cleanup_unverified": (not absent or closed["active_or_partial_cell"] is not None
                                              or len(accepted) < len(rows)),
                "independently_observed_registered_prefix": [row["cell_id"] for row in accepted] if absent else [],
                "registered_prefix_observations": absence, "role_equipment": equipment,
                "qualified_equipment": core.EQUIPMENT, "score_claim_made": False,
                "credit": close._stop_credit(exact, closed["status"])}
        core.write_new(stopped_path, stop)
        return stop

    core.verify_owned_waits(absence, binding, request, core.load(launch_ref), core.load(awake_start_ref), core.load(awake_ref))
    core.first._verify_owned_rosters(relative, accepted, absence, original)
    core.write_new(owned_path, absence)
    proof = {"schema": core.SCHEMAS["suffix-closure"], "status": "verified_closed_suffix", "observed_at_utc": now,
             "admission": admission_ref, **binding, "launch": launch_ref,
             "owned_awake_request": awake_start_ref, "owned_awake_closed": awake_ref, "controller_pid": top["controller"],
             "caffeinate_os_exit": caffeinate_exit, "owned_absence_verified": True,
             "previous_threads_checked": prior_count, "new_threads_checked": len(threads) - prior_count,
             "frozen_original_inputs": frozen, "formal_scored_cells": sum(row["status"] == "scored" for row in accepted),
             "independent_owned_closure": core.file_ref(owned_path), "qualified_equipment": core.EQUIPMENT,
             "role_equipment": equipment}
    core.write_new(proof_path, proof)
    suffix_closure = core.file_ref(proof_path)
    stitch = {"schema": core.SCHEMAS["stitch"], "status": "verified_three_segment_round",
              "round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "admission": admission_ref,
              "segments": core.physical_segments(suffix_closure), "permanent_unscored_cells": list(core.HOLES),
              "qualified_equipment": core.EQUIPMENT, "suffix_closure": suffix_closure, "decision": closed["decision"]}
    core.write_new(core.STITCH, stitch)
    core.verified_stitch()
    return stitch


def guard_slot_counts(slots):
    """Keep the cell count distinct from the number of affected logical rounds."""
    keys = [(slot["round"], slot["cell_id"]) for slot in slots]
    _require(all(type(number) is int and 1 <= number <= core.LIMIT and cell_id in core.ORDER
                 for number, cell_id in keys) and len(keys) == len(set(keys)), "invalid or duplicate permanent guard slot")
    return len(keys), len({number for number, _ in keys})


def qualified_round_row(proof, *, proposal, partial_validation, segments, role_equipment):
    plan, closed = proof.plan, proof.closed
    rows, decided = closed["cells"], closed["decision"]
    cells = [second._cell(row) for row in rows]
    targets = {cell["cell_id"]: cell["target"] for cell in cells}
    regressions = {cell["cell_id"]: cell["regression"] for cell in cells}
    _require(closed["status"] == "verified_three_segment_round"
             and tuple(cell["cell_id"] for cell in cells) == core.ORDER
             and all(row["status"] == core.UNSCORED and row["target"] is row["regression"] is None
                     and type(row["formal_attempts"]) is int and row["formal_attempts"] == 0 for row in rows[:len(core.HOLES)])
             and all(core._settled_row(row) for row in rows[len(core.HOLES):])
             and all((row["status"] == "scored" and type(row["target"]) is bool
                      and (row["regression"] is None or type(row["regression"]) is bool))
                     or (row["status"] == "budget_unknown" and row["target"] is row["regression"] is None)
                     for row in rows[len(core.HOLES):])
             and decided["targets"] == targets and decided["all_four_T_known"] is False
             and decided["protocol_adoption"] == "inconclusive" and decided["memory_benefit"] == "unknown"
             and decided["regression_used_for_adoption"] is False and decided["production_promoted"] is False
             and len(segments) == 3 and set(partial_validation) == set(core.HOLES)
             and set(role_equipment) == set(core.SUFFIX_ORDER), "public report cannot alter R50's two permanent unknowns")
    submissions = Counter("memory" if role["original_card_sent"] else "empty" for cell in cells
                          for role in cell["roles"].values() if role["stdin_submitted"])
    validation = Counter()
    for row in rows[len(core.HOLES):]:
        for role in row["validation"].values():
            validation.update(role["trusted_verification"]["summary"])
    return {"round": ROUND, "global_round": ROUND + display.PRIOR_ROUNDS, "status": "three_segment_cells_closed",
            "rule_id": proposal["rule_id"], "dimension": proposal["dimension"], "cells": cells, "T": targets,
            "R": regressions, "formal_target_known": False, "protocol_adoption": "inconclusive",
            "memory_benefit": "unknown", "rule_T_benefit": None, "candidate_card_comparison": "missing",
            "formal_scored_cells": sum(cell["state"] == "scored" for cell in cells),
            "verified_role_submissions": dict(submissions), "registered_validation": dict(validation),
            "locked_partial_registered_public_validation": partial_validation,
            "protocol_sha256": {side: ref["sha256"] for side, ref in plan["protocols"].items()},
            "previous_closed_sha256": plan["previous_completed"]["sha256"],
            "previous_controller_closure_sha256": plan["previous_external_closure"]["sha256"],
            "closed_sha256": proof.closed_ref["sha256"], "controller_closure_sha256": proof.closure_ref["sha256"],
            "segments": segments, "permanent_unscored_cells": list(core.HOLES),
            "unscored_is_not_clean_budget": True, "entry_subtype_path_actor_cause": "unknown",
            "qualified_equipment": core.EQUIPMENT, "role_equipment": role_equipment,
            "sdk_inner_shell_propagation": "unknown", "complete_unmediated_coverage": "unknown"}


def _row(proof):
    closure = core.load(proof.closure_ref, core.SUFFIX / "controller-closure.json")
    partial_refs = (core.ORIGINAL_INPUTS["partial"], core.E5_INPUTS["partial_science"])
    partial_validation = {cell_id: core.load(ref)["publication_registered_validation"]
                          for cell_id, ref in zip(core.HOLES, partial_refs, strict=True)}
    return qualified_round_row(proof, proposal=core.load(proof.plan["proposal"]), partial_validation=partial_validation,
                               segments=core.physical_segments(proof.closure_ref), role_equipment=closure["role_equipment"])


def _notes():
    return ("第 50 轮原现行无卡与 E5 候选有卡分别在正式评分前停止，两格的正式 T/R 永久未知。"
            "两次真实停止和各自有限的资源核验证据保留。条目、来源、操作者和共同原因未知。"
            "两格各自的注册公开验证另列。规则采纳未定，候选有卡与无卡的配对缺测，R 只观察。"
            "E6 的提交环境与有限公开资格证据分别绑定。SDK 内部 Shell 传播与全部未介导调用覆盖仍未知。")


def seal_suffix_report():
    proof = core.verified_stitch()
    row = _row(proof)
    summary = {"status": "VERIFIED_THREE_SEGMENT_ROUND", "independently_closed_rounds": 1,
               "all_four_T_known_rounds": 0, "formal_scored_cells": row["formal_scored_cells"],
               "paired_T": display._pair_counts([row]), "stopped_round": None,
               "verified_role_submissions": row["verified_role_submissions"],
               "registered_validation": row["registered_validation"]}
    files = display._render([{**row, "report_receipt_sha256": None}], summary)
    files["report.zh.md"] += f"\n{_notes()}\n"
    directory = core.absolute(SUFFIX_REPORT)
    directory.mkdir(exist_ok=False)
    for name, body in files.items():
        with (directory / name).open("x", encoding="utf-8") as stream:
            stream.write(body)
    receipt = {"schema": core.SCHEMAS["suffix-display"], "status": "verified_read_only_three_segment_display",
               "round": ROUND, "stitch": proof.closed_ref, "suffix_closure": proof.closure_ref,
               "segments": row["segments"], "qualified_equipment": core.EQUIPMENT,
               "outputs": {name: core.file_ref(SUFFIX_REPORT / name) for name in files}}
    core.write_new(SUFFIX_REPORT / "receipt.json", receipt)
    return core.file_ref(SUFFIX_REPORT / "receipt.json")


def verified_stitched_report(proof=None):
    proof = core.verified_stitch() if proof is None else proof
    row = _row(proof)
    receipt_ref = core.file_ref(SUFFIX_REPORT / "receipt.json")
    receipt = core.load(receipt_ref)
    _require(receipt["schema"] == core.SCHEMAS["suffix-display"]
             and receipt["status"] == "verified_read_only_three_segment_display" and receipt["round"] == ROUND
             and receipt["stitch"] == proof.closed_ref and receipt["suffix_closure"] == proof.closure_ref
             and receipt["segments"] == row["segments"] and receipt["qualified_equipment"] == core.EQUIPMENT
             and set(receipt["outputs"]) == {"cells.csv", "report.zh.md", "report.json"},
             "sealed E6 display does not bind its actual three segment evidence")
    for name, ref in receipt["outputs"].items():
        core._verify(ref, SUFFIX_REPORT / name)
    actual = core.load(receipt["outputs"]["report.json"])
    _require(actual["rounds"] == [{**row, "report_receipt_sha256": None}], "sealed E6 report differs from actual results")
    return receipt_ref


def _read_stopped_prefix(stop, terminal, rows, admission, original, request, request_ref, closed_ref):
    observations = stop["registered_prefix_observations"]
    _require(stop["status"] == "blocked_stopped_or_unverified_suffix" and stop["round"] == ROUND
             and stop["global_round"] == ROUND + display.PRIOR_ROUNDS
             and stop["admission"] == core.file_ref(core.ADMISSION) and stop["plan"] == admission["plan"]
             and stop["launch_go"] == request["launch_go"]
             and stop["qualified_equipment"] == request["qualified_equipment"] == core.EQUIPMENT
             and stop["controller_status"] == terminal["status"]
             and stop["partial_or_unverified_cell"] == terminal["active_or_partial_cell"]
             and observations["closed_sha256"] == closed_ref["sha256"]
             and observations["request_sha256"] == request_ref["sha256"],
             "stopped suffix detached from its E6 registration, equipment or controller")
    accepted = [row for row in rows if core._settled_row(row)]
    if observations["verified"] is not True:
        _require(not stop["independently_observed_registered_prefix"], "unverified resources cannot support formal results")
        return []
    _require(stop["independently_observed_registered_prefix"] == [row["cell_id"] for row in accepted],
             "stopped suffix has a different accepted prefix")
    if not accepted:
        return []
    relative, exact = core.execution_coordinates(core.SUFFIX, core.SUFFIX)
    launch, awake_start, awake = (core.load(core.file_ref(relative / name)) for name in (
        "launch.json", "owned-awake-request.json", "owned-awake-closed.json"))
    waits = observations["actual_waits"]
    _require(type(waits["controller_os_exit"]) is int and waits["controller_os_exit"] != 0
             and terminal["status"] != "completed", "stopped suffix wait differs from its terminal status")
    core.verify_owned_waits(observations, {"suffix_closed": closed_ref, "suffix_request": request_ref,
                                          "launch_go": request["launch_go"], "plan": admission["plan"], **waits},
                            request, launch, awake_start, awake)
    core.first._verify_owned_rosters(relative, accepted, observations, original)
    _, _, audited, equipment = _accepted_suffix_rows(exact, accepted, original, core.prefix_threads(), request["plan_sha256"])
    _require(audited == accepted and stop["role_equipment"] == equipment,
             "stopped E6 prefix differs from its retained sidecars and exact resources")
    return accepted


def partial_suffix_display(original):
    count = core.isolated(second.partial_counts, core=core)
    return core.isolated(second.partial_suffix_display, core=core, partial_counts=count,
                         _reading_verified_prefix=_read_stopped_prefix)(original)


def aggregate():
    original, before = core.protected_original()
    stitched_rows = prior._historical_stitches()
    proof = None if core._directory_unstarted(core.STITCH) else core.verified_stitch()
    partial = partial_suffix_display(original) if proof is None else None
    sealed = None if proof is None else {**_row(proof), "report_receipt_sha256": verified_stitched_report(proof)["sha256"]}

    def row_for(round_dir, number):
        if number in stitched_rows:
            return stitched_rows[number]
        if number == ROUND and sealed is not None:
            return sealed
        result = display._round_row(round_dir, number)
        if number == ROUND:
            prior._original_stopped_row(result, original, before, partial)
            return {**result, "e5_stopped": core.E5_INPUTS["closed"], "rule_T_benefit": None,
                    "candidate_card_comparison": "missing"}
        if result["status"] == "four_cells_closed":
            observed = core.verify_historical_ordinary(Path(round_dir).relative_to(core.ROOT), number)
            _require(observed.closed_ref["sha256"] == result["closed_sha256"]
                     and observed.closure_ref["sha256"] == result["controller_closure_sha256"],
                     "ordinary display detached from its actual epoch")
        return result

    stitched = set(stitched_rows)
    if sealed is not None:
        stitched.add(ROUND)

    def classify(rows, previous_closed, previous_proof, incumbent, tested):
        return prior._classify_with_stitches(rows, previous_closed, previous_proof, incumbent, tested, stitched)

    summary = json.loads(core.isolated(display.aggregate, _round_row=row_for, _classify=classify)()["report.json"])
    rows = summary["rounds"]
    settled_count = summary["independently_closed_rounds"]
    settled = rows[:settled_count]
    started = sum(len(row["cells"]) for row in settled)
    roles = sum(len(cell["roles"]) for row in settled for cell in row["cells"])
    partial_scored = 0
    if proof is None:
        partial_cells = (partial or {}).get("cells", [])
        started += len(before) + len(partial_cells)
        roles += sum(len(row["roles"]) for row in before) + sum(len(row["roles"]) for row in partial_cells)
        partial_scored = (partial or {}).get("formal_cells_added", 0)
    elif settled_count < core.LIMIT:
        extra_started, extra_roles = core.isolated(third._ordinary_partial_counts, core=core)(settled_count + 1)
        started += extra_started
        roles += extra_roles
    _require(started <= 400 and roles <= 800 and roles <= 2 * started, "authorized physical budget exceeded")
    guard_cells, guard_rounds = guard_slot_counts(core.PERMANENT_HOLES)
    summary.update(physical_started_cells_from_requests=started, actual_native_roles_with_bound_retained_terminal=roles,
                   native_roles_without_retained_terminal_not_inferred=True,
                   permanent_unscored_guard_slots=core.PERMANENT_HOLES, permanent_unscored_guard_cells=guard_cells,
                   distinct_guard_affected_logical_rounds=guard_rounds,
                   formal_scored_cells=summary["formal_scored_cells"] + partial_scored,
                   formal_scored_cells_in_verified_stopped_suffix_prefix=partial_scored,
                   round_50_original_stop_retained=core.ORIGINAL_INPUTS["closed"],
                   round_50_e5_stop_retained=core.E5_INPUTS["closed"], round_50_partial_suffix=partial)
    files = display._render(rows, summary)
    notes = (first._notes(), second._notes(), third._notes(), prior.fourth._notes(), _notes())
    files["report.zh.md"] += "\n" + "\n\n".join(notes) + "\n"
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    suffix = commands.add_parser("close-suffix")
    ordinary = commands.add_parser("close-round")
    ordinary.add_argument("--round-dir", required=True, type=Path)
    ordinary.add_argument("--launch-go", required=True, type=Path)
    for command in (suffix, ordinary):
        command.add_argument("--controller-session", required=True, type=int)
        command.add_argument("--controller-exit", required=True, type=int)
        command.add_argument("--awake-session", required=True, type=int)
        command.add_argument("--awake-exit", required=True, type=int)
        command.add_argument("--launch-go-sha256", required=True)
    commands.add_parser("seal-suffix-report")
    report = commands.add_parser("seal-round-report")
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
        return int(close_suffix(*waits, launch_go_sha256=args.launch_go_sha256)["status"] != "verified_three_segment_round")
    result = close_round(args.round_dir, *waits, launch_go_path=args.launch_go, launch_go_sha256=args.launch_go_sha256)
    return int(result["status"] != "verified_closed_round")


if __name__ == "__main__":
    raise SystemExit(main())
