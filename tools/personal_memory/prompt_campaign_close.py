"""Independently verify the exact registered resources of an exited continuation round."""

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re

from . import mechanism_campaign_reporting as reporting
from . import mechanism_environment_reporting as display
from . import mechanism_ten_reporting as ten
from . import prompt_round_close as previous


ROOT = reporting.ROOT
HELPER_FILES = frozenset(f"tools/personal_memory/{name}.py" for name in (
    "prompt_campaign_close", "prompt_campaign_awake", "mechanism_campaign_reporting",
    "prompt_round_close", "prompt_round_awake", "mechanism_ten_reporting",
    "mechanism_environment_reporting", "mechanism_fourcell_reporting",
))
PAID_FILES = frozenset(f"tools/personal_memory/{name}.py" for name in (
    "mechanism_prompt_campaign", "mechanism_prompt_round", "mechanism_environment_bindings",
    "mechanism_search_bindings", "mechanism_environment_fourcell", "mechanism_protocol_bindings",
    "validation_evidence_v2", "full_validation_projection",
)) | {"tools/memory_rule_search/repo_failure_diagnostics.py",
      "tools/memory_rule_search/repo_failure_diagnostics_full.py",
      str((previous.ORIGIN / "environment/manifest.json").relative_to(ROOT))}
OLD_AUDIT = reporting.FIRST_CAMPAIGN / "final-audit-001/evidence.json"
OLD_AUDIT_SHA256 = "128cbaab7e35109c6f86de87f705dcf85e29cb2cb64d9dec887e91bca348d70d"
_require = previous._require


def _check_go(round_dir, number, path, pin, plan_path, plan, plan_pin, auth):
    path = Path(path).absolute()
    _require(path == round_dir / "launch-go.json" and isinstance(pin, str) and previous.SHA.fullmatch(pin),
             "actual launch requires the exact pre-registered continuation GO")
    go, _ = previous._read(path, pin)
    _require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["status"] == "READY_FOR_SINGLE_RUN"
             and go["round"] == number and go["global_round"] == number + reporting.PRIOR_ROUNDS
             and go["authorization"] == plan["authorization"] and go["proposal"] == plan["proposal"]
             and go["plan_sha256"] == plan_pin and previous._path(go["plan_path"]) == plan_path
             and go["source_pins"] == plan["source_pins"] and set(go["source_pins"]) == PAID_FILES
             and go["new_provider_calls_before_launch"] == 0
             and go["predecessor_actual_external_closure"] == plan["previous_external_closure"],
             "launch GO differs from the frozen plan or pending authorization")
    helper_pins = go["operational_helper_sha256"]
    _require(type(helper_pins) is dict and HELPER_FILES <= helper_pins.keys(),
             "launch GO omitted an operational helper or its immutable dependency")
    for filename, expected in helper_pins.items():
        _require(isinstance(expected, str) and previous.SHA.fullmatch(expected), "invalid launched helper pin")
        previous._digest(previous._path(filename), expected)
    if number == 1:
        _require(go["predecessor_seal"] == auth["completed_predecessor_seal"], "launch GO lost the sealed prior ten rounds")
    older = reporting.predecessor_directory(number)
    if number > 1:
        ten._same_ref(go["predecessor_seal"], older.parent / "reporting-001/receipt.json")
    for ref in (go["environment_revalidation"], go["predecessor_seal"],
                {"path": go["peer_path"], "sha256": go["peer_sha256"]},
                {"path": go["unit_path"], "sha256": go["unit_sha256"]}):
        previous._digest(previous._path(ref["path"]), ref["sha256"])
    return helper_pins


