"""Resume round 50 from its three original, never-started conditions."""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path

from . import mechanism_campaign_fourth_continuation as fourth
from . import mechanism_campaign_second_continuation as second
from . import mechanism_campaign_third_continuation as third
from .mechanism_campaign_continuation import (
    AUTHORIZATION, CAMPAIGN, GUARD_SOURCE, LIMIT, ROOT, ROLES, SCHEMA, UNSCORED,
    _absent, _directory_unstarted, _read, _verify, absolute, file_ref, isolated,
    load, reference, require, write_new,
)

first = fourth.first
ROUND = 50
ROUND_DIR = CAMPAIGN / "rounds/round-050"
ORIGINAL = ROUND_DIR / "execution-001"
ORDER = first.ORDER
HOLE, SUFFIX_ORDER = ORDER[0], ORDER[1:]
PARTIAL = ORIGINAL / "cells" / HOLE / "xarray/none"
EPOCH = CAMPAIGN / "continuation-005"
SUFFIX = EPOCH / "execution-001"
PLAN = EPOCH / "prepare-001/plan.json"
FREEZE = EPOCH / "source-freeze-001.json"
ADMISSION = EPOCH / "admission-001.json"
GREEN = EPOCH / "prelaunch-green-001.json"
GO = EPOCH / "launch-go.json"
STITCH = EPOCH / "stitch-001.json"
RECURRENCE = EPOCH / "recurrence-review-001.json"
SCHEMAS = {name: f"personal-memory/prompt-rsi-r50-{name}/v1" for name in second.SCHEMAS}
SUFFIX_SCHEMA = SCHEMAS["protected-suffix"]
ORIGINAL_SOURCE_COUNT, SOURCE_COUNT = 20, 22
PRIOR_THREADS, STOPPED_THREADS = 480, 482
STOPPED_STARTS, HISTORICAL_ROLES = 197, 88
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "mechanism_campaign_fifth_continuation.py", "mechanism_campaign_fifth_continuation_reporting.py",
))
UNIT_SOURCE = Path("tests/unit/test_mechanism_campaign_fifth_continuation.py")
STATIC_REVIEW = EPOCH / "source-test-independent-static-review-001.json"
CANDIDATE = "bb89504e6d3cd477f9bb14ce568df3b3025832b15631e744d1704191169e77e7"
CARD = "fba58578afbc838dcc4e58b24c828ffbae65b766aa57e559703cdeb549ab8c67"
MODEL = {"model": "gpt-6.2-sol", "effort": "medium", "transport": "codex-cli"}
OUTER_FLAGS = {"active_or_partial_cleanup_unverified": True, "verified_registered_absence": False}
PUBLIC_COUNTS = {"registered_checks": 3, "runs": 7, "proven_pairs": 2, "unknown_pairs": 1}
PERMANENT_HOLES = [
    {"round": 19, "cell_id": ORDER[1]},
    {"round": 23, "cell_id": ORDER[0]},
    {"round": 24, "cell_id": ORDER[2]},
    {"round": 42, "cell_id": ORDER[2]},
    {"round": ROUND, "cell_id": HOLE},
]
RELEASE_PATHS = {
    "full": ROUND_DIR / "full-public-assessment-001.json",
    "publication": ROUND_DIR / "publication-readback-001.json",
    "independent": ROUND_DIR / "publication-independent-readback-001.json",
    "memory": CAMPAIGN / "experiment-memory/round-050.json",
}
ORIGINAL_INPUTS = {
    "engineering": reference(EPOCH / "engineering-decision-001.json", "ba390bcc82123728a293a59cd91a42d2ca54865b19dd0ee5cff1b5fd8b0b43d9"),
    "old_freeze": reference(fourth.FREEZE, "6eeb99b5e354981e7c863c5fa4534efd1421ffa59221082f9eb6700af7fe06ac"),
    "old_stitch": reference(fourth.STITCH, "86170222106c682e0a29fddbab870789f1e6f2149fd56da6d87b820ee86228a1"),
    "plan": reference(ROUND_DIR / "prepare-001/plan.json", "74d7a58cf88ca9694ee746ac129de9fdc6d571b0b793085e0b59dd2f67d4346f"),
    "request": reference(ORIGINAL / "request.json", "641e5913f9c17b307e5ab20ae466f025e365c51e14cca1074429d55099c90147"),
    "closed": reference(ORIGINAL / "closed.json", "99148036f80377f876bf7f1f0bcde11b49f75fea1cd15bbe1cac5b644e02204d"),
    "stop": reference(ORIGINAL / "stopped-round-audit.json", "a245d3528de80dddff5f0072ffb5354e8c4e8f133f1c8c2fbf512e2ed8dd914b"),
    "guard": reference(ORIGINAL / "source-guard-stop.json", "b557033b29ad80786a8b4b001b17c23284fd7fef038f6ceb606bcf47562aa7c3"),
    "guard_audit": reference(ORIGINAL / "source-guard-stopped-audit.json", "767c326f57824d8411f6e2f9a37f701113dfea19ec00790da2253a04ade4e1c1"),
    "owned": reference(CAMPAIGN / "engineering/r50-partial-exact-owned-absence-001.json", "d7945966e9597dd50a61456942a645856b06d25ac36fd49f954423eacc3bc11c"),
    "diagnosis": reference(CAMPAIGN / "engineering/r50-stopped-typed-diagnosis-001.json", "bd8cf1e1b9953a8e1692644d2d220b662ee94bdd9c1d718576b7e17c4c924419"),
    "scope": reference(ROUND_DIR / "partial-continuation-scope-independent-review-001.json", "a4f80e715e71da7837d4577525b3bf17ece8a9ed5c89931b374036dba82105f9"),
    "scope_root_read": reference(EPOCH / "scope-root-readback-001.json", "32ca0ef0592d95b9358fc2a1973ab190f1c265675c1bcb8fa88b09ddc69888ec"),
    "partial": reference(CAMPAIGN / "experiment-memory/round-050-incumbent-none-partial-public-assessment-001.json", "dd9586a9c5b336bc7dc682f94a57e39c57388eae5a5289d9bcd97fee00c6da08"),
    "partial_root_read": reference(EPOCH / "incumbent-none-partial-science-root-readback-001.json", "599ff6e8808e8d5488fdc20061fa36df9f9227e7b37280a49509a3c3e4612c3e"),
    "old_go": reference(ROUND_DIR / "launch-go.json", "6eef380e4b953c9d2b3fb7e9ed62f28a62a243cbee7766ccffa31403f857bd50"),
    "peer": reference(ROUND_DIR / "peer-go.json", "be342c570194606a7944562259447226b95d053a427e7801f208e7240339fe1f"),
    "launch": reference(ORIGINAL / "launch.json", "f9997d4f54697c4d473f955eefbd8f9ba32433ed3d5bf8182ac09c78d0a963f3"),
    "root_stop": reference(ROUND_DIR / "root-stopped-completion-observed-001.json", "db6ffed65d3a93d0886979e48ef113dbdac43bf3f3b0c718b3ba356581214cbd"),
    "previous_independent_publication": reference(CAMPAIGN / "rounds/round-049/publication-independent-readback-001.json", "1c52be95fb2dc7a096f6dc74ce00d9c1b4c9508ef4d0f002d8aff03f9386b3b4"),
}

execution_coordinates = third.execution_coordinates
protected_decision = second.protected_decision
_settled_row = third._settled_row
expected_cell_request = second.expected_cell_request
verify_round_archive = second.verify_round_archive
check_capacity = second.check_capacity
validate_unit_green_counts = third.validate_unit_green_counts


