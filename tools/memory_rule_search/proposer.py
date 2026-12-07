"""Deterministic, evidence-guided proposals over the finite memory policy space.

The proposer makes hypotheses, not promotion decisions. Counts describe measured
failure categories; optional comparable history supplies successful changes and
observed regression losses. Unknown outcomes are never scored as failures.
"""
from __future__ import annotations

from itertools import combinations, product
import re

from .policy import BASE_POLICY, POLICY_DOMAINS, validate_policy

_CATEGORIES = ("regressions", "misses", "irrelevant", "delivery", "writeback", "redundant", "budget")
_PRIORITY = dict(zip(_CATEGORIES, (100, 80, 80, 75, 75, 60, 50)))
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_LABELS = {
    "regressions": "回归退步", "misses": "漏召回", "irrelevant": "不相关注入",
    "delivery": "交付问题", "writeback": "写回问题", "redundant": "重复记忆", "budget": "预算排除",
}


def _counts(feedback: dict) -> dict[str, int]:
    """Prefer incumbent diagnostics when a caller provides both measured arms."""
    source = feedback.get("diagnostics", feedback)
    if type(source) is not dict:
        raise ValueError("feedback diagnostics must be an object")
    if type(source.get("incumbent")) is dict:
        source = source["incumbent"]
    elif type(feedback.get("incumbent")) is dict:
        source = feedback["incumbent"].get("diagnostics", feedback["incumbent"])
    if type(source) is not dict:
        raise ValueError("incumbent diagnostics must be an object")
    result = {}
    for category in _CATEGORIES:
        value = source.get(category, feedback.get(category, 0))
        if value is None:
            value = 0
        if type(value) is not int or value < 0:
            raise ValueError("failure counts must be nonnegative integers or null")
        result[category] = value
    return result


def _history(feedback: dict, digest) -> tuple[set[str], dict[tuple, int]]:
    rows = feedback.get("history", feedback.get("archive", []))
    if type(rows) is not list:
        raise ValueError("feedback history must be a list")
    seen, effects = set(), {}
    for row in rows:
        if type(row) is not dict:
            raise ValueError("history summaries must be objects")
        request = row.get("request") if type(row.get("request")) is dict else {}
        candidate = row.get("candidate", request.get("candidate", row.get("policy")))
        if type(candidate) is dict:
            candidate = candidate.get("policy", candidate)
            try:
                seen.add(digest(validate_policy(candidate)))
            except ValueError:
                # An effect-only summary need not contain a full policy.
                pass
        verdict = row.get("verdict") if type(row.get("verdict")) is dict else row
        credit = 2 if verdict.get("decision") == "promoted" else 0
        metrics = verdict.get("metrics", row.get("metrics", {}))
        paired = metrics.get("paired", {}) if type(metrics) is dict else {}
        regression = paired.get("regression", {}) if type(paired) is dict else {}
        losses = regression.get("losses", 0) if type(regression) is dict else 0
        if type(losses) is int and losses > 0:
            credit -= 3 * losses
        changes = row.get("changes", request.get("changes", []))
        if type(changes) is not list:
            raise ValueError("history changes must be a list")
        for change in changes:
            if type(change) is not dict:
                raise ValueError("history changes must be objects")
            field = change.get("field")
            after = change.get("to", change.get("after"))
            if (type(field) is str and field in POLICY_DOMAINS
                    and type(after) is type(POLICY_DOMAINS[field][0])
                    and after in POLICY_DOMAINS[field]):
                key = (field, after)
                effects[key] = effects.get(key, 0) + credit
    return seen, effects


def _active(field: str, policy: dict) -> bool:
    if field == "min_concept_matches":
        return policy["recall_strategy"] == "concepts"
    if field == "min_field_matches":
        return policy["recall_strategy"] == "field_aware"
    return True