def _freeze(plan_path, plan, round_dir):
    pins = plan["source_pins"]
    _require(set(pins) == PAID_FILES, "paid source inventory differs")
    archives, archive_pin = previous._read(plan_path.parent / "source-archive.json", kind=list)
    _require(len(archives) == len(pins) and {row["source"] for row in archives} == set(pins),
             "raw source archive inventory differs")
    for row in archives:
        source = previous._path(row["source"])
        archive = plan_path.parent / "source-archive" / source.name
        _require(row["sha256"] == pins[row["source"]] and previous._path(row["archive"]) == archive,
                 "source archive differs from the actual frozen plan")
        previous._digest(source, row["sha256"])
        previous._digest(archive, row["sha256"])

    base, _ = previous._read(previous._path(plan["base_plan"]["path"]), plan["base_plan"]["sha256"])
    _require(len(base["source_pins"]) == 105 and len(base["control_result_pins"]) == 4,
             "sealed prior source or control roster differs")
    for key, expected in base["source_pins"].items():
        previous._digest(previous._base_path(key), expected)
    for path, expected in base["control_result_pins"].items():
        previous._digest(previous._path(path), expected)
    for name, expected in previous.HELPERS.items():
        previous._digest(previous.ARTIFACTS / "card-cap-nine-repos-20261121-001" / name, expected)

    environment_path = round_dir / "environment/manifest.json"
    origin_path = previous.ORIGIN / "environment/manifest.json"
    pin = previous.ORIGIN_ENV_SHA
    _require(plan["environment"] == previous._ref(environment_path, pin)
             and plan["environment_origin"] == previous._ref(origin_path, pin),
             "round changed its byte-identical qualified environment")
    previous._digest(origin_path, pin)
    environment, _ = previous._read(environment_path, pin)
    runtime = {**environment["file_pins"], **environment["check_sandbox_prefix_absolute_file_pins"]}
    _require(len(runtime) == 378, "qualified runtime file roster differs")
    for path, expected in runtime.items():
        previous._digest(Path(path), expected)
    capsule = Path(environment["capsule_path"])
    _require(capsule.is_dir() and capsule.resolve() == capsule, "qualified capsule is missing or nonordinary")
    entries = tuple(capsule.rglob("*"))
    _require(all(not path.is_symlink() and (path.is_file() or path.is_dir()) for path in entries),
             "unexpected capsule entry")
    actual = {str(path) for path in entries if path.is_file()}
    _require(actual == {path for path in runtime if Path(path).is_relative_to(capsule)} and len(actual) == 368,
             "qualified capsule inventory differs")
    for path in map(Path, environment["check_environment_variables"].values()):
        _require(path.is_dir() and path.resolve() == path, "qualified checker directory differs")
    for ref in environment["evidence"].values():
        previous._digest(previous._path(ref["path"]), ref["sha256"])
    card = plan["original_card"]
    previous._digest(previous._path(card["card_path"]), card["card_raw_sha256"])
    return {"runtime_source": len(pins), "source_archives": len(archives), "base_source_and_inputs": 105,
            "untouched_controls": 4, "runtime_files": len(runtime), "capsule_files": len(actual),
            "credit_and_budget_helpers": len(previous.HELPERS), "source_archive_sha256": archive_pin}


def _history(number):
    sealed, _ = previous._read(OLD_AUDIT, OLD_AUDIT_SHA256)
    _require(sealed["status"] == "VERIFIED_CLOSED_TEN_ROUND_CAMPAIGN" and len(sealed["rounds"]) == 10,
             "prior ten-round thread anchors differ")
    origin = previous.ORIGIN / "execution-001"
    old = [origin, *(reporting.FIRST_CAMPAIGN / "rounds" / f"round-{i:03d}" / "execution-001" for i in range(1, 11))]
    new = [reporting.predecessor_directory(i + 1) for i in range(1, number)]
    threads = set()
    for index, directory in enumerate((*old, *new)):
        closed, pin = previous._read(directory / "closed.json")
        proof, proof_pin = previous._read(directory / "controller-closure.json")
        request, request_pin = previous._read(directory / "request.json")
        if directory == origin:
            _require(all(sealed["raw_file_pins"][previous._relative(directory / name)] == expected
                         for name, expected in (("closed.json", pin), ("controller-closure.json", proof_pin))),
                     "old environment origin changed from its independently sealed bytes")
        elif index < len(old):
            anchor = sealed["rounds"][index - 1]
            _require(anchor["round"] == index
                     and anchor["actual_closed"] == previous._ref(directory / "closed.json", pin)
                     and anchor["actual_request"] == previous._ref(directory / "request.json", request_pin)
                     and anchor["controller_closure"] == previous._ref(directory / "controller-closure.json", proof_pin),
                     "prior-round thread lineage differs from its immutable anchor")
        _require(closed["status"] == "completed" and len(closed["cells"]) == 4 and proof["closed_sha256"] == pin
                 and proof["request_sha256"] == request_pin and proof["plan_sha256"] == closed["plan_sha256"]
                 == request["plan_sha256"] and proof["controller_os_exit"] == proof["awake_helper_os_exit"]
                 == proof["caffeinate_os_exit"] == 0 and proof["owned_absence_verified"] is True
                 and proof["independent_pid_query_empty"] is True,
                 "previous epoch lacks the exact completed session lineage")
        previous._digest(previous._path(proof["independent_owned_closure_path"]), proof["independent_owned_closure_sha256"])
        _require(directory not in new or closed["decision"]["protocol_adoption"] != "adopt_development_candidate",
                 "previous continuation already reached its formal-T stop condition")
        for cell in closed["cells"]:
            for role in cell["roles"].values():
                for thread in role["thread_sha256s"]:
                    _require(previous.SHA.fullmatch(thread) and thread not in threads, "previous thread identity was reused")
                    threads.add(thread)
        if directory == old[-1]:
            _require(len(threads) == 88, "prior independently closed 88-thread roster differs")
    return threads


