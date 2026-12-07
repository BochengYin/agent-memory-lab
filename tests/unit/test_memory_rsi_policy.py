"""Synthetic policy choices; no task assets, capture files, providers or actors."""
from dataclasses import replace
import socket
import subprocess

import pytest

from tools.memory_rule_search import policy as p
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory, render_lessons_prompt, select_cards,
    build_transferable_capture_prompt,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import capture_prompt_builder


@pytest.fixture(autouse=True)
def no_actors(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("policy tests must not start external actors")
    monkeypatch.setattr(socket, "socket", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)
    monkeypatch.setattr(subprocess, "run", denied)


def card(identity, *, concepts=("alpha",), task=None, surfaces=("public API",), trigger="A matching public request"):
    return TransferableLessonMemory(memory_id=identity, source_task_id=task or "task-" + identity,
        source_revision="revision", invariant="Preserve a concrete invariant.", concepts=concepts,
        affected_surfaces=surfaces, trigger=trigger, verification_contexts=("ordinary input", "composed input"),
        change_summary="A source change.", preserve="Existing behavior.", do_not_apply_when="Outside this contract.",
        source_target_passed=True, source_regression_passed=True, source_outcome="first_try_success")


def policy(**changes):
    return {**p.BASE_POLICY, **changes}


def test_base_matches_existing_selector_and_rendering():
    cards = (card("old"), card("strong", concepts=("alpha", "beta")), card("recent"))
    actual = p.select(policy(), cards, "alpha beta", lambda text: ())
    expected = select_cards(cards, "alpha beta", limit=2)
    assert actual.cards == expected
    assert actual.body == render_lessons_prompt(expected, "alpha beta")
    assert p.select(policy(tie_break="recent"), cards, "alpha beta", lambda text: ()).cards == (cards[1], cards[2])


@pytest.mark.parametrize("changes", [{"extra": True}, {"min_concept_matches": True}, {"min_field_matches": 5},
    {"max_cards": 2.0}, {"proxy_token_budget": 4096}, {"capture_strategy": "invented"}])
def test_strict_finite_policy_rejects_coercion_and_unknowns(changes):
    with pytest.raises(ValueError):
        p.validate_policy(policy(**changes))


def test_field_recall_is_independent_from_concept_recall():
    value = card("field", concepts=("unrelated",), surfaces=("reshape_matrix",), trigger="Matrix shape dimensions disagree")
    assert p.select(policy(), (value,), "reshape_matrix shape", lambda text: ()).cards == ()
    actual = p.select(policy(recall_strategy="field_aware", min_field_matches=2),
        (value,), "reshape_matrix shape", lambda text: ())
    assert actual.cards == (value,)
    assert actual.evidence["match_counts"][value.memory_id]["fields"] >= 2


def test_scope_rerank_and_abstention_can_change_retrieval_independently():
    broad = card("broad", concepts=("alpha", "beta"), surfaces=("elsewhere",), trigger="elsewhere")
    scoped = card("scoped", surfaces=("reshape_matrix",))
    text = "alpha beta reshape_matrix"
    assert p.select(policy(max_cards=1), (broad, scoped), text, lambda text: ()).cards == (broad,)
    assert p.select(policy(max_cards=1, scope_rerank="surface"), (broad, scoped), text, lambda text: ()).cards == (scoped,)
    assert p.select(policy(abstention="trigger_or_surface"), (broad,), text, lambda text: ()).cards == ()


def test_diversity_uses_source_identity_without_rewriting_cards():
    cards = (card("one", task="same"), card("two", task="same"), card("three"))
    assert p.select(policy(), cards, "alpha", lambda text: ()).cards == cards[:2]
    assert p.select(policy(diversity="source"), cards, "alpha", lambda text: ()).cards == (cards[0], cards[2])


def test_budget_drops_tail_cards_and_preserves_encoder_errors():
    cards = (card("one"), card("two"))
    def encode(text):
        return range(2049 if '"memory_id":"two"' in text else 1024)
    selection = p.select(policy(proxy_token_budget=1024), cards, "alpha", encode)
    assert selection.cards == cards[:1]
    assert selection.evidence["proxy_tokens"] == 1024 and selection.evidence["budget_dropped_ids"] == ["two"]
    assert p.select(policy(), cards, "alpha", lambda text: range(2049)).body == ""
    def broken(text):
        raise RuntimeError("synthetic encoder failure")
    with pytest.raises(RuntimeError):
        p.select(policy(), cards, "alpha", broken)


def test_byte_budget_also_drops_whole_tail_cards():
    heavy = replace(card("heavy"), invariant="x" * 640, trigger="x" * 300, change_summary="x" * 300,
        preserve="x" * 300, do_not_apply_when="x" * 300,
        affected_surfaces=tuple(str(i) + "x" * 100 for i in range(6)),
        verification_contexts=tuple(str(i) + "x" * 140 for i in range(6)))
    other = replace(heavy, memory_id="other", source_task_id="task-other")
    selected = p.select(policy(), (heavy, other), "alpha", lambda text: ())
    assert selected.cards == (heavy,) and len(selected.body.encode("utf-8")) <= 6000


@pytest.mark.parametrize("delivery,roles", [("both", {"implementation", "review"}),
    ("implementation", {"implementation"}), ("review", {"review"})])
def test_exact_role_packets(delivery, roles):
    config = policy(role_delivery=delivery)
    selected = p.select(config, (card("one"),), "alpha", lambda text: ())
    packets = p.packets(config, selected)
    assert set(packets) == {"implementation", "review"}
    assert {role for role, body in packets.items() if body} == roles
    assert all(body in ("", selected.body) for body in packets.values())


@pytest.mark.parametrize("protocol", p.POLICY_DOMAINS["application_protocol"])
def test_application_protocol_is_independent_from_recall(protocol):
    cards = (card("one"),)
    selected = p.select(policy(application_protocol=protocol), cards, "alpha", lambda text: ())
    assert selected.cards == cards
    assert selected.body == render_lessons_prompt(cards, "alpha", protocol_variant=protocol)


@pytest.mark.parametrize("strategy", p.POLICY_DOMAINS["capture_strategy"])
def test_capture_strategy_reuses_real_validated_builder(strategy):
    config = policy(capture_strategy=strategy)
    builder = build_transferable_capture_prompt if strategy == "default" else capture_prompt_builder(strategy)
    assert p.capture_prompt(config, output_path="capture.json", source_outcome="first_try_success") == builder(
        output_path="capture.json", source_outcome="first_try_success")
    with pytest.raises(MemoryCardError):
        p.capture_prompt(config, output_path="../capture.json", source_outcome="first_try_success")


@pytest.mark.parametrize("failed_gate", ["target_passed", "regression_passed", "cleanup_proven"])
def test_failed_gate_never_changes_bank(failed_gate):
    bank = (card("old"),)
    flags = dict(target_passed=True, regression_passed=True, cleanup_proven=True)
    flags[failed_gate] = None
    assert p.writeback(policy(bank_retention="recent2"), bank, card("new"), **flags) is bank


def test_writer_retains_exact_cards_and_deduplicates_only_explicit_keys():
    cards = tuple(card(str(i)) for i in range(5))
    flags = dict(target_passed=True, regression_passed=True, cleanup_proven=True)
    assert p.writeback(policy(bank_retention="recent2"), cards[:4], cards[4], **flags) == cards[3:]
    replacement = card("replacement", task=cards[0].source_task_id)
    assert p.writeback(policy(bank_dedup="source"), cards[:2], replacement, **flags) == (cards[1], replacement)
    assert p.writeback(policy(), cards[:2], cards[0], **flags) == cards[:2]
    with pytest.raises(ValueError):
        p.writeback(policy(), cards[:2], replace(cards[0], invariant="Changed identity content"), **flags)
    bank = cards[:2]
    assert p.writeback(policy(), bank, None, **flags) is bank


def test_forged_card_cannot_weaken_source_provenance():
    invalid = card("forged")
    object.__setattr__(invalid, "source_target_passed", False)
    with pytest.raises(MemoryCardError):
        p.writeback(policy(), (), invalid, target_passed=True, regression_passed=True, cleanup_proven=True)