def suffix_cells(plan):
    cells = plan["cells"]
    require(plan["round_number"] == ROUND and tuple(map(third._cell_identity, cells))
            == tuple(map(third._condition, ORDER)), "only the original round-50 condition order is supported")
    return cells[1:]


def verify_original_previews(plan, scope=None):
    from . import prompt_round_close as close

    path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    protocols = {key: _read(_verify(ref)).decode("utf-8") for key, ref in plan["protocols"].items()}
    require(set(protocols) == {"incumbent", "candidate"} and not protocols["incumbent"]
            and len(protocols["candidate"].encode()) == 4837
            and plan["protocols"]["candidate"]["sha256"] == CANDIDATE,
            "the original public protocol bytes changed")
    if scope is None:
        scope = load(ORIGINAL_INPUTS["scope"])
    reviewed = scope["remaining_original_unstarted_suffix"]["cells"]
    previews = []
    for cell, cited in zip(suffix_cells(plan), reviewed, strict=True):
        arm, protocol, cell_id = cell["arm"], cell["protocol"], cell["cell_id"]
        require(cited["original_predeclared_cell_id"] == cell_id
                and cited["exact_cell_registration_directory_absent"] is True
                and cited["actual_model_or_grader_started_here"] is False
                and cited["T"] is cited["R"] is None, "independent review did not describe an untouched slot")
        for role in ROLES:
            exposure = cell["case"]["exposure"][arm][role]
            preview = cell["role_prompt_refs"][role]
            close._prompt(cell, role, protocols[protocol], exposure, path)
            row = {"cell_id": cell_id, "role": role, "preview": preview,
                   "effective_stdin_sha256": exposure["stdin_sha256"], "packet_bytes": exposure["bytes"]}
            prior = cited["frozen_previews"][role]
            require(preview == prior["exact_verified_preview"]
                    and exposure["stdin_sha256"] == prior["stdin_sha256"]
                    and len(load(preview)["input"].encode("utf-8")) == prior["full_stdin_utf8_bytes"]
                    and exposure["bytes"] == prior["original_packet_bytes"] == (3603 if arm == "memory" else 0)
                    and exposure["sha256"] == prior["original_card_packet_sha256"] == (CARD if arm == "memory" else second.EMPTY)
                    and prior["actual_submission_observed"] is False, "one of the original six stdin commitments changed")
            previews.append(row)
    return previews


def validate_partial_owned(owned, prefix, diagnosis, top):
    """Bind existing observations to the entire known roster without a process or workspace query."""
    top_rows = prefix["top_pid_queries"]
    require(prefix["verified"] is True and prefix["checker_queries"] == prefix["evaluator_queries"] == []
            and len(top_rows) == len(set(top.values())) == 3
            and {entry["role"]: entry["pid"] for entry in top_rows} == top and all(_absent(row) for row in top_rows)
            and all(prefix[key] is False for key in ("global_resource_enumeration", "live_processes_terminated",
                                                    "permission_denied_counted_as_absent")),
            "the old independent query proves only its empty prefix and three top-level PIDs")
    roster = diagnosis["active_checker_roster_for_Root_exact_scope_only"]
    expected = [(entry["role"], entry["run"], kind, entry[key]) for entry in roster
                for kind, key in (("pid", "registered_PID"), ("pgid", "registered_PGID"))]
    queries = owned["registered_partial_checker_queries"]
    require(owned["schema"] == "personal-memory/r50-partial-exact-owned-absence/v1"
            and owned["issuer"] == "/root" and owned["typed_diagnosis"] == ORIGINAL_INPUTS["diagnosis"]
            and owned["original_stopped_audit"] == ORIGINAL_INPUTS["stop"]
            and owned["actual_waits"] == prefix["actual_waits"] and len(expected) == 14
            and first._exact_roster(expected, [tuple(row[key] for key in ("role", "run", "kind", "id")) for row in queries])
            and all(type(row["id"]) is int and row["id"] > 1 and _absent(row) for row in queries)
            and owned["all_seven_exact_checker_groups_absent"] is True, "bounded checker observations differ")
    paths = diagnosis["exact_candidate_workspace_from_saved_session_starts"]
    observations = owned["exact_saved_workspace_queries"]
    require(first._exact_roster([paths["parent"], paths["repository"]],
                                [row["exact_recorded_owned_path"] for row in observations])
            and all(row["absent"] is True and row["result"] == "ENOENT" for row in observations)
            and owned["original_flags_unchanged"] == OUTER_FLAGS
            and owned["native_pid_independent_query"] == "UNKNOWN_NO_NUMERIC_NATIVE_PID_RETAINED"
            and all(owned[key] is False for key in ("global_resource_enumeration", "live_processes_terminated",
                                                  "continuation_authorized_by_this_artifact")),
            "bounded path observations cannot establish active native absence or admission")


def _partial_roles(plan, diagnosis):
    active = diagnosis["active_incumbent_none"]
    require(active["physical_started"] is active["started_cell_never_retry"] is True
            and active["T"] is active["R"] is None and active["registered_evaluator_resources"] == 0
            and type(active["formal_evaluation_attempts_registered"]) is int
            and active["formal_evaluation_attempts_registered"] == 0, "original first slot is permanently unscored")
    roles, checkers = {}, []
    for role in ROLES:
        info = active["role_receipts"][role]
        exposure = plan["cells"][0]["case"]["exposure"]["none"][role]
        ref = info["terminal"]
        terminal = load(ref, PARTIAL / f"{role}.json")
        require(terminal["role"] == role and terminal["provider"] == "codex"
                and all(terminal[key] == value for key, value in MODEL.items())
                and all(terminal[key] is True for key in ("completed", "stdin_submitted", "jsonl_complete",
                                                        "owned_process_group_absent"))
                and type(terminal["exit_code"]) is int and terminal["exit_code"] == 0
                and terminal["stop_cause"] is None and terminal["credit_observation"] == "not_observed"
                and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == 0
                and terminal["stdin_sha256"] == info["actual_stdin_sha256"] == exposure["stdin_sha256"]
                and terminal["memory_sha256"] == info["actual_packet_sha256"] == exposure["sha256"] == second.EMPTY
                and exposure["bytes"] == info["actual_empty_packet_bytes"] == 0
                and exposure["card_source_ids"] == exposure["card_sha256s"] == []
                and terminal["thread_sha256s"] == info["distinct_thread_sha256s"]
                and len(terminal["thread_sha256s"]) == 1, "original native role or actual empty delivery differs")
        _verify(info["public_SAFE_projection"], PARTIAL / "validation" / f"{role}-validation.json")
        require(info["public_SAFE_projection"]["sha256"] == terminal["validation_receipt_sha256"],
                "original terminal did not bind its saved public projection")
        journal = info["registered_journal"]
        _verify(journal, PARTIAL / "verification" / role / "manifest.json")
        start = load(info["saved_session_start"], PARTIAL / "verification" / role / "events/000001.json")
        argv = start["sandbox_prefix"]
        require(start["role"] == role and argv.count("--cd") == 1
                and argv[argv.index("--cd") + 1] == diagnosis["exact_candidate_workspace_from_saved_session_starts"]["repository"],
                "saved session does not identify the two checked workspace coordinates")
        checkers.extend(first._checker_ids(PARTIAL, role, journal["sha256"], plan))
        roles[role] = {"stdin_submitted": True, "thread_sha256s": terminal["thread_sha256s"],
                       "receipt_sha256": ref["sha256"], "packet": {"memory_ids": [], "content_sha256": second.EMPTY}}
    recorded = []
    for row in diagnosis["active_checker_roster_for_Root_exact_scope_only"]:
        role, number = row["role"], row["run"]
        receipt = load(row["saved_run_receipt"], PARTIAL / "verification" / role / "runs" / f"{number:06d}.json")
        pid, pgid, code = row["registered_PID"], row["registered_PGID"], row["code"]
        require((receipt["run"], receipt["process_pid"], receipt["process_group_id"], receipt["exit_code"])
                == (number, pid, pgid, code), "original checker result differs")
        journal = active["role_receipts"][role]["registered_journal"]
        require(row["owner_role_manifest"] == journal, "original checker has the wrong owner manifest")
        recorded.append((role, number, journal["sha256"], pid, pgid, code))
    require(len(recorded) == len({row[3] for row in recorded}) == 7 and first._exact_roster(checkers, recorded),
            "original seven checker registrations differ")
    require(len(first._threads([{"roles": roles}])) == 2, "original roles need two distinct native threads")
    return roles


