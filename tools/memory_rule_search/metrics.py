"""Validate paired local measurements and apply the selector promotion order.

Complete target and regression evidence comes first. A per-case regression loss
blocks promotion, then target net gains outrank regression improvements, and
tokens can break a tie only when both verdicts match on every case. Elapsed time
is reported but never substitutes for those priorities.
"""

from __future__ import annotations

import hashlib
import json
import math
import re

_ARMS = ("incumbent", "candidate")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ARM_FIELDS = {
    "policy_sha256", "run_id", "target", "regression", "tokens", "elapsed_seconds"
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _canonical_sha256(value: object) -> str:
    def validate(node: object) -> None:
        if type(node) is dict:
            _require(all(type(key) is str for key in node), "JSON object keys must be strings")
            for child in node.values():
                validate(child)
        elif type(node) is list:
            for child in node:
                validate(child)
        else:
            _require(node is None or type(node) in (str, bool, int, float), "JSON value required")
            _require(type(node) is not float or math.isfinite(node), "finite JSON number required")

    validate(value)
    raw = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_hash(value: object) -> bool:
    return type(value) is str and _HASH.fullmatch(value) is not None


def _validate_arm(value: object, policy_sha256: str, run_ids: set[str]) -> None:
    _require(type(value) is dict and set(value) == _ARM_FIELDS, "exact result arm fields required")
    _require(
        _is_hash(value["policy_sha256"]) and value["policy_sha256"] == policy_sha256,
        "result arm policy digest differs",
    )
    run_id = value["run_id"]
    _require(type(run_id) is str and bool(run_id.strip()), "nonempty run_id required")
    _require(run_id not in run_ids, "run_id must be globally unique within the batch")
    run_ids.add(run_id)
    for field in ("target", "regression"):
        _require(value[field] is None or type(value[field]) is bool, "verdict must be bool or null")
    tokens = value["tokens"]
    _require(
        tokens is None or (type(tokens) is int and tokens >= 0),
        "tokens must be a nonnegative integer or null",
    )
    seconds = value["elapsed_seconds"]
    _require(
        seconds is None or (
            type(seconds) in (int, float) and seconds >= 0
            and (type(seconds) is int or math.isfinite(seconds))
        ),
        "elapsed_seconds must be finite, nonnegative or null",
    )


def _measurement(values: list, field: str) -> dict:
    measured = [value for value in values if value is not None]
    if field == "tokens":
        observed_total = sum(measured)
    else:
        try:
            observed_total = math.fsum(measured)
        except (OverflowError, ValueError) as error:
            raise ValueError("elapsed_seconds total must remain finite") from error
        _require(math.isfinite(observed_total), "elapsed_seconds total must remain finite")
    missing = len(values) - len(measured)
    return {
        "total": None if missing else observed_total,
        "observed_total": observed_total,
        "measured": len(measured),
        "missing": missing,
    }


def _arm_metrics(rows: list[dict], arm: str) -> dict:
    values = [row[arm] for row in rows]
    result = {}
    for field in ("target", "regression"):
        result[field] = {
            "pass": sum(value[field] is True for value in values),
            "fail": sum(value[field] is False for value in values),
            "unknown": sum(value[field] is None for value in values),
        }
    for field in ("tokens", "elapsed_seconds"):
        result[field] = _measurement([value[field] for value in values], field)
    return result


def _paired_metrics(rows: list[dict], field: str) -> dict:
    pairs = [(row["incumbent"][field], row["candidate"][field]) for row in rows]
    gains = sum(before is False and after is True for before, after in pairs)
    losses = sum(before is True and after is False for before, after in pairs)
    unknown = sum(before is None or after is None for before, after in pairs)
    return {
        "gains": gains,
        "losses": losses,
        "ties": sum(before is not None and after is before for before, after in pairs),
        "unknown": unknown,
        "net_gain": gains - losses,
        "same_per_case": None if unknown else all(before is after for before, after in pairs),
    }


def evaluate_results(request: dict, request_sha256: str, results: dict) -> dict:
    """Return a JSON-safe decision; malformed or unbound evidence raises ValueError.

    Rows may arrive in any order, but every requested case needs exactly one row
    containing both policy-bound arms. Null verdicts remain UNKNOWN, and null
    resource measurements never become zero-cost evidence.
    """
    _require(type(request) is dict, "request must be an object")
    _require(_is_hash(request_sha256), "request_sha256 must be a lowercase SHA-256 digest")
    _require(_canonical_sha256(request) == request_sha256, "request digest differs")
    case_ids = request.get("case_ids")
    _require(
        type(case_ids) is list and bool(case_ids)
        and all(type(case_id) is str and bool(case_id.strip()) for case_id in case_ids),
        "case_ids must be nonempty strings",
    )
    _require(len(set(case_ids)) == len(case_ids), "case_ids must be unique")
    policy_hashes = {}
    for arm in _ARMS:
        binding = request.get(arm)
        _require(
            type(binding) is dict and set(binding) == {"policy", "sha256"},
            "exact policy binding required",
        )
        _require(
            type(binding["policy"]) is dict and _is_hash(binding["sha256"]),
            "policy object and digest required",
        )
        _require(_canonical_sha256(binding["policy"]) == binding["sha256"], "policy digest differs")
        policy_hashes[arm] = binding["sha256"]
    _require(
        type(results) is dict and set(results) == {"schema", "request_sha256", "rows"}
        and type(results["schema"]) is str
        and results["schema"] == "memory-rule-search.results/v1"
        and _is_hash(results["request_sha256"])
        and results["request_sha256"] == request_sha256,
        "results must bind the exact request and results schema",
    )
    _require(type(results["rows"]) is list, "results rows must be a list")
    by_case, run_ids = {}, set()
    expected = set(case_ids)
    for row in results["rows"]:
        _require(type(row) is dict and set(row) == {"case_id", *_ARMS}, "exact paired row required")
        case_id = row["case_id"]
        _require(type(case_id) is str and case_id in expected, "unregistered case_id")
        _require(case_id not in by_case, "duplicate case_id")
        for arm in _ARMS:
            _validate_arm(row[arm], policy_hashes[arm], run_ids)
        by_case[case_id] = row
    _require(set(by_case) == expected, "results must cover every requested case")
    rows = [by_case[case_id] for case_id in case_ids]
    metrics = {
        "case_count": len(rows),
        **{arm: _arm_metrics(rows, arm) for arm in _ARMS},
        "paired": {field: _paired_metrics(rows, field) for field in ("target", "regression")},
    }
    target, regression = metrics["paired"]["target"], metrics["paired"]["regression"]
    complete = not target["unknown"] and not regression["unknown"]
    metrics["complete_target_regression"] = complete
    if not complete:
        decision, reason = "inconclusive", "target_or_regression_evidence_unknown"
    elif regression["losses"]:
        decision, reason = "retained", "per_case_regression_loss"
    elif target["net_gain"] > 0:
        decision, reason = "promoted", "net_target_gain_without_regression_loss"
    elif target["same_per_case"] and regression["gains"]:
        decision, reason = "promoted", "regression_improvement_with_identical_target_verdicts"
    elif target["same_per_case"] and regression["same_per_case"]:
        incumbent_tokens = metrics["incumbent"]["tokens"]["total"]
        candidate_tokens = metrics["candidate"]["tokens"]["total"]
        if incumbent_tokens is None or candidate_tokens is None:
            decision, reason = "retained", "token_tiebreak_measurements_incomplete"
        elif candidate_tokens < incumbent_tokens:
            decision, reason = "promoted", "lower_complete_tokens_with_identical_verdicts"
        else:
            decision, reason = "retained", "complete_tokens_not_lower_with_identical_verdicts"
    else:
        decision, reason = "retained", "no_improvement_under_target_then_regression_priorities"
    return {"decision": decision, "reason": reason, "metrics": metrics}
