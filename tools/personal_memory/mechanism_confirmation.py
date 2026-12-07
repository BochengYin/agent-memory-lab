"""Prepare and compare independently verified paired coding executions."""

from __future__ import annotations

import json
import re
from collections import Counter
from copy import deepcopy
from hashlib import sha256

from .retrieval import TaskContext, _digest, _object, _text

SCHEMA = "personal-memory/mechanism-confirmation/v1"
_SIDES = ("before", "after")
_ROLES = {"implementation", "review"}
_SHA256 = re.compile(r"[a-f0-9]{64}")
_EMPTY_PACKET = sha256(b"").hexdigest()
_CASE_FIELDS = {
    "case_id", "context", "base_tree_sha256", "model", "effort", "budget_seconds",
    "source_bank", "packets",
}
_RECEIPTS = {"closure_receipt_sha256", "cleanup_receipt_sha256", "evaluation_receipt_sha256"}
_RUN_FIELDS = _RECEIPTS | {
    "case_id", "side", "run_id", "binding_sha256", "policy_sha256", "closed",
    "owned_absence_verified", "credit_stop", "target", "regression", "roles",
}


def _sha(value, name):
    if type(value) is not str or not _SHA256.fullmatch(value):
        raise ValueError(f"{name} must be a SHA-256 hex digest")