def verify_partial_science(assessment_ref, readback_ref):
    old = ORIGINAL_INPUTS
    require(assessment_ref == old["partial"] and readback_ref == old["partial_root_read"],
            "admission must bind the exact unscored assessment and Root readback")
    assessment, readback = load(assessment_ref), load(readback_ref)
    formal = assessment["formal"]
    require(assessment["schema"] == "personal-memory/prompt-rsi-partial-public-assessment/v1"
            and assessment["status"] == "VERIFIED_PARTIAL_PUBLIC_AND_TYPED_STOP_READBACK"
            and assessment["cell_local_audit"] is None and assessment["guard_stopped_round"] == old["closed"]
            and formal["T"] is formal["R"] is formal["formal_score_receipt"] is None
            and formal["scored_cell"] is False and formal["R_observation_only"] is True
            and type(formal["formal_attempts"]) is int and formal["formal_attempts"] == 0
            and assessment["publication_registered_validation"] == readback["public_validation"] == PUBLIC_COUNTS
            and readback["schema"] == "personal-memory/prompt-rsi-r50-partial-science-root-readback/v1"
            and readback["status"] == "VERIFIED_COMPLETE_PUBLIC_PARTIAL_READBACK" and readback["issuer"] == "/root"
            and readback["assessment"] == assessment_ref and readback["original_closed"] == old["closed"]
            and readback["original_stop"] == old["stop"] and readback["typed_diagnosis"] == old["diagnosis"]
            and readback["root_exact_owned_scope"] == old["owned"] and readback["T"] is readback["R"] is None
            and readback["original_outer_flags_unchanged"] == OUTER_FLAGS
            and readback["admission_or_native_GO_granted"] is readback["whole_round_completed"] is False
            and all(doc["round"] == ROUND and doc["global_round"] == ROUND + 10 and doc["cell_id"] == HOLE
                    for doc in (assessment, readback)), "partial science cannot become a normal or formal result")
    refs = assessment["raw_input_sha256"]
    require(len(refs) == readback["raw_saved_public_or_typed_refs_hashed"], "partial scientific evidence roster differs")
    for path, pin in refs.items():
        _verify(reference(path, pin))
    return assessment


def _verify_historical_launch(plan, old, stop, diagnosis, root_stop):
    go, peer, request, launch = (load(old[key]) for key in ("old_go", "peer", "request", "launch"))
    start = load(diagnosis["references"]["owned_awake_request"], ORIGINAL / "owned-awake-request.json")
    awake = load(diagnosis["references"]["owned_awake_terminal"], ORIGINAL / "owned-awake-closed.json")
    waits = stop["actual_waits"]
    observed = root_stop["actual_tools"]
    require(root_stop["status"] == "STOPPED_TYPED_AND_BOUNDED_OWNED_REVIEWED_NO_CONTINUATION_GO"
            and observed["controller"] == {"session": 71076, "start_chunk": "824f25", "completion_chunk": "912468", "exit_code": 1}
            and observed["awake"] == {"session": 67445, "start_chunk": "4fbfd9", "completion_chunk": "29a3a0", "exit_code": 0}
            and observed["stopped_close"] == {"session": 87470, "start_chunk": "88556e", "completion_chunk": "4189ea", "exit_code": 1}
            and root_stop["refs"]["partial_exact_owned"] == old["owned"]
            and waits["controller_os_exit"] == 1 and waits["awake_helper_os_exit"] == 0, "original STOP and actual waits differ")
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["status"] == "READY_FOR_SINGLE_RUN"
            and launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and go["round"] == launch["round"] == ROUND and go["global_round"] == launch["global_round"] == ROUND + 10
            and go["authorization"] == AUTHORIZATION and go["proposal"] == plan["proposal"]
            and go["source_pins"] == plan["source_pins"] and go["new_provider_calls_before_launch"] == 0
            and go["continuation_admission"] == file_ref(fourth.ADMISSION)
            and go["continuation_recurrence_review"] == file_ref(fourth.RECURRENCE)
            and reference(go["peer_path"], go["peer_sha256"]) == old["peer"]
            and peer["status"] == "VERIFIED_METADATA_ONLY"
            and request["schema"] == SCHEMA
            and launch["plan_path"] == request["plan_path"] == go["plan_path"] == old["plan"]["path"]
            and request["plan_sha256"] == launch["plan_sha256"] == go["plan_sha256"] == old["plan"]["sha256"]
            and stop["launch_go_sha256"] == launch["launch_go_sha256"] == old["old_go"]["sha256"]
            and launch["request_sha256"] == start["controller_request_sha256"] == old["request"]["sha256"]
            and launch["controller_exec_session"] == waits["controller_exec_session"] == observed["controller"]["session"]
            and launch["owned_awake_exec_session"] == waits["awake_exec_session"] == observed["awake"]["session"]
            and launch["controller_pid"] == request["os_pid"] == start["controller_pid"] == 87109
            and launch["owned_awake"] == start and all(awake[key] == value for key, value in start.items())
            and start["argv"] == ["/usr/bin/caffeinate", "-i", "-w", "87109"]
            and awake["caffeinate_os_exit"] == stop["caffeinate_os_exit"] == 0,
            "original GO, launch, request and awake lineage differ")
    archive = verify_round_archive(old["plan"]["path"], plan, live=True)
    helpers = go["operational_helper_sha256"]
    commitments = go["source_archive_pre_dispatch_commitments"]
    require(len(archive) == len(commitments) == ORIGINAL_SOURCE_COUNT + 1 and len(helpers) == 724
            and all(ref in commitments and helpers.get(ref["path"]) == ref["sha256"] for ref in archive),
            "original GO lost its 20-source archive")
    for path, pin in helpers.items():
        _verify(reference(path, pin))
    return {"controller": request["os_pid"], "awake_helper": start["helper_pid"], "caffeinate": start["caffeinate_pid"]}


def _require_no_forbidden_suffix_paths():
    require(all(_directory_unstarted(ORIGINAL / "cells" / cell) for cell in SUFFIX_ORDER)
            and _directory_unstarted(SUFFIX / "cells" / HOLE), "an original physical slot was reentered")
    folder = absolute(SUFFIX / "cells")
    if not _directory_unstarted(folder):
        require(folder.is_dir() and folder.resolve(strict=True) == folder, "suffix cells directory is not ordinary")
        names = {path.name for path in folder.iterdir()}
        require(names == set(SUFFIX_ORDER[:len(names)]), "suffix registration is not an exact original prefix")


