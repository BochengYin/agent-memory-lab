"""Target-only scoring for paired, accumulated-memory exposures."""

from collections import Counter


ARMS = ("max1", "max2")
ROLES = {"implementation", "review"}


def _count(values):
    counts = Counter(values)
    return {"pass": counts[True], "fail": counts[False], "unknown": counts[None]}


def _delivery_proven(result, expected):
    roles = result["roles"]
    return (
        len(roles) == 2
        and {role["role"] for role in roles} == ROLES
        and all(role.get("completed") is True
                and role.get("stdin_submitted") is True
                and role.get("owned_process_group_absent") is True
                and role.get("memory_sha256") == expected["body_sha256"] for role in roles)
    )


def _case_result(planned, baseline, arms):
    target = {arm: (arms[arm]["checks"] or {}).get("target") if arm in arms else None for arm in ARMS}
    regression = {arm: (arms[arm]["checks"] or {}).get("regression") if arm in arms else None for arm in ARMS}
    exposure = planned["selection"]
    first = exposure["max1"]["card_sha256s"]
    second = exposure["max2"]["card_sha256s"]
    distinct = len(first) == 1 and len(second) == 2 and first == second[:1]
    delivered = {arm: arm in arms and _delivery_proven(arms[arm], exposure[arm]) for arm in ARMS}
    if not distinct:
        comparison = "no_second_card_contrast" if first == second else "non_nested_selection"
    elif baseline.get("target") is not False:
        comparison = "unrepaired_target_failure_unverified"
    elif not all(delivered.values()) or any(value is None for value in target.values()):
        comparison = "target_or_delivery_unknown"
    elif target["max2"] and not target["max1"]:
        comparison = "gain"
    elif target["max1"] and not target["max2"]:
        comparison = "reverse"
    else:
        comparison = "tie"
    return {
        "case_id": planned["case_id"],
        "repo_id": planned["repo_id"],
        "provider": planned["provider"],
        "task_id": planned["task_id"],
        "baseline_target": baseline.get("target"),
        "baseline_regression": baseline.get("regression"),
        "target": target,
        "regression": regression,
        "selected_cards": {arm: len(exposure[arm]["card_sha256s"]) for arm in ARMS},
        "delivery_proven": delivered,
        "comparison": comparison,
    }


def summarize(cases, baseline_by_case, results, *, run_closed):
    """Assess T on real second-card pairs and report R independently."""
    expected = {case["case_id"] for case in cases}
    if len(expected) != len(cases):
        raise ValueError("duplicate planned case")
    indexed = {case_id: {} for case_id in expected}
    for result in results:
        pair = indexed.get(result["case_id"])
        arm = result["arm"]
        if pair is None or arm not in ARMS or arm in pair:
            raise ValueError("unexpected or duplicate result coordinate")
        pair[arm] = result
    rows = [_case_result(case, baseline_by_case.get(case["case_id"], {}), indexed[case["case_id"]])
            for case in cases]
    categories = ("gain", "reverse", "tie", "target_or_delivery_unknown",
                  "unrepaired_target_failure_unverified", "no_second_card_contrast",
                  "non_nested_selection")
    counts = Counter(row["comparison"] for row in rows)
    if not run_closed or counts["target_or_delivery_unknown"] or counts["unrepaired_target_failure_unverified"]:
        decision = "inconclusive"
    elif not sum(counts[name] for name in ("gain", "reverse", "tie")):
        decision = "inconclusive"
    else:
        decision = "promote_max2" if counts["gain"] > counts["reverse"] else "retain_max1"
    return {
        "decision": decision,
        "decision_metric": "repaired_target_on_proven_second_card_contrast",
        "baseline": {name: _count(row["baseline_" + name] for row in rows)
                     for name in ("target", "regression")},
        "target": {arm: _count(row["target"][arm] for row in rows) for arm in ARMS},
        "regression_observed": {arm: _count(row["regression"][arm] for row in rows) for arm in ARMS},
        "paired_target": {name: counts[name] for name in categories},
        "rows": rows,
    }
