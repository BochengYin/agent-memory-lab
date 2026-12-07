"""Continue the one original, unstarted round-24 condition after exact admission."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re

from . import mechanism_campaign_continuation as first
from . import mechanism_campaign_second_continuation as second
from .mechanism_campaign_continuation import (
    AUTHORIZATION, CAMPAIGN, GUARD_SOURCE, LIMIT, ROOT, ROLES, SCHEMA, UNSCORED,
    _absent, _directory_unstarted, _read, _verify, absolute, file_ref, isolated,
    load, reference, require, write_new,
)

ROUND = 24
ROUND_DIR = CAMPAIGN / "rounds/round-024"
ORIGINAL = ROUND_DIR / "execution-001"
ORDER = first.ORDER
PREFIX = ORDER[:2]
HOLE = ORDER[2]
SUFFIX_ORDER = ORDER[3:]
PARTIAL = ORIGINAL / "cells" / HOLE / "xarray/none"
EPOCH = CAMPAIGN / "continuation-003"
SUFFIX = EPOCH / "execution-001"
PLAN = EPOCH / "prepare-001/plan.json"
FREEZE = EPOCH / "source-freeze-001.json"
ADMISSION = EPOCH / "admission-001.json"
GO = EPOCH / "launch-go.json"
GREEN = EPOCH / "prelaunch-green-001.json"
STITCH = EPOCH / "stitch-001.json"
RECURRENCE = EPOCH / "recurrence-review-001.json"
RELEASE_PATHS = {
    "full": ROUND_DIR / "full-public-assessment-001.json",
    "publication": ROUND_DIR / "publication-readback-001.json",
    "independent": ROUND_DIR / "publication-independent-readback-001.json",
    "memory": CAMPAIGN / "experiment-memory/round-024.json",
}
UNIT_SOURCE = Path("tests/unit/test_mechanism_campaign_third_continuation.py")
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "mechanism_campaign_third_continuation.py",
    "mechanism_campaign_third_continuation_reporting.py",
))
SCHEMAS = {name: f"personal-memory/prompt-rsi-r24-{name}/v1" for name in second.SCHEMAS}
SUFFIX_SCHEMA = SCHEMAS["protected-suffix"]
EMPTY = second.EMPTY
expected_cell_request = second.expected_cell_request
verify_round_archive = second.verify_round_archive
check_capacity = second.check_capacity

ORIGINAL_INPUTS = {
    "engineering": reference(EPOCH / "engineering-decision-001.json", "9f293c2456f847e758989daf2912dc6010340903dfcbda196a06a3cb41483c9d"),
    "old_freeze": reference(second.FREEZE, "d074f3a9756a971a2f15b19b70a2484731637c607083de1b86939c48319412f6"),
    "old_stitch": reference(second.STITCH, "7792cd88c42cf96d6484395c3e3fcfed9e4773a7628455ce2fa84d57e49a5d77"),
    "old_display": reference(second.EPOCH / "reporting-001/receipt.json", "42a12c9e6bc523a46adcbce3a4114fb6011a0c4e7aa32d0f86652caa259b9bf2"),
    "plan": reference(ROUND_DIR / "prepare-001/plan.json", "24d27daab53cec28c0e7483057c0538f5cef6e788258227603916544761466cb"),
    "request": reference(ORIGINAL / "request.json", "48293be3883afdd99a95f77573c7bdc22323f507909cb14b5eb39b864d5d2e2f"),
    "closed": reference(ORIGINAL / "closed.json", "4b6a927d4b7cb73b2258bae101dd1785020161a58a0d9b9d805c2d32bb7fff41"),
    "stop": reference(ORIGINAL / "stopped-round-audit.json", "85062bf9d6a93712bfca552c6686840de2404384c44e894180bf355b583e489c"),
    "guard": reference(ORIGINAL / "source-guard-stop.json", "9dcf224a21f18a8476045fb87a3f903081072d3730a3938ecd51cf4d921549a1"),
    "guard_audit": reference(ORIGINAL / "source-guard-stopped-audit.json", "aec836773e844f0065dd9be201b754e9812705fd32a261f3303727811e443f97"),
    "owned": reference(ROUND_DIR / "partial-independent-owned-closure-001.json", "82e13476f7386f8e28303f55c97dd13ad22b107b54a3edd7933855f3155388d7"),
    "partial": reference(ROUND_DIR / "candidate-none-partial-public-assessment-001.json", "9bf080daf7373b0c9e5d0786a35a5e99984b4c1845f420a11f78239a208daa10"),
    "registry": reference(ROUND_DIR / "candidate-none-retained-registry-anchor-001.json", "004b56cb84249b56045f1bcaa2aa169af4c9629aa6eb7a2b52e08ef986cb1469"),
    "scope": reference(ROUND_DIR / "partial-continuation-scope-independent-review-001.json", "de17d4b80bc000a43223b7bff11dd0953f3e71ee6e309b5e2046f91924a49dff"),
    "old_go": reference(ROUND_DIR / "launch-go.json", "1a59d5da6e182e25ce8bd5b8589486e2c48d713254c67cd174bd89a974e82d66"),
    "old_launch": reference(ORIGINAL / "launch.json", "45100a6daa5993e1b826905c8887c4c138d1f549c99741db0843de315a31ba9e"),
    "old_awake": reference(ORIGINAL / "owned-awake-request.json", "88131d7155d9ca0e5376ca81b47fe7b8ce762aad9d672c83c9a4911ee47a8aae"),
    "old_awake_closed": reference(ORIGINAL / "owned-awake-closed.json", "2f2e0249cd8e812c392d7ca02290d3717ebc1a4d85a368bca0d76bb76007d7d1"),
    "partial_request": reference(PARTIAL / "request.json", "f463bb845a9d2b91a9d0b05d89e6e2420865301fd22458616f7600eb16dee62e"),
}


def execution_coordinates(execution, expected):
    """Return the explicit relative hash coordinate and absolute scorer coordinate."""
    expected, supplied = Path(expected), Path(execution)
    require(expected != Path(".") and not expected.is_absolute() and ".." not in expected.parts
            and supplied in {expected, ROOT / expected}, "unexpected execution coordinate")
    exact = ROOT / expected
    require(exact.is_dir() and exact.resolve(strict=True) == exact,
            "execution directory must be ordinary")
    return expected, exact


def _cell_identity(row):
    return row["cell_id"], row["protocol"], row["arm"]


def _condition(cell_id):
    return (cell_id, *cell_id.split("_", 1))


def _settled_row(row):
    return (row["credit_stop"] is False and row["owned_absence_verified"] is True
            and ((row["status"] == "scored" and type(row["target"]) is bool
                  and (row["regression"] is None or type(row["regression"]) is bool))
                 or (row["status"] == "budget_unknown" and row["target"] is row["regression"] is None)))


def validate_roster(plan_cells, prefix_rows, partial_row, suffix_rows=()):
    """Validate roles of the physical segments without manufacturing missing scores."""
    require(tuple(map(_cell_identity, plan_cells)) == tuple(map(_condition, ORDER)),
            "round 24 changed the original four conditions")
    require(tuple(map(_cell_identity, prefix_rows)) == tuple(map(_condition, PREFIX))
            and all(_settled_row(row) and row["status"] == "scored"
                    and row["target"] is False and row["regression"] is True for row in prefix_rows),
            "round 24 stopped prefix lost its independently scored outcomes")
    require(_cell_identity(partial_row) == _condition(HOLE) and partial_row["status"] == UNSCORED
            and partial_row["target"] is partial_row["regression"] is None
            and type(partial_row["formal_attempts"]) is int and partial_row["formal_attempts"] == 0,
            "the original guard slot cannot acquire a score")
    require(len(suffix_rows) <= 1 and tuple(map(_cell_identity, suffix_rows)) == tuple(
        map(_condition, SUFFIX_ORDER[:len(suffix_rows)]))
            and all(_settled_row(row) for row in suffix_rows), "only the original final condition can settle")
    return list(plan_cells[3:])


def suffix_cells(plan):
    require(plan["round_number"] == ROUND and tuple(map(_cell_identity, plan["cells"])) == tuple(map(_condition, ORDER)),
            "wrong original four-cell plan")
    return plan["cells"][3:]


def protected_decision(rows, decide):
    require(3 <= len(rows) <= 4 and tuple(map(_cell_identity, rows)) == tuple(map(_condition, ORDER[:len(rows)])),
            "protected decision changed the original order")
    hole = rows[2]
    require(hole["status"] == UNSCORED and hole["target"] is hole["regression"] is None,
            "source guard UNKNOWN cannot be scored")
    result = decide(rows)
    require(result["targets"][HOLE] is None and result["all_four_T_known"] is False
            and result["protocol_adoption"] == "inconclusive" and result["memory_benefit"] == "unknown"
            and result["regression_used_for_adoption"] is False and result["production_promoted"] is False,
            "a missing candidate T cannot imply a candidate contrast or adoption")
    return result


def verify_original_previews(plan):
    from . import prompt_round_close as close

    path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    texts = {key: _read(_verify(ref)).decode("utf-8") for key, ref in plan["protocols"].items()}
    require(set(texts) == {"incumbent", "candidate"} and not texts["incumbent"]
            and len(texts["candidate"].encode()) == 3227
            and plan["protocols"]["candidate"]["sha256"] == "224b232689d4da9fe1a414f28a0deed5d364314cd7aaf8a5c39bcc049cb6f8df",
            "original round-24 protocol bytes differ")
    inputs = []
    for cell in plan["cells"]:
        side, arm = cell["protocol"], cell["arm"]
        for role in ROLES:
            exposure = cell["case"]["exposure"][arm][role]
            close._prompt(cell, role, texts[side], exposure, path)
            if cell["cell_id"] in SUFFIX_ORDER:
                inputs.append({"cell_id": cell["cell_id"], "role": role, "preview": cell["role_prompt_refs"][role],
                               "effective_stdin_sha256": exposure["stdin_sha256"], "packet_bytes": exposure["bytes"]})
    require([row["packet_bytes"] for row in inputs] == [3603, 3603], "the last original condition needs both original cards")
    return inputs


def _old_launch(data):
    original = ORIGINAL_INPUTS
    launch, go, start, end, request, stop = (
        data[key] for key in ("old_launch", "old_go", "old_awake", "old_awake_closed", "request", "stop")
    )
    waits = stop["actual_waits"]
    require(go["status"] == "READY_FOR_SINGLE_RUN" and go["authorization"] == AUTHORIZATION
            and launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and go["round"] == launch["round"] == ROUND and go["global_round"] == launch["global_round"] == ROUND + 10
            and go["source_pins"] == data["plan"]["source_pins"] and go["proposal"] == data["plan"]["proposal"]
            and go["continuation_admission"] == second.file_ref(second.ADMISSION)
            and go["predecessor_seal"] == original["old_display"] and go["new_provider_calls_before_launch"] == 0
            and go["plan_path"] == launch["plan_path"] == request["plan_path"] == original["plan"]["path"]
            and go["plan_sha256"] == launch["plan_sha256"] == start["controller_plan_sha256"] == original["plan"]["sha256"]
            and launch["launch_go_sha256"] == stop["launch_go_sha256"] == original["old_go"]["sha256"]
            and launch["request_sha256"] == start["controller_request_sha256"] == original["request"]["sha256"]
            and launch["controller_exec_session"] == waits["controller_exec_session"] == 51147
            and launch["owned_awake_exec_session"] == waits["awake_exec_session"] == 34388
            and launch["controller_pid"] == start["controller_pid"] == request["os_pid"] == 56157
            and launch["owned_awake"] == start and all(end[key] == value for key, value in start.items())
            and end["caffeinate_os_exit"] == stop["caffeinate_os_exit"] == 0
            and start["argv"] == ["/usr/bin/caffeinate", "-i", "-w", "56157"],
            "original round-24 launch/awake/wait lineage differs")
    return {"controller": 56157, "awake_helper": start["helper_pid"], "caffeinate": start["caffeinate_pid"]}


def _read_ref_fields(ref, expected):
    return load(reference(Path(ref["path"]), ref["sha256"]), expected)


def validate_partial_owned(owned, prefix_observation, registry, top):
    """Bind distinct scored-prefix and partial isolation scopes to their exact rosters."""
    require(owned["schema"] == "personal-memory/stopped-partial-exact-owned-closure/v1"
            and owned["status"] == "VERIFIED_REGISTERED_PARTIAL_SCOPE"
            and owned["verified"] is owned["original_false_cleanup_flags_unchanged"] is True
            and owned["automatic_retry_or_admission"] is False and owned["cell_id"] == HOLE
            and owned["formal_attempts"] == 0 and owned["formal_T"] is owned["formal_R"] is None
            and owned["native_numeric_pid"] == "UNKNOWN" and owned["native_numeric_pid_independent_query_possible"] is False
            and owned["permission_denied_counted_as_absence"] is owned["global_host_or_resource_enumeration"] is False
            and owned["processes_terminated"] is False
            and owned["actual_controller_wait"] == {"session": 51147, "exit": 1, "chunk": "1733ee"}
            and owned["actual_awake_wait"] == {"session": 34388, "exit": 0, "chunk": "d48975"},
            "partial closure must preserve the original stop and known resource scope")
    top_queries = prefix_observation["top_pid_queries"]
    require(prefix_observation["verified"] is True and len(top_queries) == 3
            and {row["role"]: row["pid"] for row in top_queries} == top
            and len(set(top.values())) == 3
            and all(_absent(row) for row in top_queries)
            and len(prefix_observation["checker_queries"]) == 17 and len(prefix_observation["evaluator_queries"]) == 4,
            "wrong exact original scored-prefix observations")
    workspaces = owned["exact_workspace_path_observations"]
    paths = registry["exact_workspace_known_paths"]
    require(type(paths) is list and len(paths) == 2 and all(type(path) is str for path in paths),
            "expected two recorded exact workspace paths")
    expected = set(paths)
    require(owned["known_exact_workspace_paths_absent"] is True and len(workspaces) == len(expected) == 2
            and {row["path"] for row in workspaces} == expected
            and all(row["absent"] is True and row["result"] == "ENOENT" for row in workspaces),
            "partial workspace evidence is limited to the two retained coordinates")


def _partial_roles(plan, partial, registry, owned):
    require(partial["status"] == "VERIFIED_RETAINED_PUBLIC_EVIDENCE_FORMALLY_UNSCORED_PARTIAL"
            and partial["cell"] == HOLE and partial["formal"]["formal_attempts"] == 0
            and partial["formal"]["T"] is partial["formal"]["R"] is None
            and partial["formal"]["budget_unknown"] is False and set(partial["roles"]) == set(ROLES),
            "public partial observations cannot create a formal score")
    bindings, expected_checkers = {}, []
    cell = plan["cells"][2]
    for role in ROLES:
        info = partial["roles"][role]
        receipt = info["metadata_ref"]
        terminal = _read_ref_fields(receipt, PARTIAL / f"{role}.json")
        exposure = cell["case"]["exposure"]["none"][role]
        require(terminal["role"] == role and terminal["provider"] == "codex"
                and all(terminal[k] == v for k, v in plan["model"].items())
                and terminal["completed"] is terminal["stdin_submitted"] is terminal["jsonl_complete"]
                is terminal["owned_process_group_absent"] is True
                and terminal["exit_code"] == 0 and terminal["stop_cause"] is None
                and terminal["credit_observation"] == "not_observed"
                and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == 0
                and terminal["stdin_sha256"] == info["actual_stdin_sha256"] == exposure["stdin_sha256"]
                and terminal["memory_sha256"] == info["memory_sha256"] == exposure["sha256"] == EMPTY
                and exposure["bytes"] == info["memory_bytes"] == 0
                and not exposure["card_source_ids"] and not exposure["card_sha256s"]
                and terminal["thread_sha256s"] == info["thread_sha256s"]
                and len(terminal["thread_sha256s"]) == 1,
                "protected candidate-NONE input or terminal differs")
        manifest = info["manifest_ref"]
        refs = reference(Path(manifest["path"]), manifest["sha256"])
        _verify(refs, PARTIAL / "verification" / role / "manifest.json")
        expected_checkers.extend(first._checker_ids(PARTIAL, role, refs["sha256"], plan))
        projection = reference(Path(info["projection_ref"]["path"]), terminal["validation_receipt_sha256"])
        require(projection["sha256"] == info["projection_ref"]["sha256"], "partial role projection pin differs")
        _verify(projection, PARTIAL / "validation" / f"{role}-validation.json")
        bindings[role] = {"stdin_submitted": True, "thread_sha256s": terminal["thread_sha256s"],
                          "receipt_sha256": receipt["sha256"], "packet": {"memory_ids": [], "content_sha256": EMPTY}}
    queries = owned["checker_queries"]
    actual = [(row["pid"], row["pgid"]) for row in queries]
    registered = [(row["role"], row["run"], row["manifest"]["sha256"], row["pid"], row["pgid"],
                   row["recorded_exit_code"]) for row in registry["all_retained_registered_runs"]]
    require(len(actual) == 8 and owned["all_registered_checker_processes_verified_absent"] is True
            and first._exact_roster(expected_checkers, registered)
            and first._exact_roster([(row[3], row[4]) for row in registered], actual)
            and all(_absent(row["pid_query"]) and _absent(row["pgid_query"]) for row in queries),
            "protected partial checker roster omitted or added an identity")
    return bindings


def protected_original():
    """Load the exact stopped round, separately verifying its scored and unscored scopes."""
    data = {key: load(ref) for key, ref in ORIGINAL_INPUTS.items()}
    old = ORIGINAL_INPUTS
    engine, plan, request, closed, stop, owned, partial, registry = (
        data[k] for k in ("engineering", "plan", "request", "closed", "stop", "owned", "partial", "registry")
    )
    require(engine["status"] == "ENGINEERING_ONLY_NO_NATIVE_GO" and engine["issuer"] == "/root"
            and engine["standing_authority"] == AUTHORIZATION
            and engine["old_started_locked_forever"] == list(ORDER[:3])
            and engine["only_possible_suffix"] == list(SUFFIX_ORDER) and engine["permanent_unscored_cell"] == HOLE
            and engine["ordinary_future_round_execution_authorized_by_this_decision"] is False
            and data["scope"]["status"] == "VERIFIED_STOPPED_PREFIX_AND_REGISTERED_PARTIAL_SCOPE_HOLD_FOR_NEW_EXACT_ADMINISTRATIVE_ADMISSION"
            and data["scope"]["remaining_original_incumbent_memory"]["not_approved_by_this_receipt"] is True,
            "engineering and scope review do not authorize dispatch")
    for ref in engine["inputs"].values():
        _verify(ref)
    require(plan["schema"] == request["schema"] == closed["schema"] == SCHEMA
            and plan["round_number"] == ROUND and plan["authorization"] == AUTHORIZATION
            and request["plan_sha256"] == closed["plan_sha256"] == old["plan"]["sha256"]
            and plan["source_pins"] == data["old_freeze"]["paid_sources"] and len(plan["source_pins"]) == 16
            and plan["capture_new_cards"] is False and plan["regression"] == "observation_only"
            and plan["credit_stop"] == "global_on_confirmed_credit_exhaustion"
            and (plan["solver_seconds"], plan["review_reserve_seconds"], plan["evaluation_seconds"]) == (900, 240, 180)
            and closed["status"] == stop["controller_status"] == "stopped_execution_exception"
            and closed["error_type"] == stop["error_type"] == "LearningProductionSourceError"
            and closed["active_or_partial_cell"] == stop["active_or_partial_cell"] == HOLE
            and stop["registered_cell_prefix"] == list(PREFIX)
            and stop["controller_status"] != "completed" and stop["actual_waits"]["controller_os_exit"] == 1
            and stop["actual_waits"]["awake_helper_os_exit"] == 0 and stop["credit"] == {"state": "not_confirmed"}
            and stop["active_or_partial_cleanup_unverified"] is True and stop["verified_registered_absence"] is False
            and stop["closed_sha256"] == old["closed"]["sha256"] and stop["request_sha256"] == old["request"]["sha256"]
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False,
            "protected stop, actual waits, or original plan differs")
    require(owned["controller_closed"] == old["closed"] and owned["stopped_round_audit"] == old["stop"]
            and owned["registry_anchor"] == old["registry"] and owned["source_guard_stop"] == old["guard"]
            and data["guard_audit"]["controller_closed"] == old["closed"]
            and data["guard_audit"]["stopped_round_audit"] == old["stop"]
            and data["guard_audit"]["source_guard_diagnostic"] == old["guard"], "original scope references differ")
    archive = verify_round_archive(old["plan"]["path"], plan, live=True)
    prior_go = data["old_go"]["source_archive_pre_dispatch_commitments"]
    old_helpers = data["old_go"]["operational_helper_sha256"]
    require(len(archive) == len(prior_go) == 17 and all(ref in prior_go for ref in archive)
            and all(old_helpers.get(ref["path"]) == ref["sha256"] for ref in archive),
            "old GO no longer binds the exact 16 source archives")
    for path, pin in old_helpers.items():
        _verify(reference(Path(path), pin))
    verify_original_previews(plan)
    collation = stop["registered_prefix_observations"]
    validate_partial_owned(owned, collation, registry, _old_launch(data))
    relative, _ = execution_coordinates(ORIGINAL, ORIGINAL)
    first._verify_owned_rosters(relative, closed["cells"], collation, plan)
    for cell, row in zip(plan["cells"][:2], closed["cells"], strict=True):
        require(load(reference(ORIGINAL / "cells" / row["cell_id"] / "xarray" / row["arm"] / "request.json",
                               row["request_sha256"])) == expected_cell_request(cell),
                "a scored original condition changed its request")
    require(data["partial_request"] == expected_cell_request(plan["cells"][2])
            and _directory_unstarted(ORIGINAL / "cells" / SUFFIX_ORDER[0])
            and all(_directory_unstarted(PARTIAL / name) for name in ("evaluation", "result.json", "independent-audit.json")),
            "an original scored, partial, or untouched slot moved")
    for path, pin in owned["raw_input_sha256"].items():
        _verify(reference(Path(path), pin))
    for ref in partial["raw_refs"]:
        _verify(reference(Path(ref["path"]), ref["sha256"]))
    guard = data["guard"]
    observed, status = first.guard_diagnostic(ORIGINAL / "source-guard-stop.json", error_type=closed["error_type"],
                                             controller_status=closed["status"], identity=first.cell_identity(plan, plan["cells"][2]),
                                             guard_pin=data["old_freeze"]["auxiliary_sources"][str(GUARD_SOURCE)])
    require(observed == old["guard"] and status == "classified_original_guard_stop"
            and guard["phase"] == "candidate_initial_hash_after_roles" and guard["reason"] == "LINK_OR_SPECIAL_ENTRY"
            and guard["phase_evidence"] == "verified_exact_code_and_line" and guard["guard_substage"] == "entry_type_check"
            and guard["entry_identity"] is guard["source_root_identity_sha256"] is None, "guard cause detail differs")
    hole = {"cell_id": HOLE, "protocol": "candidate", "arm": "none", "status": UNSCORED,
            "target": None, "regression": None, "formal_attempts": 0, "credit_stop": False,
            "roles": _partial_roles(plan, partial, registry, owned), "owned_absence_verified": False,
            "partial_owned_scope": old["owned"], "cause": "unknown",
            "native_numeric_pid_independently_available": False}
    validate_roster(plan["cells"], closed["cells"], hole)
    return plan, [*closed["cells"], hole]


def expected_suffix_plan(plan):
    return {"schema": SUFFIX_SCHEMA, "authority": AUTHORIZATION, "round": ROUND, "global_round": ROUND + 10,
            "old_inputs": ORIGINAL_INPUTS, "execute_cell_ids": list(SUFFIX_ORDER),
            "scored_original_cell_ids": list(PREFIX), "unscored_original_cell": HOLE,
            "original_cell_rows": suffix_cells(plan), "original_card": plan["original_card"],
            "environment": plan["environment"], "model": plan["model"],
            "budgets_seconds": {"solver": 900, "review_reserve": 240, "evaluation": 180},
            "primary_limit": 400, "native_role_limit": 800, "regression": "observation_only"}


def expected_freeze(plan):
    previous = load(ORIGINAL_INPUTS["old_freeze"])
    old = plan["source_pins"]
    added = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    require(old == previous["paid_sources"] and len(old) == 16 and not (old.keys() & added.keys()),
            "new source freeze must extend the exact 16 old sources")
    paid = {**old, **added}
    require(len({Path(path).name for path in paid}) == 18, "duplicate source archive basename")
    return {"schema": SCHEMAS["source-freeze"], "original_plan": ORIGINAL_INPUTS["plan"],
            "prior_freeze": ORIGINAL_INPUTS["old_freeze"], "paid_sources": paid,
            "auxiliary_sources": previous["auxiliary_sources"],
            "source_archive": {path: reference(EPOCH / "source-archive-001" / Path(path).name, pin)
                               for path, pin in paid.items()}}


def verify_freeze(ref, plan):
    return isolated(second.verify_freeze, FREEZE=FREEZE, expected_freeze=expected_freeze)(ref, plan)


def verify_admission():
    original, rows = protected_original()
    proof = file_ref(ADMISSION)
    admission = load(proof, ADMISSION)
    require(admission["schema"] == SCHEMAS["admission"] and admission["issuer"] == "/root"
            and admission["status"] == "ADMIT_ORIGINAL_UNSTARTED_R24_LAST_CELL_ONLY"
            and admission["authority"] == AUTHORIZATION and admission["old_inputs"] == ORIGINAL_INPUTS
            and admission["suffix_order"] == list(SUFFIX_ORDER) and admission["unscored_original_cell"] == HOLE
            and admission["unscored_status"] == UNSCORED, "exact last-cell admission required separately")
    load(AUTHORIZATION)
    require(load(admission["plan"], PLAN) == expected_suffix_plan(original), "admission changed the old last cell")
    verify_freeze(admission["source_freeze"], original)
    return proof, admission, original, rows


def bind_history_prefix(earlier_threads, rows, prior_counts):
    require(len(earlier_threads) == 272 and first._cell_ids(rows) == ORDER[:3]
            and prior_counts["settled_prefix_rounds"] == 23
            and prior_counts["current_round_started"] == 3 and prior_counts["current_round_scored"] == 2
            and prior_counts["physical_started_total"] == 95 and prior_counts["formal_scored_total"] == 92
            and prior_counts["new_native_role_receipts_total"] == 190
            and prior_counts["historical_threads_total"] == 278
            and prior_counts["prospective_cells"] == 1 and prior_counts["prospective_roles_upper_bound"] == 2
            and prior_counts["formal_outcome_prefilled"] is False, "unexpected prior physical accounting")
    threads = first._with_fresh(earlier_threads, rows)
    require(len(threads) == 278, "charge all six actual original round-24 role threads")
    check_capacity(prior_counts["physical_started_total"], len(threads) - 88, 1)
    return threads


def prefix_threads():
    from . import mechanism_campaign_second_continuation_reporting as reporting

    original, rows = protected_original()
    prior = second.verified_stitch()
    require(prior.closed_ref == ORIGINAL_INPUTS["old_stitch"]
            and reporting.verified_stitched_report(prior) == ORIGINAL_INPUTS["old_display"]
            and original["previous_completed"] == prior.closed_ref
            and original["previous_external_closure"] == prior.closure_ref, "detached original predecessor")
    threads = isolated(second.prefix_threads, _metadata_closed=verify_historical_ordinary)()
    threads = first._with_fresh(threads, prior.closed["cells"][1:])
    # The original close validated the sequential history. Read it again to reject
    # a changed prior scientific denominator or prior adoption before registration.
    prior_counts = load(ORIGINAL_INPUTS["engineering"])["current_actual_accounting"]
    return bind_history_prefix(threads, rows, prior_counts)


def validate_unit_green_counts(unit):
    require(type(unit["tests_passed"]) is int and unit["tests_passed"] > 0
            and all(type(unit[k]) is int and unit[k] == 0 for k in ("tests_failed", "tests_errors", "tests_skipped")),
            "the entire provider-free module must pass with no errors or skips")


def verify_go(pin, admission_ref, admission):
    go_ref = reference(GO, pin)
    go = load(go_ref, GO)
    require(go["schema"] == SCHEMAS["launch-go"] and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["issuer"] == "/root" and go["admission"] == admission_ref and go["plan"] == admission["plan"]
            and go["source_freeze"] == admission["source_freeze"] and go["suffix_order"] == list(SUFFIX_ORDER),
            "exact new Root GO for the single remaining condition is required")
    green = load(go["green_evidence"], GREEN)
    require(green["schema"] == SCHEMAS["prelaunch-green"] and green["status"] == "verified_local_prelaunch_green"
            and green["issuer"] == "/root" and green["plan"] == admission["plan"]
            and green["source_freeze"] == admission["source_freeze"]
            and green["unit_green"] == go["unit_green"] and green["metadata_green"] == go["metadata_green"]
            and green["independent_review"] == go["independent_review"], "GO green references differ")
    _verify(green["unit_source"], UNIT_SOURCE)
    frozen = load(admission["source_freeze"], FREEZE)
    require(green["observer_source"] == reference(second.SOURCE_SET, frozen["paid_sources"][str(second.SOURCE_SET)]),
            "guard observer bytes changed")
    docs = {}
    for key, schema in (("unit_green", "unit-green"), ("metadata_green", "metadata-green"), ("independent_review", "independent-review")):
        ref = go[key]
        require(Path(ref["path"]).is_relative_to(EPOCH), "prelaunch proof belongs to another epoch")
        doc = load(ref)
        require(doc["schema"] == SCHEMAS[schema] and doc["plan"] == admission["plan"]
                and doc["source_freeze"] == admission["source_freeze"], "prelaunch proof plan or freeze differs")
        docs[key] = doc
    unit, meta, independent = (docs[k] for k in ("unit_green", "metadata_green", "independent_review"))
    validate_unit_green_counts(unit)
    require(unit["status"] == "verified_provider_free_unit_green" and unit["issuer"] == "/root"
            and unit["selection"] == "entire_explicit_test_module" and unit["unit_source"] == green["unit_source"]
            and meta["status"] == "verified_exact_prelaunch_metadata" and meta["issuer"] == "/root"
            and meta["original_plan"] == ORIGINAL_INPUTS["plan"] and meta["previous_threads_checked"] == 278
            and meta["cold_and_warm_raw_replay_verified"] is True
            and meta["full_previews"] == verify_original_previews(load(ORIGINAL_INPUTS["plan"]))
            and meta["paid_source_count"] == meta["archive_count"] == 18
            and independent["status"] == "verified_independent_dispatch_scope" and independent["issuer"] == "/root/external_data"
            and independent["unit_green"] == go["unit_green"] and independent["metadata_green"] == go["metadata_green"]
            and independent["one_original_unstarted_cell_only"] is True
            and all(second._observed_zero_exit(doc) and type(doc["provider_Docker_eval_or_auth_calls"]) is int
                    and doc["provider_Docker_eval_or_auth_calls"] == 0 for doc in (unit, meta)),
            "actual unit, metadata, and independent scope proofs are required")
    for ref in unit["actual_output_refs"].values():
        require(Path(ref["path"]).is_relative_to(EPOCH), "unit output escaped the epoch")
        _verify(ref)
    require(set(unit["actual_output_refs"]) == {"stdout", "stderr", "junit"}, "complete provider-free unit output required")
    return go_ref


def _require_no_forbidden_suffix_paths():
    require(all(_directory_unstarted(SUFFIX / "cells" / name) for name in ORDER[:3]),
            "an already-started round-24 condition appeared in the new execution")
    folder = absolute(SUFFIX / "cells")
    if not _directory_unstarted(folder):
        require(folder.is_dir() and folder.resolve(strict=True) == folder
                and {path.name for path in folder.iterdir()} <= set(SUFFIX_ORDER), "unexpected new physical condition")


def suffix_results(closed, admission, *, allow_stopped=False):
    return isolated(second.suffix_results, SUFFIX_SCHEMA=SUFFIX_SCHEMA, SUFFIX_ORDER=SUFFIX_ORDER, SUFFIX=SUFFIX)(
        closed, admission, allow_stopped=allow_stopped)


def verified_stitch():
    from . import mechanism_fourcell_reporting as display
    from . import prompt_round_close as close

    admission_ref, admission, original, before = verify_admission()
    stitch = load(stitch_ref := file_ref(STITCH), STITCH)
    require(stitch["schema"] == SCHEMAS["stitch"] and stitch["status"] == "verified_two_segment_round"
            and stitch["round"] == ROUND and stitch["global_round"] == ROUND + 10 and stitch["admission"] == admission_ref
            and stitch["original_closed"] == ORIGINAL_INPUTS["closed"] and stitch["original_stopped_audit"] == ORIGINAL_INPUTS["stop"]
            and stitch["original_partial_owned"] == ORIGINAL_INPUTS["owned"] and stitch["unscored_original_cell"] == HOLE,
            "stitch does not bind the original stopped segment")
    proof = load(stitch["suffix_closure"], SUFFIX / "controller-closure.json")
    request = load(proof["suffix_request"], SUFFIX / "request.json")
    closed = load(proof["suffix_closed"], SUFFIX / "closed.json")
    require(proof["schema"] == SCHEMAS["suffix-closure"] and proof["status"] == "verified_closed_suffix"
            and proof["admission"] == admission_ref and proof["plan"] == admission["plan"]
            and all(type(proof[k]) is int and proof[k] == 0 for k in
                    ("controller_os_exit", "awake_helper_os_exit", "caffeinate_os_exit"))
            and len({proof["controller_exec_session"], proof["awake_exec_session"]}) == 2
            and all(type(proof[k]) is int and proof[k] > 0 for k in ("controller_exec_session", "awake_exec_session"))
            and proof["controller_pid"] == request["os_pid"] and proof["owned_absence_verified"] is True
            and request["schema"] == SCHEMA and request["plan_path"] == admission["plan"]["path"]
            and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == proof["launch_go"]
            and _directory_unstarted(SUFFIX / "credit-stop.json"), "a true complete suffix wait and identity are required")
    require(verify_go(proof["launch_go"]["sha256"], admission_ref, admission) == proof["launch_go"], "suffix GO detached")
    absence = load(proof["independent_owned_closure"], SUFFIX / "independent-owned-closure.json")
    launch = load(proof["launch"], SUFFIX / "launch.json")
    awake_start = load(proof["owned_awake_request"], SUFFIX / "owned-awake-request.json")
    awake = load(proof["owned_awake_closed"], SUFFIX / "owned-awake-closed.json")
    isolated(second.verify_owned_waits, ROUND=ROUND)(absence, proof, request, launch, awake_start, awake)
    after = suffix_results(closed, admission)
    require(closed["status"] == "completed", "a stopped suffix is never a stitch")
    validate_roster(original["cells"], before[:2], before[2], after)
    _require_no_forbidden_suffix_paths()
    relative, exact = execution_coordinates(SUFFIX, SUFFIX)
    first._verify_owned_rosters(relative, after, absence, original)
    threads = prefix_threads()
    new = first._threads(after)
    require(threads.isdisjoint(new) and proof["previous_threads_checked"] == len(threads)
            and proof["new_threads_checked"] == len(new)
            and proof["formal_scored_cells"] == sum(row["status"] == "scored" for row in after), "suffix role account differs")
    archive = verify_round_archive(ORIGINAL_INPUTS["plan"]["path"], original)
    frozen = proof["frozen_original_inputs"]
    require(frozen["runtime_source"] == frozen["source_archives"] == 16
            and frozen["source_archive_sha256"] == archive[0]["sha256"], "proof lost the original 16-source archive")
    selected = suffix_cells(original)[0]
    protocol = _read(_verify(original["protocols"][selected["protocol"]])).decode("utf-8")
    close._audit_cell(exact, selected, after[0], absolute(ORIGINAL_INPUTS["plan"]["path"]), original, protocol, threads)
    require(len(threads) == proof["previous_threads_checked"] + len(new) and new <= threads,
            "actual independent audit did not check the exact fresh threads")
    rows = [*before, *after]
    display._check_closed_decision(closed, [{"cell_id": row["cell_id"], "state": row["status"], "target": row["target"]} for row in rows])
    require(stitch["decision"] == closed["decision"], "stitch changed the formal decision")
    return first.Predecessor(stitch_ref, stitch["suffix_closure"],
                             {"status": "verified_two_segment_round", "cells": rows, "decision": stitch["decision"]}, original)


def history_round(round_dir, number, ordinary, *, anchor=None):
    if anchor is None and number == ROUND and absolute(round_dir) == absolute(ROUND_DIR):
        return verified_stitch()
    return second.history_round(round_dir, number, ordinary, anchor=anchor)


def verify_historical_ordinary(round_dir, number, *, anchor=None):
    """Recheck GO and the archive from the historical epoch, without loading native runtime."""
    proof = second._metadata_closed(round_dir, number, anchor=anchor)
    closure = load(proof.closure_ref)
    require(number < first.ROUND or second.ROUND > number > first.ROUND or ROUND < number <= LIMIT,
            "protected rounds must use their own stitch")
    roster_count = 11 if number < first.ROUND else 14 if number < second.ROUND else 18
    require(len(proof.plan["source_pins"]) == roster_count, "historical round changed its epoch source roster")
    go_path = Path(round_dir) / "launch-go.json"
    go = load(reference(go_path, closure["launch_go_sha256"]), go_path)
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["round"] == number
            and go["plan_sha256"] == closure["plan_sha256"] and go["source_pins"] == proof.plan["source_pins"],
            "historical GO detached from its sealed closure")
    archive = verify_round_archive(closure["plan_path"], proof.plan)
    recorded = go.get("source_archive_pre_dispatch_commitments")
    if recorded is not None or number > ROUND:
        require(type(recorded) is list and len(recorded) == len(archive) and all(ref in recorded for ref in archive),
                "historical GO detached from its archive commitment")
    return proof


def native_epoch(campaign, freeze):
    return isolated(second.native_epoch, history_round=history_round,
                    _metadata_closed=verify_historical_ordinary)(campaign, freeze)


def _credit_open(campaign):
    second._credit_open(campaign)
    for execution in (ORIGINAL, SUFFIX):
        campaign._credit_open(absolute(execution))


def run_suffix(plan_pin, go_pin):
    require(_directory_unstarted(SUFFIX), "the one-slot execution cannot be resumed")
    admission_ref, admission, original, before = verify_admission()
    require(admission["plan"]["sha256"] == plan_pin, "wrong suffix plan pin")
    go_ref = verify_go(go_pin, admission_ref, admission)
    freeze = verify_freeze(admission["source_freeze"], original)
    expected_threads = prefix_threads()
    campaign = first._native()
    _credit_open(campaign)
    second._verify_future_empty(ROUND)
    prior = campaign.prior

    def under_role_lease():
        second._verify_role_lease(admission_ref, go_ref, admission["plan"], admission["source_freeze"])
        _require_no_forbidden_suffix_paths()
        second._verify_future_empty(ROUND)

    arm = isolated(second._scoped_arm, _credit_open=_credit_open)(campaign, freeze, under_role_lease)
    scored, status, error, active = [], "completed", None, None
    with ExitStack() as stack:
        for lock in (prior.base.GUARD, prior.base.GUARD / "campaign"):
            stack.enter_context(prior._lock(lock))
        require(_directory_unstarted(SUFFIX), "the execution was already registered")
        require(verify_admission()[0] == admission_ref and verify_go(go_pin, admission_ref, admission) == go_ref,
                "the exact suffix authorization changed before registration")
        _credit_open(campaign)
        _, validate_original, _ = second.native_epoch(campaign, load(ORIGINAL_INPUTS["old_freeze"]))
        frozen, proposal, spec, question = validate_original(original)
        history, _, _ = native_epoch(campaign, freeze)
        _, earlier = history(proposal)
        threads = bind_history_prefix(earlier, before, load(ORIGINAL_INPUTS["engineering"])["current_actual_accounting"])
        require(threads == expected_threads, "frozen and independent history differ before the one slot")
        root = prior.repo_pair._new_output(absolute(SUFFIX))
        write_new(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_pin, "plan_path": str(PLAN),
                                          "launch_go": go_ref, "os_pid": os.getpid(), "started_at_utc": prior.base._now()})
        (root / "cells").mkdir()
        cell = suffix_cells(original)[0]
        try:
            _credit_open(campaign)
            under_role_lease()
            active = cell["cell_id"]
            prior.base._progress(root, phase="cell_starting", cell_id=active, protocol=cell["protocol"], arm=cell["arm"], completed_cells=0)
            row = arm(original, frozen, proposal, spec, question, cell, root, threads)
            scored.append(row)
            active = None
            prior.base._progress(root, phase="cell_closed", cell_id=row["cell_id"], target=row["target"],
                                 regression=row["regression"], status=row["status"], completed_cells=1)
            if row["credit_stop"]:
                raise prior.base.NativeStop("stopped_credit_exhausted")
            _credit_open(campaign)
            require(_settled_row(row), "unqualified result must stop the only suffix cell")
        except prior.base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = ("stopped_credit_exhausted" if (root / "credit-stop.json").exists() else "stopped_execution_exception")
            error = type(exc).__name__
        finally:
            for process in tuple(prior.base._ACTIVE_PROCESSES):
                prior.base._kill_owned(process)
        diagnostic, diagnostic_status = first.guard_diagnostic(
            root / "source-guard-stop.json", error_type=error, controller_status=status,
            identity=first.cell_identity(original, cell) if active else None,
            guard_pin=freeze["auxiliary_sources"][str(GUARD_SOURCE)])
        decision = protected_decision([*before, *scored], prior.decide)
        write_new(root / "closed.json", {"schema": SUFFIX_SCHEMA, "plan_sha256": plan_pin, "status": status,
                  "active_or_partial_cell": active, "error_type": error, "cells": scored, "decision": decision,
                  "source_guard_diagnostic": diagnostic, "source_guard_diagnostic_status": diagnostic_status,
                  "new_cards_written": 0, "production_promoted": False, "controller_os_wait": "external_observer_required"})
        prior.base._progress(root, phase="controller_closed", status=status, completed_cells=len(scored),
                             error_type=error, decision=decision)
    return int(status != "completed")


def hold_suffix_awake(pid, request_pin):
    return isolated(first.hold_suffix_awake, SUFFIX=SUFFIX, PLAN=PLAN, verify_admission=verify_admission,
                    verify_go=verify_go)(pid, request_pin)


def _next_number(number):
    require(type(number) is int and ROUND < number <= LIMIT, "ordinary rounds are scoped to 25–100")
    return number


def verify_science_release(refs, predecessor, suffix_display):
    """Verify the fixed prospective two-segment publication contract before ordinary preparation."""
    require(set(refs) == RELEASE_PATHS.keys(), "ordinary restart needs all four sealed science documents")
    docs = {key: load(refs[key], path) for key, path in RELEASE_PATHS.items()}
    full, publication, peer, memory = (docs[key] for key in ("full", "publication", "independent", "memory"))
    require(all(doc["round"] == ROUND and doc["global_round"] == ROUND + 10
                and doc["verification_kind"] == "two_segment" for doc in docs.values()),
            "a science release belongs to another round or physical shape")
    require(full["schema"] == "personal-memory/prompt-rsi-two-segment-full-public-assessment/v1"
            and full["status"] == "VERIFIED_SEALED_TWO_SEGMENT_PUBLIC_EVIDENCE"
            and publication["schema"] == "personal-memory/prompt-extended-publication-readback/v1"
            and peer["schema"] == "personal-memory/prompt-extended-publication-independent-readback/v1"
            and publication["status"] == peer["status"] == "VERIFIED_SEALED_ROUND_DISPLAY"
            and memory["schema"] == "personal-memory/extended-prompt-experiment-memory/v1"
            and memory["status"] == "independently_closed"
            and memory["campaign_goal_completed"] is False, "wrong closed scientific release contract")
    next_round = {"closed": predecessor.closed_ref, "external_closure": predecessor.closure_ref}
    closure = load(predecessor.closure_ref, SUFFIX / "controller-closure.json")
    require(full["experiment_memory"] == publication["experiment_memory"] == refs["memory"]
            and publication["full_public_assessment"] == refs["full"]
            and peer["actual_outputs"] == {key: refs[key] for key in ("full", "publication", "memory")}
            and publication["next_round_predecessor"] == peer["next_round_predecessor"] == next_round
            and memory["controller_closed"] == closure["suffix_closed"]
            and memory["logical_round_stitch"] == predecessor.closed_ref
            and memory["independent_external_closure"] == predecessor.closure_ref
            and memory["sealed_report_receipt"] == suffix_display, "science release is detached from sealed physical evidence")
    actual = predecessor.closed["cells"]
    shown = full["formal"]["cells"]
    require(memory["cells"] == shown and first._cell_ids(shown) == ORDER
            and all(view["T"] is row["target"] and view["R"] is row["regression"] and view["state"] == row["status"]
                    for view, row in zip(shown, actual, strict=True))
            and full["formal"]["decision"] == memory["decision"] == predecessor.closed["decision"]
            and publication["protocol_adoption"] == "inconclusive"
            and publication["rule_T_benefit"] is None and publication["candidate_fixed_rule_card_exclusive_T_gain"] is None
            and publication["R_observation_only"] is True, "science release must preserve missing T and raw scored outcomes")
    for axis, field in (("T", "target"), ("R", "regression")):
        vals = [row[field] for row in actual]
        counts = {"pass": sum(value is True for value in vals), "fail": sum(value is False for value in vals),
                  "unknown": sum(value is None for value in vals)}
        require(publication[axis] == full["formal"][axis] == memory[f"formal_{axis}"] == counts,
                "science release changed the pass/fail/unknown denominator")
    return docs


def verify_recurrence_review(ref):
    from .mechanism_campaign_third_continuation_reporting import verified_stitched_report

    doc = load(ref, RECURRENCE)
    proof = verified_stitch()
    require(doc["schema"] == "personal-memory/prompt-rsi-r24-recurrence-review/v1"
            and doc["issuer"] == "/root" and doc["status"] == "APPROVED_ORDINARY_PREPARATION_WITH_SEPARATE_ROUND_GO"
            and doc["authority"] == AUTHORIZATION and doc["stitch"] == proof.closed_ref
            and doc["suffix_closure"] == proof.closure_ref and doc["suffix_display"] == verified_stitched_report(proof)
            and doc["original_guard_unchanged"] is True and doc["no_prior_cell_retry"] is True
            and doc["all_closed_science_reviewed"] is True and doc["original_guard_cause"] == "unknown"
            and doc["permanent_unknown_cells"] == [{"round": 19, "cell_id": ORDER[1]},
                                                  {"round": 23, "cell_id": ORDER[0]}, {"round": ROUND, "cell_id": HOLE}],
            "ordinary preparation requires a separate Root recurrence review of the completed suffix")
    verify_science_release(doc["science_release"], proof, doc["suffix_display"])
    return doc


def prepare_round(proposal, output, recurrence_pin):
    from .mechanism_campaign_third_continuation_reporting import inspect_proposal

    verify_recurrence_review(reference(RECURRENCE, recurrence_pin))
    _, admission, original, _ = verify_admission()
    campaign = first._native()
    _credit_open(campaign)
    _next_number(campaign._read_proposal(file_ref(proposal))["round"])
    _, _, prepare = native_epoch(campaign, verify_freeze(admission["source_freeze"], original))
    plan = prepare(absolute(AUTHORIZATION["path"]), AUTHORIZATION["sha256"], proposal, output)
    inspect_proposal(absolute(output).parent, plan)
    return plan


def archive_round_sources(plan_path, pin):
    from .mechanism_campaign_third_continuation_reporting import inspect_proposal

    return _archive_round_sources(plan_path, pin, inspect_proposal)


def _archive_round_sources(plan_path, pin, inspect_proposal):
    # Keep the existing archive writer's exact preview and file checks. The
    # import in E2's entry point is fixed, so bind the inspector explicitly here.
    from . import prompt_round_close as closure

    path = absolute(plan_path)
    plan = load(reference(path.relative_to(ROOT), pin), path)
    number = _next_number(plan["round_number"])
    require(path.parent.parent == absolute(CAMPAIGN / "rounds" / f"round-{number:03d}")
            and path.name == "plan.json" and re.fullmatch(r"prepare-[0-9]{3}", path.parent.name)
            and _directory_unstarted(path.parent.parent / "execution-001"), "expected an unstarted ordinary round")
    _, admission, original, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"], original)
    require(plan["source_pins"] == freeze["paid_sources"] and first._cell_ids(plan["cells"]) == ORDER,
            "ordinary round must use the exact 18-source epoch and four conditions")
    _, protocols = inspect_proposal(path.parent.parent, plan)
    for cell in plan["cells"]:
        for role in ROLES:
            closure._prompt(cell, role, protocols[cell["protocol"]], cell["case"]["exposure"][cell["arm"]][role], path)
    folder, index = path.parent / "source-archive", path.parent / "source-archive.json"
    require(_directory_unstarted(folder) and _directory_unstarted(index)
            and len({Path(name).name for name in plan["source_pins"]}) == len(plan["source_pins"]),
            "archive must be exclusive with unique source names")
    folder.mkdir(exist_ok=False)
    entries = []
    for name, digest in sorted(plan["source_pins"].items()):
        source = _verify(reference(Path(name), digest))
        data = _read(source)
        require(first.sha256(data).hexdigest() == digest, "source changed while archiving")
        target = folder / source.name
        _write_bytes(target, data)
        entries.append({"source": name, "archive": str(target.relative_to(ROOT)), "sha256": digest})
    write_new(index, entries)
    verify_round_archive(path, plan, live=True)
    return file_ref(index)


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_third_continuation_reporting import preflight_round_go

    admission_ref, admission, original, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"], original)
    campaign = first._native()
    history, validate, _ = native_epoch(campaign, freeze)
    plan_ref = reference(absolute(path).relative_to(ROOT), pin)
    plan = load(plan_ref)
    number = _next_number(plan["round_number"])
    _credit_open(campaign)
    preflight_round_go(path, pin, go_pin, plan)
    _, threads = history(campaign._pinned(plan["proposal"]))
    check_capacity(4 * (number - 1), len(threads) - 88, len(ORDER))

    def validate_under_lane(candidate):
        require(candidate == plan, "registered ordinary continuation plan differs")
        _credit_open(campaign)
        second._verify_future_empty(number)
        preflight_round_go(path, pin, go_pin, plan)
        return validate(candidate)

    ordinary_go = reference(CAMPAIGN / "rounds" / f"round-{number:03d}/launch-go.json", go_pin)
    go = load(ordinary_go)
    first_arm = isolated(second._scoped_arm, _credit_open=_credit_open)(
        campaign, freeze, lambda: second._verify_role_lease(admission_ref, ordinary_go, plan_ref,
                                                          admission["source_freeze"], go["continuation_recurrence_review"]))

    def arm(*args, **kwargs):
        row = first_arm(*args, **kwargs)
        if not row["credit_stop"]:
            require(_settled_row(row), "unqualified result must stop the ordinary continuation")
        return row

    return isolated(campaign.run, _history_state=history, validate=validate_under_lane, _arm=arm)(
        path, pin, output, AUTHORIZATION["sha256"])


def _write_bytes(target, data):
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def materialize_suffix_metadata():
    original, _ = protected_original()
    previous = prefix_threads()
    archive = EPOCH / "source-archive-001"
    require(all(_directory_unstarted(path) for path in (archive, PLAN.parent, FREEZE, ADMISSION, GO, SUFFIX)),
            "suffix preparation must use exclusively empty metadata and execution paths")
    freeze = expected_freeze(original)
    absolute(archive).mkdir(exist_ok=False)
    for path, ref in freeze["source_archive"].items():
        source = _verify(reference(Path(path), ref["sha256"]))
        _write_bytes(absolute(ref["path"]), _read(source))
        _verify(ref)
    absolute(PLAN.parent).mkdir(exist_ok=False)
    write_new(PLAN, expected_suffix_plan(original))
    write_new(FREEZE, freeze)
    verify_freeze(file_ref(FREEZE), original)
    return {"plan": file_ref(PLAN), "source_freeze": file_ref(FREEZE), "original_plan": ORIGINAL_INPUTS["plan"],
            "previous_threads_checked": len(previous), "full_previews": verify_original_previews(original),
            "paid_source_count": len(freeze["paid_sources"]), "archive_count": len(freeze["source_archive"]),
            "provider_Docker_eval_or_auth_calls": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare-suffix-metadata")
    suffix = sub.add_parser("run-suffix")
    suffix.add_argument("--plan-sha256", required=True)
    suffix.add_argument("--launch-go-sha256", required=True)
    awake = sub.add_parser("hold-suffix-awake")
    awake.add_argument("--controller-pid", required=True, type=int)
    awake.add_argument("--request-sha256", required=True)
    ordinary = sub.add_parser("prepare-round")
    ordinary.add_argument("--proposal", required=True, type=Path)
    ordinary.add_argument("--output", required=True, type=Path)
    ordinary.add_argument("--recurrence-review-sha256", required=True)
    archive = sub.add_parser("archive-round")
    archive.add_argument("--plan", required=True, type=Path)
    archive.add_argument("--plan-sha256", required=True)
    run = sub.add_parser("run-round")
    run.add_argument("--plan", required=True, type=Path)
    run.add_argument("--output", required=True, type=Path)
    run.add_argument("--plan-sha256", required=True)
    run.add_argument("--launch-go-sha256", required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare-suffix-metadata":
        print(json.dumps(materialize_suffix_metadata(), sort_keys=True))
    elif args.command == "run-suffix":
        return run_suffix(args.plan_sha256, args.launch_go_sha256)
    elif args.command == "hold-suffix-awake":
        return hold_suffix_awake(args.controller_pid, args.request_sha256)
    elif args.command == "prepare-round":
        prepare_round(args.proposal, args.output, args.recurrence_review_sha256)
    elif args.command == "archive-round":
        archive_round_sources(args.plan, args.plan_sha256)
    else:
        return run_round(args.plan, args.plan_sha256, args.output, args.launch_go_sha256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