def protected_original():
    """Recover the immutable, unscored first condition and its actual two role terminals."""
    old = ORIGINAL_INPUTS
    engine, plan, closed, stop, diagnosis, guard, guard_stop, old_freeze = (
        load(old[key]) for key in ("engineering", "plan", "closed", "stop", "diagnosis", "guard", "guard_audit", "old_freeze"))
    scope, scope_read = load(old["scope"]), load(old["scope_root_read"])
    require(engine["schema"] == "personal-memory/prompt-rsi-r50-continuation-engineering-decision/v1"
            and engine["status"] == "ENGINEERING_ONLY_NO_NATIVE_GO" and engine["issuer"] == "/root"
            and engine["standing_authority"] == AUTHORIZATION and engine["new_test_path"] == str(UNIT_SOURCE)
            and set(engine["new_source_paths"]) == set(map(str, SOURCE_PATHS))
            and engine["old_started_locked_forever"] == [HOLE] and engine["only_possible_suffix"] == list(SUFFIX_ORDER)
            and engine["permanent_unscored_cell"] == HOLE and engine["unscored_T"] is engine["unscored_R"] is None
            and engine["ordinary_future_round_execution_authorized_by_this_decision"] is False,
            "engineering decision does not cover these exact additions and three untouched slots")
    for ref in engine["inputs"].values():
        _verify(ref)
    require(scope["issuer"] == "/root/fresh_applicability_review"
            and scope["status"] == "VERIFIED_STOPPED_PREFIX_AND_REGISTERED_PARTIAL_SCOPE_HOLD_FOR_NEW_EXACT_ADMINISTRATIVE_ADMISSION"
            and scope["previously_scored_prefix"] == []
            and scope["bounded_known_owned_evidence"]["actual_partial_exact_owned"] == old["owned"]
            and scope["remaining_original_unstarted_suffix"]["only_possible_new_epoch_cell_order"] == list(SUFFIX_ORDER)
            and scope["remaining_original_unstarted_suffix"]["native_dispatch_authorized"] is False
            and scope_read["issuer"] == "/root"
            and scope_read["status"] == "ENGINEERING_SCOPE_REVIEWED_NO_ADMISSION_OR_NATIVE_GO"
            and scope_read["independent_scope"] == old["scope"] and scope_read["engineering_decision"] == old["engineering"]
            and scope_read["actual_partial_final"] == old["partial"] and scope_read["Root_partial_science_readback"] == old["partial_root_read"]
            and scope_read["original_outer_flags_unchanged"] == OUTER_FLAGS and scope_read["native_dispatch_authorized"] is False,
            "independent scope and separate Root readback are required")
    require(plan["schema"] == closed["schema"] == SCHEMA and plan["authorization"] == AUTHORIZATION
            and plan["source_pins"] == old_freeze["paid_sources"] and len(plan["source_pins"]) == ORIGINAL_SOURCE_COUNT
            and plan["model"] == MODEL and (plan["solver_seconds"], plan["review_reserve_seconds"],
                                              plan["evaluation_seconds"]) == (900, 240, 180)
            and plan["capture_new_cards"] is False and plan["regression"] == "observation_only"
            and plan["credit_stop"] == "global_on_confirmed_credit_exhaustion"
            and closed["status"] == stop["controller_status"] == "stopped_execution_exception"
            and closed["error_type"] == stop["error_type"] == "LearningProductionSourceError"
            and closed["active_or_partial_cell"] == stop["active_or_partial_cell"] == HOLE
            and closed["plan_sha256"] == old["plan"]["sha256"] and closed["cells"] == stop["registered_cell_prefix"] == []
            and closed["decision"]["targets"] == dict.fromkeys(ORDER) and closed["decision"]["all_four_T_known"] is False
            and closed["decision"]["protocol_adoption"] == "inconclusive"
            and stop["closed_sha256"] == old["closed"]["sha256"] and stop["request_sha256"] == old["request"]["sha256"]
            and stop["score_claim_made"] is False and stop["credit"] == {"state": "not_confirmed"}
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False
            and all(stop[key] is value for key, value in OUTER_FLAGS.items()), "original STOP or frozen treatment differs")
    observed, status = first.guard_diagnostic(ORIGINAL / "source-guard-stop.json", error_type=closed["error_type"],
                                             controller_status=closed["status"], identity=first.cell_identity(plan, plan["cells"][0]),
                                             guard_pin=old_freeze["auxiliary_sources"][str(GUARD_SOURCE)])
    require(observed == old["guard"] and status == "classified_original_guard_stop"
            and guard["phase"] == "candidate_initial_hash_after_roles"
            and guard["reason"] == "LINK_OR_SPECIAL_ENTRY" and guard["guard_substage"] == "entry_type_check"
            and guard["entry_identity"] is guard["source_root_identity_sha256"] is None
            and guard_stop["controller_closed"] == old["closed"] and guard_stop["stopped_round_audit"] == old["stop"]
            and guard_stop["source_guard_diagnostic"] == old["guard"]
            and guard_stop["separate_reauthorization_required"] is True and guard_stop["automatic_retry_or_admission"] is False,
            "the typed protected refusal did not identify its triggering entry or grant any retry")
    top = _verify_historical_launch(plan, old, stop, diagnosis, load(old["root_stop"]))
    validate_partial_owned(load(old["owned"]), stop["registered_prefix_observations"], diagnosis, top)
    verify_original_previews(plan, scope)
    _require_no_forbidden_suffix_paths()
    require(load(diagnosis["references"]["active_cell_request"], PARTIAL / "request.json") == expected_cell_request(plan["cells"][0])
            and all(_directory_unstarted(PARTIAL / name) for name in ("evaluation", "result.json", "independent-audit.json"))
            and all(_directory_unstarted(ORIGINAL / name) for name in ("controller-closure.json", "independent-owned-closure.json")),
            "the original partial acquired a forbidden score or ordinary closure")
    hole = {"cell_id": HOLE, "protocol": "incumbent", "arm": "none", "status": UNSCORED,
            "target": None, "regression": None, "formal_attempts": 0, "credit_stop": False,
            "roles": _partial_roles(plan, diagnosis), "owned_absence_verified": False,
            "partial_owned_scope": old["owned"], "cause": "unknown",
            "native_numeric_pid_independently_available": False}
    return plan, [hole]


def expected_suffix_plan(plan):
    return {**isolated(second.expected_suffix_plan, ROUND=ROUND, SUFFIX_SCHEMA=SUFFIX_SCHEMA,
                       ORIGINAL_INPUTS=ORIGINAL_INPUTS, SUFFIX_ORDER=SUFFIX_ORDER, suffix_cells=suffix_cells)(plan),
            "full_previews": verify_original_previews(plan)}


def expected_freeze(plan):
    previous = load(ORIGINAL_INPUTS["old_freeze"])
    old_sources = plan["source_pins"]
    fresh = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    require(old_sources == previous["paid_sources"] and len(old_sources) == ORIGINAL_SOURCE_COUNT
            and not (fresh.keys() & old_sources.keys()) and len(previous["auxiliary_sources"]) == 13,
            "only the original 20 paid and 13 auxiliary sources can be extended")
    paid = {**old_sources, **fresh}
    require(len(paid) == len({Path(path).name for path in paid}) == SOURCE_COUNT, "new archive roster differs")
    return {"schema": SCHEMAS["source-freeze"], "original_plan": ORIGINAL_INPUTS["plan"],
            "prior_freeze": ORIGINAL_INPUTS["old_freeze"], "paid_sources": paid,
            "auxiliary_sources": previous["auxiliary_sources"],
            "source_archive": {path: reference(EPOCH / "source-archive-001" / Path(path).name, pin)
                               for path, pin in paid.items()}}


