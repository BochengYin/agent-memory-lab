"""Admit only the two untouched round-50 conditions with qualified temp isolation."""

from __future__ import annotations

from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
from tempfile import mkdtemp
import tomllib
from types import SimpleNamespace

from . import mechanism_campaign_fifth_continuation as fifth
from .mechanism_campaign_continuation import (
    AUTHORIZATION, CAMPAIGN, GUARD_SOURCE, LIMIT, ROOT, ROLES, SCHEMA, UNSCORED,
    _absent, _directory_unstarted, _read, _verify, absolute, file_ref, isolated,
    load, reference, require, write_new,
)


first, second, third, fourth = fifth.first, fifth.second, fifth.third, fifth.fourth
ROUND, ORDER, ROUND_DIR = fifth.ROUND, fifth.ORDER, fifth.ROUND_DIR
HOLES, SUFFIX_ORDER = ORDER[:2], ORDER[2:]
ORIGINAL = fifth.ORIGINAL
EPOCH = CAMPAIGN / "continuation-006"
SUFFIX = EPOCH / "execution-001"
PLAN = EPOCH / "prepare-001/plan.json"
FREEZE = EPOCH / "source-freeze-001.json"
ADMISSION = EPOCH / "admission-001.json"
GREEN = EPOCH / "prelaunch-green-001.json"
GO = EPOCH / "launch-go.json"
STITCH = EPOCH / "stitch-001.json"
RECURRENCE = EPOCH / "recurrence-review-001.json"
STATIC_REVIEW = EPOCH / "source-test-independent-static-review-001.json"
METADATA_AUTH = EPOCH / "metadata-prepare-authorization-001.json"
UNIT_EXECUTION = EPOCH / "unit-root-readback-001.json"
ENGINEERING = reference(EPOCH / "engineering-decision-001.json",
                        "a7c9254fdb2901dbe50972580bc9fd269cf9ff44092150f8b03843ff10f3ef2a")
SCHEMAS = {name: f"personal-memory/prompt-rsi-r50-three-segment-{name}/v1" for name in (
    *second.SCHEMAS, "metadata-readback", "source-test-independent-static-review", "recurrence-review",
    "cell-equipment", "role-route-observation", "metadata-prepare-authorization", "unit-execution",
)}
SUFFIX_SCHEMA = SCHEMAS["protected-suffix"]
UNIT_SOURCE = Path("tests/unit/test_mechanism_campaign_sixth_continuation.py")
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / name for name in (
    "mechanism_campaign_sixth_continuation.py", "mechanism_campaign_sixth_continuation_reporting.py",
))
ORIGINAL_INPUTS = fifth.ORIGINAL_INPUTS
RELEASE_PATHS = fifth.RELEASE_PATHS
PERMANENT_HOLES = [*fifth.PERMANENT_HOLES, {"round": ROUND, "cell_id": HOLES[1]}]
STOPPED_STARTS, STOPPED_THREADS, HISTORICAL_ROLES = 198, 484, fifth.HISTORICAL_ROLES
E5_INPUTS = {
    "request": reference(fifth.SUFFIX / "request.json", "1095cea50cc3db170f6de42f21850b714301e6ce32dd4b50a365e2c9d78d7eb2"),
    "closed": reference(fifth.SUFFIX / "closed.json", "98223455f5903424c9ad9a29509e546c5f1a3e1179a55db441be22780c207721"),
    "stopped_audit": reference(fifth.SUFFIX / "stopped-suffix-audit.json", "14dcbfdfc0a8f5da41bbda5c3483cb8385a16994fff86f564c08c75fd86ee787"),
    "guard": reference(fifth.SUFFIX / "source-guard-stop.json", "20d3f56d0056c49776f9c6381ce0856c801f58750312769df5f54fd88f6cea29"),
    "launch": reference(fifth.SUFFIX / "launch.json", "96daf76814c5ed345fc984e68eb379f9f630c44a00074297a6dae08b286200a1"),
    "awake_request": reference(fifth.SUFFIX / "owned-awake-request.json", "f31faecf1aa68c221da26649c305ac5b7e336471d9870b41e05064f3e0092074"),
    "awake_closed": reference(fifth.SUFFIX / "owned-awake-closed.json", "72baf04bff8c6f20552e155758b6f429af23c50f36b00faf11024c82d83995ac"),
    "admission": reference(fifth.ADMISSION, "67d6c8dc07653db78341e84c0e5757e793188849de51a9a3f0b86d2a6ed3b240"),
    "go": reference(fifth.GO, "ec86a69fc625cee6f0de98ad54ecc7daa853eac016ee566b0c1ae52d6320a938"),
    "source_freeze": reference(fifth.FREEZE, "3fcc99145992168dcbb6a344173231499d1f4794c2f9e46c3592dcc8edeba359"),
    "root_stop": reference(fifth.EPOCH / "root-stopped-completion-observed-001.json",
                           "123e8f810ff45cba9163f9e08b018c1c2c44f022a76927d1cd8b78ead4700e8f"),
    "typed_diagnosis": reference(CAMPAIGN / "engineering/r50-e5-stopped-typed-diagnosis-001.json",
                                  "507b555b2a64d901fb350e0b65a39cbd9e72918e6ef743c3ff653dfc042a6f48"),
    "exact_known_owned": reference(CAMPAIGN / "engineering/r50-e5-partial-exact-owned-absence-001.json",
                                    "bffb903251eb9252302e64b16f7d360e576f31917bc5ca5fde7db002dca67be5"),
    "partial_science": reference(CAMPAIGN / "experiment-memory/round-050-candidate-memory-e5-partial-public-assessment-001.json",
                                  "01e4b2214d55fdceb370140ba675d247c4ab9eb666c250733ea59d71268ea6b4"),
    "root_science_readback": reference(fifth.EPOCH / "candidate-memory-partial-science-root-readback-001.json",
                                        "0aab75c9d415c400c4ab5482666d5f825219fe764f2aa9c01fc13f8b9e090224"),
}
SCOPE = reference(fifth.EPOCH / "two-remaining-continuation-scope-independent-review-001.json",
                  "88492bae80cd78233a2f60ff512a52975cbf78ccbd2955593d7367f0efdbde31")
ROOT_SCOPE = reference(fifth.EPOCH / "two-remaining-scope-root-readback-001.json",
                       "740f8d2aa0e73b041f8cdc2c8077fee8fb397977de5063d6f1f5866affbfdf79")
EQUIPMENT_SOURCES = {
    "src/agent_memory_lab/execution/owned_pytest_startup.py": "04603ad3448df483ba1be14c7c39d5234aadbfd700da0421f7fa76f1342ac469",
    "src/agent_memory_lab/execution/owned_pytest_temp.py": "0f7b05d81b83fe8352297f6445c09d667ef484d6dc1890c21d40d3d8e46132c0",
    "tools/personal_memory/mechanism_pytest_temp_bindings_v2.py": "cb9ccd518d405842f93fd033d5ff7d80885f0eaa45eb3346244b0e820704ab2b",
}
POLICY_SOURCE = "tools/personal_memory/mechanism_pytest_temp_bindings_v2.py"
QUALIFICATION_WORK = Path("/private/tmp/aml-xarray-pytest-isolation-green-004")
QUALIFICATION_OUT = CAMPAIGN / "engineering/pytest-temp-isolation-green-run-004"
EQUIPMENT = {
    "base_environment_sha256": "cdab56934f8bd41f2d510982863bbca05cf1cee2da38ffae37a22bbe9b0cc404",
    "capsule_path": str(QUALIFICATION_WORK / "extension-capsule"),
    "plugin_sha256": EQUIPMENT_SOURCES["src/agent_memory_lab/execution/owned_pytest_temp.py"],
    "startup_sha256": EQUIPMENT_SOURCES["src/agent_memory_lab/execution/owned_pytest_startup.py"],
    "extension_manifest": reference(QUALIFICATION_OUT / "pytest-temp-extension.json",
                                    "7ef0dc87bc05e8f971a6e0522493831c2b0b7d00872ca961b08a662c4297ee84"),
    "policy_source": reference(POLICY_SOURCE, EQUIPMENT_SOURCES[POLICY_SOURCE]),
    "qualification_result": reference(QUALIFICATION_OUT / "result.json",
                                       "b3a66d7cd65cd5608ee6c4ddcd2729a5dc9edcdcd7b17d7df776406337294615"),
    "qualification_root_readback": reference(CAMPAIGN / "engineering/pytest-temp-isolation-actual-root-readback-004.json",
                                              "7fbc2af68fb8679a0dc56128626f375d2a9518c5f0a693359934a09637d7af18"),
    "qualification_independent_readback": reference(CAMPAIGN / "engineering/pytest-temp-isolation-independent-actual-readback-004.json",
                                                     "c522a5dde8d744c3b4fa219487b26a7c355e4d6ad906e1b2cbd97d29b97db0f5"),
}
check_capacity = second.check_capacity
verify_round_archive = second.verify_round_archive
execution_coordinates = third.execution_coordinates
expected_cell_request = second.expected_cell_request
verify_owned_waits = fifth.verify_owned_waits
_settled_row = third._settled_row


def _stable_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def suffix_cells(plan):
    return fifth.suffix_cells(plan)[1:]