def _effect(field: str, before, after) -> str:
    if field in ("min_concept_matches", "min_field_matches"):
        return "恢复低重叠相关卡，可能增加噪声" if after < before else "减少弱匹配注入，可能损失召回"
    return {
        "recall_strategy": "改变召回所用字段，检验相关卡覆盖是否改善",
        "scope_rerank": "检验作用面重排能否减少同名但不适用的卡",
        "abstention": "检验触发条件与作用面筛选的错误注入和错误弃用",
        "max_cards": "检验上下文覆盖、重复程度与曝光成本的变化",
        "proxy_token_budget": "检验整卡预算排除、任务质量与实际总 token 的变化",
        "tie_break": "检验同分卡的时间顺序是否影响后续任务",
        "diversity": "检验不同来源的卡是否提供互补信息",
        "application_protocol": "检验使用指引是否带来可验证的任务或回归改善",
        "role_delivery": "检验角色放置对任务与回归的影响，仍须核验实际交付",
        "capture_strategy": "重新生成并核验卡片后，检验抽象和写回覆盖是否改善",
        "bank_retention": "检验旧卡保留与噪声之间的取舍，不删除原始证据",
        "bank_dedup": "检验候选视图去重是否减少重复而保留有效经验",
    }.get(field, "检验该维度对任务、回归和资源计量的影响")


def _recipes(policy: dict):
    """Named interactions encode testable mechanisms, rather than random bundles."""
    recipes = [
        ("regressions", {"abstention": "trigger_or_surface"}, "先过滤缺少适用证据的注入"),
        ("regressions", {"scope_rerank": "surface", "abstention": "trigger_or_surface"}, "联合重排与弃用控制负迁移"),
        ("misses", {"recall_strategy": "field_aware"}, "用卡片字段补充概念召回"),
        ("misses", {"recall_strategy": "field_aware", "min_field_matches": 1}, "切换召回表面并降低该表面的门槛"),
        ("misses", {"recall_strategy": "field_aware", "scope_rerank": "surface"}, "扩展召回后用作用面重排控制噪声"),
        ("misses", {"abstention": "none"}, "检验适用性筛选是否错误弃用了相关卡"),
        ("misses", {"bank_retention": "all"}, "检验保留较早经验是否恢复漏召回"),
        ("misses", {"max_cards": 2}, "检验第二张卡是否提供缺失信息"),
        ("irrelevant", {"abstention": "trigger_or_surface"}, "对缺少触发或作用面证据的卡弃用"),
        ("irrelevant", {"scope_rerank": "surface"}, "用作用面区分共享术语的不同问题"),
        ("irrelevant", {"max_cards": 1}, "检验减少附加卡能否避免不相关注入"),
        ("irrelevant", {"recall_strategy": "field_aware", "abstention": "trigger_or_surface"}, "联合宽召回与适用性筛选"),
        ("delivery", {"role_delivery": "both"}, "检验双角色是否都需要同一记忆"),
        ("delivery", {"role_delivery": "both", "application_protocol": "transferable-lesson-paths-v1"}, "联合角色放置与明确的使用指引"),
        ("writeback", {"capture_strategy": "transferable-derived-laws-bounded-v4"}, "检验有界推导写回是否减少空泛经验"),
        ("writeback", {"capture_strategy": "transferable-derived-laws-v3"}, "检验推导不变量的写回策略"),
        ("writeback", {"capture_strategy": "transferable-derived-laws-bounded-v4", "application_protocol": "transferable-lesson-parameter-v1"}, "联合写回抽象与使用时的具体参数实例"),
        ("writeback", {"capture_strategy": "transferable-derived-laws-v3", "recall_strategy": "field_aware"}, "联合改进卡片抽象与字段召回"),
        ("redundant", {"bank_dedup": "source"}, "检验按来源去重的候选视图"),
        ("redundant", {"bank_dedup": "source", "diversity": "source"}, "联合库内去重与所选卡来源多样性"),
        ("redundant", {"bank_dedup": "source", "bank_retention": "recent4"}, "联合来源去重与有限近期候选视图"),
        ("redundant", {"max_cards": 1}, "检验一张卡能否覆盖重复卡提供的信息"),
        ("budget", {"proxy_token_budget": 1024}, "检验较紧整卡预算能否降低总成本"),
        ("budget", {"max_cards": 1}, "检验单卡能否保留质量并减少曝光成本"),
        ("budget", {"application_protocol": "transferable-lesson-v2"}, "检验基础使用协议能否减少机制开销"),
        ("budget", {"proxy_token_budget": 1024, "max_cards": 1}, "联合整卡预算与卡数，避免无效的尾部装入"),
        ("budget", {"proxy_token_budget": 1024, "application_protocol": "transferable-lesson-paths-v1"}, "检验更明确指引能否补偿较紧曝光预算"),
    ]
    threshold = "min_field_matches" if policy["recall_strategy"] == "field_aware" else "min_concept_matches"
    for value in POLICY_DOMAINS[threshold]:
        if value < policy[threshold]:
            recipes.append(("misses", {threshold: value}, "降低当前有效召回门槛"))
        elif value > policy[threshold]:
            recipes.append(("irrelevant", {threshold: value}, "提高当前有效召回门槛"))
    return recipes