def verify_freeze(ref, plan):
    freeze = load(ref, FREEZE)
    require(freeze == expected_freeze(plan), "the exact E5 22-source freeze differs")
    for table in (freeze["paid_sources"], freeze["auxiliary_sources"]):
        for path, pin in table.items():
            _verify(reference(path, pin))
    for archived in freeze["source_archive"].values():
        _verify(archived)
    return freeze


def bind_history_prefix(earlier_threads, rows, counts):
    require(len(earlier_threads) == PRIOR_THREADS and first._cell_ids(rows) == (HOLE,)
            and rows[0]["status"] == UNSCORED and rows[0]["target"] is rows[0]["regression"] is None
            and counts["prior_settled_rounds"] == ROUND - 1 and counts["prior_history_threads"] == PRIOR_THREADS
            and counts["prior_physical_starts"] == 196 and counts["prior_campaign_roles"] == 392
            and counts["physical_starts"] == STOPPED_STARTS and counts["campaign_roles"] == 394
            and counts["R50_started"] == 1 and counts["R50_formal_scored"] == 0 and counts["R50_actual_role_terminals"] == 2
            and counts["formal_scored"] == 192 and counts["history_threads"] == STOPPED_THREADS
            and counts["unstarted_current_primary_slots"] == len(SUFFIX_ORDER)
            and counts["unstarted_current_role_upper_bound"] == 2 * len(SUFFIX_ORDER)
            and counts["primary_cap"] == 400 and counts["native_role_cap"] == 800
            and counts["actual_outcomes_not_prefilled"] is True, "pre-suffix physical accounting differs")
    threads = first._with_fresh(earlier_threads, rows)
    require(len(threads) == STOPPED_THREADS, "original first slot requires two fresh actual roles")
    check_capacity(STOPPED_STARTS, len(threads) - HISTORICAL_ROLES, len(SUFFIX_ORDER))
    return threads


def prefix_threads():
    from . import mechanism_campaign_fourth_continuation_reporting as reporting

    original, before = protected_original()
    predecessor = fourth.verified_stitch()
    require(predecessor.closed_ref == ORIGINAL_INPUTS["old_stitch"], "R42 stitch changed")
    reporting.verified_stitched_report(predecessor)
    threads = first._with_fresh(fourth.prefix_threads(), predecessor.closed["cells"][-1:])
    tested = {predecessor.plan["protocols"]["candidate"]["sha256"]}
    for number in range(fourth.ROUND + 1, ROUND):
        directory = CAMPAIGN / "rounds" / f"round-{number:03d}"
        proof = fourth.verify_historical_ordinary(directory, number)
        candidate = proof.plan["protocols"]["candidate"]["sha256"]
        require(proof.plan["previous_completed"] == predecessor.closed_ref
                and proof.plan["previous_external_closure"] == predecessor.closure_ref
                and proof.plan["protocols"]["incumbent"]["sha256"] == predecessor.plan["protocols"]["incumbent"]["sha256"] == second.EMPTY
                and candidate not in tested and proof.closed["decision"]["protocol_adoption"] != "adopt_development_candidate",
                "historical E4 closure or retained protocol differs")
        tested.add(candidate)
        threads = first._with_fresh(threads, proof.closed["cells"])
        predecessor = proof
    independent = load(ORIGINAL_INPUTS["previous_independent_publication"])
    publication = load(independent["actual_outputs"]["publication"])
    refs = {"closed": predecessor.closed_ref, "external_closure": predecessor.closure_ref}
    require(original["previous_completed"] == predecessor.closed_ref
            and original["previous_external_closure"] == predecessor.closure_ref
            and independent["next_round_predecessor"] == publication["next_round_predecessor"] == refs
            and independent["thread_lineage"]["total"] == PRIOR_THREADS
            and publication["aggregate_readback"]["independently_closed_rounds"] == ROUND - 1
            and CANDIDATE not in tested, "original R50 did not bind the independently published R49 predecessor")
    return bind_history_prefix(threads, before, load(ORIGINAL_INPUTS["engineering"])["current_actual_accounting"])


def verify_admission():
    original, before = protected_original()
    ref = file_ref(ADMISSION)
    doc = load(ref, ADMISSION)
    require(doc["schema"] == SCHEMAS["admission"] and doc["issuer"] == "/root"
            and doc["status"] == "ADMIT_ORIGINAL_UNSTARTED_R50_THREE_CELLS_ONLY"
            and doc["authority"] == AUTHORIZATION and doc["old_inputs"] == ORIGINAL_INPUTS
            and doc["suffix_order"] == list(SUFFIX_ORDER) and doc["unscored_original_cell"] == HOLE
            and doc["unscored_status"] == UNSCORED, "a separate Root admission for the exact three untouched slots is required")
    load(AUTHORIZATION)
    verify_partial_science(doc["partial_science"], doc["partial_science_root_readback"])
    require(load(doc["plan"], PLAN) == expected_suffix_plan(original), "admission changed the three frozen slots")
    verify_freeze(doc["source_freeze"], original)
    return ref, doc, original, before


def verify_go(pin, admission_ref, admission):
    from .mechanism_campaign_reporting import authorization

    go_ref = reference(GO, pin)
    go = load(go_ref, GO)
    green = load(go["green_evidence"], GREEN)
    require(go["schema"] == SCHEMAS["launch-go"] and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["issuer"] == "/root" and go["admission"] == admission_ref and go["plan"] == admission["plan"]
            and go["source_freeze"] == admission["source_freeze"] and go["suffix_order"] == list(SUFFIX_ORDER)
            and green["schema"] == SCHEMAS["prelaunch-green"] and green["status"] == "verified_local_prelaunch_green"
            and green["issuer"] == "/root" and green["plan"] == admission["plan"]
            and green["source_freeze"] == admission["source_freeze"], "one exact E5 execution needs a new Root GO")
    authorization(AUTHORIZATION)
    _verify(green["unit_source"], UNIT_SOURCE)
    freeze = load(admission["source_freeze"], FREEZE)
    require(green["observer_source"] == reference(second.SOURCE_SET, freeze["paid_sources"][str(second.SOURCE_SET)]),
            "the source-guard observer changed")
    static_ref = go["independent_static_review"]
    require(static_ref == green["independent_static_review"], "GO detached from independent source and test review")
    static = load(static_ref, STATIC_REVIEW)
    require(static["schema"] == "personal-memory/prompt-rsi-r50-source-test-independent-static-review/v1"
            and static["status"] == "STATIC_VERIFIED_SOURCE_AND_TESTS_ONLY"
            and static["issuer"] == "/root/fresh_applicability_review"
            and static["native_dispatch_authorized"] is False and static["unit_source"] == green["unit_source"]
            and static["new_source_sha256"] == {str(path): freeze["paid_sources"][str(path)] for path in SOURCE_PATHS},
            "independent static review does not bind the current bridge and test bytes")

    docs = {}
    for key in ("unit_green", "metadata_green", "independent_review"):
        ref = go[key]
        require(ref == green[key] and Path(ref["path"]).is_relative_to(EPOCH), "proof belongs to another epoch")
        doc = load(ref)
        require(doc["schema"] == SCHEMAS[key.replace("_", "-")] and doc["plan"] == admission["plan"]
                and doc["source_freeze"] == admission["source_freeze"], "proof belongs to another plan or source freeze")
        docs[key] = doc
    unit, meta, review = (docs[key] for key in ("unit_green", "metadata_green", "independent_review"))
    validate_unit_green_counts(unit)
    require(unit["status"] == "verified_provider_free_unit_green" and unit["issuer"] == "/root"
            and unit["selection"] == "entire_explicit_test_module" and unit["unit_source"] == green["unit_source"]
            and meta["status"] == "verified_exact_prelaunch_metadata" and meta["issuer"] == "/root"
            and meta["original_plan"] == ORIGINAL_INPUTS["plan"] and meta["previous_threads_checked"] == STOPPED_THREADS
            and meta["cold_and_warm_raw_replay_verified"] is True
            and meta["full_previews"] == load(admission["plan"], PLAN)["full_previews"]
            and meta["paid_source_count"] == meta["archive_count"] == SOURCE_COUNT
            and review["status"] == "verified_independent_dispatch_scope" and review["issuer"] == "/root/fresh_applicability_review"
            and review["admission"] == admission_ref and review["unit_green"] == go["unit_green"]
            and review["metadata_green"] == go["metadata_green"]
            and review["only_original_unstarted_cell_ids"] == list(SUFFIX_ORDER)
            and review["partial_science"] == admission["partial_science"]
            and review["partial_science_root_readback"] == admission["partial_science_root_readback"]
            and all(second._observed_zero_exit(doc) and type(doc["provider_Docker_eval_or_auth_calls"]) is int
                    and doc["provider_Docker_eval_or_auth_calls"] == 0 for doc in (unit, meta)),
            "actual provider-free checks, metadata replay and independent dispatch review are required")
    require(set(unit["actual_output_refs"]) == {"stdout", "stderr", "junit"}, "unit evidence is incomplete")
    for ref in unit["actual_output_refs"].values():
        require(Path(ref["path"]).is_relative_to(EPOCH), "unit output escaped the epoch")
        _verify(ref)
    return go_ref


