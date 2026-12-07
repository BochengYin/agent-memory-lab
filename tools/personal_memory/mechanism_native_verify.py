"""Read back one native arm without claiming the controller has exited."""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt
from tools.memory_rule_search import repo_pair, repo_pair_absence
from tools.memory_rule_search.loop import digest

SCHEMA = "personal-memory/native-arm-readback/v1"
_ROLES = ("implementation", "review")
_SHA = re.compile(r"[a-f0-9]{64}")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _is_sha(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def _read(path):
    path = repo_pair_absence._ordinary_path(path)
    _require(path.is_file() and path.stat().st_size <= 32 * 1024 * 1024,
             "bounded regular arm metadata required")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return repo_pair_absence._metadata(path, digest=sha), sha


def _scored_evaluation(directory, native_plan, case, result):
    checks = result["checks"]
    candidate = result["candidate_tree_sha256"]
    baseline = case["baseline_commitments"]
    _require(_is_sha(case["base_tree_sha256"]) and _is_sha(candidate)
             and type(baseline) is dict
             and baseline.get("supplied_candidate_sha256") == case["base_tree_sha256"],
             "scored arm lacks its frozen candidate and fresh base commitments")
    commitments = {**baseline, "supplied_candidate_sha256": candidate}
    _require(checks["commitments"] == commitments
             and checks["status"] == "completed" and checks["provider_called"] is False
             and checks["reference_solution_loaded"] is False
             and checks["private_content_exported"] is False
             and checks["target_only_evidence"] is True
             and checks["lifecycle"] and all(value is True for value in checks["lifecycle"].values()),
             "evaluator score, commitments, or lifecycle differs from the frozen base")
    evaluations = {"pass": True, "fail": False, "infrastructure_failure": None, None: None}
    partitions = checks["partition_statuses"]
    for metric in ("target", "regression"):
        observed = partitions.get(metric)
        _require((observed is None or type(observed) is str) and observed in evaluations
                 and checks[metric] is evaluations[observed],
                 "T and R must match their own reported evaluator partition")
    _require(type(checks["target"]) is bool, "evaluator has no independently scored T")
    evaluation = directory / "evaluation"
    registration, registration_sha = _read(evaluation / "request.json")
    stored, result_sha = _read(evaluation / "result.json")
    _require(stored == checks and registration == {
        "schema": checks["schema"],
        "repo_id": case["repo_id"],
        "task_id": case["task_id"],
        "phase": "attempt",
        "evaluation_timeout_seconds": native_plan["evaluation_seconds"],
        "target_only_evidence": True,
        "commitments": commitments,
        "provider_called": False,
        "adapter_sha256": native_plan["source_runner_pins"]["repo_checks.py"],
    }, "evaluator registration or raw result does not match the scored arm")
    return registration_sha, result_sha


def audit_arm(parent, native_plan, case, arm, result, expected_selection, question, *,
              docker_run=subprocess.run):
    """Verify metadata, exact evaluator absence and both actual role input receipts.

    Use a separate observed controller OS wait before confirming a round. An
    unscored credit or budget stop cannot be converted to a scored execution.
    """
    parent = Path(parent)
    _require(native_plan["policies"][arm]["role_delivery"] == "both",
             "native verification requires the same frozen packet for both roles")
    cards = expected_selection.cards
    rendered = render_lessons_prompt(cards, question) if cards else ""
    _require(rendered == expected_selection.body and (arm != "none" or not cards),
             "expected packet differs from the original admitted card rendering")
    exposure = repo_pair._packet_evidence(native_plan["policies"][arm], expected_selection, question)
    _require(exposure == case["exposure"][arm], "frozen role exposure differs from original cards")
    directory = parent / case["repo_id"] / arm
    registration, registration_sha = _read(directory / "request.json")
    stored, result_sha = _read(directory / "result.json")
    audit = repo_pair_absence._arm_audit(parent, native_plan, case, arm, result)
    _require(stored == result and all(result[key] == value for key, value in registration.items()),
             "native registration and raw result differ")
    _require(result["roles"] and all(row["terminal_reported_group_absent"]
                                    for row in audit["role_terminals"]),
             "a real native role is missing or its owned process group did not close")
    credit = False
    roles, threads = {}, set()
    for role, terminal in zip(_ROLES, result["roles"], strict=False):
        raw, raw_sha = _read(directory / f"{role}.json")
        expected = exposure[role]
        _require(raw == terminal and raw["stdin_sha256"] == expected["stdin_sha256"]
                 and raw["memory_sha256"] == expected["sha256"]
                 and type(raw["stdin_submitted"]) is bool, "actual role input lineage differs")
        confirmed = raw["credit_observation"] == "confirmed"
        _require(confirmed == (raw["stop_cause"] == "provider_credit_exhausted"),
                 "native credit status differs from terminal evidence")
        if confirmed:
            _require(type(raw["credit_terminal_error_count"]) is int
                     and type(raw["provider_error_envelope_count"]) is int
                     and 0 < raw["credit_terminal_error_count"] <= raw["provider_error_envelope_count"]
                     and raw["completed"] is False,
                     "credit stop lacks a trusted provider error observation")
            credit = True
        if raw["completed"] is True:
            host_threads = raw["thread_sha256s"]
            _require(raw["stop_cause"] is None and raw["exit_code"] == 0
                     and raw["jsonl_complete"] is True and raw["stdin_submitted"] is True
                     and raw["credit_observation"] == "not_observed"
                     and raw["credit_terminal_error_count"] == raw["provider_error_envelope_count"] == 0
                     and type(host_threads) is list and len(host_threads) == 1
                     and _is_sha(host_threads[0]) and host_threads[0] not in threads,
                     "a completed role lacks a distinct clean native session")
            threads.add(host_threads[0])
        packet = {"memory_ids": [card.memory_id for card in cards],
                  "content_sha256": raw["memory_sha256"]} if raw["stdin_submitted"] else None
        roles[role] = {"receipt_sha256": raw_sha, "stdin_submitted": raw["stdin_submitted"],
                       "packet": packet,
                       "thread_sha256s": raw["thread_sha256s"]}
    status = "scored"
    checks = result["checks"]
    eval_request_sha = eval_sha = None
    if credit:
        _require(result["roles"][-1]["stop_cause"] == "provider_credit_exhausted"
                 and all(row["completed"] is True for row in result["roles"][:-1])
                 and checks is None and result["candidate_tree_sha256"] is None,
                 "credit evidence must terminate the arm before evaluation")
        status = "credit_stop"
    elif checks is None:
        deadlines = repo_pair._helper("continue-003.py")
        _require(deadlines._clean_deadline(result)
                 and all(row["credit_observation"] == "not_observed"
                         and row["credit_terminal_error_count"] == row["provider_error_envelope_count"] == 0
                         for row in result["roles"]), "unscored arm lacks a clean owned budget stop")
        status = "budget_unknown"
    else:
        _require(tuple(roles) == _ROLES and all(row["completed"] is True for row in result["roles"]),
                 "scored arm requires both complete native roles")
        records = checks["owned_evaluator_cleanup"]
        _require(any(row["created"] for row in records)
                 and all(row["removed"] is True and row["network_none"] is True for row in records),
                 "scored arm lacks created and cleaned offline evaluator evidence")
        eval_request_sha, eval_sha = _scored_evaluation(directory, native_plan, case, result)
    names = sorted(row["name"] for row in audit["journaled_evaluators"])
    _require(len(names) == len(set(names)) and (status != "scored" or bool(names)),
             "scored arm must declare distinct owned evaluator resources")
    docker = repo_pair_absence._observe_docker(names, run=docker_run)
    _require(docker["status"] == ("absent" if names else "no_journaled_names"),
             "independent exact evaluator absence is unverified")
    closure = {"scope": "post_arm_only", "request_sha256": registration_sha, "result_sha256": result_sha,
               "roles": {role: row["receipt_sha256"] for role, row in roles.items()}, "status": status}
    cleanup = {**closure, "exact_evaluators": names, "docker": docker,
               "native_process_groups": "verified_terminal_receipts"}
    return {
        "schema": SCHEMA, "case_id": case["case_id"], "arm": arm, "status": status,
        "target": checks["target"] if status == "scored" else None,
        "regression": checks["regression"] if status == "scored" else None,
        "base_tree_sha256": case["base_tree_sha256"], "candidate_tree_sha256": result["candidate_tree_sha256"],
        "request_sha256": registration_sha, "result_sha256": result_sha,
        "closure": closure, "closure_receipt_sha256": digest(closure),
        "cleanup": cleanup, "cleanup_receipt_sha256": digest(cleanup),
        "evaluation_request_sha256": eval_request_sha, "evaluation_receipt_sha256": eval_sha,
        "selected": [{"memory_id": card.memory_id, "source_task_id": card.source_task_id,
                      "content_sha256": card.content_sha256} for card in cards],
        "roles": roles, "owned_absence_verified": True, "credit_stop": credit,
        "controller_os_wait_observed": False,
    }
