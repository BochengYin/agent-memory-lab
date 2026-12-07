"""Continue only the original round-42 condition that did not start."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from . import mechanism_campaign_continuation as first
from . import mechanism_campaign_second_continuation as second
from . import mechanism_campaign_third_continuation as third
from .mechanism_campaign_continuation import (
    AUTHORIZATION, CAMPAIGN, GUARD_SOURCE, LIMIT, ROOT, ROLES, SCHEMA, UNSCORED,
    _absent, _directory_unstarted, _read, _verify, absolute, file_ref, isolated,
    load, reference, require, write_new,
)

ROUND = 42
ROUND_DIR = CAMPAIGN / "rounds/round-042"
ORIGINAL = ROUND_DIR / "execution-001"
ORDER = first.ORDER
PREFIX, HOLE, SUFFIX_ORDER = ORDER[:2], ORDER[2], ORDER[3:]
PARTIAL = ORIGINAL / "cells" / HOLE / "xarray/none"
EPOCH = CAMPAIGN / "continuation-004"
SUFFIX = EPOCH / "execution-001"
PLAN = EPOCH / "prepare-001/plan.json"
FREEZE = EPOCH / "source-freeze-001.json"
ADMISSION = EPOCH / "admission-001.json"
GO = EPOCH / "launch-go.json"
GREEN = EPOCH / "prelaunch-green-001.json"
STITCH = EPOCH / "stitch-001.json"
RECURRENCE = EPOCH / "recurrence-review-001.json"
PARTIAL_SCIENCE = ROUND_DIR / "candidate-none-partial-public-assessment-001.json"
PARTIAL_SCIENCE_REF = reference(PARTIAL_SCIENCE, "b0ce4bba77ea162ccd51e56905e761fc051fc57417660044b7456474438f0524")
PARTIAL_ROOT_READ = EPOCH / "candidate-none-partial-science-root-readback-001.json"
PARTIAL_ROOT_READ_REF = reference(PARTIAL_ROOT_READ, "b94d641f0af87938599294fbba265a8e45a5cf7f8c2bd13ccaeb751a790541fd")
RELEASE_PATHS = {
    "full": ROUND_DIR / "full-public-assessment-001.json",
    "publication": ROUND_DIR / "publication-readback-001.json",
    "independent": ROUND_DIR / "publication-independent-readback-001.json",
    "memory": CAMPAIGN / "experiment-memory/round-042.json",
}
UNIT_SOURCE = Path("tests/unit/test_mechanism_campaign_fourth_continuation.py")
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "mechanism_campaign_fourth_continuation.py", "mechanism_campaign_fourth_continuation_reporting.py",
))
SCHEMAS = {name: f"personal-memory/prompt-rsi-r42-{name}/v1" for name in second.SCHEMAS}
SUFFIX_SCHEMA = SCHEMAS["protected-suffix"]
ORIGINAL_SOURCE_COUNT, SOURCE_COUNT = 18, 20
PRIOR_THREADS, STOPPED_THREADS = 416, 422
ORIGINAL_INPUTS = {
    "engineering": reference(EPOCH / "engineering-decision-001.json", "ef31af6f939e741f40c58a5fd630b4a5c8c05cb50fc1ee9ed5bddc5e8982c065"),
    "old_freeze": reference(third.FREEZE, "7f90545cdc94be96d312da3179e5f6765f8917ac2ad8fd0e79be17a9753a30d3"),
    "old_stitch": reference(third.STITCH, "844c8cb506815cec7b5ac86522d7300042ac54d44aaa407b31733fb17d018616"),
    "old_display": reference(third.EPOCH / "reporting-001/receipt.json", "908c606d9256299d748a93ed7c06508f5e72cdd128eb637cd4e5ef724db72d16"),
    "plan": reference(ROUND_DIR / "prepare-001/plan.json", "434986efc23db15fc7508032d1456da9e579837a2a16d00fab05b7e5fa67c019"),
    "request": reference(ORIGINAL / "request.json", "43c7ec7f71231f7656502c889d20a11f42bd7ca4594f8221452831200a64c697"),
    "closed": reference(ORIGINAL / "closed.json", "45b64bd72107337239789a85658d8f500a3e88e8e7b5504078ec78a760eda8ce"),
    "stop": reference(ORIGINAL / "stopped-round-audit.json", "7ba6a07611ce969c3a9189de07b30102f018e9a92ee6f8b1f20b71826ada4b87"),
    "guard": reference(ORIGINAL / "source-guard-stop.json", "f2dd3973ce4f1c35c33fd0573b1f5cf286cab088fde5ca6955067acd35de0fd3"),
    "guard_audit": reference(ORIGINAL / "source-guard-stopped-audit.json", "c656a14d26dd38331f3a59d67a2b1d18f45e82aa295eb79e65db635ad81109b7"),
    "owned": reference(CAMPAIGN / "engineering/r42-partial-exact-owned-absence-001.json", "a1d90e045a5ad30a54b2a4543f21457a62896b5ec8a577cefe2e47e392f80ec7"),
    "diagnosis": reference(CAMPAIGN / "engineering/r42-stopped-typed-diagnosis-001.json", "8f948bb4f0fc5b9eb5bdf16b2f7150c31d452a6008bc9eea8b2b039eead277f7"),
    "scope": reference(ROUND_DIR / "partial-continuation-scope-independent-review-001.json", "df10be6f5f83c768903453a9a27e84f4e18328b9bfd8eb30121549052c854cbc"),
    "old_go": reference(ROUND_DIR / "launch-go.json", "bcfad1491a29bed33a7dbf44fcf2217fb75ad48d465e7913e07014918b6e604f"),
    "peer": reference(ROUND_DIR / "peer-go-002.json", "de91f3fdf66d8af57bb5d2b0d969d2ff77a1465343049b94ab8d2e834a398f60"),
    "bad_peer": reference(ROUND_DIR / "peer-go.json", "5affa80fc26e37d5abcc74021151a12e0e76237e3ef81662db98a0726983cd43"),
    "issuer": reference(CAMPAIGN / "engineering/continued_epoch3_root_go_draft_003.py", "e020f58e39489f8de9a16e66db72f03a581951e93431794d116b6b0c1586c188"),
    "launch": reference(ORIGINAL / "launch.json", "3406b2571ed1a4db86d4540e75b595303b3c5f7f1672b8f5ab652ec6a1aafdcd"),
    "awake_start": reference(ORIGINAL / "owned-awake-request.json", "090ff6a9b44f1c551f965dbd36dba1a12a7223c23201f6ca6f9662970b11c2c5"),
    "awake": reference(ORIGINAL / "owned-awake-closed.json", "2308e2696a6bd7fc86204bc2582e2be6e4e3a901e6f174047b5a4f8b71bbafd8"),
    "partial_request": reference(PARTIAL / "request.json", "5d3f4b0e4eddcc6472f8e7138d253f03fde8776f45b8beb1ad8313840825f313"),
    "previous_publication": reference(CAMPAIGN / "rounds/round-041/publication-readback-001.json", "a0b4b0517af420a61d2683ac7817dddcd3bd0dafd1cc67d7a990c4dfd15f510c"),
    "previous_independent_publication": reference(CAMPAIGN / "rounds/round-041/publication-independent-readback-001.json", "519b42cf562e4bb5204c6abd4b5b3ab89e156cbae876152ef85dd0c90746b358"),
}

execution_coordinates = third.execution_coordinates
validate_roster = third.validate_roster  # E3 and E4 have the identical original slot order.
protected_decision = third.protected_decision
_settled_row = third._settled_row
expected_cell_request = second.expected_cell_request
verify_round_archive = second.verify_round_archive
check_capacity = second.check_capacity
validate_unit_green_counts = third.validate_unit_green_counts


def suffix_cells(plan):
    return isolated(third.suffix_cells, ROUND=ROUND)(plan)


def verify_original_previews(plan):
    from . import prompt_round_close as close

    path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    texts = {key: _read(_verify(ref)).decode("utf-8") for key, ref in plan["protocols"].items()}
    require(set(texts) == {"incumbent", "candidate"} and not texts["incumbent"]
            and len(texts["candidate"].encode()) == 4797,
            "wrong original R42 protocol")
    inputs = []
    for cell in plan["cells"]:
        protocol, arm = cell["protocol"], cell["arm"]
        for role in ROLES:
            exposure = cell["case"]["exposure"][arm][role]
            close._prompt(cell, role, texts[protocol], exposure, path)
            if cell["cell_id"] in SUFFIX_ORDER:
                inputs.append({"cell_id": cell["cell_id"], "role": role, "preview": cell["role_prompt_refs"][role],
                               "effective_stdin_sha256": exposure["stdin_sha256"], "packet_bytes": exposure["bytes"]})
    require([row["packet_bytes"] for row in inputs] == [3603, 3603], "the last condition must retain both original cards")
    return inputs


def validate_partial_owned(owned, prefix_observation, diagnosis, top):
    """Check the saved query records without looking at the original host resources."""
    require(owned["schema"] == "personal-memory/r42-partial-exact-owned-absence/v1"
            and owned["issuer"] == "/root" and owned["all_four_exact_checker_groups_absent"] is True
            and owned["native_pid_independent_query"] == "UNKNOWN_NO_NUMERIC_NATIVE_PID_RETAINED"
            and owned["no_evaluation_requested_for_partial"] is True
            and owned["original_flags_unchanged"] == {"active_or_partial_cleanup_unverified": True,
                                                      "verified_registered_absence": False}
            and owned["continuation_authorized_by_this_artifact"] is False
            and owned["global_resource_enumeration"] is owned["live_processes_terminated"] is False,
            "wrong protected scope or invented original ownership")
    queries = prefix_observation["top_pid_queries"]
    require(prefix_observation["verified"] is True and len(queries) == len(top) == 3
            and {q["role"]: q["pid"] for q in queries} == top
            and len(set(top.values())) == 3 and all(_absent(q) for q in queries)
            and len(prefix_observation["checker_queries"]) == 10
            and len(prefix_observation["evaluator_queries"]) == 4, "original scored prefix coverage differs")
    rows = diagnosis["active_checker_roster_for_Root_exact_scope_only"]
    keys = {(r["role"], r["run"], k, r[k]) for r in rows for k in ("pid", "pgid")}
    queries = owned["registered_partial_checker_queries"]
    require(len(rows) == 4 and len(keys) == len(queries) == 8
            and keys == {(q["role"], q["run"], q["kind"], q["id"]) for q in queries}
            and all(_absent(q) for q in queries), "partial exact role checker queries do not match")
    saved = diagnosis["exact_candidate_workspace_from_saved_session_starts"]
    observations = owned["exact_saved_workspace_queries"]
    paths = {saved["parent"], saved["repository"]}
    require(saved["identity_is_not_guard_offending_entry"] is True and len(observations) == len(paths) == 2
            and {q["exact_recorded_owned_path"] for q in observations} == paths
            and all(q["absent"] is True and q["result"] == "ENOENT" for q in observations),
            "partial workspace closure exceeds or omits its two saved coordinates")


def _partial_roles(plan, diagnosis, scope):
    observed = diagnosis["active_candidate_none"]
    require(observed["physical_started"] is observed["started_cell_never_retry"] is True
            and observed["T"] is observed["R"] is None
            and type(observed["formal_evaluation_attempts_registered"]) is int
            and observed["formal_evaluation_attempts_registered"] == observed["registered_evaluator_resources"] == 0,
            "the original hole must stay started and unscored")
    roles, checkers = {}, []
    for role in ROLES:
        info = observed["role_receipts"][role]
        scoped = scope["original_active_candidate_none"]["exact_role_refs"][role]
        receipt = info["terminal"]
        terminal = load(receipt, PARTIAL / f"{role}.json")
        exposure = plan["cells"][2]["case"]["exposure"]["none"][role]
        require(terminal["role"] == role and terminal["provider"] == "codex"
                and all(terminal[k] == v for k, v in plan["model"].items())
                and terminal["completed"] is terminal["stdin_submitted"] is terminal["jsonl_complete"]
                is terminal["owned_process_group_absent"] is True
                and terminal["exit_code"] == 0 and terminal["stop_cause"] is None
                and terminal["credit_observation"] == info["credit_observation"] == "not_observed"
                and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == 0
                and terminal["stdin_sha256"] == info["stdin_sha256"] == scoped["stdin_sha256"] == exposure["stdin_sha256"]
                and terminal["memory_sha256"] == info["card_sha256"] == exposure["sha256"] == second.EMPTY
                and exposure["bytes"] == info["card_bytes"] == 0
                and exposure["card_source_ids"] == exposure["card_sha256s"] == []
                and terminal["thread_sha256s"] == info["thread_sha256s"] == scoped["thread_sha256s"]
                and len(terminal["thread_sha256s"]) == 1,
                "a protected native role differs from the original empty input")
        require(all(info[k] == scoped[k] for k in ("terminal", "SAFE_filtered_validation", "registry", "workspace_session_start"))
                and info["SAFE_filtered_validation"]["sha256"] == terminal["validation_receipt_sha256"],
                "the typed role and independent scope references differ")
        _verify(info["SAFE_filtered_validation"], PARTIAL / "validation" / f"{role}-validation.json")
        _verify(info["registry"], PARTIAL / "verification" / role / "manifest.json")
        start = load(info["workspace_session_start"], PARTIAL / "verification" / role / "events/000001.json")
        argv = start["sandbox_prefix"]
        require(start["role"] == role and argv.count("--cd") == 1
                and argv[argv.index("--cd") + 1] == diagnosis["exact_candidate_workspace_from_saved_session_starts"]["repository"],
                "the saved role session does not anchor the bounded workspace observation")
        checkers.extend(first._checker_ids(PARTIAL, role, info["registry"]["sha256"], plan))
        roles[role] = {"stdin_submitted": True, "thread_sha256s": terminal["thread_sha256s"],
                       "receipt_sha256": receipt["sha256"], "packet": {"memory_ids": [], "content_sha256": second.EMPTY}}
    roster = diagnosis["active_checker_roster_for_Root_exact_scope_only"]
    require(first._exact_roster(checkers, [(r["role"], r["run"], r["registry"]["sha256"], r["pid"], r["pgid"],
                                         r["actual_registered_exit"]) for r in roster]), "partial checker manifest lineage differs")
    for row in roster:
        role, run = row["role"], row["run"]
        receipt = load(row["receipt"], PARTIAL / "verification" / role / "runs" / f"{run:06d}.json")
        require((receipt["run"], receipt["process_pid"], receipt["process_group_id"], receipt["exit_code"])
                == (run, row["pid"], row["pgid"], row["actual_registered_exit"]), "partial run receipt differs")
    return roles


def _old_launch(plan, request, go, peer, launch, awake_start, awake, stop):
    old = ORIGINAL_INPUTS
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["status"] == "READY_FOR_SINGLE_RUN"
            and launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and go["authorization"] == AUTHORIZATION and go["new_provider_calls_before_launch"] == 0
            and go["round"] == launch["round"] == ROUND and go["global_round"] == launch["global_round"] == ROUND + 10
            and go["proposal"] == plan["proposal"] and go["source_pins"] == plan["source_pins"]
            and go["plan_path"] == launch["plan_path"] == request["plan_path"] == old["plan"]["path"]
            and go["plan_sha256"] == launch["plan_sha256"] == awake_start["controller_plan_sha256"] == old["plan"]["sha256"]
            and launch["launch_go_sha256"] == stop["launch_go_sha256"] == old["old_go"]["sha256"]
            and launch["request_sha256"] == awake_start["controller_request_sha256"] == old["request"]["sha256"]
            and launch["controller_exec_session"] == stop["actual_waits"]["controller_exec_session"] == 70426
            and launch["owned_awake_exec_session"] == stop["actual_waits"]["awake_exec_session"] == 6590
            and launch["controller_pid"] == awake_start["controller_pid"] == request["os_pid"] == 1750
            and launch["owned_awake"] == awake_start and all(awake[key] == value for key, value in awake_start.items())
            and awake["caffeinate_os_exit"] == stop["caffeinate_os_exit"] == 0
            and awake_start["argv"] == ["/usr/bin/caffeinate", "-i", "-w", "1750"],
            "original launch or awake lineage differs")
    require(reference(go["peer_path"], go["peer_sha256"]) == old["peer"]
            and go["superseded_peer_receipt_preserved"] == peer["correction_of"] == old["bad_peer"]
            and peer["correction_status"] == "CORRECTED_R42_HUMAN_NOTE_ORIGINAL_RETAINED"
            and peer["prospective_root_go_issuer"] == old["issuer"]
            and peer["R34_retained_metadata_correction_predecessor_only"]["R34_correction_occurring_in_current_round"] is False
            and go["operational_helper_sha256"][old["issuer"]["path"]] == old["issuer"]["sha256"],
            "R42 corrected dispatch differs or was confused with R34")
    require(go["continuation_admission"] == file_ref(third.ADMISSION)
            and go["continuation_recurrence_review"] == file_ref(third.RECURRENCE),
            "the original R42 dispatch did not bind its own epoch")
    return {"controller": 1750, "awake_helper": awake_start["helper_pid"], "caffeinate": awake_start["caffeinate_pid"]}


def protected_original():
    """Read the frozen stopped segment and verify only the bounded ownership evidence."""
    old = ORIGINAL_INPUTS
    data = {key: load(ref) for key, ref in old.items() if key != "issuer"}
    _verify(old["issuer"])
    engine, plan, request, closed, stop, owned, diagnosis, scope = (
        data[key] for key in ("engineering", "plan", "request", "closed", "stop", "owned", "diagnosis", "scope"))
    require(engine["schema"] == "personal-memory/prompt-rsi-r42-continuation-engineering-decision/v1",
            "unexpected engineering record")
    require(engine["status"] == "ENGINEERING_ONLY_NO_NATIVE_GO" and engine["issuer"] == "/root"
            and engine["standing_authority"] == AUTHORIZATION
            and set(engine["new_source_paths"]) == set(map(str, SOURCE_PATHS))
            and engine["old_started_locked_forever"] == list(ORDER[:3])
            and engine["only_possible_suffix"] == list(SUFFIX_ORDER) and engine["permanent_unscored_cell"] == HOLE
            and engine["ordinary_future_round_execution_authorized_by_this_decision"] is False
            and scope["status"] == "VERIFIED_STOPPED_PREFIX_AND_REGISTERED_PARTIAL_SCOPE_HOLD_FOR_NEW_EXACT_ADMINISTRATIVE_ADMISSION"
            and scope["remaining_original_incumbent_memory"]["not_approved_by_this_receipt"] is True,
            "engineering and independent scope are not dispatch admission")
    for ref in engine["inputs"].values():
        _verify(ref)
    require(plan["schema"] == request["schema"] == closed["schema"] == SCHEMA
            and plan["round_number"] == ROUND and plan["authorization"] == AUTHORIZATION
            and request["plan_sha256"] == closed["plan_sha256"] == old["plan"]["sha256"]
            and plan["source_pins"] == data["old_freeze"]["paid_sources"] and len(plan["source_pins"]) == ORIGINAL_SOURCE_COUNT
            and plan["capture_new_cards"] is False and plan["regression"] == "observation_only"
            and plan["credit_stop"] == "global_on_confirmed_credit_exhaustion"
            and (plan["solver_seconds"], plan["review_reserve_seconds"], plan["evaluation_seconds"]) == (900, 240, 180)
            and closed["status"] == stop["controller_status"] == "stopped_execution_exception"
            and closed["error_type"] == stop["error_type"] == "LearningProductionSourceError"
            and closed["active_or_partial_cell"] == stop["active_or_partial_cell"] == HOLE
            and stop["registered_cell_prefix"] == list(PREFIX) and stop["score_claim_made"] is False
            and stop["actual_waits"]["controller_os_exit"] == 1 and stop["actual_waits"]["awake_helper_os_exit"] == 0
            and stop["credit"] == {"state": "not_confirmed"} and owned["actual_waits"] == stop["actual_waits"]
            and stop["active_or_partial_cleanup_unverified"] is True and stop["verified_registered_absence"] is False
            and stop["closed_sha256"] == old["closed"]["sha256"] and stop["request_sha256"] == old["request"]["sha256"]
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False,
            "original stop, locked slots, waits or experimental conditions differ")
    require(owned["original_stopped_audit"] == old["stop"] and scope["input_refs"]["actual_active_exact_owned_close"] == old["owned"]
            and data["guard_audit"]["controller_closed"] == old["closed"]
            and data["guard_audit"]["stopped_round_audit"] == old["stop"]
            and data["guard_audit"]["source_guard_diagnostic"] == old["guard"]
            and data["guard_audit"]["automatic_retry_or_admission"] is False,
            "original stop and scoped observations do not share the same evidence")
    archive = verify_round_archive(old["plan"]["path"], plan, live=True)
    go = data["old_go"]
    helpers = go["operational_helper_sha256"]
    require(first._exact_roster([(r["path"], r["sha256"]) for r in archive],
                                [(r["path"], r["sha256"]) for r in go["source_archive_pre_dispatch_commitments"]])
            and len(archive) == ORIGINAL_SOURCE_COUNT + 1 and len(helpers) == 444
            and all(helpers.get(r["path"]) == r["sha256"] for r in archive), "original R42 GO lost its 18-source archive")
    for path, pin in helpers.items():
        _verify(reference(path, pin))
    previews = verify_original_previews(plan)
    scoped_previews = scope["remaining_original_incumbent_memory"]["frozen_previews"]
    require(all(row["preview"] == scoped_previews[row["role"]]["exact_verified_preview"]
                and row["effective_stdin_sha256"] == scoped_previews[row["role"]]["stdin_sha256"]
                and scoped_previews[row["role"]]["actual_submission_observed"] is False for row in previews),
            "unstarted slot previews differ from the independent readback")
    top = _old_launch(plan, request, go, data["peer"], data["launch"], data["awake_start"], data["awake"], stop)
    observation = stop["registered_prefix_observations"]
    validate_partial_owned(owned, observation, diagnosis, top)
    relative, _ = execution_coordinates(ORIGINAL, ORIGINAL)
    first._verify_owned_rosters(relative, closed["cells"], observation, plan)
    for cell, row in zip(plan["cells"][:2], closed["cells"], strict=True):
        path = relative / "cells" / row["cell_id"] / "xarray" / row["arm"] / "request.json"
        require(load(reference(path, row["request_sha256"]), path) == expected_cell_request(cell),
                "a scored prefix request was changed")
    require(data["partial_request"] == expected_cell_request(plan["cells"][2])
            and _directory_unstarted(ORIGINAL / "cells" / SUFFIX_ORDER[0])
            and all(_directory_unstarted(PARTIAL / name) for name in ("evaluation", "result.json", "independent-audit.json"))
            and all(_directory_unstarted(ORIGINAL / name) for name in ("controller-closure.json", "independent-owned-closure.json")),
            "an original partial, settled or untouched condition changed")
    guard = data["guard"]
    observed, status = first.guard_diagnostic(ORIGINAL / "source-guard-stop.json", error_type=closed["error_type"],
                                             controller_status=closed["status"], identity=first.cell_identity(plan, plan["cells"][2]),
                                             guard_pin=data["old_freeze"]["auxiliary_sources"][str(GUARD_SOURCE)])
    require(observed == old["guard"] and status == "classified_original_guard_stop"
            and guard["phase"] == "candidate_initial_hash_after_roles" and guard["reason"] == "LINK_OR_SPECIAL_ENTRY"
            and guard["phase_evidence"] == "verified_exact_code_and_line" and guard["guard_substage"] == "entry_type_check"
            and guard["entry_identity"] is guard["source_root_identity_sha256"] is None,
            "the saved typed refusal does not identify its exact entry or cause")
    hole = {"cell_id": HOLE, "protocol": "candidate", "arm": "none", "status": UNSCORED,
            "target": None, "regression": None, "formal_attempts": 0, "credit_stop": False,
            "roles": _partial_roles(plan, diagnosis, scope), "owned_absence_verified": False,
            "partial_owned_scope": old["owned"], "cause": "unknown",
            "native_numeric_pid_independently_available": False}
    validate_roster(plan["cells"], closed["cells"], hole)
    return plan, [*closed["cells"], hole]


def expected_suffix_plan(plan):
    return isolated(third.expected_suffix_plan, SCHEMAS=SCHEMAS, ROUND=ROUND, SUFFIX_SCHEMA=SUFFIX_SCHEMA,
                    ORIGINAL_INPUTS=ORIGINAL_INPUTS, suffix_cells=suffix_cells)(plan)


def expected_freeze(plan):
    previous = load(ORIGINAL_INPUTS["old_freeze"], third.FREEZE)
    old = plan["source_pins"]
    added = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    require(old == previous["paid_sources"] and len(old) == ORIGINAL_SOURCE_COUNT and not (old.keys() & added.keys()),
            "only the exact historical 18 sources can be extended")
    paid = {**old, **added}
    require(len(paid) == len({Path(path).name for path in paid}) == SOURCE_COUNT
            and len(previous["auxiliary_sources"]) == 13, "source and auxiliary roster differs")
    return {"schema": SCHEMAS["source-freeze"], "original_plan": ORIGINAL_INPUTS["plan"],
            "prior_freeze": ORIGINAL_INPUTS["old_freeze"], "paid_sources": paid,
            "auxiliary_sources": previous["auxiliary_sources"],
            "source_archive": {path: reference(EPOCH / "source-archive-001" / Path(path).name, pin)
                               for path, pin in paid.items()}}


def verify_freeze(ref, plan):
    return isolated(second.verify_freeze, FREEZE=FREEZE, expected_freeze=expected_freeze)(ref, plan)


def bind_history_prefix(earlier_threads, rows, prior_counts):
    require(len(earlier_threads) == PRIOR_THREADS and first._cell_ids(rows) == ORDER[:3]
            and prior_counts["prior_historical_threads"] == PRIOR_THREADS
            and prior_counts["prior_settled"] == ROUND - 1
            and prior_counts["current_round_started"] == 3 and prior_counts["current_round_scored"] == 2
            and prior_counts["physical_starts_in_campaign"] == 167 and prior_counts["formal_scored_in_campaign"] == 163
            and prior_counts["actual_campaign_roles"] == 334
            and prior_counts["historical_scope_total_from_prior_and_six_roles"] == STOPPED_THREADS
            and prior_counts["remaining_original_cells"] == 1 and prior_counts["remaining_original_role_upper_bound"] == 2
            and prior_counts["no_outcome_prefill"] is True, "wrong pre-suffix physical accounting")
    threads = first._with_fresh(earlier_threads, rows)
    require(len(threads) == STOPPED_THREADS, "the original three conditions need six distinct native roles")
    check_capacity(prior_counts["physical_starts_in_campaign"], len(threads) - 88, len(SUFFIX_ORDER))
    return threads


def prefix_threads():
    from . import mechanism_campaign_third_continuation_reporting as reporting

    original, stopped = protected_original()
    old = third.verified_stitch()
    require(old.closed_ref == ORIGINAL_INPUTS["old_stitch"] and reporting.verified_stitched_report(old) == ORIGINAL_INPUTS["old_display"],
            "sealed third continuation differs")
    threads = first._with_fresh(third.prefix_threads(), old.closed["cells"][-1:])
    predecessor = old
    tested = {old.plan["protocols"]["candidate"]["sha256"]}
    for number in range(third.ROUND + 1, ROUND):
        path = CAMPAIGN / "rounds" / f"round-{number:03d}"
        proof = third.verify_historical_ordinary(path, number)
        incumbent = proof.plan["protocols"]["incumbent"]["sha256"]
        candidate = proof.plan["protocols"]["candidate"]["sha256"]
        require(proof.plan["previous_completed"] == predecessor.closed_ref
                and proof.plan["previous_external_closure"] == predecessor.closure_ref
                and incumbent == predecessor.plan["protocols"]["incumbent"]["sha256"] == second.EMPTY
                and candidate not in tested and proof.closed["decision"]["protocol_adoption"] != "adopt_development_candidate",
                "historical R25–41 closure or incumbent chain differs")
        tested.add(candidate)
        threads = first._with_fresh(threads, proof.closed["cells"])
        predecessor = proof
    previous = load(ORIGINAL_INPUTS["previous_publication"])
    independent = load(ORIGINAL_INPUTS["previous_independent_publication"])
    previous_refs = {"closed": predecessor.closed_ref, "external_closure": predecessor.closure_ref}
    require(original["previous_completed"] == predecessor.closed_ref
            and original["previous_external_closure"] == predecessor.closure_ref
            and previous["next_round_predecessor"] == independent["next_round_predecessor"] == previous_refs
            and independent["actual_outputs"]["publication"] == ORIGINAL_INPUTS["previous_publication"]
            and independent["thread_lineage"]["total"] == PRIOR_THREADS
            and previous["aggregate_readback"]["independently_closed_rounds"] == ROUND - 1,
            "original R42 did not bind the actual R41 predecessor")
    return bind_history_prefix(threads, stopped, load(ORIGINAL_INPUTS["engineering"])["current_actual_accounting"])


def verify_partial_science(assessment_ref, readback_ref):
    """A stopped partial needs its actual public assessment and a separate Root readback."""
    require(assessment_ref == PARTIAL_SCIENCE_REF and readback_ref == PARTIAL_ROOT_READ_REF,
            "the actual R42 partial assessment and Root readback are required")
    assessment = load(assessment_ref, PARTIAL_SCIENCE)
    root_readback = load(readback_ref, PARTIAL_ROOT_READ)
    require(root_readback["schema"] == "personal-memory/prompt-rsi-r42-partial-science-root-readback/v1"
            and root_readback["status"] == "VERIFIED_COMPLETE_PUBLIC_PARTIAL_READBACK"
            and root_readback["issuer"] == "/root" and root_readback["round"] == ROUND
            and root_readback["global_round"] == ROUND + 10 and root_readback["cell_id"] == HOLE
            and root_readback["assessment"] == assessment_ref
            and root_readback["original_closed"] == ORIGINAL_INPUTS["closed"]
            and root_readback["original_stop"] == ORIGINAL_INPUTS["stop"]
            and root_readback["typed_diagnosis"] == ORIGINAL_INPUTS["diagnosis"]
            and root_readback["T"] is root_readback["R"] is None,
            "partial public science has not been read and sealed by Root")
    formal = assessment["formal"]
    stop = assessment["retained_stop"]
    require(assessment["schema"] == "personal-memory/prompt-rsi-partial-public-assessment/v1"
            and assessment["status"] == "VERIFIED_SAVED_PUBLIC_AND_TYPED_STOP_READBACK_NOT_NORMAL_CLOSURE"
            and assessment["issuer"] == "fresh_applicability_review"
            and assessment["cell_id"] == HOLE and assessment["round"] == ROUND and assessment["global_round"] == ROUND + 10
            and assessment["protocol"] == "candidate" and assessment["arm"] == "none"
            and formal["T"] is formal["R"] is None
            and type(formal["formal_attempts"]) is int and formal["formal_attempts"] == 0
            and formal["physical_started"] is True
            and formal["budget_unknown"] is formal["evaluation_requested"] is formal["retry_permitted"] is False
            and stop["closed"] == ORIGINAL_INPUTS["closed"] and stop["stopped_round_audit"] == ORIGINAL_INPUTS["stop"]
            and stop["guard"] == ORIGINAL_INPUTS["guard"] and stop["normal_closure_exists"] is False
            and assessment["known_owned_scope"]["receipt"] == ORIGINAL_INPUTS["owned"]
            and assessment["publication_registered_validation"] == load(
                ORIGINAL_INPUTS["diagnosis"])["active_candidate_none"]["registered_public_check_counts"],
            "partial science does not preserve the stopped denominator")
    for ref in assessment["raw_refs"]:
        _verify(ref)
    return assessment


def verify_admission():
    original, before = protected_original()
    ref = file_ref(ADMISSION)
    document = load(ref, ADMISSION)
    require(document["schema"] == SCHEMAS["admission"] and document["issuer"] == "/root"
            and document["status"] == "ADMIT_ORIGINAL_UNSTARTED_R42_LAST_CELL_ONLY"
            and document["authority"] == AUTHORIZATION and document["old_inputs"] == ORIGINAL_INPUTS
            and document["suffix_order"] == list(SUFFIX_ORDER) and document["unscored_original_cell"] == HOLE
            and document["unscored_status"] == UNSCORED, "separate exact R42 last-cell admission required")
    load(AUTHORIZATION)
    verify_partial_science(document["partial_science"], document["partial_science_root_readback"])
    require(load(document["plan"], PLAN) == expected_suffix_plan(original), "admission changed the unstarted original condition")
    verify_freeze(document["source_freeze"], original)
    return ref, document, original, before


def verify_go(pin, admission_ref, admission):
    go = load(reference(GO, pin), GO)
    green = load(go["green_evidence"], GREEN)
    require(go["schema"] == SCHEMAS["launch-go"] and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["issuer"] == "/root" and go["admission"] == admission_ref and go["plan"] == admission["plan"]
            and go["source_freeze"] == admission["source_freeze"] and go["suffix_order"] == list(SUFFIX_ORDER)
            and green["schema"] == SCHEMAS["prelaunch-green"] and green["status"] == "verified_local_prelaunch_green"
            and green["issuer"] == "/root" and green["plan"] == admission["plan"]
            and green["source_freeze"] == admission["source_freeze"], "GO is not the exact E4 single-run decision")
    _verify(green["unit_source"], UNIT_SOURCE)
    freeze = load(admission["source_freeze"], FREEZE)
    require(green["observer_source"] == reference(second.SOURCE_SET, freeze["paid_sources"][str(second.SOURCE_SET)]),
            "the original source-guard observer changed")
    docs = {}
    for key in ("unit_green", "metadata_green", "independent_review"):
        ref = go[key]
        require(ref == green[key] and Path(ref["path"]).is_relative_to(EPOCH), "proof belongs to another epoch")
        doc = load(ref)
        require(doc["schema"] == SCHEMAS[key.replace("_", "-")] and doc["plan"] == admission["plan"]
                and doc["source_freeze"] == admission["source_freeze"], "proof differs from exact plan or source freeze")
        docs[key] = doc
    unit, meta, review = (docs[k] for k in ("unit_green", "metadata_green", "independent_review"))
    validate_unit_green_counts(unit)
    require(unit["status"] == "verified_provider_free_unit_green" and unit["issuer"] == "/root"
            and unit["selection"] == "entire_explicit_test_module" and unit["unit_source"] == green["unit_source"]
            and meta["status"] == "verified_exact_prelaunch_metadata" and meta["issuer"] == "/root"
            and meta["original_plan"] == ORIGINAL_INPUTS["plan"] and meta["previous_threads_checked"] == STOPPED_THREADS
            and meta["cold_and_warm_raw_replay_verified"] is True
            and meta["full_previews"] == verify_original_previews(load(ORIGINAL_INPUTS["plan"]))
            and meta["paid_source_count"] == meta["archive_count"] == SOURCE_COUNT
            and review["status"] == "verified_independent_dispatch_scope" and review["issuer"] == "/root/external_data"
            and review["unit_green"] == go["unit_green"] and review["metadata_green"] == go["metadata_green"]
            and review["one_original_unstarted_cell_only"] is True
            and review["partial_science"] == admission["partial_science"]
            and review["partial_science_root_readback"] == admission["partial_science_root_readback"]
            and all(second._observed_zero_exit(doc) and type(doc["provider_Docker_eval_or_auth_calls"]) is int
                    and doc["provider_Docker_eval_or_auth_calls"] == 0 for doc in (unit, meta)),
            "actual provider-free unit, metadata and independent dispatch proof are required")
    require(set(unit["actual_output_refs"]) == {"stdout", "stderr", "junit"}, "unit evidence is incomplete")
    for ref in unit["actual_output_refs"].values():
        require(Path(ref["path"]).is_relative_to(EPOCH), "unit output left the new epoch")
        _verify(ref)
    return reference(GO, pin)


def _require_no_forbidden_suffix_paths():
    isolated(third._require_no_forbidden_suffix_paths, SUFFIX=SUFFIX)()


def suffix_results(closed, admission, *, allow_stopped=False):
    return isolated(second.suffix_results, SUFFIX_SCHEMA=SUFFIX_SCHEMA, SUFFIX_ORDER=SUFFIX_ORDER, SUFFIX=SUFFIX)(
        closed, admission, allow_stopped=allow_stopped)


def verified_stitch():
    """The sole readback of both protected segments; no resource query here."""
    from . import mechanism_fourcell_reporting as display
    from . import prompt_round_close as close

    admission_ref, admission, original, before = verify_admission()
    stitch_ref = file_ref(STITCH)
    stitch = load(stitch_ref, STITCH)
    require(stitch["schema"] == SCHEMAS["stitch"] and stitch["status"] == "verified_two_segment_round"
            and stitch["round"] == ROUND and stitch["global_round"] == ROUND + 10 and stitch["admission"] == admission_ref
            and stitch["original_closed"] == ORIGINAL_INPUTS["closed"] and stitch["original_stopped_audit"] == ORIGINAL_INPUTS["stop"]
            and stitch["original_partial_owned"] == ORIGINAL_INPUTS["owned"] and stitch["unscored_original_cell"] == HOLE,
            "stitch detached from the original protected stop")
    proof = load(stitch["suffix_closure"], SUFFIX / "controller-closure.json")
    request = load(proof["suffix_request"], SUFFIX / "request.json")
    closed = load(proof["suffix_closed"], SUFFIX / "closed.json")
    require(proof["schema"] == SCHEMAS["suffix-closure"] and proof["status"] == "verified_closed_suffix"
            and proof["admission"] == admission_ref and proof["plan"] == admission["plan"]
            and all(type(proof[k]) is int and proof[k] == 0 for k in
                    ("controller_os_exit", "awake_helper_os_exit", "caffeinate_os_exit"))
            and all(type(proof[k]) is int and proof[k] > 0 for k in ("controller_exec_session", "awake_exec_session"))
            and proof["controller_exec_session"] != proof["awake_exec_session"]
            and proof["controller_pid"] == request["os_pid"] and proof["owned_absence_verified"] is True
            and request["schema"] == SCHEMA and request["plan_path"] == admission["plan"]["path"]
            and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == proof["launch_go"]
            and _directory_unstarted(SUFFIX / "credit-stop.json"), "actual clean suffix closure differs")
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
    require(frozen["runtime_source"] == frozen["source_archives"] == ORIGINAL_SOURCE_COUNT
            and frozen["source_archive_sha256"] == archive[0]["sha256"], "original archive has lost its 18-source identity")
    selected = suffix_cells(original)[0]
    protocol = _read(_verify(original["protocols"][selected["protocol"]])).decode("utf-8")
    close._audit_cell(exact, selected, after[0], absolute(ORIGINAL_INPUTS["plan"]["path"]), original, protocol, threads)
    require(len(threads) == proof["previous_threads_checked"] + len(new) and new <= threads,
            "the actual audit did not cover exactly the newly retained roles")
    rows = [*before, *after]
    display._check_closed_decision(closed, [{"cell_id": row["cell_id"], "state": row["status"], "target": row["target"]}
                                            for row in rows])
    require(stitch["decision"] == closed["decision"], "stitch changed the formal decision")
    return first.Predecessor(stitch_ref, stitch["suffix_closure"],
                             {"status": "verified_two_segment_round", "cells": rows, "decision": stitch["decision"]}, original)


def history_round(round_dir, number, ordinary, *, anchor=None):
    if anchor is None and number == ROUND and absolute(round_dir) == absolute(ROUND_DIR):
        return verified_stitch()
    return third.history_round(round_dir, number, ordinary, anchor=anchor)


def verify_historical_ordinary(round_dir, number, *, anchor=None):
    if number < ROUND:
        return third.verify_historical_ordinary(round_dir, number, anchor=anchor)
    require(ROUND < number <= LIMIT, "R42 requires its actual stitch")
    proof = second._metadata_closed(round_dir, number, anchor=anchor)
    closure = load(proof.closure_ref)
    go_path = Path(round_dir) / "launch-go.json"
    go = load(reference(go_path, closure["launch_go_sha256"]), go_path)
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["round"] == number
            and go["plan_sha256"] == closure["plan_sha256"] and go["source_pins"] == proof.plan["source_pins"]
            and go["continuation_admission"] == file_ref(ADMISSION)
            and len(proof.plan["source_pins"]) == SOURCE_COUNT, "historical E4 GO and 20-source closure differ")
    archive = verify_round_archive(closure["plan_path"], proof.plan)
    committed = go["source_archive_pre_dispatch_commitments"]
    require(len(archive) == len(committed) == SOURCE_COUNT + 1 and all(ref in committed for ref in archive),
            "historical E4 archive differs from its GO")
    return proof


def native_epoch(campaign, freeze):
    return isolated(second.native_epoch, history_round=history_round,
                    _metadata_closed=verify_historical_ordinary)(campaign, freeze)


def _credit_open(campaign):
    third._credit_open(campaign)
    for number in range(1, ROUND + 1):
        campaign._credit_open(absolute(CAMPAIGN / "rounds" / f"round-{number:03d}" / "execution-001"))
    campaign._credit_open(absolute(SUFFIX))


def _verify_suffix_lease(admission_ref, go_ref, plan_ref, freeze_ref):
    second._verify_role_lease(admission_ref, go_ref, plan_ref, freeze_ref)
    admission = load(admission_ref, ADMISSION)
    require(admission["plan"] == plan_ref or Path(plan_ref["path"]).parent.parent.parent == CAMPAIGN / "rounds",
            "role lease is detached from a canonical E4 plan")
    verify_partial_science(admission["partial_science"], admission["partial_science_root_readback"])
    require(all(_directory_unstarted(PARTIAL / name) for name in ("evaluation", "result.json", "independent-audit.json"))
            and _directory_unstarted(ORIGINAL / "cells" / SUFFIX_ORDER[0]), "an original protected coordinate was reused")


def run_suffix(plan_pin, go_pin):
    reused = SimpleNamespace(**{**vars(second), "native_epoch": native_epoch, "_verify_role_lease": _verify_suffix_lease})
    return isolated(third.run_suffix, second=reused, ROUND=ROUND, SUFFIX=SUFFIX, PLAN=PLAN, SUFFIX_SCHEMA=SUFFIX_SCHEMA,
                    ORIGINAL_INPUTS=ORIGINAL_INPUTS, verify_admission=verify_admission, verify_freeze=verify_freeze,
                    verify_go=verify_go, prefix_threads=prefix_threads, _credit_open=_credit_open,
                    native_epoch=native_epoch, bind_history_prefix=bind_history_prefix, suffix_cells=suffix_cells,
                    _require_no_forbidden_suffix_paths=_require_no_forbidden_suffix_paths)(plan_pin, go_pin)


def hold_suffix_awake(pid, request_pin):
    return isolated(first.hold_suffix_awake, SUFFIX=SUFFIX, PLAN=PLAN, verify_admission=verify_admission,
                    verify_go=verify_go)(pid, request_pin)


def _next_number(number):
    require(type(number) is int and ROUND < number <= LIMIT, "ordinary E4 rounds are scoped to 43–100")
    return number


def verify_science_release(refs, predecessor, suffix_display):
    return isolated(third.verify_science_release, ROUND=ROUND, SUFFIX=SUFFIX, RELEASE_PATHS=RELEASE_PATHS)(
        refs, predecessor, suffix_display)


def verify_recurrence_review(ref):
    from .mechanism_campaign_fourth_continuation_reporting import verified_stitched_report

    doc = load(ref, RECURRENCE)
    proof = verified_stitch()
    require(doc["schema"] == "personal-memory/prompt-rsi-r42-recurrence-review/v1"
            and doc["issuer"] == "/root" and doc["status"] == "APPROVED_ORDINARY_PREPARATION_WITH_SEPARATE_ROUND_GO"
            and doc["authority"] == AUTHORIZATION and doc["stitch"] == proof.closed_ref
            and doc["suffix_closure"] == proof.closure_ref and doc["suffix_display"] == verified_stitched_report(proof)
            and doc["original_guard_unchanged"] is True and doc["no_prior_cell_retry"] is True
            and doc["all_closed_science_reviewed"] is True and doc["original_guard_cause"] == "unknown"
            and doc["permanent_unknown_cells"] == [
                {"round": 19, "cell_id": ORDER[1]}, {"round": 23, "cell_id": ORDER[0]},
                {"round": 24, "cell_id": ORDER[2]}, {"round": ROUND, "cell_id": HOLE}],
            "ordinary preparation requires a separate recurrence review of the exact R42 settlement")
    verify_science_release(doc["science_release"], proof, doc["suffix_display"])
    return doc


def prepare_round(proposal, output, recurrence_pin):
    from .mechanism_campaign_fourth_continuation_reporting import inspect_proposal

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
    from .mechanism_campaign_fourth_continuation_reporting import inspect_proposal

    return isolated(third._archive_round_sources, _next_number=_next_number, verify_admission=verify_admission,
                    verify_freeze=verify_freeze)(plan_path, pin, inspect_proposal)


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_fourth_continuation_reporting import preflight_round_go

    admission_ref, admission, original, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"], original)
    plan_ref = reference(absolute(path).relative_to(ROOT), pin)
    plan = load(plan_ref)
    number = _next_number(plan["round_number"])
    preflight_round_go(path, pin, go_pin, plan)
    campaign = first._native()
    _credit_open(campaign)
    history, validate, _ = native_epoch(campaign, freeze)
    _, threads = history(campaign._pinned(plan["proposal"]))
    check_capacity(4 * (number - 1), len(threads) - 88, len(ORDER))
    ordinary_go = reference(CAMPAIGN / "rounds" / f"round-{number:03d}/launch-go.json", go_pin)
    go = load(ordinary_go)

    def under_lease():
        _verify_suffix_lease(admission_ref, ordinary_go, plan_ref, admission["source_freeze"])
        _verify(go["continuation_recurrence_review"], RECURRENCE)
        second._verify_future_empty(number)

    def validate_under_lane(candidate):
        require(candidate == plan, "ordinary registered plan differs")
        _credit_open(campaign)
        under_lease()
        preflight_round_go(path, pin, go_pin, plan)
        return validate(candidate)

    bound = isolated(second._scoped_arm, _credit_open=_credit_open)(campaign, freeze, under_lease)

    def arm(*args, **kwargs):
        row = bound(*args, **kwargs)
        if not row["credit_stop"]:
            require(_settled_row(row), "an unqualified result stops the ordinary continuation")
        return row

    return isolated(campaign.run, _history_state=history, validate=validate_under_lane, _arm=arm)(
        path, pin, output, AUTHORIZATION["sha256"])


def materialize_suffix_metadata():
    return isolated(third.materialize_suffix_metadata, protected_original=protected_original, prefix_threads=prefix_threads,
                    EPOCH=EPOCH, PLAN=PLAN, FREEZE=FREEZE, ADMISSION=ADMISSION, GO=GO, SUFFIX=SUFFIX,
                    ORIGINAL_INPUTS=ORIGINAL_INPUTS, expected_freeze=expected_freeze, expected_suffix_plan=expected_suffix_plan,
                    verify_freeze=verify_freeze, verify_original_previews=verify_original_previews)()


def main(argv=None):
    return isolated(third.main, materialize_suffix_metadata=materialize_suffix_metadata, run_suffix=run_suffix,
                    hold_suffix_awake=hold_suffix_awake, prepare_round=prepare_round, archive_round_sources=archive_round_sources,
                    run_round=run_round)(argv)


if __name__ == "__main__":
    raise SystemExit(main())