def suffix_results(closed, admission, *, allow_stopped=False):
    return isolated(second.suffix_results, SUFFIX_SCHEMA=SUFFIX_SCHEMA, SUFFIX_ORDER=SUFFIX_ORDER, SUFFIX=SUFFIX)(
        closed, admission, allow_stopped=allow_stopped)


def verify_owned_waits(*args):
    return isolated(second.verify_owned_waits, ROUND=ROUND)(*args)


def verified_stitch():
    from . import mechanism_fourcell_reporting as display
    from . import prompt_round_close as close

    admission_ref, admission, original, before = verify_admission()
    stitch_ref = file_ref(STITCH)
    stitch = load(stitch_ref, STITCH)
    require(stitch["schema"] == SCHEMAS["stitch"] and stitch["status"] == "verified_two_segment_round"
            and stitch["round"] == ROUND and stitch["global_round"] == ROUND + 10 and stitch["admission"] == admission_ref
            and stitch["original_closed"] == ORIGINAL_INPUTS["closed"] and stitch["original_stopped_audit"] == ORIGINAL_INPUTS["stop"]
            and stitch["original_partial_owned"] == ORIGINAL_INPUTS["owned"] and stitch["unscored_original_cell"] == HOLE,
            "R50 stitch does not bind the original unscored segment")
    proof = load(stitch["suffix_closure"], SUFFIX / "controller-closure.json")
    request = load(proof["suffix_request"], SUFFIX / "request.json")
    closed = load(proof["suffix_closed"], SUFFIX / "closed.json")
    sessions = (proof["controller_exec_session"], proof["awake_exec_session"])
    require(proof["schema"] == SCHEMAS["suffix-closure"] and proof["status"] == "verified_closed_suffix"
            and proof["admission"] == admission_ref and proof["plan"] == admission["plan"]
            and all(type(proof[key]) is int and proof[key] == 0 for key in
                    ("controller_os_exit", "awake_helper_os_exit", "caffeinate_os_exit"))
            and all(type(session) is int and session > 0 for session in sessions) and len(set(sessions)) == 2
            and proof["controller_pid"] == request["os_pid"] and proof["owned_absence_verified"] is True
            and request["schema"] == SCHEMA and request["plan_path"] == admission["plan"]["path"]
            and request["plan_sha256"] == admission["plan"]["sha256"]
            and request["launch_go"] == proof["launch_go"] == verify_go(proof["launch_go"]["sha256"], admission_ref, admission)
            and _directory_unstarted(SUFFIX / "credit-stop.json"), "canonical R50 stitch requires an actual clean suffix close")
    absence = load(proof["independent_owned_closure"], SUFFIX / "independent-owned-closure.json")
    launch = load(proof["launch"], SUFFIX / "launch.json")
    awake_start = load(proof["owned_awake_request"], SUFFIX / "owned-awake-request.json")
    awake = load(proof["owned_awake_closed"], SUFFIX / "owned-awake-closed.json")
    verify_owned_waits(absence, proof, request, launch, awake_start, awake)
    after = suffix_results(closed, admission)
    _require_no_forbidden_suffix_paths()
    relative, exact = execution_coordinates(SUFFIX, SUFFIX)
    first._verify_owned_rosters(relative, after, absence, original)
    threads = prefix_threads()
    new = first._threads(after)
    require(threads.isdisjoint(new) and proof["previous_threads_checked"] == len(threads)
            and proof["new_threads_checked"] == len(new)
            and proof["formal_scored_cells"] == sum(row["status"] == "scored" for row in after),
            "suffix scores, fresh threads or earlier history differ")
    path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    archive = verify_round_archive(path, original)
    frozen = proof["frozen_original_inputs"]
    require(frozen["runtime_source"] == frozen["source_archives"] == ORIGINAL_SOURCE_COUNT
            and frozen["source_archive_sha256"] == archive[0]["sha256"],
            "suffix closure does not bind the original 20-source archive")
    for cell, row in zip(suffix_cells(original), after, strict=True):
        protocol = _read(_verify(original["protocols"][cell["protocol"]])).decode("utf-8")
        close._audit_cell(exact, cell, row, path, original, protocol, threads)
    require(len(threads) == proof["previous_threads_checked"] + len(new) and new <= threads,
            "independently audited role inputs do not match the exact fresh threads")
    rows = [*before, *after]
    display._check_closed_decision(closed, [{"cell_id": row["cell_id"], "state": row["status"],
                                           "target": row["target"]} for row in rows])
    require(stitch["decision"] == closed["decision"], "stitch changed the actual formal decision")
    return first.Predecessor(stitch_ref, stitch["suffix_closure"],
                             {"status": "verified_two_segment_round", "cells": rows, "decision": stitch["decision"]}, original)


def history_round(round_dir, number, ordinary, *, anchor=None):
    if number == ROUND:
        require(anchor is None and absolute(round_dir) == absolute(ROUND_DIR),
                "R50 stitch was requested at another coordinate or through an ordinary anchor")
        return verified_stitch()
    return fourth.history_round(round_dir, number, ordinary, anchor=anchor)


def verify_historical_ordinary(round_dir, number, *, anchor=None):
    if number < ROUND:
        return fourth.verify_historical_ordinary(round_dir, number, anchor=anchor)
    require(ROUND < number <= LIMIT, "R50 requires its actual stitch")
    proof = second._metadata_closed(round_dir, number, anchor=anchor)
    closure = load(proof.closure_ref)
    go_path = Path(round_dir) / "launch-go.json"
    go = load(reference(go_path, closure["launch_go_sha256"]), go_path)
    admission_ref = file_ref(ADMISSION)
    admission = load(admission_ref, ADMISSION)
    recurrence = go["continuation_recurrence_review"]
    load(recurrence, RECURRENCE)
    helpers = go["operational_helper_sha256"]
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["round"] == number
            and go["plan_sha256"] == closure["plan_sha256"] and go["source_pins"] == proof.plan["source_pins"]
            and go["continuation_admission"] == admission_ref
            and helpers.get(recurrence["path"]) == recurrence["sha256"]
            and proof.plan["source_pins"] == load(admission["source_freeze"], FREEZE)["paid_sources"]
            and len(proof.plan["source_pins"]) == SOURCE_COUNT, "historical E5 GO and 22-source closure differ")
    archive = verify_round_archive(closure["plan_path"], proof.plan)
    commitments = go["source_archive_pre_dispatch_commitments"]
    require(len(archive) == len(commitments) == SOURCE_COUNT + 1
            and all(ref in commitments and helpers.get(ref["path"]) == ref["sha256"] for ref in archive),
            "historical E5 archive differs from its GO")
    return proof


