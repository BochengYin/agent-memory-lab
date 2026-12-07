"""Verify and stitch the two immutable physical segments of R77."""

import argparse

from . import mechanism_campaign_ninth_continuation as recovery
from . import prompt_round_close as typed_close


EPOCH, ROUND, GLOBAL_ROUND = recovery.EPOCH, recovery.ROUND, recovery.GLOBAL_ROUND
ORIGINAL, SUFFIX = recovery.ORIGINAL, recovery.SUFFIX
absolute, file_ref, load = recovery.absolute, recovery.file_ref, recovery.load
require, write_new = recovery.require, recovery.write_new
e8 = recovery.e8
DIRECTORY = EPOCH / "r77-stitched-001"
CLOSED, CLOSURE = DIRECTORY / "closed.json", DIRECTORY / "controller-closure.json"
INPUT_PATH = EPOCH / "r77-suffix-stitch-inputs-001.json"
SCHEMA = "personal-memory/e9-r77-verified-two-segment-round/v1"
CLOSURE_SCHEMA = "personal-memory/e9-r77-stitch-external-closure/v1"
STATUS = "verified_two_segment_round"


def _actual_waits(ref, launch, native_exit):
    summary = load(ref)
    require(summary["issuer"] == "/root" and summary["round"] == ROUND
            and summary["native_called_once"] is summary["original_waits_are_real"] is True
            and summary["score_or_reason_backfilled"] is False,
            "wait capture does not assert original single-execution tool observations")
    sessions = (launch["controller_exec_session"], launch["owned_awake_exec_session"])
    require(all(type(value) is int and value > 0 for value in sessions) and len(set(sessions)) == 2,
            "suffix native and owned-awake must have distinct actual sessions")
    for role, session, expected_exit, launch_chunk in zip(
            ("native", "awake"), sessions, (native_exit, 0),
            (launch["controller_start_tool_chunk"], launch["awake_start_tool_chunk"]), strict=True):
        meta = summary[role]
        original_tools = load(meta["original_tools"])
        start, subsequent = original_tools["start"], original_tools["subsequent"]
        require(type(subsequent) is list and bool(subsequent) and start["session_id"] == meta["session"] == session
                and start["chunk_id"] == meta["start_chunk"] == launch_chunk and start.get("exit_code") is None,
                "original tool start and launch do not bind the same process observation")
        for poll in subsequent[:-1]:
            require(poll["input"]["session_id"] == poll["result"]["session_id"] == session
                    and poll["result"].get("exit_code") is None, "an original wait changed session or ended early")
        final = subsequent[-1]["result"]
        require(subsequent[-1]["input"]["session_id"] == session and final.get("session_id") is None
                and type(final["exit_code"]) is int and final["exit_code"] == meta["os_exit"] == expected_exit
                and final["chunk_id"] == meta["completion_chunk"],
                "the actual terminal tool result has a different status")
    return sessions


def _verify_suffix_launch(operator, request, launch, start, awake, sessions, go):
    pid = request["os_pid"]
    require(type(pid) is int and pid > 1
            and launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and (launch["round"], launch["global_round"]) == (ROUND, GLOBAL_ROUND)
            and launch["plan_path"] == request["plan_path"] == recovery.ORIGINAL_PLAN["path"]
            and launch["plan_sha256"] == request["plan_sha256"] == recovery.ORIGINAL_PLAN["sha256"]
            and launch["launch_go_sha256"] == go["sha256"]
            and launch["request_sha256"] == awake["controller_request_sha256"] == operator["request"]["sha256"]
            and awake["controller_plan_sha256"] == recovery.ORIGINAL_PLAN["sha256"]
            and launch["controller_pid"] == awake["controller_pid"] == pid
            and (launch["controller_exec_session"], launch["owned_awake_exec_session"]) == sessions
            and launch["owned_awake"] == start and all(awake[k] == v for k, v in start.items())
            and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", str(pid)]
            and type(awake["caffeinate_os_exit"]) is int and awake["caffeinate_os_exit"] == 0
            and awake["true_Popen_wait"] is True,
            "the actual suffix request, launch and true awake wait differ")


