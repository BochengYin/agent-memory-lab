"""Deterministic local memory policies; acquisition and provenance stay caller-owned.

Field-aware relevance is a lexical heuristic, not a claim of applicability.
The caller supplies only validated, own-repository, earlier cards in time order.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, fields
import re

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    MAX_PROMPT_BYTES_V2,
    PROTOCOL_VARIANT_IDS,
    TransferableLessonMemory,
    build_transferable_capture_prompt,
    concept_overlap,
    render_lessons_prompt,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import (
    CAPTURE_STRATEGY_IDS,
    capture_prompt_builder,
)

POLICY_DOMAINS = {
    "recall_strategy": ("concepts", "field_aware"),
    "min_concept_matches": (1, 2, 3, 4),
    "min_field_matches": (1, 2, 3, 4),
    "scope_rerank": ("none", "surface"),
    "abstention": ("none", "trigger_or_surface"),
    "max_cards": (1, 2),
    "proxy_token_budget": (1024, 2048),
    "tie_break": ("chronological", "recent"),
    "diversity": ("none", "source"),
    "application_protocol": PROTOCOL_VARIANT_IDS,
    "role_delivery": ("both", "implementation", "review"),
    "capture_strategy": ("default", *CAPTURE_STRATEGY_IDS),
    "bank_retention": ("all", "recent4", "recent2"),
    "bank_dedup": ("identity", "source"),
}
BASE_POLICY = {
    "recall_strategy": "concepts", "min_concept_matches": 1, "min_field_matches": 2,
    "scope_rerank": "none", "abstention": "none", "max_cards": 2,
    "proxy_token_budget": 2048, "tie_break": "chronological", "diversity": "none",
    "application_protocol": "transferable-lesson-v2", "role_delivery": "both",
    "capture_strategy": "default", "bank_retention": "all", "bank_dedup": "identity",
}
_STOP_WORDS = frozenset("a an and are as at be been by can for from has have if in is it its may not of on or should that the their then these this to use used using was were when where which with without".split())


@dataclass(frozen=True)
class Selection:
    cards: tuple[TransferableLessonMemory, ...]
    body: str
    evidence: dict = field(default_factory=dict)


def validate_policy(policy: dict) -> dict:
    """Normalize flat finite fields without coercing bools, numbers or strings."""
    if type(policy) is not dict or set(policy) != set(POLICY_DOMAINS) or any(type(k) is not str for k in policy):
        raise ValueError("policy must contain exactly the documented flat fields")
    result = {}
    for name, domain in POLICY_DOMAINS.items():
        value = policy[name]
        if type(value) is not type(domain[0]) or value not in domain:
            raise ValueError(f"invalid policy value for {name}")
        result[name] = value
    return result


def _cards(values: tuple) -> tuple[TransferableLessonMemory, ...]:
    if type(values) is not tuple:
        raise ValueError("bank must be a tuple of validated v2 cards")
    identities = {}
    for card in values:
        if type(card) is not TransferableLessonMemory:
            raise ValueError("only validated v2 cards are accepted")
        # Revalidate even a frozen object that a caller may have forged/mutated.
        TransferableLessonMemory(**{f.name: getattr(card, f.name) for f in fields(TransferableLessonMemory)})
        digest = card.content_sha256
        if card.memory_id in identities and identities[card.memory_id] != digest:
            raise ValueError("a memory identity cannot change content or provenance")
        identities[card.memory_id] = digest
    return values


def _terms(text: str) -> set[str]:
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text.lower())
    return {part for token in tokens for part in (token, *token.split("_"))
        if len(part) >= 3 and part not in _STOP_WORDS}


def _source(card: TransferableLessonMemory) -> tuple[str, str]:
    return card.source_task_id, card.source_revision


def select(policy: dict, cards: tuple[TransferableLessonMemory, ...], task_text: str, encode: Callable) -> Selection:
    """Recall, optionally rerank/abstain, then tail-drop whole cards to fit caps."""
    policy = validate_policy(policy)
    cards = _cards(cards)
    if type(task_text) is not str or not callable(encode):
        raise ValueError("public task text and a callable proxy encoder are required")
    task_terms = _terms(task_text)
    ranked, counts, abstained = [], {}, []
    recalled = 0
    for index, card in enumerate(cards):
        concept_hits = len(concept_overlap(card, task_text))
        trigger_hits = len(_terms(card.trigger) & task_terms)
        surface_hits = len(_terms(" ".join(card.affected_surfaces)) & task_terms)
        field_hits = len(_terms(" ".join((card.invariant, card.trigger, *card.affected_surfaces))) & task_terms)
        counts[card.memory_id] = {"concept": concept_hits, "fields": field_hits,
            "trigger": trigger_hits, "surface": surface_hits}
        score, threshold = ((concept_hits, policy["min_concept_matches"]) if policy["recall_strategy"] == "concepts"
            else (field_hits, policy["min_field_matches"]))
        if score < threshold:
            continue
        recalled += 1
        if policy["abstention"] == "trigger_or_surface" and not (trigger_hits or surface_hits):
            abstained.append(card.memory_id)
            continue
        tie = index if policy["tie_break"] == "chronological" else -index
        key = (-surface_hits, -score, tie) if policy["scope_rerank"] == "surface" else (-score, tie)
        ranked.append((key, card))
    ranked.sort(key=lambda item: item[0])
    chosen, sources = [], set()
    for _, card in ranked:
        if policy["diversity"] == "source" and _source(card) in sources:
            continue
        chosen.append(card)
        sources.add(_source(card))
        if len(chosen) == policy["max_cards"]:
            break
    selected, dropped, body, tokens = tuple(chosen), [], "", 0
    while selected:
        try:
            body = render_lessons_prompt(selected, task_text, protocol_variant=policy["application_protocol"])
        except MemoryCardError:
            dropped.append(selected[-1].memory_id)
            selected = selected[:-1]
            continue
        tokens = len(encode(body))  # Encoder errors are not silently reclassified.
        if len(body.encode("utf-8")) <= MAX_PROMPT_BYTES_V2 and tokens <= policy["proxy_token_budget"]:
            break
        dropped.append(selected[-1].memory_id)
        selected = selected[:-1]
    if not selected:
        body, tokens = "", 0
    return Selection(selected, body, {"policy": policy, "candidate_count": len(cards),
        "recalled_count": recalled, "match_counts": counts, "abstained_ids": abstained,
        "budget_dropped_ids": dropped, "proxy_tokens": tokens, "body_bytes": len(body.encode("utf-8"))})


def packets(policy: dict, selection: Selection) -> dict[str, str]:
    """Route an already rendered selection to the two native roles exactly."""
    policy = validate_policy(policy)
    if type(selection) is not Selection or type(selection.body) is not str:
        raise ValueError("a typed selection is required")
    _cards(selection.cards)
    if selection.evidence.get("policy", policy) != policy or len(selection.body.encode("utf-8")) > MAX_PROMPT_BYTES_V2:
        raise ValueError("selection policy or exposure budget differs")
    if selection.body and not selection.cards:
        raise ValueError("context requires selected source cards")
    delivery = policy["role_delivery"]
    return {"implementation": selection.body if delivery in ("both", "implementation") else "",
        "review": selection.body if delivery in ("both", "review") else ""}


def capture_prompt(policy: dict, *, output_path: str, source_outcome: str) -> str:
    """Use existing source-only v2 capture builders; do not acquire a card here."""
    strategy = validate_policy(policy)["capture_strategy"]
    builder = build_transferable_capture_prompt if strategy == "default" else capture_prompt_builder(strategy)
    return builder(output_path=output_path, source_outcome=source_outcome)


def writeback(policy: dict, bank: tuple, candidate: TransferableLessonMemory | None, *,
        target_passed, regression_passed, cleanup_proven) -> tuple[TransferableLessonMemory, ...]:
    """Admit only dual-PASS/clean validated cards; retain their exact provenance."""
    policy = validate_policy(policy)
    bank = _cards(bank)
    if not (target_passed is True and regression_passed is True and cleanup_proven is True) or candidate is None:
        return bank
    _cards((*bank, candidate))  # Reject identity conflicts, not just malformed JSON.
    items = bank if any(item.memory_id == candidate.memory_id for item in bank) else (*bank, candidate)
    seen, kept = set(), []
    for card in reversed(items):
        key = card.memory_id if policy["bank_dedup"] == "identity" else _source(card)
        if key not in seen:
            seen.add(key)
            kept.append(card)
    result = tuple(reversed(kept))
    limit = {"all": None, "recent4": 4, "recent2": 2}[policy["bank_retention"]]
    return result if limit is None else result[-limit:]