def native_epoch(campaign, freeze):
    return isolated(second.native_epoch, history_round=history_round,
                    _metadata_closed=verify_historical_ordinary)(campaign, freeze)


def _credit_open(campaign):
    fourth._credit_open(campaign)
    for number in range(fourth.ROUND + 1, ROUND + 1):
        campaign._credit_open(absolute(CAMPAIGN / "rounds" / f"round-{number:03d}" / "execution-001"))
    campaign._credit_open(absolute(SUFFIX))


def _verify_lease(admission, go, plan, freeze):
    second._verify_role_lease(admission, go, plan, freeze)
    _require_no_forbidden_suffix_paths()


def run_suffix(plan_pin, go_pin):
    require(_directory_unstarted(SUFFIX), "registered suffix cannot be resumed")
    admission_ref, admission, original, before = verify_admission()
    require(admission["plan"]["sha256"] == plan_pin, "wrong suffix plan pin")
    go_ref = verify_go(go_pin, admission_ref, admission)
    freeze = verify_freeze(admission["source_freeze"], original)
    independent_history = prefix_threads()
    second._verify_future_empty(ROUND)
    check_capacity(STOPPED_STARTS, len(independent_history) - HISTORICAL_ROLES, len(SUFFIX_ORDER))
    campaign = first._native()
    prior = campaign.prior

    def under_lease():
        _verify_lease(admission_ref, go_ref, admission["plan"], admission["source_freeze"])
        _verify(ORIGINAL_INPUTS["plan"])
        _verify(ORIGINAL_INPUTS["partial"])
        _verify(ORIGINAL_INPUTS["partial_root_read"])
        _verify(original["environment"])
        _verify(original["environment_origin"])
        verify_freeze(admission["source_freeze"], original)
        verify_original_previews(original)
        second._verify_future_empty(ROUND)

    with ExitStack() as stack:
        for lock in (prior.base.GUARD, prior.base.GUARD / "campaign"):
            stack.enter_context(prior._lock(lock))
        require(_directory_unstarted(SUFFIX), "registered suffix cannot be resumed")
        require(verify_admission()[0] == admission_ref and verify_go(go_pin, admission_ref, admission) == go_ref,
                "the exact Root admission or GO changed before registration")
        under_lease()
        _credit_open(campaign)
        # Original validation must read the 20-source plan in its own epoch.
        history, validate_original, _ = fourth.native_epoch(campaign, load(ORIGINAL_INPUTS["old_freeze"]))
        frozen, proposal, spec, question = validate_original(original)
        _, earlier = history(proposal)
        threads = first._with_fresh(earlier, before)
        require(threads == independent_history, "native and independent history disagree")
        root = prior.repo_pair._new_output(absolute(SUFFIX))
        write_new(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_pin, "plan_path": str(PLAN),
                                          "launch_go": go_ref, "os_pid": os.getpid(),
                                          "started_at_utc": prior.base._now()})
        (root / "cells").mkdir()
        rows, status, error, active = [], "completed", None, None

        def check_dispatch_capacity():
            check_capacity(STOPPED_STARTS + len(rows), len(threads) - HISTORICAL_ROLES, len(SUFFIX_ORDER) - len(rows))

        def under_role_lease():
            under_lease()
            check_dispatch_capacity()
            require(active is not None and active["cell_id"] == SUFFIX_ORDER[len(rows)]
                    and not _directory_unstarted(SUFFIX / "cells" / active["cell_id"]),
                    "native role is outside the current original slot")
            path = SUFFIX / "cells" / active["cell_id"] / "xarray" / active["arm"] / "request.json"
            require(load(file_ref(path), path) == expected_cell_request(active),
                    "native role request differs from the original condition")

        arm = isolated(second._scoped_arm, _credit_open=_credit_open)(campaign, freeze, under_role_lease)
        try:
            for cell in suffix_cells(original):
                under_lease()
                _credit_open(campaign)
                check_dispatch_capacity()
                for completed in rows:
                    first._verify_scored_binding(SUFFIX, completed)
                require(_directory_unstarted(SUFFIX / "cells" / cell["cell_id"]), "suffix cell is already registered")
                active = cell
                prior.base._progress(root, phase="cell_starting", cell_id=cell["cell_id"], protocol=cell["protocol"],
                                     arm=cell["arm"], completed_cells=len(rows))
                row = arm(original, frozen, proposal, spec, question, cell, root, threads)
                require(third._cell_identity(row) == third._cell_identity(cell), "native result changed an original condition")
                rows.append(row)
                active = None
                prior.base._progress(root, phase="cell_closed", cell_id=row["cell_id"], target=row["target"],
                                     regression=row["regression"], status=row["status"], completed_cells=len(rows))
                if row["credit_stop"]:
                    raise prior.base.NativeStop("stopped_credit_exhausted")
                _credit_open(campaign)
                require(_settled_row(row), "an unqualified result stops the suffix")
        except prior.base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = ("stopped_credit_exhausted" if not _directory_unstarted(SUFFIX / "credit-stop.json")
                      else "stopped_execution_exception")
            error = type(exc).__name__
        finally:
            for process in tuple(prior.base._ACTIVE_PROCESSES):
                prior.base._kill_owned(process)
        diagnostic, diagnostic_status = first.guard_diagnostic(
            root / "source-guard-stop.json", error_type=error, controller_status=status,
            identity=first.cell_identity(original, active) if active else None,
            guard_pin=freeze["auxiliary_sources"][str(GUARD_SOURCE)])
        decision = protected_decision([*before, *rows], prior.decide)
        write_new(root / "closed.json", {"schema": SUFFIX_SCHEMA, "plan_sha256": plan_pin, "status": status,
                  "active_or_partial_cell": active["cell_id"] if active else None, "error_type": error, "cells": rows,
                  "decision": decision, "source_guard_diagnostic": diagnostic, "source_guard_diagnostic_status": diagnostic_status,
                  "new_cards_written": 0, "production_promoted": False, "controller_os_wait": "external_observer_required"})
        prior.base._progress(root, phase="controller_closed", status=status, completed_cells=len(rows),
                             error_type=error, decision=decision)
    return int(status != "completed")


def hold_suffix_awake(pid, request_pin):
    return isolated(first.hold_suffix_awake, SUFFIX=SUFFIX, PLAN=PLAN, verify_admission=verify_admission,
                    verify_go=verify_go)(pid, request_pin)


def _next_number(number):
    require(type(number) is int and ROUND < number <= LIMIT, "ordinary E5 rounds are scoped to 51–100")
    return number