def propose(policy: dict, feedback: dict, tried: set[str], *, limit: int) -> list[dict]:
    """Propose fresh policies without changing inputs or invoking a model.

    Feedback accepts nonnegative category counts, optionally under diagnostics
    and/or incumbent, plus history (archive alias) rows with measured verdicts
    and changes. Callers must select comparable history. `from`/`to` changes are
    returned; historical `before`/`after` aliases are accepted. Exhaustion means
    every valid single-field and two-field neighbor has already been tried.
    """
    # The engine imports this module; defer its canonical hash import to avoid
    # a module-initialization cycle while sharing exactly its policy identity.
    from .loop import digest

    current = validate_policy(policy)
    if type(feedback) is not dict:
        raise ValueError("feedback must be an object")
    if type(tried) is not set or any(type(value) is not str or not _HASH.fullmatch(value) for value in tried):
        raise ValueError("tried must be a set of lowercase policy SHA-256 digests")
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    counts = _counts(feedback)
    historical, effects = _history(feedback, digest)
    seen = {*tried, *historical, digest(current)}
    plans = {}
    order = tuple(name for name in BASE_POLICY if name in POLICY_DOMAINS)

    def add(updates: dict, category: str | None, explanation: str) -> None:
        if any(name not in POLICY_DOMAINS or value not in POLICY_DOMAINS[name] for name, value in updates.items()):
            return
        candidate = validate_policy({**current, **updates})
        changes = [{"field": name, "from": current[name], "to": candidate[name]}
            for name in order if current[name] != candidate[name]]
        if not changes or any(not _active(change["field"], candidate) for change in changes):
            return
        identity = digest(candidate)
        if identity in seen:
            return
        count = counts[category] if category is not None else 0
        priority = _PRIORITY[category] if count else 0
        archive_credit = sum(effects.get((change["field"], change["to"]), 0) for change in changes)
        if count:
            reason = f"已测{_LABELS[category]}计数为 {count}：{explanation}。"
        else:
            reason = f"尚无该方向的判别性失败证据，探索假设：{explanation}。"
        if archive_credit:
            reason += f"可比历史对这些取值的效果信号为 {archive_credit:+d}，仅用于提议排序。"
        prediction = "；".join(_effect(c["field"], c["from"], c["to"]) for c in changes)
        prediction += "；以同条件成对 T/R 和包含机制开销的资源测量检验，不预先晋升。"
        score = (priority, archive_credit, count, -len(plans))
        row = {"policy": candidate, "changes": changes, "reason": reason, "prediction": prediction}
        if identity not in plans or score > plans[identity][0]:
            plans[identity] = (score, row)

    for category, updates, explanation in _recipes(current):
        add(updates, category, explanation)
    for field in order:
        for value in POLICY_DOMAINS[field]:
            if value != current[field]:
                add({field: value}, None, f"调整 {field}，检验未覆盖的机制维度")
    for left, right in combinations(order, 2):
        for a, b in product(POLICY_DOMAINS[left], POLICY_DOMAINS[right]):
            if a != current[left] and b != current[right]:
                add({left: a, right: b}, None, f"联合调整 {left} 与 {right}，检验单维邻居遗漏的交互")

    ranked = sorted(plans.values(), key=lambda plan: plan[0], reverse=True)
    if limit < 2:
        return [row for _, row in ranked[:limit]]
    # Keep both an attributable single change and an interaction available in
    # a multi-candidate round, then fill from the same evidence-ranked archive.
    single = next((plan for plan in ranked if len(plan[1]["changes"]) == 1), None)
    interaction = next((plan for plan in ranked if len(plan[1]["changes"]) == 2), None)
    first = sorted([plan for plan in (single, interaction) if plan is not None],
        key=lambda plan: plan[0], reverse=True)
    chosen = {digest(row["policy"]) for _, row in first}
    ordered = first + [plan for plan in ranked if digest(plan[1]["policy"]) not in chosen]
    return [row for _, row in ordered[:limit]]
