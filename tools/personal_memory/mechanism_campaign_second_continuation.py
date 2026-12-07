"""Protect the stopped round 23 and dispatch only its original unstarted suffix."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

from . import mechanism_campaign_continuation as first
from .mechanism_campaign_continuation import (
    AUTHORIZATION, CAMPAIGN, GUARD_SOURCE, LIMIT, ROOT, ROLES, SCHEMA, UNSCORED,
    absolute, file_ref, isolated, load, reference, require, write_new,
)
from .mechanism_campaign_continuation import _absent, _directory_unstarted, _read, _verify

ROUND = 23
ROUND_DIR = CAMPAIGN / "rounds/round-023"
ORIGINAL = ROUND_DIR / "execution-001"
PARTIAL = ORIGINAL / "cells/incumbent_none/xarray/none"
EPOCH = CAMPAIGN / "continuation-002"
SUFFIX = EPOCH / "execution-001"
PLAN = EPOCH / "prepare-001/plan.json"
FREEZE = EPOCH / "source-freeze-001.json"
ADMISSION = EPOCH / "admission-001.json"
GO = EPOCH / "launch-go.json"
GREEN = EPOCH / "prelaunch-green-001.json"
STITCH = EPOCH / "stitch-001.json"
ORDER = first.ORDER
SUFFIX_ORDER = ORDER[1:]
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "mechanism_campaign_second_continuation.py",
    "mechanism_campaign_second_continuation_reporting.py",
))
SCHEMAS = {name: f"personal-memory/prompt-rsi-r23-{name}/v1" for name in (
    "protected-suffix", "source-freeze", "admission", "launch-go", "prelaunch-green",
    "unit-green", "metadata-green", "independent-review", "suffix-closure", "stitch", "suffix-display",
)}
SUFFIX_SCHEMA = SCHEMAS["protected-suffix"]
SOURCE_SET = Path("tools/personal_memory/source_guard_diagnostics.py")
UNIT_SOURCE = Path("tests/unit/test_mechanism_campaign_second_continuation.py")
EMPTY = sha256(b"").hexdigest()

ORIGINAL_INPUTS = {
    "engineering": reference(EPOCH / "engineering-decision-001.json", "63290c460c6c6b6f8478a76dccfc3138d713d552c245a8feb74e14a4af904126"),
    "old_admission": reference(first.ADMISSION, "525c7f10616918687755724455a228817db62445f1470f9b3ba70d7cd4ce89ed"),
    "old_freeze": reference(first.EPOCH / "source-freeze-002.json", "5b1e53dbb9e32377b2f675b9d7f02553ae931ec01fd27fe91f3cd951cb56a123"),
    "old_stitch": reference(first.STITCH, "d5e979914cd05477709e0f276880d57af2a917626718db9517e94058ba7856fc"),
    "old_display": reference(first.EPOCH / "reporting-001/receipt.json", "3aabf9b6a31f9ce0168e68e2c154c34ab88bc152c323a47e2d5cfe2f465476dd"),
    "plan": reference(ROUND_DIR / "prepare-001/plan.json", "bdf01200d3aa6eb3eb335e2d1ee8fc9ff4da1dfd6f06b98d19b2aae2cfe7a0a8"),
    "request": reference(ORIGINAL / "request.json", "c0d625b20e0ca76bae4148f86f36691285417fbfb0c7bde11fd4f12e4b96671b"),
    "closed": reference(ORIGINAL / "closed.json", "b48464d8849debe5fbf0b1ebaacf18d0c0203f80871dc8d44d04d5697d81c716"),
    "stop": reference(ORIGINAL / "stopped-round-audit.json", "362895e267bb54bd2c29c3c186612244c891961b8cfc021610b0ff1b3240b5a9"),
    "guard": reference(ORIGINAL / "source-guard-stop.json", "fb8115ba4f14ad6093ccd58f55321dfe862b81b7b90ed00816d078ff8fa6bd96"),
    "guard_audit": reference(ORIGINAL / "source-guard-stopped-audit.json", "cfba1e03a2195956e422fdc0632a8f7e2f3877fc3ad27ddf43cea51eafa1e4c2"),
    "guard_review": reference(ROUND_DIR / "source-guard-stop-independent-static-review-001.json", "7cfa53e254f9cd6c0510d0ec3c6151dfac5405025f58c1f70ba4ef26f89e8786"),
    "owned": reference(ROUND_DIR / "partial-independent-owned-closure-001.json", "f7ae5c5e1b4803b76b9e779245317261ba85c354fb6f5f67c7a51c786bc8be06"),
    "partial": reference(ROUND_DIR / "partial-incumbent-none-public-assessment-001.json", "0b29765552d0f07953ac50fee4ca4323bae7dd7ede8fb7060d2ec18332b1275b"),
    "scope_review": reference(ROUND_DIR / "partial-independent-authorization-review-001.json", "6c20e394b72142a36907e109bc008a5f1d6af9ae1b70f18d01e1714f88b1b6a2"),
    "old_go": reference(ROUND_DIR / "launch-go.json", "894c4ccde51b80432753d545d437b4d22fe5be54701cd9202742a736146f03c9"),
    "old_launch": reference(ORIGINAL / "launch.json", "ea81b9ddb5b1ed9dd9aab2217a5c4f75b95b8420bd6db43df1498726f102bd4a"),
    "old_awake": reference(ORIGINAL / "owned-awake-request.json", "5000a410bc205e4b91730af5ebcdff9ae48ed9b1d5671bfb8cd2bc2e8594a0ef"),
    "old_awake_closed": reference(ORIGINAL / "owned-awake-closed.json", "ae18b78f6d7c3605731d24003181a5110122a58047584d1e2080d93a2f72eb01"),
    "first_request": reference(PARTIAL / "request.json", "6c0cd8e424d017186eaa08953e30eb6a04ca50fd8b3f701cab2f7935c798c1a1"),
}


def suffix_cells(original_plan):
    cells = original_plan["cells"]
    require(original_plan["round_number"] == ROUND and tuple(
        (cell["cell_id"], cell["protocol"], cell["arm"]) for cell in cells
    ) == (("incumbent_none", "incumbent", "none"), ("candidate_memory", "candidate", "memory"),
          ("candidate_none", "candidate", "none"), ("incumbent_memory", "incumbent", "memory")),
        "only the exact original four-cell order at round 23 is supported")
    return cells[1:]


def expected_cell_request(cell):
    arm, case = cell["arm"], cell["case"]
    return {"arm": arm, "case_id": case["case_id"], "base_tree_sha256": case["base_tree_sha256"],
            "exposure": case["exposure"][arm], "policy_sha256": cell["native_plan"]["policy_sha256s"][arm]}


def verify_round_archive(plan_path, plan, *, live=False):
    folder = absolute(plan_path).parent
    index = file_ref(folder / "source-archive.json")
    rows = json.loads(_read(_verify(index)))
    sources = plan["source_pins"]
    require(type(rows) is list and len(rows) == len(sources)
            and {row["source"] for row in rows} == set(sources)
            and len({Path(name).name for name in sources}) == len(sources),
            "source archive does not match its own historical plan")
    refs = [index]
    for row in rows:
        source = Path(row["source"])
        require(row["sha256"] == sources[row["source"]], "wrong archive source digest")
        ref = {"path": row["archive"], "sha256": row["sha256"]}
        _verify(ref, folder / "source-archive" / source.name)
        if live:
            _verify(reference(source, row["sha256"]))
        refs.append(ref)
    return refs


def _old_launch(data):
    launch, go, awake, end = (data[key] for key in ("old_launch", "old_go", "old_awake", "old_awake_closed"))
    waits = data["stop"]["actual_waits"]
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["authorization"] == AUTHORIZATION and go["source_pins"] == data["plan"]["source_pins"]
            and go["proposal"] == data["plan"]["proposal"] and go["new_provider_calls_before_launch"] == 0
            and go["round"] == launch["round"] == ROUND and go["global_round"] == launch["global_round"] == ROUND + 10
            and launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and go["plan_path"] == launch["plan_path"] == ORIGINAL_INPUTS["plan"]["path"]
            and go["plan_sha256"] == launch["plan_sha256"] == awake["controller_plan_sha256"] == ORIGINAL_INPUTS["plan"]["sha256"]
            and launch["launch_go_sha256"] == data["stop"]["launch_go_sha256"] == ORIGINAL_INPUTS["old_go"]["sha256"]
            and launch["request_sha256"] == awake["controller_request_sha256"] == ORIGINAL_INPUTS["request"]["sha256"]
            and launch["controller_exec_session"] == waits["controller_exec_session"] == 47952
            and launch["owned_awake_exec_session"] == waits["awake_exec_session"] == 76993
            and launch["controller_pid"] == awake["controller_pid"] == data["request"]["os_pid"] == 41734
            and launch["owned_awake"] == awake and all(end[key] == value for key, value in awake.items())
            and end["caffeinate_os_exit"] == 0 and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", "41734"],
            "protected stopped launch and actual wait commitments differ")
    return {"controller": awake["controller_pid"], "awake_helper": awake["helper_pid"],
            "caffeinate": awake["caffeinate_pid"]}


def _partial_roles(plan, cell, partial, owned):
    from . import prompt_round_close as close

    require(set(partial["role_evidence"]) == set(ROLES), "original partial roles differ")
    protocol = _read(_verify(plan["protocols"][cell["protocol"]])).decode("utf-8")
    roles, checker_ids = {}, []
    for role in ROLES:
        recorded = partial["role_evidence"][role]
        terminal_ref = recorded["terminal"]
        terminal = load(terminal_ref, PARTIAL / f"{role}.json")
        arm = cell["case"]["exposure"]["none"][role]
        close._prompt(cell, role, protocol, arm, absolute(ORIGINAL_INPUTS["plan"]["path"]))
        require(terminal["provider"] == "codex" and terminal["role"] == role
                and all(terminal[key] == value for key, value in plan["model"].items())
                and terminal["completed"] is terminal["stdin_submitted"] is terminal["jsonl_complete"]
                is terminal["owned_process_group_absent"] is True
                and terminal["exit_code"] == 0 and terminal["stop_cause"] is None
                and terminal["credit_observation"] == "not_observed"
                and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == 0
                and terminal["stdin_sha256"] == arm["stdin_sha256"]
                and arm["bytes"] == 0 and not arm["card_sha256s"] and not arm["card_source_ids"]
                and terminal["memory_sha256"] == arm["sha256"] == EMPTY
                and terminal["thread_sha256s"] == [recorded["thread_sha256"]],
                "original partial native delivery differs from its exact empty-card input")
        validation_path = PARTIAL / f"validation/{role}-validation.json"
        _verify(reference(validation_path, terminal["validation_receipt_sha256"]), validation_path)
        manifest_ref = recorded["registered_validation"]["manifest"]
        manifest = PARTIAL / f"verification/{role}/manifest.json"
        _verify(manifest_ref, manifest)
        checker_ids.extend((item[0], item[1], item[3], item[4])
                           for item in first._checker_ids(PARTIAL, role, manifest_ref["sha256"], plan))
        roles[role] = {"stdin_submitted": True, "thread_sha256s": terminal["thread_sha256s"],
                       "packet": {"memory_ids": [], "content_sha256": EMPTY},
                       "receipt_sha256": terminal_ref["sha256"], "original_card_sent": False}
    queries = owned["checker_exact_queries"]
    actual = [(q["role"], q["run"], q["pid"]["identity"], q["pgid"]["identity"]) for q in queries]
    require(len(actual) == 5 and first._exact_roster(checker_ids, actual)
            and all(_absent(q["pid"]) and _absent(q["pgid"]) for q in queries),
            "original five typed checkers lack their exact independent observations")
    return roles


def validate_original_owned(owned, stop, partial, original_top):
    """Validate the bounded registered absence, separately from the old STOP."""
    independent_top = owned["prior_top_three_queries_retained"]
    waits = stop["actual_waits"]
    require(owned["schema"] == "personal-memory/r23-partial-independent-exact-owned-closure/v1"
            and owned["status"] == "VERIFIED_REGISTERED_PARTIAL_SCOPE"
            and owned["round"] == ROUND and owned["T"] is owned["R"] is None
            and owned["registered_partial_scope_verified"] is True and owned["formal_attempts"] == 0
            and owned["resume_or_new_admission_authorized_by_this_record"] is False
            and owned["native_numeric_pid_independent_query_possible"] is False
            and owned["registered_evaluator_resources"] == 0 and owned["permission_denied_is_absence"] is False
            and len(independent_top) == 3 and {q["role"]: q["pid"] for q in independent_top} == original_top
            and independent_top == stop["registered_prefix_observations"]["top_pid_queries"]
            and all(_absent(q) for q in independent_top)
            and owned["actual_root_controller_wait"] == {"session": 47952, "exit": 1, "chunk": "2509ad"}
            and owned["actual_root_awake_wait"] == {"session": 76993, "exit": 0, "chunk": "eac774"}
            and waits["controller_os_exit"] == 1 and waits["awake_helper_os_exit"] == stop["caffeinate_os_exit"] == 0,
            "registered original scope lacks the true stopped waits and keyed cleanup")
    workspace = partial["owned_workspace_exact_query_inputs_only"]
    queries = owned["known_workspace_lstat_queries"]
    require(len(queries) == 2 and {q["path"] for q in queries} == {workspace["repository"], workspace["parent"]}
            and all(q["result"] == "ENOENT" and q["absent"] is True for q in queries),
            "original scoped workspace observations differ")


def verify_original_previews(plan):
    from . import prompt_round_close as close

    original_path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    protocols = {name: _read(_verify(ref)).decode("utf-8") for name, ref in plan["protocols"].items()}
    require(set(protocols) == {"incumbent", "candidate"} and not protocols["incumbent"]
            and len(protocols["candidate"].encode("utf-8")) == 3416, "wrong originally registered protocol")
    bindings = []
    for cell in suffix_cells(plan):
        arm = cell["arm"]
        for role in ROLES:
            exposure = cell["case"]["exposure"][arm][role]
            close._prompt(cell, role, protocols[cell["protocol"]], exposure, original_path)
            bindings.append({"cell_id": cell["cell_id"], "role": role, "preview": cell["role_prompt_refs"][role],
                             "effective_stdin_sha256": exposure["stdin_sha256"], "packet_bytes": exposure["bytes"]})
    require([row["packet_bytes"] for row in bindings] == [3603, 3603, 0, 0, 3603, 3603],
            "wrong selected original role packet sizes")
    return bindings


def protected_original():
    """Read the exact stopped evidence, including the old immutable false cleanup flags."""
    data = {key: load(ref) for key, ref in ORIGINAL_INPUTS.items()}
    engineering, plan, request, closed, stop, owned, partial = (
        data[k] for k in ("engineering", "plan", "request", "closed", "stop", "owned", "partial"))
    expected_protection = {"T": None, "R": None, "cell_id": ORDER[0], "ever_retryable": False,
                           "formal_attempts": 0, "started_native_roles": 2}
    require(engineering["schema"] == "personal-memory/r23-second-continuation-engineering-decision/v1"
            and engineering["status"] == "ROOT_APPROVED_EXACT_R23_CONTINUATION_ENGINEERING_NOT_LAUNCH"
            and engineering["issuer"] == "/root" and engineering["inherited_user_authorization"] == AUTHORIZATION
            and engineering["new_GO_or_native_launch_authorized"] is False
            and engineering["protected_first_cell"] == expected_protection
            and engineering["allowed_unstarted_suffix"] == list(SUFFIX_ORDER)
            and engineering["independent_partial_scope"] == ORIGINAL_INPUTS["owned"]
            and engineering["independent_scope_review"] == ORIGINAL_INPUTS["scope_review"],
            "exact R23 engineering scope differs")
    scope = data["scope_review"]
    require(scope["status"] == "VERIFIED_STOPPED_PARTIAL_SUPPORTS_SAME_SCOPE_NEW_ADMISSION_DESIGN_ONLY"
            and scope["confirmed_unstarted_suffix_in_original_order"] == list(SUFFIX_ORDER),
            "independent design-only scope differs")
    for ref in scope["refs"].values():
        _verify(ref)
    require(data["old_admission"]["source_freeze"] == ORIGINAL_INPUTS["old_freeze"]
            and data["old_freeze"]["paid_sources"] == plan["source_pins"] and len(plan["source_pins"]) == 14
            and data["old_stitch"]["round"] == first.ROUND and data["old_display"]["stitch"] == ORIGINAL_INPUTS["old_stitch"],
            "old R19 stitch or source epoch differs")
    original_top = _old_launch(data)
    require(plan["schema"] == request["schema"] == closed["schema"] == SCHEMA
            and plan["authorization"] == AUTHORIZATION and plan["round_number"] == ROUND
            and request["plan_path"] == ORIGINAL_INPUTS["plan"]["path"]
            and request["plan_sha256"] == closed["plan_sha256"] == ORIGINAL_INPUTS["plan"]["sha256"]
            and plan["capture_new_cards"] is False and plan["regression"] == "observation_only"
            and plan["credit_stop"] == "global_on_confirmed_credit_exhaustion"
            and (plan["solver_seconds"], plan["review_reserve_seconds"], plan["evaluation_seconds"]) == (900, 240, 180)
            and closed["status"] == stop["controller_status"] == "stopped_execution_exception"
            and closed["error_type"] == stop["error_type"] == "LearningProductionSourceError"
            and closed["active_or_partial_cell"] == stop["active_or_partial_cell"] == ORDER[0]
            and closed["cells"] == stop["registered_cell_prefix"] == []
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False
            and stop["closed_sha256"] == ORIGINAL_INPUTS["closed"]["sha256"]
            and stop["request_sha256"] == ORIGINAL_INPUTS["request"]["sha256"]
            and stop["credit"] == {"state": "not_confirmed"}
            and stop["active_or_partial_cleanup_unverified"] is True and stop["verified_registered_absence"] is False
            and owned["old_audit_fields_unchanged"] == {"active_or_partial_cleanup_unverified": True,
                                                        "verified_registered_absence": False}, "original stop differs")
    suffix_cells(plan)
    verify_original_previews(plan)
    archive = verify_round_archive(ORIGINAL_INPUTS["plan"]["path"], plan, live=True)
    go_archive = data["old_go"]["source_archive_pre_dispatch_commitments"]
    require(len(go_archive) == 15 and set(row["path"] for row in go_archive) == set(row["path"] for row in archive)
            and all(ref in go_archive for ref in archive), "original GO archive commitments differ")
    cell = plan["cells"][0]
    require(data["first_request"] == expected_cell_request(cell)
            and all(_directory_unstarted(ORIGINAL / "cells" / name) for name in SUFFIX_ORDER)
            and all(_directory_unstarted(PARTIAL / name) for name in ("evaluation", "result.json", "independent-audit.json")),
            "original no-grading and untouched suffix boundary differs")
    guard = data["guard"]
    observed, status = first.guard_diagnostic(ORIGINAL / "source-guard-stop.json", error_type=closed["error_type"],
                                             controller_status=closed["status"], identity=first.cell_identity(plan, cell),
                                             guard_pin=data["old_freeze"]["auxiliary_sources"][str(GUARD_SOURCE)])
    require(observed == ORIGINAL_INPUTS["guard"] and status == "classified_original_guard_stop"
            and guard["reason"] == "LINK_OR_SPECIAL_ENTRY" and guard["guard_substage"] == "entry_type_check"
            and guard["phase"] == "candidate_initial_hash_after_roles"
            and guard["phase_evidence"] == "verified_exact_code_and_line"
            and guard["entry_identity"] is guard["source_root_identity_sha256"] is None,
            "original failure-class evidence differs")
    validate_original_owned(owned, stop, partial, original_top)
    for path, pin in owned["raw_input_sha256"].items():
        _verify(reference(Path(path), pin))
    for ref in partial["raw_inputs"].values():
        _verify(ref)
    require(partial["formal"]["T"] is partial["formal"]["R"] is None and partial["formal"]["formal_attempts"] == 0,
            "partial public evidence cannot change formal score")
    roles = _partial_roles(plan, cell, partial, owned)
    row = {"cell_id": ORDER[0], "protocol": "incumbent", "arm": "none",
           "status": UNSCORED, "target": None, "regression": None, "credit_stop": False,
           "roles": roles, "owned_absence_verified": False, "recorded_process_group_absent": True,
           "native_numeric_pid_independently_available": False, "cause": "unknown",
           "phase": guard["phase"], "source_guard_reason": guard["reason"], "formal_attempts": 0,
           "partial_owned_scope": ORIGINAL_INPUTS["owned"],
           "evidence_pins": {ref["path"]: ref["sha256"] for ref in partial["raw_inputs"].values()}}
    require(len(first._threads([row])) == 2, "original partial needs two actual distinct role threads")
    return plan, [row]


def expected_suffix_plan(original_plan):
    return {"schema": SUFFIX_SCHEMA, "authority": AUTHORIZATION, "round": ROUND, "global_round": ROUND + 10,
            "old_inputs": ORIGINAL_INPUTS, "execute_cell_ids": list(SUFFIX_ORDER),
            "scored_original_cell_ids": [], "unscored_original_cell": ORDER[0],
            "original_cell_rows": suffix_cells(original_plan), "original_card": original_plan["original_card"],
            "environment": original_plan["environment"], "model": original_plan["model"],
            "budgets_seconds": {"solver": 900, "review_reserve": 240, "evaluation": 180},
            "primary_limit": 400, "native_role_limit": 800, "regression": "observation_only"}


def expected_freeze(original_plan):
    old = load(ORIGINAL_INPUTS["old_freeze"])
    paid = dict(original_plan["source_pins"])
    require(paid == old["paid_sources"] and len(paid) == 14, "exact prior epoch source set required")
    added = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    require(not (paid.keys() & added.keys()), "new source overlaps the existing paid source set")
    paid_sources = {**paid, **added}
    return {"schema": SCHEMAS["source-freeze"], "original_plan": ORIGINAL_INPUTS["plan"],
            "prior_freeze": ORIGINAL_INPUTS["old_freeze"], "paid_sources": paid_sources,
            "auxiliary_sources": old["auxiliary_sources"],
            "source_archive": {path: reference(EPOCH / "source-archive-001" / Path(path).name, pin)
                               for path, pin in paid_sources.items()}}


def verify_freeze(ref, original_plan):
    freeze = load(ref, FREEZE)
    require(freeze == expected_freeze(original_plan), "the new 16-source freeze differs")
    for table in (freeze["paid_sources"], freeze["auxiliary_sources"]):
        for path, pin in table.items():
            _verify(reference(Path(path), pin))
    for archived in freeze["source_archive"].values():
        _verify(archived)
    return freeze


def verify_admission():
    original_plan, rows = protected_original()
    admission_ref = file_ref(ADMISSION)
    admission = load(admission_ref, ADMISSION)
    require(admission["schema"] == SCHEMAS["admission"]
            and admission["status"] == "ADMIT_ORIGINAL_UNSTARTED_R23_SUFFIX_ONLY" and admission["issuer"] == "/root"
            and admission["authority"] == AUTHORIZATION and admission["old_inputs"] == ORIGINAL_INPUTS
            and admission["suffix_order"] == list(SUFFIX_ORDER)
            and admission["unscored_original_cell"] == ORDER[0] and admission["unscored_status"] == UNSCORED,
            "exact R23 administrative admission is required")
    load(AUTHORIZATION)
    require(load(admission["plan"], PLAN) == expected_suffix_plan(original_plan),
            "resuming R23 would change a frozen input or include a previously started cell")
    verify_freeze(admission["source_freeze"], original_plan)
    return admission_ref, admission, original_plan, rows


def _observed_zero_exit(doc):
    wait = doc["tool_wait"]
    session, chunk = wait["session"], wait["completion_chunk_id"]
    return (type(doc["actual_os_exit"]) is int and doc["actual_os_exit"] == 0
            and type(chunk) is str and bool(re.fullmatch(r"[a-f0-9]{6,64}", chunk))
            and ((wait["kind"] == "exec_completed" and session is None)
                 or (wait["kind"] == "session_exit" and type(session) is int and session > 0)))


def verify_go(pin, admission_ref, admission):
    go_ref = reference(GO, pin)
    go = load(go_ref, GO)
    require(go["schema"] == SCHEMAS["launch-go"] and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["issuer"] == "/root" and go["admission"] == admission_ref and go["plan"] == admission["plan"]
            and go["source_freeze"] == admission["source_freeze"] and go["suffix_order"] == list(SUFFIX_ORDER),
            "exact Root dispatch GO for the same suffix is required")
    green = load(go["green_evidence"], GREEN)
    require(green["schema"] == SCHEMAS["prelaunch-green"] and green["status"] == "verified_local_prelaunch_green"
            and green["issuer"] == "/root" and green["plan"] == admission["plan"]
            and green["source_freeze"] == admission["source_freeze"]
            and green["observer_source"] == reference(SOURCE_SET, load(admission["source_freeze"])["paid_sources"][str(SOURCE_SET)])
            and green["unit_green"] == go["unit_green"] and green["metadata_green"] == go["metadata_green"]
            and green["independent_review"] == go["independent_review"]
            and green["independent_review_passed"] is True
            and all(type(green[k]) is int and green[k] == 0 for k in
                    ("unit_os_exit", "metadata_os_exit", "provider_Docker_eval_or_auth_calls")),
            "GO must bind actual local unit and metadata green and independent code review")
    _verify(green["unit_source"], UNIT_SOURCE)
    _verify(green["observer_source"], SOURCE_SET)
    evidence = {}
    for key in ("unit_green", "metadata_green", "independent_review"):
        require(Path(green[key]["path"]).is_relative_to(EPOCH), "GO proof must be local to this epoch")
        evidence[key] = load(green[key])
        require(evidence[key]["plan"] == admission["plan"] and evidence[key]["source_freeze"] == admission["source_freeze"],
                "independent prelaunch evidence refers to different bytes")
    unit, metadata, review = (evidence[k] for k in ("unit_green", "metadata_green", "independent_review"))
    original = load(ORIGINAL_INPUTS["plan"])
    require(unit["schema"] == SCHEMAS["unit-green"] and unit["status"] == "verified_provider_free_unit_green"
            and unit["issuer"] == "/root" and unit["unit_source"] == green["unit_source"]
            and unit["selection"] == "entire_explicit_test_module"
            and type(unit["tests_passed"]) is int and unit["tests_passed"] > 0
            and type(unit["tests_failed"]) is int and unit["tests_failed"] == 0
            and metadata["schema"] == SCHEMAS["metadata-green"] and metadata["status"] == "verified_exact_prelaunch_metadata"
            and metadata["issuer"] == "/root" and metadata["original_plan"] == ORIGINAL_INPUTS["plan"]
            and metadata["previous_threads_checked"] == 266 and metadata["full_previews"] == verify_original_previews(original)
            and metadata["paid_source_count"] == metadata["archive_count"] == 16
            and review["schema"] == SCHEMAS["independent-review"] and review["status"] == "verified_independent_dispatch_scope"
            and review["issuer"] == "/root/external_data" and review["unit_green"] == green["unit_green"]
            and review["metadata_green"] == green["metadata_green"] and review["three_original_unstarted_cells_only"] is True
            and all(_observed_zero_exit(doc) and type(doc["provider_Docker_eval_or_auth_calls"]) is int
                    and doc["provider_Docker_eval_or_auth_calls"] == 0 for doc in (unit, metadata)),
            "actual guard, preview or independent review evidence does not support this GO")
    for key in ("stdout", "stderr", "junit"):
        ref = unit["actual_output_refs"][key]
        require(Path(ref["path"]).is_relative_to(EPOCH), "unit output must belong to this epoch")
        _verify(ref)
    return go_ref


def suffix_results(closed, admission, *, allow_stopped=False):
    rows = closed["cells"]
    status = closed["status"]
    ids = first._cell_ids(rows)
    require(closed["schema"] == SUFFIX_SCHEMA and closed["plan_sha256"] == admission["plan"]["sha256"]
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False
            and len(rows) <= len(SUFFIX_ORDER) and ids == SUFFIX_ORDER[:len(rows)],
            "wrong suffix cell roster, order or frozen identity")
    active = closed["active_or_partial_cell"]
    if status == "completed":
        require(active is None and closed["error_type"] is None and ids == SUFFIX_ORDER,
                "completed suffix did not settle all three original slots")
    else:
        require(allow_stopped and type(status) is str and status.startswith("stopped_")
                and (active is None or (len(rows) < len(SUFFIX_ORDER) and active == SUFFIX_ORDER[len(rows)])),
                "stopped suffix cannot be admitted as completed or skip the next slot")
    for index, row in enumerate(rows):
        cell_id = row["cell_id"]
        protocol, arm = cell_id.split("_", 1)
        directory = SUFFIX / "cells" / cell_id / "xarray" / arm
        require(row["protocol"] == protocol and row["arm"] == arm and row["case_id"] == "xarray/codex/rel-7220"
                and row["directory"] == str(directory), "suffix row changed an original condition or physical identity")
        state = row["status"]
        if status != "completed" and (row["credit_stop"] or state not in {"scored", "budget_unknown"}):
            require(index == len(rows) - 1 and active is None,
                    "an unqualified result must be the last registered suffix row")
            continue
        require(row["credit_stop"] is False and row["owned_absence_verified"] is True
                and ((state == "scored" and type(row["target"]) is bool
                      and (row["regression"] is None or type(row["regression"]) is bool))
                     or (state == "budget_unknown" and row["target"] is row["regression"] is None)),
                "unsupported suffix result")
    return rows


def protected_decision(rows, decide):
    require(rows and rows[0]["cell_id"] == ORDER[0] and rows[0]["status"] == UNSCORED
            and rows[0]["target"] is rows[0]["regression"] is None
            and first._cell_ids(rows) == ORDER[:len(rows)], "the protected cell cannot acquire a score")
    decision = decide(rows)
    require(decision["protocol_adoption"] == "inconclusive" and decision["all_four_T_known"] is False
            and decision["targets"][ORDER[0]] is None and decision["production_promoted"] is False
            and decision["regression_used_for_adoption"] is False, "a missing T cannot authorize adoption")
    return decision


def verify_owned_waits(absence, proof, request, launch, awake_start, awake):
    top = absence["top_pid_queries"]
    top_ids = {item["role"]: item["pid"] for item in top}
    wait_keys = ("controller_exec_session", "controller_os_exit", "awake_exec_session",
                 "awake_helper_os_exit", "controller_os_wait_source")
    require(absence["verified"] is True and absence["closed_sha256"] == proof["suffix_closed"]["sha256"]
            and absence["request_sha256"] == proof["suffix_request"]["sha256"]
            and absence["permission_denied_counted_as_absent"] is False
            and absence["global_resource_enumeration"] is False and absence["live_processes_terminated"] is False
            and len(top) == len(set(top_ids.values())) == 3
            and top_ids == {"controller": request["os_pid"], "awake_helper": awake["helper_pid"],
                            "caffeinate": awake["caffeinate_pid"]}
            and all(type(pid) is int and pid > 1 for pid in top_ids.values()) and all(_absent(row) for row in top)
            and all(absence["actual_waits"][key] == proof[key] for key in wait_keys),
            "suffix ownership cannot substitute for the actual waits")
    pid = request["os_pid"]
    require(launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and launch["round"] == ROUND and launch["global_round"] == ROUND + 10
            and launch["request_sha256"] == awake["controller_request_sha256"] == proof["suffix_request"]["sha256"]
            and launch["launch_go_sha256"] == proof["launch_go"]["sha256"]
            and launch["plan_sha256"] == awake["controller_plan_sha256"] == proof["plan"]["sha256"]
            and launch["plan_path"] == proof["plan"]["path"]
            and launch["controller_exec_session"] == proof["controller_exec_session"]
            and launch["owned_awake_exec_session"] == proof["awake_exec_session"]
            and launch["owned_awake"] == awake_start and all(awake[key] == value for key, value in awake_start.items())
            and launch["controller_pid"] == awake["controller_pid"] == pid
            and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", str(pid)] and awake["caffeinate_os_exit"] == 0,
            "suffix launch differs from actual awake and wait bindings")


def verified_stitch():
    """Single read-only protected-round validator for all later consumers."""
    from . import mechanism_fourcell_reporting as display
    from . import prompt_round_close as close

    admission_ref, admission, original, before = verify_admission()
    stitch_ref = file_ref(STITCH)
    stitch = load(stitch_ref, STITCH)
    require(stitch["schema"] == SCHEMAS["stitch"] and stitch["status"] == "verified_two_segment_round"
            and stitch["round"] == ROUND and stitch["global_round"] == ROUND + 10
            and stitch["admission"] == admission_ref and stitch["original_closed"] == ORIGINAL_INPUTS["closed"]
            and stitch["original_stopped_audit"] == ORIGINAL_INPUTS["stop"]
            and stitch["original_partial_owned"] == ORIGINAL_INPUTS["owned"]
            and stitch["unscored_original_cell"] == ORDER[0], "invalid logical round stitch")
    proof = load(stitch["suffix_closure"], SUFFIX / "controller-closure.json")
    request = load(proof["suffix_request"], SUFFIX / "request.json")
    closed = load(proof["suffix_closed"], SUFFIX / "closed.json")
    sessions = (proof["controller_exec_session"], proof["awake_exec_session"])
    require(proof["schema"] == SCHEMAS["suffix-closure"] and proof["status"] == "verified_closed_suffix"
            and proof["admission"] == admission_ref and proof["plan"] == admission["plan"]
            and all(type(proof[k]) is int and proof[k] == 0 for k in
                    ("controller_os_exit", "awake_helper_os_exit", "caffeinate_os_exit"))
            and all(type(value) is int and value > 0 for value in sessions) and len(set(sessions)) == 2
            and proof["controller_pid"] == request["os_pid"] and proof["owned_absence_verified"] is True
            and request["schema"] == SCHEMA and request["plan_path"] == admission["plan"]["path"]
            and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == proof["launch_go"]
            and _directory_unstarted(SUFFIX / "credit-stop.json"), "actual clean sealed suffix OS outcome is required")
    verify_go(proof["launch_go"]["sha256"], admission_ref, admission)
    absence = load(proof["independent_owned_closure"], SUFFIX / "independent-owned-closure.json")
    launch = load(proof["launch"], SUFFIX / "launch.json")
    start = load(proof["owned_awake_request"], SUFFIX / "owned-awake-request.json")
    awake = load(proof["owned_awake_closed"], SUFFIX / "owned-awake-closed.json")
    verify_owned_waits(absence, proof, request, launch, start, awake)
    after = suffix_results(closed, admission)
    _require_no_forbidden_suffix_paths()
    first._verify_owned_rosters(SUFFIX, after, absence, original)
    prior_threads = prefix_threads()
    new = first._threads(after)
    require(prior_threads.isdisjoint(new) and proof["previous_threads_checked"] == len(prior_threads)
            and proof["new_threads_checked"] == len(new)
            and proof["formal_scored_cells"] == sum(row["status"] == "scored" for row in after),
            "suffix roles, formal scores or prior history differ")
    old_path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    original_archive = verify_round_archive(old_path, original)
    original_frozen = proof["frozen_original_inputs"]
    require(original_frozen["source_archive_sha256"] == original_archive[0]["sha256"]
            and original_frozen["source_archives"] == original_frozen["runtime_source"] == 14,
            "suffix closure does not bind the original prepared source archive")
    protocols = {name: _read(_verify(ref)).decode("utf-8") for name, ref in original["protocols"].items()}
    independently_seen = set(prior_threads)
    for cell, row in zip(suffix_cells(original), after, strict=True):
        close._audit_cell(absolute(SUFFIX), cell, row, old_path, original,
                          protocols[cell["protocol"]], independently_seen)
    require(independently_seen == prior_threads | new, "audited role packets do not match the exact new roster")
    rows = [*before, *after]
    display._check_closed_decision(closed, [{"cell_id": row["cell_id"], "state": row["status"],
                                            "target": row["target"]} for row in rows])
    require(stitch["decision"] == closed["decision"], "stitch does not bind the reviewed formal scores")
    return first.Predecessor(stitch_ref, stitch["suffix_closure"],
                             {"status": "verified_two_segment_round", "cells": rows, "decision": stitch["decision"]}, original)


def _require_no_forbidden_suffix_paths():
    require(_directory_unstarted(SUFFIX / "cells" / ORDER[0]), "the already-started original slot must never be reentered")


def history_round(round_dir, number, ordinary, *, anchor=None):
    if anchor is None and number in (first.ROUND, ROUND):
        if absolute(round_dir) == absolute(first.ROUND_DIR if number == first.ROUND else ROUND_DIR):
            return first.verified_stitch() if number == first.ROUND else verified_stitch()
    return ordinary(round_dir, number, anchor=anchor)


def _metadata_closed(round_dir, number, *, anchor=None):
    require(anchor is None and absolute(round_dir) == absolute(CAMPAIGN / "rounds" / f"round-{number:03d}"),
            "wrong normal metadata predecessor path")
    ex = round_dir / "execution-001"
    request_ref, closed_ref, proof_ref = (file_ref(ex / name) for name in
                                        ("request.json", "closed.json", "controller-closure.json"))
    request, closed, proof = (load(ref) for ref in (request_ref, closed_ref, proof_ref))
    plan_ref = reference(Path(request["plan_path"]), request["plan_sha256"])
    plan_path = Path(plan_ref["path"])
    plan = load(plan_ref)
    receipt = load(file_ref(ex / "close-round-receipt.json"))
    require(plan_path.parent.parent == round_dir and plan_path.name == "plan.json"
            and re.fullmatch(r"prepare-[0-9]{3}", plan_path.parent.name)
            and request["schema"] == closed["schema"] == plan["schema"] == SCHEMA and plan["round_number"] == number
            and closed["status"] == "completed" and closed["active_or_partial_cell"] is None
            and closed["error_type"] is None and first._cell_ids(closed["cells"]) == ORDER
            and all(row["owned_absence_verified"] is True and row["credit_stop"] is False for row in closed["cells"])
            and receipt["status"] == "verified_closed_round" and receipt["round"] == number
            and receipt["controller_closed"] == closed_ref and receipt["controller_closure"] == proof_ref
            and proof["closed_sha256"] == closed_ref["sha256"] and proof["request_sha256"] == request_ref["sha256"]
            and proof["plan_sha256"] == closed["plan_sha256"] == plan_ref["sha256"]
            and proof["controller_pid"] == request["os_pid"] and proof["owned_absence_verified"] is True
            and proof["source_and_input_pins_verified"] is True
            and proof["controller_os_exit"] == proof["awake_helper_os_exit"] == proof["caffeinate_os_exit"] == 0,
            "normal historical round lacks its sealed plan and exact OS completion")
    owned_ref = reference(Path(proof["independent_owned_closure_path"]), proof["independent_owned_closure_sha256"])
    meta_ref = reference(Path(proof["metadata_audit_path"]), proof["metadata_audit_sha256"])
    require(receipt["independent_owned_closure"] == owned_ref and receipt["metadata_audit"] == meta_ref,
            "historical external closure and close receipt disagree")
    owned = load(owned_ref, ex / "independent-owned-closure.json")
    metadata = load(meta_ref, ex / "metadata-final-audit.json")
    archive = verify_round_archive(plan_path, plan)
    require(owned["verified"] is True and owned["closed_sha256"] == closed_ref["sha256"]
            and owned["request_sha256"] == request_ref["sha256"]
            and metadata["closed_sha256"] == closed_ref["sha256"] and metadata["plan_sha256"] == plan_ref["sha256"]
            and metadata["source_and_inputs"]["source_archive_sha256"] == archive[0]["sha256"],
            "historical archive or owned closure is detached from sealed evidence")
    for cell, row in zip(plan["cells"], closed["cells"], strict=True):
        require(cell["cell_id"] == row["cell_id"] and cell["protocol"] == row["protocol"] and cell["arm"] == row["arm"],
                "historical registered cells differ from their approved conditions")
        directory = ex / "cells" / row["cell_id"] / "xarray" / row["arm"]
        require(load(reference(directory / "request.json", row["request_sha256"])) == expected_cell_request(cell),
                "historical physical cell receipt differs from its frozen request")
        for role, evidence in row["roles"].items():
            terminal = load(reference(directory / f"{role}.json", evidence["receipt_sha256"]))
            exposure = cell["case"]["exposure"][cell["arm"]][role]
            require(terminal["role"] == role and terminal["thread_sha256s"] == evidence["thread_sha256s"]
                    and terminal["stdin_submitted"] is True and terminal["stdin_sha256"] == exposure["stdin_sha256"]
                    and terminal["memory_sha256"] == exposure["sha256"], "historical native input or thread differs")
    return first.Predecessor(closed_ref, proof_ref, closed, plan)


def prefix_threads():
    """Re-read the actual pre-R23 lineage and both original unscored roles."""
    from . import prompt_campaign_close as close

    original, before = protected_original()
    threads = close._history(1)
    require(len(threads) == 88, "old origin and ten closed rounds no longer bind their role history")
    latest, accepted = None, set()
    for number in range(1, ROUND):
        predecessor = history_round(CAMPAIGN / "rounds" / f"round-{number:03d}", number, _metadata_closed)
        if latest is not None:
            require(predecessor.plan["previous_completed"] == latest.closed_ref
                    and predecessor.plan["previous_external_closure"] == latest.closure_ref,
                    "old rounds changed the prior actual closure chain")
        require(predecessor.closed["decision"]["protocol_adoption"] != "adopt_development_candidate",
                "an earlier verified adoption already stopped the experiment")
        threads = first._with_fresh(threads, predecessor.closed["cells"])
        candidate = predecessor.plan["protocols"]["candidate"]["sha256"]
        require(candidate not in accepted, "old round reused a candidate")
        accepted.add(candidate)
        latest = predecessor
    require(len(threads) == 264 and latest.closed_ref == original["previous_completed"]
            and latest.closure_ref == original["previous_external_closure"]
            and original["protocols"]["candidate"]["sha256"] not in accepted, "R23 original predecessor chain differs")
    threads = first._with_fresh(threads, before)
    require(len(threads) == 266, "R23 must charge both already used roles")
    return threads


def _next_number(number):
    require(type(number) is int and ROUND < number <= LIMIT, "only ordinary continuation rounds 24–100 are admitted")
    return number


def native_epoch(campaign, freeze):
    def ordinary(round_dir, number, *, anchor=None):
        verified = campaign._verified_round(round_dir, number, anchor=anchor)
        if anchor is None:
            metadata = _metadata_closed(round_dir, number)
            require((metadata.closed_ref, metadata.closure_ref) == (verified.closed_ref, verified.closure_ref),
                    "historical native and archive readback differ")
        return verified

    def verified(round_dir, number, *, anchor=None):
        return history_round(round_dir, number, ordinary, anchor=anchor)

    history = isolated(campaign._history_state, _verified_round=verified)

    def metadata(function):
        return isolated(function, _authority=campaign._authority, _sources=lambda: freeze["paid_sources"],
                        _round_path=campaign._round_path, _environment_path=campaign._environment_path,
                        _history=history, _protocol=campaign._protocol, _ref=campaign._ref,
                        _pinned=campaign._pinned, validate=validate)

    validate = isolated(campaign.validate, _legacy_metadata=metadata)
    prepare = isolated(campaign.prepare, _legacy_metadata=metadata)
    return history, validate, prepare


def _credit_open(campaign):
    for execution in (first.ORIGINAL, first.SUFFIX, ORIGINAL, SUFFIX):
        campaign._credit_open(absolute(execution))


def check_capacity(started, retained_roles, prospective_cells):
    require(all(type(value) is int for value in (started, retained_roles, prospective_cells))
            and started >= 0 and 0 <= retained_roles <= 2 * started and prospective_cells > 0
            and started + prospective_cells <= 400 and retained_roles + 2 * prospective_cells <= 800,
            "physical cell or role budget exhausted")


def _verify_future_empty(number):
    require(all(_directory_unstarted(CAMPAIGN / "rounds" / f"round-{later:03d}" / "execution-001")
                for later in range(number + 1, LIMIT + 1)),
            "a later physical execution already exists")


def _verify_role_lease(*refs):
    for ref in refs:
        _verify(ref)


def _scoped_arm(campaign, freeze, admission_check):
    """Apply admission and all immutable credit scopes at each existing role entry point."""
    class ScopedBindings(campaign.prior.ProtocolBindings):
        def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
            admission_check()
            _credit_open(campaign)
            campaign._credit_open(self.credit_root)
            return super().run_role(provider, workspace, public_task_text, role, memory_text, seconds)

    prior = SimpleNamespace(**{**vars(campaign.prior), "ProtocolBindings": ScopedBindings})
    arm = isolated(campaign._arm, prior=prior)
    runner = SimpleNamespace(**{**vars(campaign), "_arm": arm})
    return first._arm_wrapper(runner, freeze)


def run_suffix(plan_pin, go_pin):
    require(_directory_unstarted(SUFFIX), "a registered suffix cannot be resumed")
    admission_ref, admission, original, before = verify_admission()
    require(admission["plan"]["sha256"] == plan_pin, "wrong suffix plan pin")
    go_ref = verify_go(go_pin, admission_ref, admission)
    freeze = verify_freeze(admission["source_freeze"], original)
    prior_threads = prefix_threads()
    campaign = first._native()
    _credit_open(campaign)
    _verify_future_empty(ROUND)
    check_capacity(89, len(prior_threads) - 88, len(SUFFIX_ORDER))

    def check_registered_lease():
        require(verify_admission()[0] == admission_ref and verify_go(go_pin, admission_ref, admission) == go_ref,
                "suffix approval changed before the next native role")
        _require_no_forbidden_suffix_paths()
        _verify_future_empty(ROUND)

    arm = _scoped_arm(campaign, freeze, lambda: _verify_role_lease(
        admission_ref, go_ref, admission["plan"], admission["source_freeze"]))
    prior = campaign.prior
    scored, status, error, active = [], "completed", None, None
    with ExitStack() as stack:
        for lock in (prior.base.GUARD, prior.base.GUARD / "campaign"):
            stack.enter_context(prior._lock(lock))
        require(_directory_unstarted(SUFFIX), "a registered suffix cannot be resumed")
        require(verify_admission()[0] == admission_ref and verify_go(go_pin, admission_ref, admission) == go_ref,
                "suffix approval changed before registration")
        _credit_open(campaign)
        # The selected inputs were prepared under the 14-source epoch. Validate that exact plan there.
        _, validate_original, _ = native_epoch(campaign, load(ORIGINAL_INPUTS["old_freeze"]))
        frozen, proposal, spec, question = validate_original(original)
        history, _, _ = native_epoch(campaign, freeze)
        _, earlier = history(proposal)
        threads = first._with_fresh(earlier, before)
        require(threads == prior_threads, "frozen native and independent history readbacks disagree")
        root = prior.repo_pair._new_output(absolute(SUFFIX))
        write_new(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_pin, "plan_path": str(PLAN),
                                          "launch_go": go_ref, "os_pid": os.getpid(),
                                          "started_at_utc": prior.base._now()})
        (root / "cells").mkdir()
        try:
            for cell in suffix_cells(original):
                _credit_open(campaign)
                check_registered_lease()
                active = cell["cell_id"]
                prior.base._progress(root, phase="cell_starting", cell_id=active, protocol=cell["protocol"],
                                     arm=cell["arm"], completed_cells=len(scored))
                row = arm(original, frozen, proposal, spec, question, cell, root, threads)
                scored.append(row)
                prior.base._progress(root, phase="cell_closed", cell_id=active, target=row["target"],
                                     regression=row["regression"], status=row["status"], completed_cells=len(scored))
                active = None
                if row["credit_stop"]:
                    raise prior.base.NativeStop("stopped_credit_exhausted")
                _credit_open(campaign)
                require(row["status"] in {"scored", "budget_unknown"}
                        and row["owned_absence_verified"] is True, "unqualified result must stop the suffix")
        except prior.base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = ("stopped_credit_exhausted" if (root / "credit-stop.json").exists()
                      else "stopped_execution_exception")
            error = type(exc).__name__
        finally:
            for process in tuple(prior.base._ACTIVE_PROCESSES):
                prior.base._kill_owned(process)
        live_cell = next((cell for cell in suffix_cells(original) if cell["cell_id"] == active), None)
        diagnostic, diagnostic_status = first.guard_diagnostic(
            root / "source-guard-stop.json", error_type=error, controller_status=status,
            identity=first.cell_identity(original, live_cell) if live_cell else None,
            guard_pin=freeze["auxiliary_sources"][str(GUARD_SOURCE)])
        decision = protected_decision([*before, *scored], prior.decide)
        write_new(root / "closed.json", {
            "schema": SUFFIX_SCHEMA, "plan_sha256": plan_pin, "status": status, "active_or_partial_cell": active,
            "error_type": error, "cells": scored, "decision": decision, "source_guard_diagnostic": diagnostic,
            "source_guard_diagnostic_status": diagnostic_status, "new_cards_written": 0, "production_promoted": False,
            "controller_os_wait": "external_observer_required",
        })
        prior.base._progress(root, phase="controller_closed", status=status, completed_cells=len(scored),
                             error_type=error, decision=decision)
    return int(status != "completed")


def hold_suffix_awake(pid, request_pin):
    return isolated(first.hold_suffix_awake, SUFFIX=SUFFIX, PLAN=PLAN, verify_admission=verify_admission,
                    verify_go=verify_go)(pid, request_pin)


def prepare_round(proposal, output):
    from .mechanism_campaign_second_continuation_reporting import inspect_proposal

    _, admission, original, _ = verify_admission()
    verified_stitch()
    freeze = verify_freeze(admission["source_freeze"], original)
    campaign = first._native()
    _credit_open(campaign)
    proposal_value = campaign._read_proposal(file_ref(proposal))
    _next_number(proposal_value["round"])
    _, _, prepare = native_epoch(campaign, freeze)
    plan = prepare(absolute(AUTHORIZATION["path"]), AUTHORIZATION["sha256"], proposal, output)
    inspect_proposal(absolute(output).parent, plan)
    return plan


def archive_round_sources(plan_path, pin):
    from .mechanism_campaign_second_continuation_reporting import inspect_proposal
    from . import prompt_round_close as closure

    plan_path = absolute(plan_path)
    plan = load(reference(plan_path.relative_to(ROOT), pin), plan_path)
    number = _next_number(plan["round_number"])
    require(plan_path.parent.parent == absolute(CAMPAIGN / "rounds" / f"round-{number:03d}")
            and plan_path.name == "plan.json" and re.fullmatch(r"prepare-[0-9]{3}", plan_path.parent.name)
            and _directory_unstarted(plan_path.parent.parent / "execution-001"), "expected exact unstarted round archive")
    _, admission, original, _ = verify_admission()
    verified_stitch()
    freeze = verify_freeze(admission["source_freeze"], original)
    require(plan["source_pins"] == freeze["paid_sources"] and first._cell_ids(plan["cells"]) == ORDER,
            "prepared round does not bind the 16-source roster")
    _, protocols = inspect_proposal(plan_path.parent.parent, plan)
    for cell in plan["cells"]:
        for role in ROLES:
            closure._prompt(cell, role, protocols[cell["protocol"]], cell["case"]["exposure"][cell["arm"]][role], plan_path)
    folder = plan_path.parent / "source-archive"
    manifest = plan_path.parent / "source-archive.json"
    require(_directory_unstarted(folder) and _directory_unstarted(manifest), "archive must be exclusive")
    require(len({Path(path).name for path in plan["source_pins"]}) == len(plan["source_pins"]), "duplicate archive basename")
    folder.mkdir(exist_ok=False)
    entries = []
    for path, digest in sorted(plan["source_pins"].items()):
        source = _verify(reference(Path(path), digest))
        raw = _read(source)
        require(sha256(raw).hexdigest() == digest, "source changed while archiving")
        target = folder / source.name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        entries.append({"source": path, "archive": str(target.relative_to(ROOT)), "sha256": digest})
    write_new(manifest, entries)
    verify_round_archive(plan_path, plan, live=True)
    return file_ref(manifest)


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_second_continuation_reporting import preflight_round_go

    admission_ref, admission, original, _ = verify_admission()
    verified_stitch()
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

    def check_registered_lease():
        _credit_open(campaign)
        _verify_future_empty(number)
        preflight_round_go(path, pin, go_pin, plan)

    def validate_under_lane(candidate):
        require(candidate == plan, "registered ordinary continuation plan differs")
        check_registered_lease()
        return validate(candidate)

    def arm(*args, **kwargs):
        row = first_arm(*args, **kwargs)
        if not row["credit_stop"]:
            require(row["status"] in {"scored", "budget_unknown"} and row["owned_absence_verified"] is True,
                    "unqualified result must stop the ordinary continuation")
        return row

    ordinary_go = reference(CAMPAIGN / "rounds" / f"round-{number:03d}/launch-go.json", go_pin)
    first_arm = _scoped_arm(campaign, freeze, lambda: _verify_role_lease(
        admission_ref, ordinary_go, plan_ref, admission["source_freeze"]))
    run = isolated(campaign.run, _history_state=history, validate=validate_under_lane, _arm=arm)
    return run(path, pin, output, AUTHORIZATION["sha256"])


def materialize_suffix_metadata():
    """Write frozen metadata only. Admission and GO are independent future actions."""
    original, _ = protected_original()
    threads = prefix_threads()
    freeze = expected_freeze(original)
    require(len(threads) == 266 and all(_directory_unstarted(path) for path in
                                       (PLAN.parent, FREEZE, ADMISSION, GO, STITCH, SUFFIX, EPOCH / "source-archive-001")),
            "suffix metadata is exclusive and requires its exact untouched evidence boundary")
    archive = absolute(EPOCH / "source-archive-001")
    archive.mkdir(exist_ok=False)
    for path, ref in freeze["source_archive"].items():
        raw = _read(_verify(reference(Path(path), ref["sha256"])))
        fd = os.open(absolute(ref["path"]), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        _verify(ref)
    write_new(FREEZE, freeze)
    verify_freeze(file_ref(FREEZE), original)
    absolute(PLAN.parent).mkdir(exist_ok=False)
    write_new(PLAN, expected_suffix_plan(original))
    return {"plan": file_ref(PLAN), "source_freeze": file_ref(FREEZE), "previous_threads_checked": len(threads),
            "full_previews": verify_original_previews(original),
            "paid_source_count": len(freeze["paid_sources"]), "archive_count": len(freeze["source_archive"]),
            "new_native_Docker_or_evaluator_calls": 0}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare-suffix-metadata")
    suffix = sub.add_parser("run-suffix")
    suffix.add_argument("--plan-sha256", required=True)
    suffix.add_argument("--launch-go-sha256", required=True)
    awake = sub.add_parser("hold-suffix-awake")
    awake.add_argument("--controller-pid", type=int, required=True)
    awake.add_argument("--request-sha256", required=True)
    prepare = sub.add_parser("prepare-round")
    prepare.add_argument("--proposal", required=True, type=Path)
    prepare.add_argument("--output", required=True, type=Path)
    archive = sub.add_parser("archive-round")
    archive.add_argument("--plan", required=True, type=Path)
    archive.add_argument("--plan-sha256", required=True)
    ordinary = sub.add_parser("run-round")
    ordinary.add_argument("--plan", required=True, type=Path)
    ordinary.add_argument("--plan-sha256", required=True)
    ordinary.add_argument("--output", required=True, type=Path)
    ordinary.add_argument("--launch-go-sha256", required=True)
    args = p.parse_args(argv)
    if args.cmd == "prepare-suffix-metadata":
        print(json.dumps(materialize_suffix_metadata(), sort_keys=True))
    elif args.cmd == "run-suffix":
        return run_suffix(args.plan_sha256, args.launch_go_sha256)
    elif args.cmd == "hold-suffix-awake":
        return hold_suffix_awake(args.controller_pid, args.request_sha256)
    elif args.cmd == "prepare-round":
        prepare_round(args.proposal, args.output)
    elif args.cmd == "archive-round":
        archive_round_sources(args.plan, args.plan_sha256)
    else:
        return run_round(args.plan, args.plan_sha256, args.output, args.launch_go_sha256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