def _verify_suffix_resources(operator, request, sessions, awake, rows, plan):
    owned = load(operator["external_owned_closure"], SUFFIX / "independent-owned-closure.json")
    top = owned["top_pid_queries"]
    top_ids = {row["role"]: row["pid"] for row in top}
    wait = owned["actual_waits"]
    require(owned["schema"] == "personal-memory/prompt-round-exact-owned-closure/v1"
            and owned["verified"] is True and owned["closed_sha256"] == operator["closed"]["sha256"]
            and owned["request_sha256"] == operator["request"]["sha256"]
            and all(owned[key] is False for key in (
                "global_resource_enumeration", "permission_denied_counted_as_absent", "live_processes_terminated"))
            and (wait["controller_exec_session"], wait["awake_exec_session"]) == sessions
            and type(wait["controller_os_exit"]) is type(wait["awake_helper_os_exit"]) is int
            and wait["controller_os_exit"] == wait["awake_helper_os_exit"] == 0
            and top_ids == {"controller": request["os_pid"], "awake_helper": awake["helper_pid"],
                            "caffeinate": awake["caffeinate_pid"]}
            and len(top) == len(set(top_ids.values())) == 3
            and all(type(pid) is int and pid > 1 for pid in top_ids.values())
            and all(e8.first._absent(row) for row in top)
            and all(row["semantics"] == "exact_no_such_container" and row["docker_exit_code"] == 1
                    for row in owned["evaluator_queries"]),
            "saved exact-owned queries do not prove the actual suffix roster absent")
    e8.first._verify_owned_rosters(SUFFIX, rows, owned, plan)
    return owned


def _suffix_inputs(inputs):
    operator = inputs["suffix_segment"]
    require(set(operator) == {"request", "closed", "actual_wait_refs", "launch", "owned_awake_request",
                             "owned_awake_closed", "external_owned_closure", "registered_public_docker_closure"},
            "the suffix needs the exact saved registration and closure references")
    request = load(operator["request"], SUFFIX / "request.json")
    closed = load(operator["closed"], SUFFIX / "closed.json")
    launch = load(operator["launch"], SUFFIX / "launch.json")
    start = load(operator["owned_awake_request"], SUFFIX / "owned-awake-request.json")
    awake = load(operator["owned_awake_closed"], SUFFIX / "owned-awake-closed.json")
    waits = operator["actual_wait_refs"]
    require(set(waits) == {"combined", "native", "awake"}, "missing original native or awake tool evidence")
    summary = load(waits["combined"])
    require(all(summary[role]["original_tools"] == waits[role] for role in ("native", "awake")),
            "the physical suffix wait summary and original tools differ")
    sessions = _actual_waits(waits["combined"], launch, 0)
    return operator, request, closed, launch, start, awake, sessions