def verify_original_previews(plan):
    # The original E5 validator binds the byte-exact original preview and role exposure.
    remaining = fifth.verify_original_previews(plan)[2:]
    scope = load(SCOPE)
    for cell, protected in zip(suffix_cells(plan), scope["remaining_original_unstarted_cells"], strict=True):
        require(protected["cell_id"] == cell["cell_id"] and protected["T"] is protected["R"] is None
                and protected["actual_submission_observed"] is False,
                "a previously executed condition cannot be admitted")
        # This is the independent scope's own canonical cell hash convention.
        require(sha256(json.dumps(cell, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                == protected["full_original_cell_row_sha256"], "original entire cell differs")
        for role, witness in zip(ROLES, protected["frozen_previews"], strict=True):
            checked = next(row for row in remaining if row["cell_id"] == cell["cell_id"] and row["role"] == role)
            exposure = cell["case"]["exposure"][cell["arm"]][role]
            require(witness["role"] == role and witness["actual_submission_observed"] is False
                    and witness["preview"] == checked["preview"]
                    and witness["effective_stdin_sha256"] == checked["effective_stdin_sha256"]
                    and witness["packet_bytes"] == checked["packet_bytes"]
                    and witness["packet_sha256"] == exposure["sha256"]
                    and len(load(checked["preview"])["input"].encode("utf-8")) == witness["full_stdin_utf8_bytes"],
                    "one of the four original exact stdin commitments differs")
    return remaining


def _require_no_forbidden_suffix_paths():
    require(all(_directory_unstarted(fifth.SUFFIX / "cells" / cell) for cell in SUFFIX_ORDER)
            and all(_directory_unstarted(SUFFIX / "cells" / cell) for cell in HOLES),
            "a protected or previously unstarted physical slot was registered in the wrong epoch")
    folder = absolute(SUFFIX / "cells")
    if not _directory_unstarted(folder):
        require(folder.is_dir() and folder.resolve(strict=True) == folder, "suffix cells directory must be ordinary")
        names = {entry.name for entry in folder.iterdir()}
        require(names == set(SUFFIX_ORDER[:len(names)]), "suffix registered an unordered or extra condition")


def _approval(ref):
    require(Path(ref["path"]).is_relative_to(CAMPAIGN), "approval evidence escaped this campaign")
    return _verify(ref)


def engineering_decision():
    doc = load(ENGINEERING)
    require(doc["schema"] == "personal-memory/prompt-rsi-r50-three-segment-continuation-engineering-decision/v1"
            and doc["status"] == "AUTHOR_NEW_E6_BRIDGE_REPORTER_AND_TESTS_ONLY_NO_NATIVE_GO"
            and doc["issuer"] == "/root" and doc["authority"] == AUTHORIZATION
            and doc["round"] == ROUND and doc["global_round"] == ROUND + 10
            and doc["new_unit_source"] == str(UNIT_SOURCE) and set(doc["new_sources"]) == set(map(str, SOURCE_PATHS))
            and doc["remaining_order"] == list(SUFFIX_ORDER) and doc["two_protected_R50_cells"] == list(HOLES)
            and doc["qualified_equipment_sources"] == EQUIPMENT_SOURCES
            and doc["base_environment_sha256"] == EQUIPMENT["base_environment_sha256"]
            and doc["original_candidate_protocol_sha256"] == fifth.CANDIDATE
            and doc["original_card_packet_sha256"] == fifth.CARD
            and doc["frozen_model"] == fifth.MODEL
            and doc["native_dispatch_authorized"] is doc["new_environment_qualification_authorized"] is False,
            "engineering-only authorization is not admission or dispatch GO")
    for ref in doc["evidence"].values():
        _approval(ref)
    return doc


def _physical_pin(path, pin, *, mode=None):
    require(path.is_absolute() and path.resolve(strict=True) == path, "noncanonical qualified physical path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and (mode is None or stat.S_IMODE(info.st_mode) == mode),
                "qualified physical input mode or type differs")
        digest = sha256()
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(part)
    require(digest.hexdigest() == pin, "qualified physical input bytes differ")


def verify_equipment(environment):
    base = load(environment)
    require(environment["sha256"] == EQUIPMENT["base_environment_sha256"], "the original cdab environment differs")
    extension = load(EQUIPMENT["extension_manifest"])
    require(extension == {"schema": "personal-memory/owned-pytest-temp-extension/v1",
                          **{key: EQUIPMENT[key] for key in ("base_environment_sha256", "capsule_path",
                                                           "plugin_sha256", "startup_sha256")}},
            "only the actual qualified two-file capsule may be used")
    result = load(EQUIPMENT["qualification_result"])
    root = load(EQUIPMENT["qualification_root_readback"])
    independent = load(EQUIPMENT["qualification_independent_readback"])
    require(result["effective_temp_extension"] == EQUIPMENT["extension_manifest"]
            and result["actual_pytest_calls_attested_on_success"] == root["actual_public_pytest_calls"] == 4
            and result["provider_calls"] == result["observed_model_or_E6_roles"] == 0
            and root["issuer"] == "/root" and root["result"] == independent["subject"] == EQUIPMENT["qualification_result"]
            and root["all_three_original_guards_green"] is True and root["known_queries_all_ESRCH"] == 26
            and root["SDK_inner_shell_propagation_observed"] is root["complete_unmediated_coverage_claimed"] is False
            and independent["issuer"] == "/root/fresh_applicability_review" and independent["required_changes"] == []
            and independent["status"] == "VERIFIED_BOUNDED_PUBLIC_QUALIFICATION_CURRENT_LOCAL_ROUTES_ONLY"
            and independent["native_dispatch_authorized"] is False
            and all(result["new_source_pins"][path] == root["current_source_pins"][path]
                    == independent["current_five_source_pins"][path] == pin for path, pin in EQUIPMENT_SOURCES.items()),
            "local public qualification is incomplete or detached")
    _approval(root["independent_known_owned_readback"])
    for path, digest in EQUIPMENT_SOURCES.items():
        _verify(reference(path, digest))
    capsule = Path(EQUIPMENT["capsule_path"])
    properties = ((capsule.parent, 0o700), (capsule, 0o555))
    require(all(path.resolve(strict=True) == path and stat.S_ISDIR(path.lstat().st_mode)
                and stat.S_IMODE(path.lstat().st_mode) == mode and path.lstat().st_uid == os.getuid()
                for path, mode in properties), "the retained qualification capsule is not the qualified ordinary directory")
    files = {"sitecustomize.py": EQUIPMENT["startup_sha256"], "aml_owned_pytest_temp.py": EQUIPMENT["plugin_sha256"]}
    require({entry.name for entry in capsule.iterdir()} == set(files)
            and result["capsule_files"] == [reference(capsule / name, digest) for name, digest in files.items()],
            "retained qualification capsule inventory differs")
    for name, pin in files.items():
        _physical_pin(capsule / name, pin, mode=0o444)
    # Physical proofs are the exact immutable map in the 004 receipt, separately from approval references.
    # A path from a caller's admission is never used to extend that map.
    host = {**base["file_pins"], **base.get("check_sandbox_prefix_absolute_file_pins", {})}
    current_pytest = Path(base["python_path"]).parents[1] / "lib/python3.11/site-packages/_pytest"
    allowed_current = {Path("/usr/bin/git"), *(current_pytest / name for name in ("tmpdir.py", "pathlib.py", "legacypath.py"))}
    retained = root["raw_refs"]
    require(len(retained) == 456, "qualification raw roster differs")
    for name, pin in retained.items():
        path = Path(name)
        if path.is_absolute():
            require((name in host and host[name] == pin) or path in allowed_current
                    or path.is_relative_to(QUALIFICATION_WORK), "unexpected qualification physical reference")
            _physical_pin(path, pin)
        else:
            _verify(reference(path, pin))
    return extension


def expected_freeze(original):
    previous = fifth.verify_freeze(E5_INPUTS["source_freeze"], original)
    new = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    require(not (previous["paid_sources"].keys() & (new.keys() | EQUIPMENT_SOURCES.keys()))
            and not (new.keys() & EQUIPMENT_SOURCES.keys()), "E6 source set overlaps its prior epoch")
    paid = {**previous["paid_sources"], **new, **EQUIPMENT_SOURCES}
    require(len(paid) == len({Path(path).name for path in paid}), "source archive needs unique file names")
    return {"schema": SCHEMAS["source-freeze"], "original_plan": ORIGINAL_INPUTS["plan"],
            "prior_freeze": E5_INPUTS["source_freeze"], "paid_sources": paid,
            "auxiliary_sources": previous["auxiliary_sources"], "qualified_equipment": EQUIPMENT,
            "source_archive": {path: reference(EPOCH / "source-archive-001" / Path(path).name, pin)
                               for path, pin in paid.items()}}


def verify_freeze(ref, original):
    freeze = load(ref, FREEZE)
    require(freeze == expected_freeze(original), "E6 source or qualified equipment differs from the exact freeze")
    for table in (freeze["paid_sources"], freeze["auxiliary_sources"]):
        for path, pin in table.items():
            _verify(reference(path, pin))
    for archived in freeze["source_archive"].values():
        _verify(archived)
    return freeze


def _verify_second_stop(original, scope):
    docs = {key: load(ref) for key, ref in E5_INPUTS.items()}
    closed, stop, root = (docs[key] for key in ("closed", "stopped_audit", "root_stop"))
    diagnosis, guard, owned = (docs[key] for key in ("typed_diagnosis", "guard", "exact_known_owned"))
    launch, request, awake_start, awake = (docs[key] for key in ("launch", "request", "awake_request", "awake_closed"))
    proof = stop["registered_prefix_observations"]
    refs = root["refs"]
    waits = root["root_observed_completions"]
    require(root["issuer"] == "/root" and root["status"] == "ACTUAL_STOPPED_SEGMENT_WAITS_AND_BOUNDED_OWNED_EVIDENCE_ONLY"
            and root["permanent_T"] is root["permanent_R"] is None and root["formal_evaluation_attempts"] == 0
            and root["no_started_cell_retry"] is True
            and root["old_outer_active_cleanup_unverified_preserved"] is True
            and root["new_E5_outer_active_cleanup_unverified_preserved"] is True
            and root["native_dispatch_authorized"] is False
            and tuple(waits[key]["os_exit"] for key in ("controller", "awake", "close_suffix")) == (1, 0, 1)
            and all(type(waits[key]["session"]) is int and waits[key]["session"] > 0
                    and re.fullmatch(r"[a-f0-9]{6,64}", waits[key]["completion_chunk_id"])
                    for key in ("controller", "awake", "close_suffix"))
            and all(refs[key] == E5_INPUTS[key] for key in
                    ("request", "closed", "stopped_audit", "guard", "launch", "awake_request", "awake_closed",
                     "source_freeze", "typed_diagnosis", "admission"))
            and refs["partial_exact_owned"] == E5_INPUTS["exact_known_owned"] and refs["launch_go"] == E5_INPUTS["go"],
            "second STOP must retain its actual controller/awake/close waits and pinned scopes")
    require(closed["schema"] == fifth.SUFFIX_SCHEMA and closed["status"] == stop["controller_status"] == "stopped_execution_exception"
            and closed["error_type"] == "LearningProductionSourceError"
            and closed["active_or_partial_cell"] == stop["partial_or_unverified_cell"] == HOLES[1]
            and closed["cells"] == stop["independently_observed_registered_prefix"] == []
            and closed["decision"]["targets"] == dict.fromkeys(ORDER)
            and closed["decision"]["protocol_adoption"] == "inconclusive"
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False
            and stop["status"] == "blocked_stopped_or_unverified_suffix" and stop["active_cleanup_unverified"] is True
            and stop["score_claim_made"] is False and stop["credit"] == {"state": "not_confirmed"}
            and stop["suffix_request"] == E5_INPUTS["request"] and stop["suffix_closed"] == E5_INPUTS["closed"]
            and closed["source_guard_diagnostic"] == stop["source_guard_diagnostic"] == E5_INPUTS["guard"]
            and closed["source_guard_diagnostic_status"] == stop["source_guard_diagnostic_status"] == "classified_original_guard_stop",
            "a second physical STOP cannot become a completed formal run")
    admission_ref, e5, _, _ = fifth.verify_admission()
    require(admission_ref == E5_INPUTS["admission"] and e5 == docs["admission"]
            and fifth.verify_go(E5_INPUTS["go"]["sha256"], admission_ref, e5) == E5_INPUTS["go"]
            and request["launch_go"] == E5_INPUTS["go"] and request["schema"] == SCHEMA
            and e5["source_freeze"] == E5_INPUTS["source_freeze"]
            and request["plan_path"] == refs["plan"]["path"] == e5["plan"]["path"]
            and request["plan_sha256"] == closed["plan_sha256"] == refs["plan"]["sha256"] == e5["plan"]["sha256"],
            "actual stopped second segment must bind its original admission, GO and source freeze")
    _verify(refs["plan"], fifth.PLAN)
    waits_proof = proof["actual_waits"]
    verify_owned_waits(proof, {
        **waits_proof, "suffix_closed": E5_INPUTS["closed"], "suffix_request": E5_INPUTS["request"],
        "launch_go": E5_INPUTS["go"], "plan": e5["plan"],
    }, request, launch, awake_start, awake)
    require(waits_proof["controller_exec_session"] == waits["controller"]["session"]
            and waits_proof["awake_exec_session"] == waits["awake"]["session"]
            and waits_proof["controller_os_exit"] == 1 and waits_proof["awake_helper_os_exit"] == 0
            and proof["checker_queries"] == proof["evaluator_queries"] == []
            and owned["old_three_top_queries_consumed_not_repeated"] == proof
            and owned["E5_stopped_audit"] == E5_INPUTS["stopped_audit"]
            and owned["typed_diagnosis"] == E5_INPUTS["typed_diagnosis"], "second STOP known ownership is detached")
    observed, diagnostic_status = first.guard_diagnostic(
        fifth.SUFFIX / "source-guard-stop.json", error_type=closed["error_type"], controller_status=closed["status"],
        identity=first.cell_identity(original, original["cells"][1]),
        guard_pin=docs["source_freeze"]["auxiliary_sources"][str(GUARD_SOURCE)])
    require(observed == E5_INPUTS["guard"] and diagnostic_status == "classified_original_guard_stop"
            and guard["reason"] == "LINK_OR_SPECIAL_ENTRY" and guard["phase"] == "candidate_initial_hash_after_roles"
            and guard["guard_substage"] == "entry_type_check"
            and guard["entry_identity"] is guard["source_root_identity_sha256"] is None
            and diagnosis["guard_classification"]["genuine_cause"] == "unknown",
            "second protected guard result does not identify its offending entry")
    partial = _verify_e5_partial_science(docs)
    row = _e5_partial_row(original, diagnosis, owned, scope)
    for path, pin in diagnosis["verified_typed_public_raw_sha256"].items():
        _verify(reference(path, pin))
    for path, pin in partial["raw_input_sha256"].items():
        _verify(reference(path, pin))
    return row


def _verify_e5_partial_science(docs):
    partial, readback = (docs[key] for key in ("partial_science", "root_science_readback"))
    formal = partial["formal"]
    require(partial["schema"] == "personal-memory/prompt-rsi-partial-public-assessment/v1"
            and partial["status"] == "VERIFIED_PARTIAL_PUBLIC_AND_TYPED_STOP_READBACK"
            and formal["T"] is formal["R"] is formal["formal_score_receipt"] is None
            and formal["formal_attempts"] == 0 and formal["scored_cell"] is False
            and readback["issuer"] == "/root" and readback["status"] == "VERIFIED_PARTIAL_PUBLIC_SCIENCE_AND_TYPED_STOP_READBACK"
            and readback["partial_science"] == E5_INPUTS["partial_science"]
            and readback["exact_owned_scope"] == E5_INPUTS["exact_known_owned"]
            and readback["typed_diagnosis"] == E5_INPUTS["typed_diagnosis"] and readback["root_stop_observed"] == E5_INPUTS["root_stop"]
            and readback["formal"] == formal and readback["registered_validation"] == partial["publication_registered_validation"]
            and readback["permanent_unscored_no_retry"] is True and readback["native_dispatch_authorized"] is False
            and all(doc["round"] == ROUND and doc["global_round"] == ROUND + 10 and doc["cell_id"] == HOLES[1]
                    for doc in (partial, readback)), "second partial scientific evidence cannot confer a score")
    return partial


def _e5_partial_row(original, diagnosis, owned, scope):
    cell = original["cells"][1]
    directory = fifth.SUFFIX / "cells" / HOLES[1] / "xarray/memory"
    active = diagnosis["active_candidate_memory"]
    require(active["cell_id"] == HOLES[1] and active["started_cell_never_retry"] is True
            and active["T"] is active["R"] is None and type(active["formal_evaluation_attempts_registered"]) is int
            and active["formal_evaluation_attempts_registered"] == 0,
            "a stopped second segment is not formally scored")
    require(load(diagnosis["references"]["active_cell_request"], directory / "request.json") == expected_cell_request(cell)
            and all(_directory_unstarted(directory / name) for name in ("evaluation", "result.json", "independent-audit.json"))
            and all(_directory_unstarted(fifth.SUFFIX / name) for name in ("controller-closure.json", "independent-owned-closure.json")),
            "the second STOP unexpectedly has formal or clean-closure artifacts")
    roles, checkers = {}, []
    for role, witness in zip(ROLES, scope["new_E5_actual_role_bindings"], strict=True):
        info = active["role_receipts"][role]
        ref = info["terminal"]
        terminal = load(ref, directory / f"{role}.json")
        exposure = cell["case"]["exposure"]["memory"][role]
        require(witness["role"] == terminal["role"] == role and witness["terminal"] == ref
                and terminal["provider"] == "codex" and all(terminal[key] == value for key, value in fifth.MODEL.items())
                and terminal["completed"] is terminal["stdin_submitted"] is terminal["jsonl_complete"] is True
                and terminal["exit_code"] == witness["actual_role_exit"] == 0
                and terminal["owned_process_group_absent"] is True and terminal["stop_cause"] is None
                and terminal["credit_observation"] == "not_observed"
                and terminal["stdin_sha256"] == exposure["stdin_sha256"] == witness["stdin_sha256"] == info["actual_stdin_sha256"]
                and terminal["memory_sha256"] == exposure["sha256"] == witness["packet_sha256"] == fifth.CARD
                and exposure["bytes"] == witness["packet_bytes"] == 3603
                and terminal["thread_sha256s"] == witness["thread_sha256s"] == info["thread_sha256s"]
                and len(terminal["thread_sha256s"]) == 1, "second STOP lost an actual role, original card or distinct thread")
        projection, journal = (info[key] for key in ("public_SAFE_projection", "registered_journal"))
        _verify(projection, directory / "validation" / f"{role}-validation.json")
        require(projection["sha256"] == terminal["validation_receipt_sha256"], "partial role projection is detached")
        _verify(journal, directory / "verification" / role / "manifest.json")
        _verify(info["saved_session_start"], directory / "verification" / role / "events/000001.json")
        checkers.extend(first._checker_ids(directory, role, journal["sha256"], original))
        roles[role] = {"stdin_submitted": True, "thread_sha256s": terminal["thread_sha256s"],
                       "receipt_sha256": ref["sha256"],
                       "packet": {"memory_ids": exposure["card_source_ids"], "content_sha256": fifth.CARD}}
    actual = {(row["role"], row["run"], row["kind"], row["id"]) for row in owned["registered_partial_checker_queries"]}
    expected = {(role, run, kind, value) for role, run, _, pid, pgid, _ in checkers
                for kind, value in (("pid", pid), ("pgid", pgid))}
    require(len(checkers) == 4 and len(actual) == len(owned["registered_partial_checker_queries"]) == 8
            and actual == expected and all(_absent(row) for row in owned["registered_partial_checker_queries"])
            and owned["all_exact_saved_workspace_coordinates_absent"] is True
            and len(owned["exact_saved_workspace_queries"]) == 2
            and all(row["absent"] is True and row["result"] == "ENOENT" for row in owned["exact_saved_workspace_queries"])
            and owned["exact_native_numeric_PID_independently_available"] is False
            and owned["global_resource_enumeration"] is owned["full_native_grants_or_unmediated_streams_claimed"] is False,
            "partial ownership remains the four real checker groups and two exact saved paths only")
    return {"cell_id": HOLES[1], "protocol": "candidate", "arm": "memory", "status": UNSCORED,
            "target": None, "regression": None, "formal_attempts": 0, "credit_stop": False, "roles": roles,
            "owned_absence_verified": False, "partial_owned_scope": E5_INPUTS["exact_known_owned"], "cause": "unknown",
            "native_numeric_pid_independently_available": False}


def protected_original():
    authority = engineering_decision()
    original, old_rows = fifth.protected_original()
    scope, readback = load(SCOPE), load(ROOT_SCOPE)
    first_science = fifth.verify_partial_science(ORIGINAL_INPUTS["partial"], ORIGINAL_INPUTS["partial_root_read"])
    require(readback["issuer"] == "/root" and readback["independent_scope"] == SCOPE
            and readback["status"] == "READ_COMPLETE_SCOPE_ONLY_NO_ENGINEERING_OR_NATIVE_GO"
            and readback["original_incumbent_none_partial_science"] == ORIGINAL_INPUTS["partial"]
            and readback["original_incumbent_none_Root_science"] == ORIGINAL_INPUTS["partial_root_read"]
            and readback["candidate_memory_partial_science"] == E5_INPUTS["partial_science"]
            and readback["candidate_memory_Root_science"] == E5_INPUTS["root_science_readback"]
            and readback["all553_raw_refs_fresh_match"] is True and readback["all_two_original_full_cell_rows_match"] is True
            and readback["history_threads"] == scope["actual_total_distinct_history_threads"] == STOPPED_THREADS
            and readback["thread_set_sha256"] == scope["new_thread_set_sha256"]
            and scope["issuer"] == "/root/fresh_applicability_review"
            and scope["only_possible_unstarted_cell_order"] == list(SUFFIX_ORDER)
            and scope["native_dispatch_authorized"] is readback["native_dispatch_authorized"] is False
            and first_science["formal"]["formal_attempts"] == 0
            and authority["evidence"]["actual_original_two_remaining_scope"] == SCOPE
            and authority["evidence"]["Root_two_remaining_scope"] == ROOT_SCOPE,
            "independently checked two-cell scope and both science readbacks must remain immutable")
    refs = scope["raw_input_sha256"]
    require(len(refs) == scope["raw_distinct_paths_verified"] == 553, "two-cell scope raw roster differs")
    for path, pin in refs.items():
        _verify(reference(path, pin))
    second_row = _verify_second_stop(original, scope)
    verify_original_previews(original)
    _require_no_forbidden_suffix_paths()
    return original, [*old_rows, second_row]


def bind_history_prefix(earlier, rows, accounting):
    require(len(earlier) == fifth.STOPPED_THREADS and first._cell_ids(rows) == HOLES,
            "the E5 prefix already includes the first stopped role pair")
    for row in rows:
        require(row["status"] == UNSCORED and row["target"] is row["regression"] is None
                and type(row["formal_attempts"]) is int and row["formal_attempts"] == 0
                and len(first._threads([row])) == 2,
                "both protected conditions require two actual role receipts and zero formal attempts")
    require(accounting["physical_started"] == STOPPED_STARTS and accounting["formal_scored"] == 192
            and accounting["campaign_actual_role_terminals"] == STOPPED_THREADS - HISTORICAL_ROLES
            and accounting["all_actual_unique_threads"] == STOPPED_THREADS
            and accounting["permanent_guard_UNKNOWN_cells"] == len(PERMANENT_HOLES)
            and accounting["distinct_guard_affected_logical_rounds"] == len({row["round"] for row in PERMANENT_HOLES})
            and accounting["R50_remaining_never_started_cells"] == len(SUFFIX_ORDER), "unchanged accounting scope differs")
    require(first._threads(rows[:1]) <= earlier, "the first STOP has already been counted")
    threads = first._with_fresh(earlier, rows[1:])
    require(len(threads) == STOPPED_THREADS, "expected two additional E5 threads")
    check_capacity(STOPPED_STARTS, len(threads) - HISTORICAL_ROLES, len(SUFFIX_ORDER))
    return threads


def prefix_threads():
    _, rows = protected_original()
    return bind_history_prefix(fifth.prefix_threads(), rows, load(ENGINEERING)["actual_pre_E6_accounting"])


def expected_suffix_plan(original):
    return {"schema": SUFFIX_SCHEMA, "authority": AUTHORIZATION, "engineering": ENGINEERING,
            "round": ROUND, "global_round": ROUND + 10,
            "original_plan": ORIGINAL_INPUTS["plan"], "original_stopped_inputs": ORIGINAL_INPUTS,
            "second_stopped_inputs": E5_INPUTS, "two_remaining_scope": SCOPE, "scope_root_readback": ROOT_SCOPE,
            "execute_cell_ids": list(SUFFIX_ORDER), "permanent_unscored_cells": list(HOLES),
            "original_cell_rows": suffix_cells(original), "full_previews": verify_original_previews(original),
            "original_card": original["original_card"], "environment": original["environment"],
            "qualified_equipment": EQUIPMENT, "model": original["model"],
            "budgets_seconds": {"solver": 900, "review_reserve": 240, "evaluation": 180},
            "primary_limit": 400, "native_role_limit": 800, "regression": "observation_only"}


def verify_admission():
    original, rows = protected_original()
    ref = file_ref(ADMISSION)
    doc = load(ref, ADMISSION)
    require(doc["schema"] == SCHEMAS["admission"] and doc["issuer"] == "/root"
            and doc["status"] == "ADMIT_ORIGINAL_UNSTARTED_R50_TWO_CELLS_ONLY"
            and doc["authority"] == AUTHORIZATION and doc["engineering"] == ENGINEERING
            and doc["two_remaining_scope"] == SCOPE and doc["scope_root_readback"] == ROOT_SCOPE
            and doc["suffix_order"] == list(SUFFIX_ORDER) and doc["permanent_unscored_cells"] == list(HOLES)
            and doc["qualified_equipment"] == EQUIPMENT
            and doc["original_science"] == [ORIGINAL_INPUTS["partial"], E5_INPUTS["partial_science"]]
            and doc["root_science_readbacks"] == [ORIGINAL_INPUTS["partial_root_read"], E5_INPUTS["root_science_readback"]],
            "a separate Root admission for the original two unstarted conditions is required")
    load(AUTHORIZATION)
    require(load(doc["plan"], PLAN) == expected_suffix_plan(original), "admission changed the frozen conditions")
    verify_freeze(doc["source_freeze"], original)
    verify_equipment(original["environment"])
    return ref, doc, original, rows


def _static_review(ref, unit_source, paid_sources):
    static = load(ref, STATIC_REVIEW)
    require(static["engineering"] == ENGINEERING and static["schema"] == SCHEMAS["source-test-independent-static-review"]
            and static["status"] == "STATIC_VERIFIED_SOURCE_AND_TESTS_ONLY"
            and static["issuer"] == "/root/fresh_applicability_review" and static["native_dispatch_authorized"] is False
            and static["unit_source"] == unit_source and static["qualified_equipment_sources"] == EQUIPMENT_SOURCES
            and static["new_source_sha256"] == {str(path): paid_sources[str(path)] for path in SOURCE_PATHS},
            "static evidence must cover exact E6 sources, unit module and unchanged qualification equipment")


def _unit_outputs(unit):
    require(set(unit["actual_output_refs"]) == {"stdout", "stderr", "junit"}, "whole unit stdout/stderr/JUnit required")
    for evidence in unit["actual_output_refs"].values():
        require(Path(evidence["path"]).is_relative_to(EPOCH), "unit output escaped E6")
        _verify(evidence)


def verify_metadata_preparation(ref):
    """Read the pre-plan authorization and observed unit result, before a plan/freeze can exist."""
    engineering_decision()
    doc = load(ref, METADATA_AUTH)
    require(doc["schema"] == SCHEMAS["metadata-prepare-authorization"] and doc["issuer"] == "/root"
            and doc["status"] == "AUTHORIZE_EXACT_PROVIDER_FREE_E6_METADATA_REPLAY_ONLY"
            and doc["engineering"] == ENGINEERING and doc["authority"] == AUTHORIZATION
            and doc["qualified_equipment"] == EQUIPMENT and doc["native_dispatch_authorized"] is False,
            "metadata preparation needs a separate actual Root authorization")
    unit = load(doc["unit_execution"], UNIT_EXECUTION)
    unit_source = file_ref(UNIT_SOURCE)
    paid = {str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}
    _static_review(doc["independent_static_review"], unit_source, paid)
    third.validate_unit_green_counts(unit)
    require(unit["schema"] == SCHEMAS["unit-execution"] and unit["status"] == "verified_provider_free_entire_unit_module"
            and unit["issuer"] == "/root" and unit["selection"] == "entire_explicit_test_module"
            and unit["unit_source"] == unit_source and unit["engineering"] == ENGINEERING
            and unit["independent_static_review"] == doc["independent_static_review"]
            and unit["new_source_sha256"] == paid and unit["qualified_equipment_sources"] == EQUIPMENT_SOURCES
            and unit["native_dispatch_authorized"] is False and second._observed_zero_exit(unit)
            and type(unit["provider_Docker_eval_or_auth_calls"]) is int and unit["provider_Docker_eval_or_auth_calls"] == 0,
            "metadata may be prepared after an actual provider-free entire new unit run only")
    _unit_outputs(unit)
    return doc


def verify_go(pin, admission_ref, admission):
    from .mechanism_campaign_reporting import authorization

    ref = reference(GO, pin)
    go = load(ref, GO)
    green = load(go["green_evidence"], GREEN)
    require(go["schema"] == SCHEMAS["launch-go"] and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["issuer"] == "/root" and go["admission"] == admission_ref
            and go["suffix_order"] == list(SUFFIX_ORDER)
            and go["plan"] == green["plan"] == admission["plan"]
            and go["source_freeze"] == green["source_freeze"] == admission["source_freeze"]
            and go["qualified_equipment"] == green["qualified_equipment"] == EQUIPMENT
            and green["schema"] == SCHEMAS["prelaunch-green"] and green["issuer"] == "/root"
            and green["status"] == "verified_local_prelaunch_green", "one exact E6 execution requires new Root GO")
    authorization(AUTHORIZATION)
    _verify(green["unit_source"], UNIT_SOURCE)
    freeze = load(admission["source_freeze"], FREEZE)
    static_ref = go["independent_static_review"]
    require(static_ref == green["independent_static_review"]
            and green["observer_source"] == reference(second.SOURCE_SET, freeze["paid_sources"][str(second.SOURCE_SET)]),
            "GO detached from the static review or observer source")
    _static_review(static_ref, green["unit_source"], freeze["paid_sources"])

    docs = {}
    for key in ("unit_green", "metadata_green", "independent_review"):
        evidence = go[key]
        require(evidence == green[key] and Path(evidence["path"]).is_relative_to(EPOCH), "proof belongs to another epoch")
        doc = load(evidence)
        require(doc["schema"] == SCHEMAS[key.replace("_", "-")] and doc["plan"] == admission["plan"]
                and doc["source_freeze"] == admission["source_freeze"], "proof belongs to another plan or freeze")
        docs[key] = doc
    unit, meta, independent = (docs[key] for key in ("unit_green", "metadata_green", "independent_review"))
    third.validate_unit_green_counts(unit)
    preparation = verify_metadata_preparation(meta["preparation_authorization"])
    require(unit["status"] == "verified_provider_free_unit_green" and unit["issuer"] == "/root"
            and unit["selection"] == "entire_explicit_test_module" and unit["unit_source"] == green["unit_source"]
            and unit["unit_execution"] == preparation["unit_execution"] and preparation["independent_static_review"] == static_ref
            and unit["actual_output_refs"] == load(preparation["unit_execution"], UNIT_EXECUTION)["actual_output_refs"]
            and meta["status"] == "verified_exact_prelaunch_metadata" and meta["issuer"] == "/root"
            and meta["original_plan"] == ORIGINAL_INPUTS["plan"] and meta["previous_threads_checked"] == STOPPED_THREADS
            and meta["qualified_equipment"] == EQUIPMENT
            and meta["cold_and_warm_raw_replay_verified"] is True
            and meta["full_previews"] == load(admission["plan"], PLAN)["full_previews"]
            and meta["paid_source_count"] == meta["archive_count"] == len(freeze["paid_sources"])
            and independent["status"] == "verified_independent_dispatch_scope"
            and independent["issuer"] == "/root/fresh_applicability_review"
            and independent["admission"] == admission_ref and independent["unit_green"] == go["unit_green"]
            and independent["metadata_green"] == go["metadata_green"]
            and independent["qualified_equipment"] == EQUIPMENT
            and independent["only_original_unstarted_cell_ids"] == list(SUFFIX_ORDER)
            and independent["permanent_unscored_cells"] == list(HOLES)
            and independent["original_science"] == admission["original_science"]
            and independent["root_science_readbacks"] == admission["root_science_readbacks"]
            and all(second._observed_zero_exit(doc) and type(doc["provider_Docker_eval_or_auth_calls"]) is int
                    and doc["provider_Docker_eval_or_auth_calls"] == 0 for doc in (unit, meta)),
            "actual full unit run, source replay and independent scoped review are required")
    _verify_replays(meta, admission, freeze)
    _unit_outputs(unit)
    return ref


def _verify_replays(meta, admission, freeze):
    warm = load(meta["cold_and_warm_proof"], EPOCH / "metadata-readback-001.json")
    fresh = load(meta["fresh_process_proof"], EPOCH / "metadata-fresh-process-readback-001.json")
    stable = {"plan": admission["plan"], "source_freeze": admission["source_freeze"],
              "full_previews": meta["full_previews"], "previous_threads_checked": STOPPED_THREADS,
              "qualified_equipment": EQUIPMENT, "archive_count": len(freeze["source_archive"])}
    require(warm["schema"] == fresh["schema"] == SCHEMAS["metadata-readback"]
            and warm["kind"] == "cold_and_warm_replay" and fresh["kind"] == "independent_fresh_process_replay"
            and warm["stable"] == fresh["stable"] == stable and warm["actual_cold_and_warm_match"] is True
            and warm["preparation_authorization"] == fresh["preparation_authorization"] == meta["preparation_authorization"]
            and warm["tool_wait"] != fresh["tool_wait"]
            and fresh["no_materialization"] is True and fresh["prior_warm_proof"] == meta["cold_and_warm_proof"]
            and fresh["actual_fresh_match"] is True and meta["fresh_process_replay_verified"] is True
            and all(second._observed_zero_exit(proof) and proof["runtime_or_model_calls"] == 0
                    and proof["source_and_archive_raw_match"] is True
                    for proof in (warm, fresh)), "fresh replay must actually match the exact frozen metadata")


def suffix_results(closed, admission, *, allow_stopped=False):
    require(closed["qualified_equipment"] == EQUIPMENT, "E6 closed report lost its equipment scope")
    return isolated(second.suffix_results, SUFFIX_SCHEMA=SUFFIX_SCHEMA, SUFFIX_ORDER=SUFFIX_ORDER, SUFFIX=SUFFIX)(
        closed, admission, allow_stopped=allow_stopped)


def protected_decision(rows, decide):
    require(len(rows) >= len(HOLES) and first._cell_ids(rows) == ORDER[:len(rows)]
            and all(row["status"] == UNSCORED and row["target"] is row["regression"] is None
                    and type(row["formal_attempts"]) is int and row["formal_attempts"] == 0 for row in rows[:len(HOLES)]),
            "both previously started conditions stay permanent unscored UNKNOWN")
    decision = second.protected_decision(rows, decide)
    require(decision["targets"][HOLES[1]] is None and decision["memory_benefit"] == "unknown",
            "an absent candidate-memory T cannot count as a known card comparison")
    return decision


def physical_segments(suffix_closure):
    return [
        {"epoch": "original_R50", "kind": "stopped_unscored", "cell_id": HOLES[0],
         "closed": ORIGINAL_INPUTS["closed"], "stopped_audit": ORIGINAL_INPUTS["stop"],
         "root_stop": ORIGINAL_INPUTS["root_stop"], "exact_known_owned": ORIGINAL_INPUTS["owned"],
         "partial_science": ORIGINAL_INPUTS["partial"], "root_science_readback": ORIGINAL_INPUTS["partial_root_read"]},
        {"epoch": "E5", "kind": "stopped_unscored", "cell_id": HOLES[1],
         **{key: E5_INPUTS[key] for key in ("closed", "stopped_audit", "root_stop", "exact_known_owned",
                                           "partial_science", "root_science_readback")}},
        {"epoch": "E6", "kind": "verified_suffix", "closure": suffix_closure},
    ]


_FILESYSTEM = "permissions.rsi-public-repo.filesystem="
_TMP = Path("/private/tmp")
_ROUTE_NAMES = re.compile(r"pytest-call-[a-z0-9_]{8}\Z")
_PASSED_CASES = re.compile(r"(?m)^\s*=*\s*(?:[0-9]+ [a-zA-Z_]+, )*[1-9][0-9]* passed\b[^\n]*\bin [0-9.]+s(?:\s*=+)?\s*$")


def _context_path(execution, cell):
    return Path(execution) / "equipment" / f"{cell['cell_id']}.json"


def _cell_equipment(execution, cell, plan_pin, base):
    require(cell["cell_id"] in ORDER, "unknown cell equipment owner")
    path = _context_path(execution, cell)
    require(_directory_unstarted(path), "cell equipment is already registered")
    physical = Path(mkdtemp(prefix=f"aml-rsi-e6-{cell['cell_id']}-", dir=_TMP))
    info = physical.lstat()
    require(physical.parent == _TMP and physical.resolve(strict=True) == physical
            and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid(),
            "scratch parent must be owned, private and outside the prepared source tree")
    absolute(path).parent.mkdir(mode=0o700, exist_ok=True)
    write_new(path, {"schema": SCHEMAS["cell-equipment"], "cell_id": cell["cell_id"], "plan_sha256": plan_pin,
                     "execution": str(absolute(execution).relative_to(ROOT)), "base_environment": base,
                     "qualified_equipment": EQUIPMENT, "scratch_parent": str(physical),
                     "scratch_identity": f"{info.st_dev}:{info.st_ino}"})
    return physical


def _checked_context(doc, execution, cell, plan_pin, base):
    scratch = Path(doc["scratch_parent"])
    require(doc["schema"] == SCHEMAS["cell-equipment"] and doc["cell_id"] == cell["cell_id"]
            and doc["plan_sha256"] == plan_pin and doc["execution"] == str(execution)
            and doc["qualified_equipment"] == EQUIPMENT and doc["base_environment"] == base
            and scratch.parent == _TMP and re.fullmatch(rf"aml-rsi-e6-{cell['cell_id']}-[a-z0-9_]{{8}}", scratch.name)
            and re.fullmatch(r"[0-9]+:[0-9]+", doc["scratch_identity"]), "cell scratch context is detached")
    return scratch


def _filesystem_options(baseline, additions):
    """Independent proof of the same byte-exact permission stanza, without the model adapter."""
    index, = [i for i, token in enumerate(baseline) if token.startswith(_FILESYSTEM)]
    original = baseline[index][len(_FILESYSTEM):]
    table = tomllib.loads("filesystem=" + original)["filesystem"]
    require(not set(additions).intersection(table), "observed equipment conflicts with base permission entries")
    appended = ", ".join(f"{json.dumps(path, ensure_ascii=False)}={json.dumps(mode)}" for path, mode in additions.items())
    result = list(baseline)
    result[index] = _FILESYSTEM + original[:-1] + ", " + appended + "}"
    return result, result[index]


def _exact_role_profile(base, workspace, scratch, role):
    other = next(name for name in ROLES if name != role)
    additions = {EQUIPMENT["capsule_path"]: "read", str(scratch): "write", str(scratch.parent / other): "deny"}
    checker, _ = _filesystem_options([str(workspace) if item == "{workspace}" else item
                                      for item in base["check_sandbox_prefix"]], additions)
    _, native = _filesystem_options(base["native_permission_options"], additions)
    return checker, native


def _role_delta(workspace, scratch, identity, role, base):
    return {"AML_OWNED_PYTEST_CAPSULE": EQUIPMENT["capsule_path"],
            "AML_OWNED_PYTEST_STARTUP_SHA256": EQUIPMENT["startup_sha256"],
            "AML_OWNED_PYTEST_PLUGIN_SHA256": EQUIPMENT["plugin_sha256"],
            "AML_OWNED_PYTEST_WORKSPACE": str(workspace), "AML_OWNED_PYTEST_SCRATCH": str(scratch),
            "AML_OWNED_PYTEST_SCRATCH_DEVINO": identity, "AML_OWNED_PYTEST_ROLE": role,
            "PYTEST_PLUGINS": "aml_owned_pytest_temp",
            "PYTHONPATH": os.pathsep.join((EQUIPMENT["capsule_path"], str(workspace), base["capsule_path"]))}


def _validate_role_sidecars(native, mediated, start, observed, *, base_ref, base, role, scratch, exposure, terminal):
    workspace = Path(observed["workspace"])
    require(workspace.is_absolute() and ".." not in workspace.parts and not workspace.is_relative_to(ROOT)
            and observed["scratch"] == str(scratch) and observed["role"] == role
            and re.fullmatch(r"[0-9]+:[0-9]+", observed["scratch_identity"])
            and observed["SDK_inner_shell_propagation_verified"] is False
            and observed["complete_unmediated_execution_coverage"] == "unknown",
            "sidecars cannot prove SDK-internal propagation or unobserved commands")
    delta = _role_delta(workspace, scratch, observed["scratch_identity"], role, base)
    checker, stanza = _exact_role_profile(base, workspace, scratch, role)
    active_environment = {"PYTHONUTF8": "1", **base["environment_variables"],
                          **base["check_environment_variables"], **delta}
    submitted_base = reference(absolute(base_ref["path"]), base_ref["sha256"])
    extension = EQUIPMENT["extension_manifest"]
    submitted_extension = reference(absolute(extension["path"]), extension["sha256"])
    require(all(sidecar["schema"] == "personal-memory/owned-pytest-temp-binding/v1"
                and sidecar["role"] == role and sidecar["base_environment"] == submitted_base
                and sidecar["pytest_temp_extension"] == submitted_extension
                and sidecar["environment_delta"] == delta and sidecar["loaded_origin_or_effective_temp_inferred"] is False
                for sidecar in (native, mediated)), "base, extension, exact environment and observed role differ")
    require(native["kind"] == "native_environment_submitted" and native["role_stdin_sha256"] == exposure["stdin_sha256"]
            == terminal["stdin_sha256"] and native["original_transport_exit_code"] == terminal["exit_code"]
            and native["filesystem_stanza_sha256"] == sha256(stanza.encode()).hexdigest()
            and mediated["kind"] == "mediated_environment_bound" and mediated["session_id"] == start["session_id"]
            and mediated["capsule"] == {key: EQUIPMENT[key] for key in ("capsule_path", "plugin_sha256", "startup_sha256")}
            and mediated["sandbox_prefix_sha256"] == sha256(json.dumps(tuple(checker)).encode()).hexdigest()
            and start["kind"] == "session_started" and start["role"] == role and start["sandbox_prefix"] == checker
            and start["python_path"] == base["python_path"] and start["environment_keys"] == sorted(active_environment)
            and start["environment_sha256"] == sha256(_stable_bytes(active_environment)).hexdigest(),
            "actual native submission or mediated startup is not the original profile plus exact role deltas")


def _pytest_direct(event):
    """Recognize only a completed, unredacted ordinary command, never arbitrary shell programs."""
    value = event.get("command")
    if (event.get("kind") != "command_execution" or event.get("event_type") != "item.completed"
            or event.get("text_redacted") is not False or type(value) is not str):
        return None
    try:
        tokens = shlex.split(value)
        if len(tokens) == 3 and Path(tokens[0]).name in {"sh", "bash", "zsh"} and tokens[1] in {"-c", "-lc"}:
            value = tokens[2]
        lexer = shlex.shlex(value, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    if not tokens or any(re.fullmatch(r"[();<>|&]+", token) for token in tokens):
        return None
    extra = []
    while tokens and (Path(tokens[0]).name == "env" or "=" in tokens[0] or tokens[0].startswith("-")):
        extra.append(tokens.pop(0))
    if not tokens:
        return None
    executable, *arguments = tokens
    name = Path(executable).name
    if name == "pytest":
        interpreter_flags, options = [], arguments
    elif re.fullmatch(r"python(?:3(?:\.\d+)?)?", name) and "-m" in arguments:
        module = arguments.index("-m")
        if arguments[module + 1:module + 2] != ["pytest"]:
            return None
        interpreter_flags, options = arguments[:module], arguments[module + 2:]
    else:
        return None
    unsupported = any(token in {"-I", "-E", "-S", "-i", "--ignore-environment"}
                      or token.startswith(("PYTHONPATH=", "PYTEST_PLUGINS=", "AML_OWNED_PYTEST_"))
                      for token in [*extra, *interpreter_flags]) or any(
        token in {"no:aml_owned_pytest_temp", "-pno:aml_owned_pytest_temp"} for token in options)
    requested = None
    for index, token in enumerate(options):
        if token.startswith("--basetemp="):
            requested = token.split("=", 1)[1]
        elif token == "--basetemp" and index + 1 < len(options):
            requested = options[index + 1]
    result = event.get("aggregated_output")
    passed = (event.get("exit_code") == 0 and isinstance(result, str) and bool(_PASSED_CASES.search(result))
              and not any(flag in options for flag in ("--version", "--collect-only", "--co", "--help", "--fixtures")))
    return {"ordinal": event["ordinal"], "requested_basetemp": requested, "unsupported": unsupported,
            "positive_test_completion_observed": passed, "exit_code": event.get("exit_code")}


def _mediated_groups_with_observed_passes(manifest, evidence):
    groups = set()
    for row in manifest["runs"]:
        stream = row["outputs"]["stdout"]
        if not (row["mode"] == "pytest" and row["exit_code"] == 0 and row["complete"] is True
                and stream["complete"] is True and stream["redacted"] is False):
            continue
        expected = f"runs/{row['run']:06d}.stdout.txt"
        require(stream["path"] == expected, "registered stdout lost its exact own path")
        path = absolute(evidence / expected)
        raw = _read(_verify(reference(path.relative_to(ROOT), stream["saved_sha256"]), path))
        if _PASSED_CASES.search(raw.decode("utf-8")):
            groups.add(row["process_group_id"])
    return groups


def _check_public_routes(manifest, projection, records, scratch, role, python, mediated):
    candidates = [claim for event in projection["events"] if (claim := _pytest_direct(event)) is not None]
    actual = [item for item in candidates if item["positive_test_completion_observed"]]
    require(not any(item["unsupported"] for item in actual), "evidenced required pytest invocation opted out of isolation")
    source = str(Path(EQUIPMENT["capsule_path"]) / "aml_owned_pytest_temp.py")
    require(len({record["path"] for record in records}) == len(records) <= 128, "unbounded or duplicate role observations")
    for record in records:
        observation = record["observation"]
        proposed = Path(observation["assigned_basetemp"])
        require(observation["schema"] == "personal-memory/owned-pytest-temp-observation/v1"
                and observation["role"] == role and observation["plugin_origin"] == source
                and observation["plugin_sha256"] == EQUIPMENT["plugin_sha256"]
                and proposed.parent.parent == scratch and _ROUTE_NAMES.fullmatch(proposed.parent.name)
                and proposed.name == "basetemp" and record["path"] == str(proposed.parent / "receipt.json")
                and observation["actual_basetemp"] in {None, str(proposed)}
                and type(observation["pid"]) is int and type(observation["pgid"]) is int
                and observation["pid"] > 1 and observation["pgid"] > 1,
                "actual owned pytest receipt has an unsupported or unisolated invocation")
    groups = {row["process_group_id"] for row in manifest["runs"]}
    require(mediated <= {record["observation"]["pgid"] for record in records},
            "registered public tests passed but lack their scoped required isolation evidence")
    direct_needed = Counter(claim["requested_basetemp"] for claim in actual)
    direct_seen = Counter(record["observation"]["requested_basetemp"] for record in records
                          if record["observation"]["pgid"] not in groups and record["observation"]["exit_status"] == 0)
    require(direct_needed <= direct_seen, "observed direct public test passes lack scoped required isolation evidence")
    return {"observed_direct_pytest_commands": candidates, "verified_mediated_positive_test_group_ids": sorted(mediated),
            "direct_receipts_are_not_independent_process_bindings": True, "qualified_python": python}


def _save_route_observations(binding, workspace, role, terminal, exposure, base_ref):
    directory = binding.evidence_root.parent
    evidence = directory / "verification" / role
    scratch = binding.temp_scratch_parent / role
    info = scratch.lstat()
    require(scratch.resolve(strict=True) == scratch and stat.S_IMODE(info.st_mode) == 0o700
            and info.st_uid == os.getuid(), "active role scratch changed before its observations could be saved")
    records = []
    for entry in sorted(scratch.iterdir()):
        if not _ROUTE_NAMES.fullmatch(entry.name):
            continue
        require(len(records) < 128 and entry.resolve(strict=True) == entry and stat.S_ISDIR(entry.lstat().st_mode),
                "role pytest observations are not bounded ordinary invocation paths")
        path = entry / "receipt.json"
        if not path.exists() and not path.is_symlink():
            continue
        require(path.resolve(strict=True) == path and stat.S_ISREG(path.lstat().st_mode)
                and path.stat().st_size <= 8192, "role pytest receipt changed type or bounds")
        raw = path.read_bytes()
        records.append({"path": str(path), "sha256": sha256(raw).hexdigest(), "observation": json.loads(raw)})
    projection = load(reference((directory / "validation" / f"{role}-validation.json").relative_to(ROOT),
                                terminal["validation_receipt_sha256"]))
    journal = load(file_ref(evidence / "manifest.json"))
    mediated_passes = _mediated_groups_with_observed_passes(journal, evidence)
    summary = _check_public_routes(journal, projection, records, scratch, role, binding.environment["python_path"], mediated_passes)
    observed = {
        "schema": SCHEMAS["role-route-observation"], "workspace": str(workspace), "role": role,
        "scratch": str(scratch), "scratch_identity": f"{info.st_dev}:{info.st_ino}", "records": records,
        "SDK_inner_shell_propagation_verified": False, "complete_unmediated_execution_coverage": "unknown",
        "records_from_role_writable_scratch_are_observations_only": True, **summary,
    }
    manifest_start = journal["events"][0]
    require(manifest_start["path"] == "events/000001.json", "missing exact role start event")
    start = load(reference((evidence / "events/000001.json").relative_to(ROOT), manifest_start["sha256"]))
    native, mediated = (load(file_ref(evidence / name)) for name in
                        ("pytest-temp-native-submission.json", "pytest-temp-session.json"))
    _validate_role_sidecars(native, mediated, start, observed, base_ref=base_ref, base=binding.environment,
                            role=role, scratch=scratch, exposure=exposure, terminal=terminal)
    write_new(evidence / "pytest-temp-observed-routes.json", observed)


def verify_role_equipment(execution, cell, row, plan_pin):
    execution = absolute(execution).relative_to(ROOT)
    requested = load(file_ref(execution / "request.json"))
    require(requested["plan_sha256"] == plan_pin, "equipment belongs to a different registered plan")
    physical_plan = load(reference(requested["plan_path"], plan_pin))
    base_ref = physical_plan["environment"]
    require(base_ref["sha256"] == EQUIPMENT["base_environment_sha256"], "base environment scope differs")
    base = load(base_ref)
    context_ref = file_ref(_context_path(execution, cell))
    context = load(context_ref)
    parent = _checked_context(context, execution, cell, plan_pin, base_ref)
    directory = execution / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
    require((row["cell_id"], row["arm"], row["directory"]) == (cell["cell_id"], cell["arm"], str(directory)),
            "qualified role equipment belongs to a different cell")
    checked = {}
    for role, entry in row["roles"].items():
        require(role in ROLES, "unknown role in qualified cell")
        terminal = load(reference(directory / f"{role}.json", entry["receipt_sha256"]))
        evidence = directory / "verification" / role
        journal_sha = row["validation"][role]["trusted_verification"]["manifest_sha256"]
        manifest = load(reference(evidence / "manifest.json", journal_sha))
        sources = {"native_submission": "pytest-temp-native-submission.json", "mediated_session": "pytest-temp-session.json",
                   "observed_routes": "pytest-temp-observed-routes.json"}
        refs = {key: file_ref(evidence / name) for key, name in sources.items()}
        start = manifest["events"][0]
        refs["session_started"] = reference(evidence / "events/000001.json", start["sha256"])
        require(start["path"] == "events/000001.json" and all(
            row["evidence_pins"].get(str(absolute(ref["path"]))) == ref["sha256"] for ref in refs.values()),
            "role sidecars are not among the original controller-pinned evidence")
        docs = {key: load(ref) for key, ref in refs.items()}
        projection = load(reference(directory / "validation" / f"{role}-validation.json", terminal["validation_receipt_sha256"]))
        observed = docs["observed_routes"]
        mediated_passes = _mediated_groups_with_observed_passes(manifest, evidence)
        expected = _check_public_routes(manifest, projection, observed["records"], parent / role, role,
                                        base["python_path"], mediated_passes)
        require(observed["schema"] == SCHEMAS["role-route-observation"]
                and observed["records_from_role_writable_scratch_are_observations_only"] is True
                and all(observed[key] == val for key, val in expected.items()), "route observation scope changed")
        _validate_role_sidecars(docs["native_submission"], docs["mediated_session"], docs["session_started"], observed,
                                base_ref=base_ref, base=base, role=role, scratch=parent / role,
                                exposure=cell["case"]["exposure"][cell["arm"]][role], terminal=terminal)
        checked[role] = refs
    return {"context": context_ref, "roles": checked}


def verified_stitch():
    from . import mechanism_fourcell_reporting as display
    from . import prompt_round_close as close

    admission_ref, admission, original, protected = verify_admission()
    ref = file_ref(STITCH)
    stitch = load(ref, STITCH)
    closure_ref = stitch["suffix_closure"]
    require(stitch["schema"] == SCHEMAS["stitch"] and stitch["status"] == "verified_three_segment_round"
            and stitch["round"] == ROUND and stitch["global_round"] == ROUND + 10
            and stitch["admission"] == admission_ref and stitch["segments"] == physical_segments(closure_ref)
            and stitch["permanent_unscored_cells"] == list(HOLES) and stitch["qualified_equipment"] == EQUIPMENT,
            "logical round must bind the original STOP, E5 STOP and actual E6 suffix")
    proof = load(closure_ref, SUFFIX / "controller-closure.json")
    request = load(proof["suffix_request"], SUFFIX / "request.json")
    closed = load(proof["suffix_closed"], SUFFIX / "closed.json")
    sessions = (proof["controller_exec_session"], proof["awake_exec_session"])
    require(proof["schema"] == SCHEMAS["suffix-closure"] and proof["status"] == "verified_closed_suffix"
            and proof["admission"] == admission_ref and proof["plan"] == admission["plan"]
            and all(type(proof[key]) is int and proof[key] == 0 for key in
                    ("controller_os_exit", "awake_helper_os_exit", "caffeinate_os_exit"))
            and all(type(s) is int and s > 0 for s in sessions) and len(set(sessions)) == 2
            and proof["controller_pid"] == request["os_pid"] and proof["owned_absence_verified"] is True
            and request["schema"] == SCHEMA and request["plan_path"] == admission["plan"]["path"]
            and request["plan_sha256"] == admission["plan"]["sha256"]
            and proof["qualified_equipment"] == request["qualified_equipment"] == EQUIPMENT
            and request["launch_go"] == proof["launch_go"] == verify_go(proof["launch_go"]["sha256"], admission_ref, admission)
            and _directory_unstarted(SUFFIX / "credit-stop.json"), "canonical stitch requires a genuinely closed E6 suffix")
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
            "the actual suffix adds only its own formal scores and fresh threads")
    path = absolute(ORIGINAL_INPUTS["plan"]["path"])
    archive = verify_round_archive(path, original)
    frozen = proof["frozen_original_inputs"]
    require(frozen["runtime_source"] == frozen["source_archives"] == len(original["source_pins"])
            and frozen["source_archive_sha256"] == archive[0]["sha256"], "original 20-source archive is detached")
    equipment = {}
    for cell, row in zip(suffix_cells(original), after, strict=True):
        first._verify_scored_binding(relative, row)
        protocol = _read(_verify(original["protocols"][cell["protocol"]])).decode("utf-8")
        close._audit_cell(exact, cell, row, path, original, protocol, threads)
        equipment[row["cell_id"]] = verify_role_equipment(relative, cell, row, proof["plan"]["sha256"])
    require(len(threads) == proof["previous_threads_checked"] + len(new) and new <= threads
            and proof["role_equipment"] == equipment, "closure evidence differs from actual new role bindings")
    full = [*protected, *after]
    display._check_closed_decision(closed, [{"cell_id": row["cell_id"], "state": row["status"], "target": row["target"]}
                                          for row in full])
    require(stitch["decision"] == closed["decision"] and closed["decision"]["memory_benefit"] == "unknown"
            and closed["decision"]["protocol_adoption"] == "inconclusive", "stitch changes unknowable adoption or card contrast")
    return first.Predecessor(ref, closure_ref, {"status": "verified_three_segment_round", "cells": full,
                                               "decision": stitch["decision"]}, original)


def _credit_open(campaign):
    fifth._credit_open(campaign)
    campaign._credit_open(absolute(SUFFIX))


def _observe_or_retain_terminal(binding, workspace, role, terminal, exposure, environment):
    try:
        _save_route_observations(binding, Path(workspace).resolve(strict=True), role, terminal, exposure, environment)
    except Exception:
        # The original _arm saves the terminal only after this callback returns.
        write_new(binding.evidence_root.parent / f"{role}.json", terminal)
        raise


def _scoped_arm(campaign, freeze, before_role, plan_pin):
    from .mechanism_pytest_temp_bindings_v2 import PytestTempBindings

    def arm(plan, frozen, proposal, spec, question, cell, root, threads):
        before_role(cell, root, "cell")
        scratch = _cell_equipment(root, cell, plan_pin, plan["environment"])

        class ScopedBindings(PytestTempBindings):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, temp_extension_ref=EQUIPMENT["extension_manifest"], temp_scratch_parent=scratch, **kwargs)

            def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
                before_role(cell, root, role)
                _credit_open(campaign)
                campaign._credit_open(self.credit_root)
                terminal = super().run_role(provider, workspace, public_task_text, role, memory_text, seconds)
                if terminal["credit_observation"] != "confirmed":
                    _observe_or_retain_terminal(self, workspace, role, terminal,
                                                cell["case"]["exposure"][cell["arm"]][role], plan["environment"])
                return terminal

        binding = SimpleNamespace(**{**vars(campaign.prior), "ProtocolBindings": ScopedBindings})
        run = isolated(campaign._arm, prior=binding)
        namespace = SimpleNamespace(**{**vars(campaign), "_arm": run})
        row = first._arm_wrapper(namespace, freeze)(plan, frozen, proposal, spec, question, cell, root, threads)
        if not row["credit_stop"] and _settled_row(row):
            verify_role_equipment(root, cell, row, plan_pin)
        return row

    return arm


def run_suffix(plan_pin, go_pin):
    require(_directory_unstarted(SUFFIX), "a registered suffix cannot be resumed")
    admitted, admission, original, before = verify_admission()
    require(admission["plan"]["sha256"] == plan_pin, "registered plan pin differs")
    go = verify_go(go_pin, admitted, admission)
    freeze = verify_freeze(admission["source_freeze"], original)
    independent_history = prefix_threads()
    second._verify_future_empty(ROUND)
    check_capacity(STOPPED_STARTS, len(independent_history) - HISTORICAL_ROLES, len(SUFFIX_ORDER))
    campaign = first._native()
    prior = campaign.prior

    def under_lease():
        second._verify_role_lease(admitted, go, admission["plan"], admission["source_freeze"])
        _verify(ORIGINAL_INPUTS["plan"])
        _verify(ORIGINAL_INPUTS["partial"])
        _verify(ORIGINAL_INPUTS["partial_root_read"])
        _verify(E5_INPUTS["partial_science"])
        _verify(E5_INPUTS["root_science_readback"])
        _verify(original["environment_origin"])
        verify_freeze(admission["source_freeze"], original)
        verify_original_previews(original)
        verify_equipment(original["environment"])
        _require_no_forbidden_suffix_paths()
        second._verify_future_empty(ROUND)
        _credit_open(campaign)

    with ExitStack() as stack:
        for lock in (prior.base.GUARD, prior.base.GUARD / "campaign"):
            stack.enter_context(prior._lock(lock))
        require(_directory_unstarted(SUFFIX) and verify_admission()[0] == admitted and verify_go(go_pin, admitted, admission) == go,
                "exact dispatch evidence changed before locked registration")
        under_lease()
        history, validate_original, _ = fourth.native_epoch(campaign, load(ORIGINAL_INPUTS["old_freeze"]))
        frozen, proposal, spec, question = validate_original(original)
        _, old = history(proposal)
        threads = first._with_fresh(old, before)
        require(len(old) == fifth.PRIOR_THREADS and threads == independent_history,
                "locked original 20-source history plus both protected pairs differs from independent 484-thread rebuild")
        root = prior.repo_pair._new_output(absolute(SUFFIX))
        write_new(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_pin, "plan_path": str(PLAN),
                                          "launch_go": go, "os_pid": os.getpid(), "qualified_equipment": EQUIPMENT,
                                          "started_at_utc": prior.base._now()})
        (root / "cells").mkdir()
        rows, status, error, active = [], "completed", None, None

        def before_role(cell, execution, role):
            under_lease()
            require(execution == root and active == cell and cell["cell_id"] == SUFFIX_ORDER[len(rows)],
                    "dispatch does not match the next original condition")
            check_capacity(STOPPED_STARTS + len(rows), len(threads) - HISTORICAL_ROLES, len(SUFFIX_ORDER) - len(rows))
            expected_location = SUFFIX / "cells" / cell["cell_id"]
            if role == "cell":
                require(_directory_unstarted(expected_location), "the physical condition was already registered")
            else:
                path = expected_location / "xarray" / cell["arm"] / "request.json"
                require(load(file_ref(path), path) == expected_cell_request(cell)
                        and _directory_unstarted(path.with_name(f"{role}.json")), "role request or single-role lease differs")

        scoped = _scoped_arm(campaign, freeze, before_role, plan_pin)
        try:
            for cell in suffix_cells(original):
                active = cell
                for settled in rows:
                    first._verify_scored_binding(SUFFIX, settled)
                prior.base._progress(root, phase="cell_starting", cell_id=cell["cell_id"], protocol=cell["protocol"],
                                     arm=cell["arm"], completed_cells=len(rows))
                row = scoped(original, frozen, proposal, spec, question, cell, root, threads)
                require(third._cell_identity(row) == third._cell_identity(cell), "native result changed a frozen condition")
                rows.append(row)
                active = None
                prior.base._progress(root, phase="cell_closed", cell_id=row["cell_id"], target=row["target"],
                                     regression=row["regression"], status=row["status"], completed_cells=len(rows))
                if row["credit_stop"]:
                    raise prior.base.NativeStop("stopped_credit_exhausted")
                _credit_open(campaign)
                require(_settled_row(row), "an unqualified result stops the physical suffix")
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
                  "new_cards_written": 0, "production_promoted": False, "controller_os_wait": "external_observer_required",
                  "qualified_equipment": EQUIPMENT})
        prior.base._progress(root, phase="controller_closed", status=status, completed_cells=len(rows),
                             error_type=error, decision=decision)
    return int(status != "completed")