def _packet(packet, bank_ids):
    packet = _object(packet, {"memory_ids", "content_sha256"}, "memory packet")
    ids = packet["memory_ids"]
    if (type(ids) is not list or any(type(key) is not str or key not in bank_ids for key in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("packet must name distinct original cards in order")
    _sha(packet["content_sha256"], "packet content")
    if bool(ids) == (packet["content_sha256"] == _EMPTY_PACKET):
        raise ValueError("packet must use the empty-byte hash exactly when no card was delivered")


def make_request(before_policy: dict, after_policy: dict, cases: list[dict]) -> dict:
    """Bind immutable expected paired inputs, including both ordered packet byte hashes."""
    policies = {"before": before_policy, "after": after_policy}
    if any(type(policy) is not dict or not policy for policy in policies.values()):
        raise ValueError("both policies must be nonempty JSON objects")
    if type(cases) is not list or not cases:
        raise ValueError("confirmation requires at least one paired case")
    try:
        policies = json.loads(json.dumps(policies, allow_nan=False, sort_keys=True))
    except (TypeError, ValueError) as error:
        raise ValueError("policies must be valid JSON objects") from error
    policy_hashes = {side: _digest(policy) for side, policy in policies.items()}
    if policy_hashes["before"] == policy_hashes["after"]:
        raise ValueError("before and after must identify different policies")
    targets, case_ids, bound = set(), set(), []
    for case in cases:
        case = deepcopy(_object(case, _CASE_FIELDS, "confirmation case"))
        for name in ("case_id", "model", "effort"):
            _text(case[name], name, 512)
        context = TaskContext.from_dict(case["context"])
        target = (context.repository.casefold(), context.task_id, context.revision)
        if case["case_id"] in case_ids or target in targets:
            raise ValueError("confirmation cases and target coordinates must be unique")
        case_ids.add(case["case_id"])
        targets.add(target)
        _sha(case["base_tree_sha256"], "base tree")
        if type(case["budget_seconds"]) is not int or case["budget_seconds"] <= 0:
            raise ValueError("budget_seconds must be a positive integer")
        if type(case["source_bank"]) is not list:
            raise ValueError("source bank must be an ordered array")
        bank_ids = set()
        for card in case["source_bank"]:
            card = _object(card, {"memory_id", "content_sha256"}, "original card")
            _text(card["memory_id"], "original card ID", 512)
            _sha(card["content_sha256"], "original card content")
            if card["memory_id"] in bank_ids:
                raise ValueError("source bank has a duplicate card ID")
            bank_ids.add(card["memory_id"])
        packets = _object(case["packets"], set(_SIDES), "paired expected packets")
        for packet in packets.values():
            _packet(packet, bank_ids)
        before, after = packets["before"], packets["after"]
        if ((before["memory_ids"] == after["memory_ids"])
                != (before["content_sha256"] == after["content_sha256"])):
            raise ValueError("ordered card identities and packet byte hashes disagree")
        binding = {key: value for key, value in case.items() if key != "packets"}
        bound.append({**case, "binding_sha256": _digest(binding)})
    body = {"schema": SCHEMA, "policies": policies, "policy_sha256": policy_hashes, "cases": bound}
    return {**body, "request_sha256": _digest(body)}


def _check_request(request):
    request = _object(request, {"schema", "policies", "policy_sha256", "cases", "request_sha256"},
                      "confirmation request")
    if request["schema"] != SCHEMA or type(request["cases"]) is not list:
        raise ValueError("invalid confirmation request schema")
    policies = _object(request["policies"], set(_SIDES), "confirmation policies")
    cases = []
    for case in request["cases"]:
        case = _object(case, _CASE_FIELDS | {"binding_sha256"}, "bound confirmation case")
        cases.append({key: value for key, value in case.items() if key != "binding_sha256"})
    rebuilt = make_request(policies["before"], policies["after"], cases)
    if request != rebuilt:
        raise ValueError("confirmation request SHA-256 or frozen binding differs")


def _validate_runs(request, runs):
    cases = {case["case_id"]: case for case in request["cases"]}
    pairs, run_ids, receipts = {}, set(), set()
    for run in runs:
        run = _object(run, _RUN_FIELDS, "execution run")
        _text(run["case_id"], "execution case ID", 512)
        _text(run["run_id"], "execution run ID", 512)
        side = run["side"]
        if side not in _SIDES or run["case_id"] not in cases:
            raise ValueError("execution run is outside the requested paired cases")
        coordinate = (run["case_id"], side)
        if coordinate in pairs or run["run_id"] in run_ids:
            raise ValueError("each arm must use a distinct actual run")
        pairs[coordinate] = run
        run_ids.add(run["run_id"])
        case = cases[run["case_id"]]
        if (run["binding_sha256"] != case["binding_sha256"]
                or run["policy_sha256"] != request["policy_sha256"][side]):
            raise ValueError("execution base, environment, bank, or policy binding differs")
        if any(run[metric] is not None and type(run[metric]) is not bool
               for metric in ("target", "regression")):
            raise ValueError("T and R must be true, false, or null")
        if any(type(run[key]) is not bool for key in ("closed", "owned_absence_verified")):
            raise ValueError("execution closure and owned absence must be Boolean")
        if not (run["closed"] and run["owned_absence_verified"]):
            continue
        roles = _object(run["roles"], _ROLES, "actual role receipts")
        receipt_hashes = [run[key] for key in sorted(_RECEIPTS)]
        for role in roles.values():
            role = _object(role, {"packet", "receipt_sha256"}, "actual role receipt")
            if role["packet"] != case["packets"][side]:
                raise ValueError("an actual role memory packet differs from the frozen packet")
            receipt_hashes.append(role["receipt_sha256"])
        for digest in receipt_hashes:
            _sha(digest, "execution or role receipt")
            if digest in receipts:
                raise ValueError("an execution or role receipt was reused")
            receipts.add(digest)
    return pairs


def _counts(values):
    counts = Counter(values)
    return {"pass": counts[True], "fail": counts[False], "unknown": counts[None]}


def decide(request: dict, result: dict | None = None, *, verify_receipts=None) -> dict:
    """Recommend from T alone, after a trusted adapter independently verifies real receipts.

    The verifier receives snapshots of both documents. It must bind actual run identity,
    matching inputs, independent exit/cleanup and formal scores, and memory submitted to
    each role to the backing artifacts. A caller-provided execution flag is not verification.
    """
    request = deepcopy(request)
    result = deepcopy(result)
    _check_request(request)
    report = {
        "request_sha256": request["request_sha256"], "decision": "pending_verified_execution",
        "reason": "verified_execution_required", "receipt_verification": False,
        "credit_stop_reported": False, "target": None, "regression": None,
    }
    if verify_receipts is not None and not callable(verify_receipts):
        raise ValueError("verify_receipts must be callable")
    if result is None:
        return report
    result = _object(result, {"request_sha256", "credit_stop", "runs"}, "execution result")
    if result["request_sha256"] != request["request_sha256"]:
        raise ValueError("execution result belongs to a different request SHA-256")
    runs = result["runs"]
    if (type(runs) is not list or type(result["credit_stop"]) is not bool
            or any(type(run) is not dict or type(run.get("credit_stop")) is not bool for run in runs)):
        raise ValueError("execution result must declare run and campaign credit status")
    if result["credit_stop"] or any(run["credit_stop"] for run in runs):
        return {**report, "decision": "inconclusive", "reason": "credit_stop_reported",
                "credit_stop_reported": True}
    pairs = _validate_runs(request, runs)
    if verify_receipts is None:
        return report
    if (len(pairs) != 2 * len(request["cases"])
            or any(not (run["closed"] and run["owned_absence_verified"]) for run in pairs.values())):
        return {**report, "decision": "inconclusive", "reason": "paired_execution_incomplete"}
    if verify_receipts(deepcopy(request), deepcopy(result)) is not True:
        return {**report, "decision": "inconclusive", "reason": "receipt_verification_failed"}
    all_cases = request["cases"]
    changed = [case for case in all_cases if case["packets"]["before"] != case["packets"]["after"]]
    outcomes = Counter(tuple(pairs[(case["case_id"], side)]["target"] for side in _SIDES)
                       for case in changed)
    unknown = sum(count for pair, count in outcomes.items() if None in pair)
    gain, reverse = outcomes[(False, True)], outcomes[(True, False)]
    target = {"changed_pairs": len(changed), "unchanged_pairs": len(all_cases) - len(changed),
              "gain": gain, "reverse": reverse, "tie": outcomes[(False, False)] + outcomes[(True, True)],
              "unknown": unknown}
    regression = {
        side: _counts(pairs[(case["case_id"], side)]["regression"] for case in all_cases)
        for side in _SIDES
    }
    if not changed:
        decision, reason = "inconclusive", "no_packet_difference"
    elif unknown:
        decision, reason = "inconclusive", "unknown_target_outcome"
    elif gain and not reverse:
        decision, reason = "recommend_adopt", "target_gain_without_reverse"
    else:
        decision, reason = "retain", "target_reverse" if reverse else "no_target_gain"
    return {**report, "decision": decision, "reason": reason, "receipt_verification": True,
            "target": target, "regression": regression}