def _logical(ref):
    inputs = load(ref, INPUT_PATH)
    require(inputs["schema"] == "personal-memory/e9-r77-suffix-stitch-inputs/v1"
            and inputs["issuer"] == "/root" and inputs["round"] == ROUND
            and inputs["global_round"] == GLOBAL_ROUND and inputs["original_plan"] == recovery.ORIGINAL_PLAN,
            "typed stitch inputs do not identify the original R77")
    admitted, admission, go, authority, prefix = recovery.admission_and_go(
        inputs["admission"]["sha256"], inputs["launch_go"]["sha256"])
    require(admitted == inputs["admission"] and go == inputs["launch_go"], "suffix GO or admission alias")
    plan = load(recovery.ORIGINAL_PLAN, recovery.PLAN)
    require(tuple(row["cell_id"] for row in plan["cells"]) == recovery.ORDER, "incorrect original plan roster")
    original_waits = load(recovery.ORIGINAL_WAITS)
    original_launch = load(recovery.ORIGINAL_LAUNCH, ORIGINAL / "launch.json")
    require(original_launch["request_sha256"] == recovery.ORIGINAL_REQUEST["sha256"]
            and original_launch["launch_go_sha256"] == recovery.ORIGINAL_GO["sha256"]
            and original_launch["plan_sha256"] == recovery.ORIGINAL_PLAN["sha256"],
            "the original launch no longer binds its original request and frozen plan")
    first_sessions = _actual_waits(recovery.ORIGINAL_WAITS, original_launch, 1)

    operator, request, physical, launch, start, awake, sessions = _suffix_inputs(inputs)
    require(len(set((*first_sessions, *sessions))) == 4, "a suffix cannot reuse a first-segment session")
    _verify_suffix_launch(operator, request, launch, start, awake, sessions, go)
    require(physical["schema"] == recovery.SCHEMA and physical["status"] == "completed"
            and physical["original_stop"] == authority["original_stop"]
            and physical["error_type"] is physical["active_or_partial_cell"] is None
            and physical["plan_sha256"] == recovery.ORIGINAL_PLAN["sha256"]
            and physical["new_cards_written"] == 0 and physical["production_promoted"] is False
            and recovery.unstarted(SUFFIX / "credit-stop.json"),
            "a stopped or incomplete suffix cannot close a legal logical round")
    after = physical["cells"]
    require(tuple(row["cell_id"] for row in after) == recovery.SUFFIX_ORDER
            and all(e8.old._settled_row(row) for row in after), "not the exact three settled suffix rows")
    owned = _verify_suffix_resources(operator, request, sessions, awake, after, plan)

    epoch = recovery.RecoveryEpoch(recovery.BINDING["sha256"])
    freeze = epoch.verify_freeze(recovery.E8_FREEZE)
    _, _, _, proposal = epoch.verify_tool_plan(absolute(recovery.PLAN), plan)
    campaign = e8._native()
    history, _, _ = epoch.native_epoch(campaign, freeze)
    _, previous = history(proposal)
    threads = e8.first._with_fresh(previous, [prefix])
    require(len(threads) == len(previous) + 2, "first segment role lineage changed")

    checkers, evaluators = [], []
    for cell, row in zip(plan["cells"][1:], after, strict=True):
        require(e8.third._cell_identity(cell) == e8.third._cell_identity(row), "crossed physical score row")
        epoch.verify_role_equipment(SUFFIX, cell, row, recovery.ORIGINAL_PLAN["sha256"])
        text = campaign._protocol(proposal, cell["protocol"])
        checker_rows, evaluator_rows = typed_close._audit_cell(
            absolute(SUFFIX), cell, row, absolute(recovery.PLAN), plan, text, threads)
        checkers.extend(checker_rows)
        evaluators.extend(evaluator_rows)
    require(len(checkers) == len(owned["checker_queries"])
            and len(evaluators) == len(owned["evaluator_queries"])
            and threads == e8.first._with_fresh(previous, [prefix, *after]),
            "suffix typed audits do not match the owned-resource and fresh-thread rosters")
    # The original E8 verifier zips cells to physical rows. Narrow only the in-memory
    # resource view; the on-disk plan and every role/score audit stay unchanged.
    epoch.verify_independent_public_closure(
        SUFFIX, {**plan, "cells": plan["cells"][1:]}, physical, operator["registered_public_docker_closure"])

    rows = [prefix, *after]
    decision = campaign.prior.decide(rows)
    logical = {"schema": SCHEMA, "status": STATUS, "round": ROUND, "global_round": GLOBAL_ROUND,
               "plan_sha256": recovery.ORIGINAL_PLAN["sha256"], "cells": rows, "decision": decision,
               "new_cards_written": 0, "production_promoted": False, "source_is_logical_not_physical": True}

    def source(execution, row, segment):
        path = execution / "cells" / row["cell_id"] / "xarray" / row["arm"] / "independent-audit.json"
        return {"execution": str(execution), "audit": file_ref(path), "segment": segment}

    first = {"execution": str(ORIGINAL), "plan": recovery.ORIGINAL_PLAN, "request": recovery.ORIGINAL_REQUEST,
             "closed": authority["original_stop"], "external_owned_closure": authority["failure_closure"],
             "actual_wait_refs": {"combined": recovery.ORIGINAL_WAITS, **{
                 role: original_waits[role]["original_tools"] for role in ("native", "awake")}},
             "original_metadata_red": authority["metadata_red"], "repaired_metadata_green": authority["metadata_green"],
             "prefix_adjudication": admission["retained_prefix"],
             "prefix_actual_root_readback": admission["retained_prefix_actual_root_readback"]}
    suffix = {**operator, "execution": str(SUFFIX), "plan": recovery.ORIGINAL_PLAN, "launch_go": go}
    proof = {"schema": CLOSURE_SCHEMA, "status": STATUS, "round": ROUND, "global_round": GLOBAL_ROUND,
             "inputs": ref, "original_plan": recovery.ORIGINAL_PLAN, "first_segment": first, "suffix_segment": suffix,
             "cell_sources": {prefix["cell_id"]: source(ORIGINAL, prefix, "first"),
                              **{row["cell_id"]: source(SUFFIX, row, "suffix") for row in after}},
             "history": {"previous_threads_checked": len(previous), "new_threads_checked": len(threads - previous),
                         "actual_roles": sum(len(row["roles"]) for row in rows),
                         "prior_legal_release": e8.PREDECESSOR},
             "decision": decision, "epoch_binding": recovery.BINDING, "source_freeze": recovery.E8_FREEZE,
             "admission": admitted, "operational_sources": admission["source_freeze"]}
    return logical, proof, plan


def build_stitch(input_sha256):
    ref = recovery.reference(INPUT_PATH, input_sha256)
    require(recovery.unstarted(DIRECTORY), "logical stitch output already exists")
    logical, proof, _ = _logical(ref)
    absolute(DIRECTORY).mkdir(mode=0o700)
    write_new(CLOSED, logical)
    write_new(CLOSURE, {**proof, "logical_closed": file_ref(CLOSED)})


def verify_stitch(pin=None):
    closed_ref, closure_ref = file_ref(CLOSED), file_ref(CLOSURE)
    require(pin is None or pin == closure_ref["sha256"], "wrong verified logical closure pin")
    closure = load(closure_ref, CLOSURE)
    logical, expected, plan = _logical(closure["inputs"])
    require(load(closed_ref, CLOSED) == logical and closure == {**expected, "logical_closed": closed_ref},
            "logical closure is detached from its exact original physical segments")
    return e8.first.Predecessor(closed_ref, closure_ref, logical, plan)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs-sha256", required=True)
    args = parser.parse_args(argv)
    build_stitch(args.inputs_sha256)


if __name__ == "__main__":
    main()