def _stop_credit(execution, controller_status):
    if controller_status != "stopped_credit_exhausted":
        return {"state": "not_confirmed"}
    marker = execution / "credit-stop.json"
    if not marker.exists() and not marker.is_symlink():
        return {"state": "guard_stop_without_current_native_terminal"}
    document, pin = previous._read(marker)
    terminal = document["native_terminal"]
    _require(document["schema"] == previous.SCHEMA and terminal["provider"] == "codex"
             and (terminal["stop_cause"] == "provider_credit_exhausted"
                  or terminal["credit_observation"] == "confirmed"), "local credit marker is not a confirmed native stop")
    return {"state": "confirmed_in_this_execution", "marker": previous._ref(marker, pin), "role": terminal["role"]}


def _waits(controller_session, controller_exit, awake_session, awake_exit):
    _require(all(type(value) is int for value in (controller_session, controller_exit, awake_session, awake_exit))
             and controller_session > 0 and awake_session > 0 and controller_session != awake_session,
             "requires both actually observed distinct tool OS waits")
    return {"controller_exec_session": controller_session, "controller_os_exit": controller_exit,
            "awake_exec_session": awake_session, "awake_helper_os_exit": awake_exit,
            "controller_os_wait_source": "actual tool wait observed by caller, not inferred from metadata"}


def _query_owned(top, children, containers):
    pids = [*top.values(), *(row["pid"] for row in children)]
    _require(len(pids) == len(set(pids)) and len(containers) == len({row["name"] for row in containers}),
             "ambiguous duplicate process or resource identity")
    top_queries = [{"role": role, "pid": pid, **previous._process(pid)} for role, pid in top.items()]
    if all(row["absent"] is True for row in top_queries):
        for row in children:
            row.update(pid_query=previous._process(row["pid"]), pgid_query=previous._process(row["pgid"], group=True))
        for row in containers:
            row.update(previous._container(row["name"]))
    absent = (all(row["absent"] is True for row in top_queries)
              and all(row["pid_query"]["absent"] is row["pgid_query"]["absent"] is True for row in children)
              and all(row["absent"] is True for row in containers))
    return absent, top_queries