def verify_science_release(refs, predecessor, suffix_display):
    require(set(refs) == RELEASE_PATHS.keys(), "ordinary restart needs all four sealed science documents")
    docs = {key: load(refs[key], path) for key, path in RELEASE_PATHS.items()}
    full, publication, peer, memory = (docs[key] for key in ("full", "publication", "independent", "memory"))
    require(all(doc["round"] == ROUND and doc["global_round"] == ROUND + 10
                and doc["verification_kind"] == "two_segment" for doc in docs.values())
            and full["schema"] == "personal-memory/prompt-rsi-two-segment-full-public-assessment/v1"
            and full["status"] == "VERIFIED_SEALED_TWO_SEGMENT_PUBLIC_EVIDENCE"
            and publication["schema"] == "personal-memory/prompt-extended-publication-readback/v1"
            and peer["schema"] == "personal-memory/prompt-extended-publication-independent-readback/v1"
            and publication["status"] == peer["status"] == "VERIFIED_SEALED_ROUND_DISPLAY"
            and memory["schema"] == "personal-memory/extended-prompt-experiment-memory/v1"
            and memory["status"] == "independently_closed" and memory["campaign_goal_completed"] is False,
            "wrong closed R50 scientific release contract")
    next_round = {"closed": predecessor.closed_ref, "external_closure": predecessor.closure_ref}
    closure = load(predecessor.closure_ref, SUFFIX / "controller-closure.json")
    require(full["experiment_memory"] == publication["experiment_memory"] == refs["memory"]
            and publication["full_public_assessment"] == refs["full"]
            and peer["actual_outputs"] == {key: refs[key] for key in ("full", "publication", "memory")}
            and peer["next_round_predecessor"] == publication["next_round_predecessor"] == next_round
            and memory["controller_closed"] == closure["suffix_closed"] and memory["logical_round_stitch"] == predecessor.closed_ref
            and memory["independent_external_closure"] == predecessor.closure_ref and memory["sealed_report_receipt"] == suffix_display,
            "science release is detached from sealed physical evidence")
    actual = predecessor.closed["cells"]
    shown = full["formal"]["cells"]
    require(memory["cells"] == shown and first._cell_ids(shown) == ORDER
            and all(view["T"] is row["target"] and view["R"] is row["regression"] and view["state"] == row["status"]
                    for view, row in zip(shown, actual, strict=True))
            and full["formal"]["decision"] == memory["decision"] == predecessor.closed["decision"]
            and publication["protocol_adoption"] == "inconclusive" and publication["rule_T_benefit"] is None
            and publication["R_observation_only"] is True, "science release changed formal scores or adoption")
    candidate_memory, candidate_none = (actual[index]["target"] for index in (1, 2))
    exclusive = candidate_memory and not candidate_none if type(candidate_memory) is type(candidate_none) is bool else None
    require(publication["candidate_fixed_rule_card_exclusive_T_gain"] is exclusive,
            "scientific release changed the candidate-only contrast")
    for axis, field in (("T", "target"), ("R", "regression")):
        values = [row[field] for row in actual]
        counts = {"pass": sum(value is True for value in values), "fail": sum(value is False for value in values),
                  "unknown": sum(value is None for value in values)}
        require(publication[axis] == full["formal"][axis] == memory[f"formal_{axis}"] == counts,
                "science release changed a pass/fail/unknown denominator")
    return docs


def verify_recurrence_review(ref):
    from .mechanism_campaign_fifth_continuation_reporting import verified_stitched_report

    doc = load(ref, RECURRENCE)
    proof = verified_stitch()
    require(doc["schema"] == "personal-memory/prompt-rsi-r50-recurrence-review/v1"
            and doc["issuer"] == "/root" and doc["status"] == "APPROVED_ORDINARY_PREPARATION_WITH_SEPARATE_ROUND_GO"
            and doc["authority"] == AUTHORIZATION and doc["stitch"] == proof.closed_ref
            and doc["suffix_closure"] == proof.closure_ref and doc["suffix_display"] == verified_stitched_report(proof)
            and doc["original_guard_unchanged"] is True and doc["no_prior_cell_retry"] is True
            and doc["all_closed_science_reviewed"] is True and doc["original_guard_cause"] == "unknown"
            and doc["permanent_unknown_cells"] == PERMANENT_HOLES,
            "ordinary rounds require separate Root recurrence review after completed R50 publication")
    verify_science_release(doc["science_release"], proof, doc["suffix_display"])
    return doc


def prepare_round(proposal, output, recurrence_pin):
    from .mechanism_campaign_fifth_continuation_reporting import inspect_proposal

    verify_recurrence_review(reference(RECURRENCE, recurrence_pin))
    _, admission, original, _ = verify_admission()
    campaign = first._native()
    _credit_open(campaign)
    _next_number(campaign._read_proposal(file_ref(proposal))["round"])
    _, _, prepare = native_epoch(campaign, verify_freeze(admission["source_freeze"], original))
    plan = prepare(absolute(AUTHORIZATION["path"]), AUTHORIZATION["sha256"], proposal, output)
    inspect_proposal(absolute(output).parent, plan)
    return plan


def archive_round_sources(plan_path, pin, recurrence_pin):
    from .mechanism_campaign_fifth_continuation_reporting import inspect_proposal

    verify_recurrence_review(reference(RECURRENCE, recurrence_pin))
    return isolated(third._archive_round_sources, _next_number=_next_number, verify_admission=verify_admission,
                    verify_freeze=verify_freeze)(plan_path, pin, inspect_proposal)


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_fifth_continuation_reporting import preflight_round_go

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
    check_capacity(4 * (number - 1), len(threads) - HISTORICAL_ROLES, len(ORDER))
    ordinary_go = reference(CAMPAIGN / "rounds" / f"round-{number:03d}/launch-go.json", go_pin)
    go = load(ordinary_go)

    def under_lease():
        _verify_lease(admission_ref, ordinary_go, plan_ref, admission["source_freeze"])
        _verify(go["continuation_recurrence_review"], RECURRENCE)
        verify_freeze(admission["source_freeze"], original)
        second._verify_future_empty(number)

    def validate_under_lane(candidate):
        require(candidate == plan, "ordinary registered plan differs")
        under_lease()
        _credit_open(campaign)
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
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare-suffix-metadata")
    run = sub.add_parser("run-suffix")
    run.add_argument("--plan-sha256", required=True)
    run.add_argument("--launch-go-sha256", required=True)
    awake = sub.add_parser("hold-suffix-awake")
    awake.add_argument("--controller-pid", type=int, required=True)
    awake.add_argument("--request-sha256", required=True)
    prep = sub.add_parser("prepare-round")
    prep.add_argument("--proposal", type=Path, required=True)
    prep.add_argument("--output", type=Path, required=True)
    prep.add_argument("--recurrence-sha256", required=True)
    archive = sub.add_parser("archive-round-sources")
    archive.add_argument("--plan", type=Path, required=True)
    archive.add_argument("--plan-sha256", required=True)
    archive.add_argument("--recurrence-sha256", required=True)
    ordinary = sub.add_parser("run-round")
    ordinary.add_argument("--plan", type=Path, required=True)
    ordinary.add_argument("--plan-sha256", required=True)
    ordinary.add_argument("--output", type=Path, required=True)
    ordinary.add_argument("--launch-go-sha256", required=True)
    args = parser.parse_args(argv)
    if args.action == "run-suffix":
        return run_suffix(args.plan_sha256, args.launch_go_sha256)
    if args.action == "hold-suffix-awake":
        return hold_suffix_awake(args.controller_pid, args.request_sha256)
    if args.action == "run-round":
        return run_round(args.plan, args.plan_sha256, args.output, args.launch_go_sha256)
    if args.action == "prepare-suffix-metadata":
        result = materialize_suffix_metadata()
    elif args.action == "prepare-round":
        result = prepare_round(args.proposal, args.output, args.recurrence_sha256)
    else:
        result = archive_round_sources(args.plan, args.plan_sha256, args.recurrence_sha256)
    import json
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