def hold_suffix_awake(pid, request_pin):
    return isolated(first.hold_suffix_awake, SUFFIX=SUFFIX, PLAN=PLAN, verify_admission=verify_admission,
                    verify_go=verify_go)(pid, request_pin)


def _next_number(number):
    require(type(number) is int and ROUND < number <= LIMIT, "ordinary E6 rounds are limited to 51–100")
    return number


def verify_science_release(refs, predecessor, suffix_display):
    require(set(refs) == RELEASE_PATHS.keys(), "ordinary work needs all four actual sealed science documents")
    docs = {key: load(refs[key], path) for key, path in RELEASE_PATHS.items()}
    full, publication, peer, memory = (docs[key] for key in ("full", "publication", "independent", "memory"))
    segments = physical_segments(predecessor.closure_ref)
    require(all(doc["round"] == ROUND and doc["global_round"] == ROUND + 10
                and doc["verification_kind"] == "three_segment" and doc["segments"] == segments
                and doc["qualified_equipment"] == EQUIPMENT for doc in docs.values())
            and full["schema"] == "personal-memory/prompt-rsi-three-segment-full-public-assessment/v1"
            and full["status"] == "VERIFIED_SEALED_THREE_SEGMENT_PUBLIC_EVIDENCE"
            and publication["schema"] == "personal-memory/prompt-extended-publication-readback/v1"
            and peer["schema"] == "personal-memory/prompt-extended-publication-independent-readback/v1"
            and publication["status"] == peer["status"] == "VERIFIED_SEALED_ROUND_DISPLAY"
            and memory["schema"] == "personal-memory/extended-prompt-experiment-memory/v1"
            and memory["status"] == "independently_closed" and memory["campaign_goal_completed"] is False,
            "wrong three-segment R50 scientific release")
    next_round = {"closed": predecessor.closed_ref, "external_closure": predecessor.closure_ref}
    closure = load(predecessor.closure_ref, SUFFIX / "controller-closure.json")
    require(full["experiment_memory"] == publication["experiment_memory"] == refs["memory"]
            and publication["full_public_assessment"] == refs["full"]
            and peer["actual_outputs"] == {key: refs[key] for key in ("full", "publication", "memory")}
            and peer["next_round_predecessor"] == publication["next_round_predecessor"] == next_round
            and memory["controller_closed"] == closure["suffix_closed"] and memory["logical_round_stitch"] == predecessor.closed_ref
            and memory["independent_external_closure"] == predecessor.closure_ref and memory["sealed_report_receipt"] == suffix_display,
            "science release is detached from independently closed physical evidence")
    rows = predecessor.closed["cells"]
    shown = full["formal"]["cells"]
    require(memory["cells"] == shown and first._cell_ids(shown) == ORDER
            and all(view["T"] is row["target"] and view["R"] is row["regression"] and view["state"] == row["status"]
                    for view, row in zip(shown, rows, strict=True))
            and full["formal"]["decision"] == memory["decision"] == predecessor.closed["decision"]
            and publication["protocol_adoption"] == "inconclusive" and publication["rule_T_benefit"] is None
            and publication["candidate_fixed_rule_card_exclusive_T_gain"] is None and publication["R_observation_only"] is True,
            "science release changed an unknown formal result, adoption or candidate card comparison")
    for axis, field in (("T", "target"), ("R", "regression")):
        values = [row[field] for row in rows]
        counts = {"pass": sum(value is True for value in values), "fail": sum(value is False for value in values),
                  "unknown": sum(value is None for value in values)}
        require(publication[axis] == full["formal"][axis] == memory[f"formal_{axis}"] == counts,
                "science release changed a pass/fail/unknown denominator")
    return docs


