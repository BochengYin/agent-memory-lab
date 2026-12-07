"""Bounded concept-based use of already admitted transferable lesson cards.

The caller must validate each source capture and its provenance before invoking
this pure renderer. A valid card object or a rendering receipt does not replace
that admission. Entire cards are either selected or omitted; their wording and
scope are never truncated to fit a budget.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as lessons
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    MemoryCardError,
    _canonical_json,
)
from tools.rsi_memory_study.mechanisms import MemoryRenderError

VARIANT_ID = "transferable-lesson-v2"
LESSON_VARIANT_IDS = lessons.PROTOCOL_VARIANT_IDS
MAX_SELECTED_CARDS = 2
MAX_BANK_CARDS = 128


@dataclass(frozen=True, slots=True)
class LessonCardSelection:
    memory_id: str
    source_task_id: str
    source_revision: str
    card_sha256: str
    matched_concepts: tuple[str, ...]
    selected: bool
    exclusion_reason: str | None


@dataclass(frozen=True, slots=True)
class RenderedLessons:
    schema_version: str
    variant_id: str
    body: str
    body_sha256: str
    bank_sha256: str
    public_task_sha256: str
    renderer_sha256: str
    lesson_module_sha256: str
    tokenizer_id: str
    token_count_kind: str
    proxy_tokens: int
    byte_count: int
    max_bytes: int
    max_tokens: int
    max_selected_cards: int
    exposed: bool
    truncated: bool
    admitted_cards: tuple[LessonCardSelection, ...]
    selected_memory_ids: tuple[str, ...]
    selected_card_sha256s: tuple[str, ...]
    dropped_zero_overlap_ids: tuple[str, ...]
    dropped_budget_ids: tuple[str, ...]
    dropped_selection_limit_ids: tuple[str, ...]

    def to_dict(self) -> dict:
        return asdict(self)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise MemoryRenderError(message)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def render_transferable_lessons(
    cards: tuple[lessons.TransferableLessonMemory, ...],
    task_text: str,
    *,
    encode: Callable[[str], Sequence[int]],
    tokenizer_id: str,
    variant_id: str = VARIANT_ID,
    max_bytes: int = 6000,
    max_tokens: int = 1024,
) -> RenderedLessons:
    """Rank by public concept overlap, exposing at most two complete cards.

    Equal overlap retains the supplied chronological bank order. A card that
    cannot fit alongside earlier selections is omitted, then the next ranked
    card is considered. This also permits a smaller lower-ranked card when the
    first card cannot fit by itself. Zero overlap or no fitting card yields an
    empty body and ``exposed=False``; callers must omit lesson content and its
    application protocol. The existing common NONE scaffold may remain, as it
    does for the none arm; this renderer does not change that separate factor.

    ``bank_sha256`` commits the chronological list of admitted card identities
    and content hashes. It is deliberately not named a single source-card hash.
    ``admitted_cards`` records caller-supplied card objects, not a new admission
    decision. Proxy token counts are not provider billing observations.
    """
    try:
        _require(type(variant_id) is str and variant_id in LESSON_VARIANT_IDS,
                 "unknown transferable lesson variant")
        _require(type(cards) is tuple and len(cards) <= MAX_BANK_CARDS,
                 "lesson bank must be a bounded immutable tuple")
        _require(all(type(card) is lessons.TransferableLessonMemory for card in cards),
                 "only v2 transferable lesson cards may be rendered")
        _require(type(task_text) is str, "public task text must be a string")
        _require(type(max_bytes) is int and 256 <= max_bytes <= lessons.MAX_PROMPT_BYTES_V2
                 and type(max_tokens) is int and 16 <= max_tokens <= 16384,
                 "invalid lesson byte or proxy token ceiling")
        _require(callable(encode) and isinstance(tokenizer_id, str)
                 and 1 <= len(tokenizer_id) <= 160
                 and all(33 <= ord(char) < 127 for char in tokenizer_id),
                 "invalid proxy tokenizer")
        _require(len({card.memory_id for card in cards}) == len(cards)
                 and len({card.content_sha256 for card in cards}) == len(cards),
                 "lesson bank contains duplicate card identity or content")
        for card in cards:
            card.__post_init__()

        def count(text: str) -> int:
            try:
                tokens = encode(text)
                _require(isinstance(tokens, Sequence) and not isinstance(tokens, (str, bytes))
                         and all(type(token) is int and token >= 0 for token in tokens)
                         and (not text or bool(tokens)),
                         "proxy tokenizer must return integer token IDs")
                return len(tokens)
            except MemoryRenderError:
                raise
            except Exception:
                raise MemoryRenderError("proxy tokenizer failed") from None

        hits = [lessons.concept_overlap(card, task_text) for card in cards]
        ranked = sorted((index for index in range(len(cards)) if hits[index]),
                        key=lambda index: (-len(hits[index]), index))
        reasons = {index: "zero_concept_overlap" for index in range(len(cards)) if not hits[index]}
        selected_indices: list[int] = []
        body = ""
        for index in ranked:
            if len(selected_indices) == MAX_SELECTED_CARDS:
                reasons[index] = "selection_limit"
                continue
            candidate_cards = tuple(cards[i] for i in (*selected_indices, index))
            try:
                candidate = lessons.render_lessons_prompt(
                    candidate_cards, task_text, protocol_variant=variant_id
                )
            except MemoryCardError as exc:
                if str(exc) != "lesson prompt exceeds the exposure budget":
                    raise
                reasons[index] = "budget"
                continue
            if len(candidate.encode("utf-8")) > max_bytes or count(candidate) > max_tokens:
                reasons[index] = "budget"
                continue
            selected_indices.append(index)
            body = candidate

        selected = set(selected_indices)
        bank = [{"memory_id": card.memory_id, "source_task_id": card.source_task_id,
                 "source_revision": card.source_revision, "card_sha256": card.content_sha256}
                for card in cards]
        return RenderedLessons(
            schema_version="rsi-memory-v1.transferable-lessons-render/v2",
            variant_id=variant_id, body=body, body_sha256=_sha(body.encode("utf-8")),
            bank_sha256=_sha(_canonical_json(bank)),
            public_task_sha256=_sha(task_text.encode("utf-8")),
            renderer_sha256=_sha(Path(__file__).read_bytes()),
            lesson_module_sha256=_sha(Path(lessons.__file__).read_bytes()),
            tokenizer_id=tokenizer_id, token_count_kind="caller_frozen_proxy_not_provider_billing",
            proxy_tokens=count(body), byte_count=len(body.encode("utf-8")),
            max_bytes=max_bytes, max_tokens=max_tokens, max_selected_cards=MAX_SELECTED_CARDS,
            exposed=bool(selected_indices), truncated=False,
            admitted_cards=tuple(LessonCardSelection(
                memory_id=card.memory_id, source_task_id=card.source_task_id,
                source_revision=card.source_revision, card_sha256=card.content_sha256,
                matched_concepts=hits[index], selected=index in selected,
                exclusion_reason=reasons.get(index),
            ) for index, card in enumerate(cards)),
            selected_memory_ids=tuple(cards[i].memory_id for i in selected_indices),
            selected_card_sha256s=tuple(cards[i].content_sha256 for i in selected_indices),
            dropped_zero_overlap_ids=tuple(cards[i].memory_id for i in range(len(cards))
                                           if reasons.get(i) == "zero_concept_overlap"),
            dropped_budget_ids=tuple(cards[i].memory_id for i in ranked
                                      if reasons.get(i) == "budget"),
            dropped_selection_limit_ids=tuple(cards[i].memory_id for i in ranked
                                              if reasons.get(i) == "selection_limit"),
        )
    except MemoryRenderError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise MemoryRenderError("transferable lesson rendering unavailable or invalid") from None