def close_round(round_dir, controller_exec_session, controller_os_exit, awake_exec_session, awake_os_exit,
                *, launch_go_path, launch_go_sha256):
    """Call after both actual tool waits. Never launch or terminate work to establish absence."""
    round_dir, number = reporting.coordinates(round_dir)
    waits = _waits(controller_exec_session, controller_os_exit, awake_exec_session, awake_os_exit)
    execution = round_dir / "execution-001"
    closed, closed_pin = previous._read(execution / "closed.json")
    request, request_pin = previous._read(execution / "request.json")
    plan_path = previous._path(request["plan_path"])
    _require(plan_path.parent.parent == round_dir and plan_path.name == "plan.json"
             and re.fullmatch(r"prepare-[0-9]{3}", plan_path.parent.name)
             and request["schema"] == closed["schema"] == previous.SCHEMA
             and request["plan_sha256"] == closed["plan_sha256"], "closed controller has no exact registered plan")
    plan, plan_pin = previous._read(plan_path, request["plan_sha256"])
    _require(plan["schema"] == previous.SCHEMA and plan["round_number"] == number, "plan round registration differs")
    auth = reporting.authorization(plan["authorization"])
    helpers = _check_go(round_dir, number, launch_go_path, launch_go_sha256, plan_path, plan, plan_pin, auth)
    launch, launch_pin = previous._read(execution / "launch.json")
    awake, awake_pin = previous._read(execution / "owned-awake-closed.json")
    awake_start, awake_start_pin = previous._read(execution / "owned-awake-request.json")
    controller = request["os_pid"]
    _require(launch["schema"] == "prompt-rsi-native-launch/v1" and launch["round"] == number
             and launch["global_round"] == number + reporting.PRIOR_ROUNDS and launch["launch_owner"] == "/root"
             and launch["launch_go_sha256"] == launch_go_sha256
             and launch["controller_exec_session"] == controller_exec_session
             and launch["owned_awake_exec_session"] == awake_exec_session
             and launch["controller_pid"] == awake["controller_pid"] == controller
             and launch["request_sha256"] == awake["controller_request_sha256"] == request_pin
             and launch["plan_sha256"] == awake["controller_plan_sha256"] == plan_pin
             and previous._path(launch["plan_path"]) == plan_path
             and launch["owned_awake"] == awake_start and all(awake[key] == value for key, value in awake_start.items())
             and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", str(controller)]
             and type(awake["caffeinate_os_exit"]) is int, "actual launch or awake registration differs")
    completed = closed["status"] == "completed"
    _require((completed and closed["active_or_partial_cell"] is None and closed["error_type"] is None
              and controller_os_exit == awake_os_exit == awake["caffeinate_os_exit"] == 0)
             or (not completed and controller_os_exit != 0), "terminal record disagrees with the actual wait outcome")
    names = ("metadata-final-audit.json", "independent-owned-closure.json", "controller-closure.json",
             "close-round-receipt.json", "stopped-round-audit.json")
    _require(not any((execution / name).exists() or (execution / name).is_symlink() for name in names),
             "exclusive round closure output already exists")

    frozen = _freeze(plan_path, plan, round_dir)
    _, protocols = reporting.inspect_proposal(round_dir, plan)
    plan_cells = ten._plan_cells(plan)
    indexed = display.previous._closed_cell_index(closed)
    _require(not completed or len(indexed) == 4, "completed round lacks its exact four-cell roster")
    _require(closed["new_cards_written"] == 0 and closed["production_promoted"] is False,
             "controller reported unauthorized writeback or promotion")
    threads = _history(number)
    previous_count = len(threads)
    rows, children, containers = [], [], []
    unchecked = []
    for name, cell in plan_cells.items():
        audit = indexed.get(name)
        if not completed and (audit is None or audit["status"] not in {"scored", "budget_unknown"} or audit["credit_stop"]):
            if audit is not None:
                unchecked.append(name)
            continue
        rows.append(display._cell(execution, cell, audit, execution_closed=True, original=plan["original_card"],
                                  environment_pin=previous.ORIGIN_ENV_SHA))
        cell_processes, cell_containers = previous._audit_cell(execution, cell, audit, plan_path, plan,
                                                               protocols[cell["protocol"]], threads)
        children.extend(cell_processes)
        containers.extend(cell_containers)
    if completed:
        display.previous._check_closed_decision(closed, rows)
    top = {"controller": controller, "awake_helper": awake["helper_pid"], "caffeinate": awake["caffeinate_pid"]}
    absent, top_queries = _query_owned(top, children, containers)
    observed = datetime.now(timezone.utc).isoformat()
    absence = {"schema": "personal-memory/prompt-round-exact-owned-closure/v1", "observed_at_utc": observed,
               "verified": absent, "closed_sha256": closed_pin, "request_sha256": request_pin,
               "actual_waits": waits, "top_pid_queries": top_queries, "checker_queries": children,
               "evaluator_queries": containers, "global_resource_enumeration": False,
               "permission_denied_counted_as_absent": False, "live_processes_terminated": False}
    if not completed:
        partial = closed["active_or_partial_cell"] is not None or bool(unchecked)
        stopped = {"schema": "personal-memory/prompt-extended-stopped-round-audit/v1", "round": number,
                   "global_round": number + reporting.PRIOR_ROUNDS, "status": "blocked_stopped_or_partial",
                   "controller_status": closed["status"], "error_type": closed["error_type"],
                   "closed_sha256": closed_pin, "request_sha256": request_pin, "launch_go_sha256": launch_go_sha256,
                   "registered_cell_prefix": list(indexed), "active_or_partial_cell": closed["active_or_partial_cell"],
                   "unchecked_registered_cells": unchecked, "active_or_partial_cleanup_unverified": partial,
                   "verified_registered_absence": absent and not partial, "actual_waits": waits,
                   "caffeinate_os_exit": awake["caffeinate_os_exit"], "score_claim_made": False,
                   "credit": _stop_credit(execution, closed["status"]),
                   "registered_prefix_observations": absence}
        previous._write_new(execution / names[-1], previous._encoded(stopped))
        return stopped
    if not absent:
        return {"status": "blocked_exact_owned_absence_unverified", "score_claim_made": False,
                "independent_owned_observations": absence}

    journals = [role["trusted_verification"] for row in rows for role in row["roles"].values()]
    summary = Counter()
    for journal in journals:
        summary.update(journal["summary"])
    totals = {"scripts": summary["registered_checks"], "runs": summary["runs"],
              "proven_pairs": summary["proven_pairs"], "unknown_pairs": summary["unknown_pairs"]}
    complete = bool(totals["runs"]) and all(run["complete"] for j in journals for run in j["runs"])
    evidence_count = sum(len(audit["evidence_pins"]) for audit in indexed.values())
    metadata = {"schema": "personal-memory/prompt-round-metadata-final-audit/v1", "observed_at_utc": observed,
                "plan_sha256": plan_pin, "closed_sha256": closed_pin, "launch_go_sha256": launch_go_sha256,
                "source_and_inputs": frozen, "audit_sources": helpers, "previous_threads_checked": previous_count,
                "new_threads_checked": len(threads) - previous_count, "actual_roles": len(journals),
                "validation_totals": totals, "raw_evidence_pin_checks": evidence_count,
                "cells": [{"cell_id": row["cell_id"], "state": row["state"], "target": row["target"],
                           "regression": row["regression"], "roles": len(row["roles"])} for row in rows],
                "all_registered_check_outputs_complete": complete,
                "unmediated_command_stream_coverage": "unknown", "regression_used_for_adoption": False}
    metadata_path, absence_path, closure_path, receipt_path = (execution / name for name in names[:4])
    metadata_raw, absence_raw = previous._encoded(metadata), previous._encoded(absence)
    metadata_ref = previous._ref(metadata_path, sha256(metadata_raw).hexdigest())
    absence_ref = previous._ref(absence_path, sha256(absence_raw).hexdigest())
    adopted = closed["decision"]["protocol_adoption"] == "adopt_development_candidate"
    condition = "first_verified_formal_T_benefit" if adopted else "round_limit" if number == reporting.ROUND_LIMIT else None
    closure = {"schema": "personal-memory/environment-fourcell-external-closure/v1", "observed_at_utc": observed,
               "round": number, "global_round": number + reporting.PRIOR_ROUNDS, "campaign_stop_condition": condition,
               "plan_path": previous._relative(plan_path), "plan_sha256": plan_pin, "closed_sha256": closed_pin,
               "request_sha256": request_pin, "controller_pid": controller, **waits, "caffeinate_os_exit": 0,
               "launch_sha256": launch_pin, "launch_go_sha256": launch_go_sha256,
               "awake_request_sha256": awake_start_pin, "awake_closed_sha256": awake_pin,
               "independent_pid_query_empty": True, "owned_absence_verified": True,
               "metadata_audit_path": metadata_ref["path"], "metadata_audit_sha256": metadata_ref["sha256"],
               "independent_owned_closure_path": absence_ref["path"], "independent_owned_closure_sha256": absence_ref["sha256"],
               "raw_evidence_pin_checks": evidence_count, "source_and_input_pins_verified": True,
               "validation_totals": totals, "all_registered_check_outputs_complete": complete,
               "unmediated_command_stream_coverage": "unknown", "provider_or_test_calls": 0,
               "new_cards_written": 0, "production_promoted": False, "regression_used_for_adoption": False}
    closure_raw = previous._encoded(closure)
    receipt = {"schema": "personal-memory/prompt-round-close-receipt/v1", "status": "verified_closed_round",
               "round": number, "global_round": number + reporting.PRIOR_ROUNDS, "campaign_stop_condition": condition,
               "controller_closure": previous._ref(closure_path, sha256(closure_raw).hexdigest()),
               "metadata_audit": metadata_ref, "independent_owned_closure": absence_ref,
               "controller_closed": previous._ref(execution / "closed.json", closed_pin)}
    receipt_raw = previous._encoded(receipt)
    for path, raw in ((metadata_path, metadata_raw), (absence_path, absence_raw), (receipt_path, receipt_raw),
                      (closure_path, closure_raw)):
        previous._write_new(path, raw)
    return {**receipt, "receipt_sha256": sha256(receipt_raw).hexdigest(), "closure": closure}