def verify_recurrence_review(ref):
    from .mechanism_campaign_sixth_continuation_reporting import verified_stitched_report

    doc = load(ref, RECURRENCE)
    proof = verified_stitch()
    require(doc["schema"] == SCHEMAS["recurrence-review"] and doc["issuer"] == "/root"
            and doc["status"] == "APPROVED_ORDINARY_PREPARATION_WITH_SEPARATE_ROUND_GO"
            and doc["authority"] == AUTHORIZATION and doc["stitch"] == proof.closed_ref
            and doc["qualified_equipment"] == EQUIPMENT and doc["suffix_closure"] == proof.closure_ref
            and doc["suffix_display"] == verified_stitched_report(proof)
            and doc["original_guard_unchanged"] is True and doc["no_prior_cell_retry"] is True
            and doc["all_closed_science_reviewed"] is True and doc["original_guard_cause"] == "unknown"
            and doc["permanent_unknown_cells"] == PERMANENT_HOLES,
            "ordinary rounds require a separate Root decision after the actual three-segment publication")
    verify_science_release(doc["science_release"], proof, doc["suffix_display"])
    return doc


def history_round(round_dir, number, ordinary, *, anchor=None):
    if number == ROUND:
        require(anchor is None and absolute(round_dir) == absolute(ROUND_DIR), "wrong protected R50 coordinates")
        return verified_stitch()
    return fourth.history_round(round_dir, number, ordinary, anchor=anchor)


