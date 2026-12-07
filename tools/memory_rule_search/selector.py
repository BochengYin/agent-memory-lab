"""Small deterministic rules over an already eligible chronological card bank.

Eligibility, ownership and source verification belong to the trusted caller.
This module only ranks cards against public task text and applies the existing
v2 exposure budgets; it performs no acquisition or external calls.
"""
from __future__ import annotations

from collections.abc import Callable

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    concept_overlap,
    render_lessons_prompt,
    select_cards,
)

BASELINE_POLICY = {"min_concept_matches": 1, "max_cards": 2, "tie_break": "chronological"}
_POLICY_KEYS = frozenset({"min_concept_matches", "max_cards", "tie_break"})
_MAX_PROXY_TOKENS = 2048


def validate_policy(policy: dict) -> dict:
    """Return an independent policy; reject extra keys, coercion and bool-as-int."""
    if (
        type(policy) is not dict or set(policy) != _POLICY_KEYS
        or any(type(key) is not str for key in policy)
    ):
        raise ValueError("policy requires exactly min_concept_matches, max_cards and tie_break")
    threshold, limit, tie = policy["min_concept_matches"], policy["max_cards"], policy["tie_break"]
    if type(threshold) is not int or not 1 <= threshold <= 4:
        raise ValueError("min_concept_matches must be an integer from 1 to 4")
    if type(limit) is not int or not 1 <= limit <= 2:
        raise ValueError("max_cards must be an integer from 1 to 2")
    if type(tie) is not str or tie not in ("chronological", "recent"):
        raise ValueError("tie_break must be chronological or recent")
    return {"min_concept_matches": threshold, "max_cards": limit, "tie_break": tie}


def neighbors(policy: dict) -> list[dict]:
    """Enumerate five single-field moves, stricter overlap thresholds first.

    Higher thresholds ascend, lower thresholds descend, then the other card
    limit and tie order follow. The input policy is never mutated.
    """
    policy = validate_policy(policy)
    result = []
    threshold = policy["min_concept_matches"]
    for value in (*range(threshold + 1, 5), *range(threshold - 1, 0, -1)):
        result.append({**policy, "min_concept_matches": value})
    result.append({**policy, "max_cards": 3 - policy["max_cards"]})
    tie = "recent" if policy["tie_break"] == "chronological" else "chronological"
    result.append({**policy, "tie_break": tie})
    return result


def select_context(
    cards: tuple[TransferableLessonMemory, ...],
    task_text: str,
    policy: dict,
    encode: Callable,
) -> tuple[tuple[TransferableLessonMemory, ...], str]:
    """Select and render v2 context, dropping lowest-priority tail cards to fit.

    Matching-concept count remains the primary rank. ``recent`` reverses only
    the caller's chronological tie order. Whole cards are removed from the tail
    until the unchanged renderer's 6000-byte and 2048 proxy-token caps both fit.
    Encoder failures propagate rather than masquerading as empty selection.
    """
    policy = validate_policy(policy)
    if not isinstance(cards, tuple) or any(
        not isinstance(card, TransferableLessonMemory) for card in cards
    ):
        raise MemoryCardError("cards must be a tuple of v2 lesson cards")
    if not isinstance(task_text, str):
        raise MemoryCardError("task text must be a string")
    if not callable(encode):
        raise TypeError("encode must be callable")
    threshold = policy["min_concept_matches"]
    eligible = tuple(card for card in cards if len(concept_overlap(card, task_text)) >= threshold)
    ordered = eligible if policy["tie_break"] == "chronological" else eligible[::-1]
    selected = select_cards(ordered, task_text, limit=policy["max_cards"])
    while selected:
        try:
            body = render_lessons_prompt(selected, task_text)
        except MemoryCardError:
            selected = selected[:-1]
            continue
        if len(encode(body)) <= _MAX_PROXY_TOKENS:
            return selected, body
        selected = selected[:-1]
    return (), ""
