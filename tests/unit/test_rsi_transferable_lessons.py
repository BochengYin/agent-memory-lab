from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    read_transferable_memory_card,
    render_lessons_prompt,
    write_transferable_memory_card,
)
from tools.rsi_memory_study.mechanisms import ALL_VARIANT_IDS, VARIANT_IDS, MemoryRenderError
from tools.rsi_memory_study.transferable_lessons import (
    LESSON_VARIANT_IDS,
    VARIANT_ID,
    render_transferable_lessons,
)


def _card(memory_id="m-1", **overrides):
    return TransferableLessonMemory(**{
        "memory_id": memory_id, "source_task_id": "source-1", "source_revision": "revision-1",
        "invariant": "normalize_path is idempotent for supported filesystem paths.",
        "concepts": ("normalize_path",), "affected_surfaces": ("paths.normalize_path",),
        "trigger": "A supported path is not normalized.",
        "verification_contexts": ("joined path inputs", "PathLike objects and strings"),
        "change_summary": "Moved normalization into the common entry point.",
        "preserve": "Leading network separators.", "do_not_apply_when": "Input is a URL.",
        "source_target_passed": True, "source_regression_passed": True,
        "source_outcome": "first_try_success", **overrides,
    })


def _encode(text):
    return list(range((len(text.encode("utf-8")) + 3) // 4))


def _render(cards, task="normalize_path supports PathLike", **kwargs):
    return render_transferable_lessons(cards, task, encode=_encode,
                                        tokenizer_id="unit-fixed-four-byte-proxy", **kwargs)


def test_selects_two_ranked_whole_cards_and_records_every_source():
    weak = _card("weak")
    strong = _card("strong", concepts=("normalize_path", "PathLike"))
    tie = _card("tie", concepts=("normalize_path", "PathLike"))
    unrelated = _card("unrelated", concepts=("database",))
    result = _render((weak, strong, tie, unrelated))
    assert result.selected_memory_ids == ("strong", "tie")
    assert result.selected_card_sha256s == (strong.content_sha256, tie.content_sha256)
    assert result.dropped_selection_limit_ids == ("weak",)
    assert result.dropped_zero_overlap_ids == ("unrelated",)
    assert result.exposed is True and result.truncated is False
    assert result.body == render_lessons_prompt((strong, tie), "normalize_path supports PathLike")
    assert result.byte_count == len(result.body.encode()) <= 6000
    assert result.proxy_tokens == len(_encode(result.body)) <= 1024
    records = result.to_dict()["admitted_cards"]
    assert [record["memory_id"] for record in records] == ["weak", "strong", "tie", "unrelated"]
    assert records[1]["matched_concepts"] == ("normalize_path", "PathLike")
    assert records[3]["exclusion_reason"] == "zero_concept_overlap"
    assert result.body_sha256 == hashlib.sha256(result.body.encode()).hexdigest()


def test_default_renderer_receipt_matches_prechange_hash():
    weak = _card("weak")
    strong = _card("strong", concepts=("normalize_path", "PathLike"))
    tie = _card("tie", concepts=("normalize_path", "PathLike"))
    unrelated = _card("unrelated", concepts=("database",))
    default = _render((weak, strong, tie, unrelated))
    assert default == _render((weak, strong, tie, unrelated), variant_id="transferable-lesson-v2")
    receipt = {key: value for key, value in default.to_dict().items()
               if key not in ("renderer_sha256", "lesson_module_sha256")}
    raw = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert hashlib.sha256(raw).hexdigest() == (
        "5f2dd4ea3d6dc4ede1133a057194623fcca7af41e803198e6d3e7d4e7755ec51"
    )


@pytest.mark.parametrize("variant", ["transferable-lesson-paths-v1",
                                     "transferable-lesson-parameter-v1"])
def test_additive_variant_preserves_schema_cards_and_selection_with_actual_body_metadata(variant):
    cards = (_card("a"), _card("b"))
    old = _render(cards)
    new = _render(cards, variant_id=variant)
    assert new.variant_id == variant
    assert new.body == render_lessons_prompt(
        cards, "normalize_path supports PathLike", protocol_variant=new.variant_id
    )
    assert new.body_sha256 == hashlib.sha256(new.body.encode()).hexdigest()
    assert new.body_sha256 != old.body_sha256
    assert new.byte_count == len(new.body.encode()) > old.byte_count
    assert new.proxy_tokens == len(_encode(new.body)) > old.proxy_tokens
    old_fields, new_fields = old.to_dict(), new.to_dict()
    assert old_fields.keys() == new_fields.keys()
    changed_fields = {"variant_id", "body", "body_sha256", "byte_count", "proxy_tokens"}
    for key in old_fields.keys() - changed_fields:
        assert old_fields[key] == new_fields[key], key
    assert all(card.to_dict()["schema"] == "memory-probe/transferable-lesson/v2" for card in cards)


@pytest.mark.parametrize("variant", LESSON_VARIANT_IDS)
def test_zero_overlap_and_empty_bank_return_no_protocol_or_card_exposure(variant):
    for bank in ((), (_card(concepts=("database",)),)):
        result = _render(bank, variant_id=variant)
        assert result.variant_id == variant
        assert result.body == ""
        assert result.byte_count == result.proxy_tokens == 0
        assert result.exposed is False
        assert result.selected_memory_ids == result.selected_card_sha256s == ()
        assert result.body_sha256 == hashlib.sha256(b"").hexdigest()


def test_matching_uses_public_whole_tokens_not_symptom_substrings():
    result = _render((_card(concepts=("sep",)),), task="separator changes unexpectedly")
    assert result.exposed is False
    assert result.admitted_cards[0].matched_concepts == ()


def test_budget_omits_entire_oversized_card_and_can_use_smaller_lower_ranked_cards():
    oversized = _card("oversized", concepts=("normalize_path", "PathLike"),
                      invariant="i" * 700, trigger="t" * 500, change_summary="c" * 500,
                      preserve="p" * 500, do_not_apply_when="d" * 500,
                      verification_contexts=("v" * 190, "w" * 190, "x" * 190,
                                             "y" * 190, "z" * 190, "q" * 190))
    small = _card("small")
    another = _card("another")
    task = "normalize_path supports PathLike"
    ceiling = len(render_lessons_prompt((small, another), task).encode())
    assert len(render_lessons_prompt((oversized,), task).encode()) > ceiling
    result = _render((oversized, small, another), max_bytes=ceiling, max_tokens=16384)
    assert result.selected_memory_ids == ("small", "another")
    assert result.dropped_budget_ids == ("oversized",)
    assert result.body == render_lessons_prompt((small, another), task)
    assert result.truncated is False
    none_fit = _render((small,), max_bytes=256, max_tokens=16)
    assert none_fit.body == "" and none_fit.exposed is False
    assert none_fit.dropped_budget_ids == ("small",)


def test_proxy_token_ceiling_is_enforced_separately_from_bytes():
    card = _card()
    body = render_lessons_prompt((card,), "normalize_path supports PathLike")
    result = _render((card,), max_bytes=6000, max_tokens=len(_encode(body)) - 1)
    assert result.exposed is False and result.dropped_budget_ids == (card.memory_id,)


@pytest.mark.parametrize("ceiling", ["bytes", "tokens"])
@pytest.mark.parametrize("variant", ["transferable-lesson-paths-v1",
                                     "transferable-lesson-parameter-v1"])
def test_additive_variant_budget_counts_its_protocol_and_omits_whole_cards(ceiling, variant):
    cards = (_card(),)
    old = _render(cards)
    budget = {"max_bytes": old.byte_count} if ceiling == "bytes" else {"max_tokens": old.proxy_tokens}
    assert _render(cards, **budget).selected_memory_ids == (cards[0].memory_id,)
    new = _render(cards, variant_id=variant, **budget)
    assert new.variant_id == variant
    assert new.body == "" and new.exposed is False and new.truncated is False
    assert new.dropped_budget_ids == (cards[0].memory_id,)
    assert new.selected_memory_ids == new.selected_card_sha256s == ()


@pytest.mark.parametrize("variant", [None, True, [], "", "successful-diff-v1", "arbitrary",
                                     "transferable-lesson-parameter-v1.empty"])
@pytest.mark.parametrize("empty", [False, True])
def test_renderer_rejects_unknown_lesson_variant_even_without_exposure(variant, empty):
    with pytest.raises(MemoryRenderError, match="unknown transferable lesson variant"):
        _render(() if empty else (_card(),), variant_id=variant)


def test_bank_order_and_public_text_are_content_pinned_without_exposing_unselected_text():
    a, b = _card("a"), _card("b")
    first = _render((a, b))
    assert first == _render((a, b))
    assert first.bank_sha256 != _render((b, a)).bank_sha256
    assert first.public_task_sha256 != _render((a, b), task="normalize_path accepts strings").public_task_sha256
    assert len(first.renderer_sha256) == len(first.lesson_module_sha256) == 64
    assert json.dumps(first.to_dict())


@pytest.mark.parametrize("bank", [[], ({"schema": "memory-probe/transferable-lesson/v2"},),
                                  (_card(), _card()), (_card(), replace(_card(), invariant="Other rule."))])
def test_rejects_nonimmutable_untyped_or_duplicate_banks(bank):
    with pytest.raises(MemoryRenderError):
        _render(bank)


@pytest.mark.parametrize("encode", [lambda text: [True], lambda text: ["token"],
                                    lambda text: [], lambda text: (-1,)])
def test_rejects_invalid_or_empty_proxy_counts_for_nonempty_bodies(encode):
    with pytest.raises(MemoryRenderError, match="integer token IDs"):
        render_transferable_lessons((_card(),), "normalize_path", encode=encode, tokenizer_id="unit")


def test_old_search_variants_stay_v1_only():
    assert VARIANT_ID == "transferable-lesson-v2"
    assert LESSON_VARIANT_IDS == (
        "transferable-lesson-v2", "transferable-lesson-paths-v1", "transferable-lesson-parameter-v1"
    )
    assert VARIANT_IDS == ("original-card-v1", "successful-diff-v1", "failure-success-diff-v1")
    assert ALL_VARIANT_IDS == (*VARIANT_IDS, *LESSON_VARIANT_IDS)


def test_card_io_roundtrip_canonical_content_and_refuses_overwrite(tmp_path):
    card = _card()
    destination = write_transferable_memory_card(tmp_path, "memories/card.json", card)
    assert read_transferable_memory_card(tmp_path, "memories/card.json") == card
    document = json.loads(destination.read_bytes())
    assert document["schema"] == document["card"]["schema"] == "memory-probe/transferable-lesson/v2"
    assert document["content_sha256"] == card.content_sha256
    before = destination.read_bytes()
    with pytest.raises(MemoryCardError):
        write_transferable_memory_card(tmp_path, "memories/card.json", replace(card, invariant="Other rule."))
    assert destination.read_bytes() == before


@pytest.mark.parametrize("mutation", ["body", "digest", "inner_schema", "outer_schema", "extra", "boolean", "list"])
def test_card_io_rejects_tampering_or_invalid_schema_fields(tmp_path, mutation):
    destination = write_transferable_memory_card(tmp_path, "card.json", _card())
    document = json.loads(destination.read_bytes())
    if mutation == "body":
        document["card"]["invariant"] = "Tampered rule."
    elif mutation == "digest":
        document["content_sha256"] = "0" * 64
    elif mutation in ("inner_schema", "outer_schema"):
        (document["card"] if mutation == "inner_schema" else document)["schema"] = "other"
    elif mutation == "extra":
        document["card"]["hidden_expected"] = "forbidden"
    elif mutation == "boolean":
        document["card"]["source_target_passed"] = 1
    else:
        document["card"]["concepts"] = "normalize_path"
    destination.write_text(json.dumps(document))
    with pytest.raises(MemoryCardError):
        read_transferable_memory_card(tmp_path, "card.json")


def test_card_io_refuses_file_symlinks_parent_symlinks_hardlinks_and_traversal(tmp_path):
    source = write_transferable_memory_card(tmp_path, "actual/card.json", _card())
    (tmp_path / "alias.json").symlink_to(source)
    (tmp_path / "alias-dir").symlink_to(source.parent, target_is_directory=True)
    (tmp_path / "hardlink.json").hardlink_to(source)
    for path in ("alias.json", "alias-dir/card.json", "hardlink.json", "../outside.json"):
        with pytest.raises(MemoryCardError):
            read_transferable_memory_card(tmp_path, path)
    for path in ("alias.json", "alias-dir/new.json", "../outside.json"):
        with pytest.raises(MemoryCardError):
            write_transferable_memory_card(tmp_path, path, _card())