def verify_historical_ordinary(round_dir, number, *, anchor=None):
    if number < ROUND:
        return fourth.verify_historical_ordinary(round_dir, number, anchor=anchor)
    _next_number(number)
    proof = second._metadata_closed(round_dir, number, anchor=anchor)
    closure = load(proof.closure_ref)
    go_path = Path(round_dir) / "launch-go.json"
    go = load(reference(go_path, closure["launch_go_sha256"]), go_path)
    admission_ref, admission, original, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"], original)
    recurrence = go["continuation_recurrence_review"]
    verify_recurrence_review(recurrence)
    helpers = go["operational_helper_sha256"]
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["round"] == number
            and go["plan_sha256"] == closure["plan_sha256"] and go["source_pins"] == proof.plan["source_pins"]
            and go["continuation_admission"] == admission_ref and go["qualified_equipment"] == EQUIPMENT
            and helpers.get(recurrence["path"]) == recurrence["sha256"]
            and proof.plan["source_pins"] == freeze["paid_sources"], "historical ordinary GO detached from qualified E6 scope")
    archive = verify_round_archive(closure["plan_path"], proof.plan)
    commitments = go["source_archive_pre_dispatch_commitments"]
    require(len(archive) == len(commitments) == len(freeze["paid_sources"]) + 1
            and all(ref in commitments and helpers.get(ref["path"]) == ref["sha256"] for ref in archive),
            "historical archive differs from its GO")
    execution = Path(round_dir) / "execution-001"
    for cell, row in zip(proof.plan["cells"], proof.closed["cells"], strict=True):
        verify_role_equipment(execution, cell, row, closure["plan_sha256"])
    return proof


