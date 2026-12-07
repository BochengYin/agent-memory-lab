"""Generate pure retrieval-rule candidates for single-card Codex evaluation."""

from itertools import combinations

from .policy import BASE_POLICY, POLICY_DOMAINS, select as _select, validate_policy
from .proposer import propose


BASE_RULE = {**BASE_POLICY, "max_cards": 1}
SELECTION_FIELDS = frozenset({"recall_strategy", "min_concept_matches", "min_field_matches",
                              "scope_rerank", "abstention", "tie_break"})


def _validated(rule):
    policy = validate_policy(rule)
    if any(policy[field] != BASE_RULE[field] for field in policy if field not in SELECTION_FIELDS):
        raise ValueError("only retrieval settings may change in a single-card selection round")
    return policy


def select(rule, cards, question, encode):
    """Run the original selector and renderer over the admitted earlier bank."""
    return _select(_validated(rule), cards, question, encode)


def _explanation(change):
    field, value = change["field"], change["to"]
    if field == "min_concept_matches":
        return f"把概念匹配的入围门槛设为 {value} 项"
    if field == "min_field_matches":
        return f"把卡片字段的入围门槛设为 {value} 项"
    return {
        ("recall_strategy", "concepts"): "按题面和卡片的概念重叠召回",
        ("recall_strategy", "field_aware"): "按题面和卡片的适用条件、影响范围及不变量的词项重叠召回",
        ("scope_rerank", "none"): "按召回分数排列入围的卡",
        ("scope_rerank", "surface"): "优先选择影响范围与题面重合更多的入围卡",
        ("abstention", "none"): "按召回门槛直接保留入围的卡",
        ("abstention", "trigger_or_surface"): "要求适用条件或影响范围与题面有词项重叠",
        ("tie_break", "chronological"): "匹配并列时优先较早写入的卡",
        ("tie_break", "recent"): "匹配并列时优先较晚写入的卡",
    }[(field, value)]


def candidates(incumbent):
    """Enumerate selection hypotheses, with single-setting changes first."""
    incumbent = _validated(incumbent)
    widths = [len(domain) - 1 for domain in POLICY_DOMAINS.values()]
    limit = sum(widths) + sum(left * right for left, right in combinations(widths, 2))
    rows = [row for row in propose(incumbent, {}, set(), limit=limit)
            if all(change["field"] in SELECTION_FIELDS for change in row["changes"])]
    return [
        {"rule": row["policy"], "changes": row["changes"],
         "why": "、".join(_explanation(change) for change in row["changes"]) + "。"}
        for row in sorted(rows, key=lambda row: len(row["changes"]))
    ]