def native_epoch(campaign, freeze):
    return isolated(second.native_epoch, history_round=history_round,
                    _metadata_closed=verify_historical_ordinary)(campaign, freeze)


def prepare_round(proposal, output, recurrence_pin):
    from .mechanism_campaign_sixth_continuation_reporting import inspect_proposal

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
    from .mechanism_campaign_sixth_continuation_reporting import inspect_proposal

    verify_recurrence_review(reference(RECURRENCE, recurrence_pin))
    return isolated(third._archive_round_sources, _next_number=_next_number, verify_admission=verify_admission,
                    verify_freeze=verify_freeze)(plan_path, pin, inspect_proposal)


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_sixth_continuation_reporting import preflight_round_go

    admitted, admission, original, _ = verify_admission()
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
        second._verify_role_lease(admitted, ordinary_go, plan_ref, admission["source_freeze"])
        _verify(go["continuation_recurrence_review"], RECURRENCE)
        verify_freeze(admission["source_freeze"], original)
        verify_equipment(plan["environment"])
        second._verify_future_empty(number)
        _credit_open(campaign)
        check_capacity(4 * (number - 1), len(threads) - HISTORICAL_ROLES, len(ORDER))

    def validate_under_lane(candidate):
        require(candidate == plan, "ordinary locked plan differs")
        under_lease()
        preflight_round_go(path, pin, go_pin, plan)
        return validate(candidate)

    def before_role(cell, root, role):
        under_lease()
        require(absolute(root) == absolute(output) and cell in plan["cells"], "unexpected ordinary cell dispatch")
        campaign._credit_open(root)
        location = root / "cells" / cell["cell_id"]
        if role == "cell":
            require(_directory_unstarted(location), "ordinary cell already started")
        else:
            request = location / "xarray" / cell["arm"] / "request.json"
            require(load(file_ref(request), request) == expected_cell_request(cell)
                    and _directory_unstarted(request.with_name(f"{role}.json")), "ordinary role request or lease differs")

    scoped = _scoped_arm(campaign, freeze, before_role, pin)

    def arm(*args, **kwargs):
        row = scoped(*args, **kwargs)
        if not row["credit_stop"]:
            require(_settled_row(row), "an unqualified result stops the ordinary continuation")
        return row

    return isolated(campaign.run, _history_state=history, validate=validate_under_lane, _arm=arm)(
        path, pin, output, AUTHORIZATION["sha256"])


def materialize_suffix_metadata(preparation_pin):
    """Reserve only exclusive metadata paths. Unit/metadata receipts and GO are separate."""
    preparation = reference(METADATA_AUTH, preparation_pin)
    verify_metadata_preparation(preparation)
    original, _ = protected_original()
    prefix_threads()
    verify_equipment(original["environment"])
    archive = EPOCH / "source-archive-001"
    require(all(_directory_unstarted(path) for path in (archive, PLAN.parent, FREEZE, ADMISSION, GO, SUFFIX, STITCH)),
            "only knowledge of the exact new metadata authorizes its exclusive physical paths")
    freeze = expected_freeze(original)
    absolute(archive).mkdir(mode=0o700)
    for path, ref in freeze["source_archive"].items():
        raw = _read(_verify(reference(path, ref["sha256"])))
        third._write_bytes(absolute(ref["path"]), raw)
        _verify(ref)
    absolute(PLAN.parent).mkdir(mode=0o700)
    write_new(PLAN, expected_suffix_plan(original))
    write_new(FREEZE, freeze)
    return replay_suffix_metadata(preparation_pin)


def replay_suffix_metadata(preparation_pin):
    """Recompute stable evidence in this process. The caller witnesses actual outer exit separately."""
    preparation = reference(METADATA_AUTH, preparation_pin)
    verify_metadata_preparation(preparation)
    original, _ = protected_original()
    threads = prefix_threads()
    plan_ref, freeze_ref = file_ref(PLAN), file_ref(FREEZE)
    freeze = verify_freeze(freeze_ref, original)
    unchanged = expected_suffix_plan(original)
    require(load(plan_ref, PLAN) == unchanged, "existing plan differs from the byte-exact two-condition preparation")
    verify_equipment(original["environment"])
    return {"preparation_authorization": preparation, "native_dispatch_authorized": False,
            "actual_outer_wait_observed_here": False,
            "stable": {"plan": plan_ref, "source_freeze": freeze_ref, "previous_threads_checked": len(threads),
                       "full_previews": unchanged["full_previews"], "qualified_equipment": EQUIPMENT,
                       "archive_count": len(freeze["source_archive"])}}


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    entries = parser.add_subparsers(dest="action", required=True)
    for label in ("prepare-suffix-metadata", "replay-suffix-metadata"):
        metadata = entries.add_parser(label)
        metadata.add_argument("--metadata-preparation-sha256", required=True)
    suffix = entries.add_parser("run-suffix")
    suffix.add_argument("--plan-sha256", required=True)
    suffix.add_argument("--launch-go-sha256", required=True)
    awake = entries.add_parser("hold-suffix-awake")
    awake.add_argument("--controller-pid", type=int, required=True)
    awake.add_argument("--request-sha256", required=True)
    prepare = entries.add_parser("prepare-round")
    prepare.add_argument("--proposal", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--recurrence-sha256", required=True)
    archive = entries.add_parser("archive-round-sources")
    archive.add_argument("--plan", type=Path, required=True)
    archive.add_argument("--plan-sha256", required=True)
    archive.add_argument("--recurrence-sha256", required=True)
    ordinary = entries.add_parser("run-round")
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
        result = materialize_suffix_metadata(args.metadata_preparation_sha256)
    elif args.action == "replay-suffix-metadata":
        result = replay_suffix_metadata(args.metadata_preparation_sha256)
    elif args.action == "prepare-round":
        result = prepare_round(args.proposal, args.output, args.recurrence_sha256)
    else:
        result = archive_round_sources(args.plan, args.plan_sha256, args.recurrence_sha256)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
