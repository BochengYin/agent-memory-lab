"""Exercise the full-bank retrieval contract without any provider calls."""

from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    render_lessons_prompt,
)
from tools.memory_rule_search.loop import canonical
from tools.personal_memory.retrieval import Evidence, TaskContext
from tools.personal_memory.semantic_memory_selection import HistoricalLesson, prepare, select


def _lesson(position):
    card = TransferableLessonMemory(
        memory_id=f"lesson-{position}",
        source_task_id=f"previous-{position}",
        source_revision=f"revision-{position}",
        invariant=f"Guarantee commutative aggregation in stage {position}.",
        concepts=("aggregation", "commutative"),
        affected_surfaces=("collect",),
        trigger="Collection forwards intermediate values.",
        verification_contexts=("Reordered values", "Repeated values"),
        change_summary="Moved filtering into collection.",
        preserve="Recipient order.",
        do_not_apply_when="Collection explicitly preserves sequence.",
        source_target_passed=True,
        source_regression_passed=True,
        source_outcome="first_try_success",
    )
    return HistoricalLesson("example/widget", position, card)


def _context():
    return TaskContext(
        "example/widget",
        "target",
        "base",
        "Reordering inputs must leave the grouped result unchanged.",
        (Evidence("excerpt-1", "code", "example.py", "result = grouped(inputs)"),),
    )


def _decision(card, **changes):
    return {
        "memory_id": card.memory_id,
        "reason": "Distinct behavior for the stage in this context.",
        "action": "Verify that reordering inputs leaves the result unchanged.",
        "rule_quote": card.invariant,
        "evidence": [{"evidence_id": "task", "quote": "Reordering inputs"}],
        **changes,
    }


def _answer(request, decisions, **changes):
    return canonical(
        {
            "request_sha256": request.request_sha256,
            "decisions": decisions,
            **changes,
        }
    ).encode()


def test_full_bank_and_one_assessment_supply_both_prefixes(tmp_path):
    entries = tuple(_lesson(position) for position in range(9))
    request = prepare(_context(), entries, 10)
    calls = []
    expected = (entries[8].card, entries[0].card)

    def assessor(payload, cwd):
        calls.append(payload.request_sha256)
        assert cwd == tmp_path
        assert len(payload.judge_input()["candidates"]) == 9
        assert [item["memory_id"] for item in payload.judge_input()["candidates"]] == [
            entry.card.memory_id for entry in entries
        ]
        return _answer(payload, [_decision(card) for card in expected]), {"completed": True}

    result = select(request, tmp_path, str.split, assess=assessor)
    assert calls == [request.request_sha256]
    assert result.status == "selected"
    assert result.one.cards == expected[:1]
    assert result.many.cards == expected
    assert result.one.body == render_lessons_prompt(expected[:1], _context().objective)
    assert result.many.body == render_lessons_prompt(expected, _context().objective)
    assert result.decisions == tuple(_decision(card) for card in expected)
    assert "Distinct behavior for the stage" not in result.many.body


def test_budget_keeps_only_the_longest_fitting_prefix(tmp_path):
    first, second = _lesson(1), _lesson(2)
    request = prepare(_context(), (first, second), 3)
    body = render_lessons_prompt((first.card,), request.context.objective)
    result = select(
        request,
        tmp_path,
        list,
        token_budget=len(body),
        assess=lambda req, _: (
            _answer(req, [_decision(first.card), _decision(second.card)]),
            {"completed": True},
        ),
    )
    assert result.one == result.many
    assert result.accepted_card_ids == (first.card.memory_id, second.card.memory_id)
    assert result.selected_card_ids == (first.card.memory_id,)


@pytest.mark.parametrize("error", ["current", "rule", "id", "duplicate", "digest", "excess"])
def test_invalid_assessment_never_delivers_a_card(tmp_path, error):
    entries = tuple(_lesson(position) for position in range(6))
    first = entries[0].card
    request = prepare(_context(), entries, 7)
    decisions = [_decision(first)]
    overrides = {}
    if error == "current":
        decisions[0]["evidence"][0]["quote"] = "fabricated quote"
    elif error == "rule":
        decisions[0]["rule_quote"] = "fabricated rule"
    elif error == "id":
        decisions[0]["memory_id"] = "unknown"
    elif error == "duplicate":
        decisions.append(_decision(first))
    elif error == "digest":
        overrides["request_sha256"] = "stale"
    else:
        decisions = [_decision(entry.card) for entry in entries]
    result = select(
        request,
        tmp_path,
        str.split,
        assess=lambda req, _: (_answer(req, decisions, **overrides), {"completed": True}),
    )
    assert result.status == "invalid_assessment"
    assert result.one.cards == result.many.cards == ()
    assert result.decisions == ()


def test_scope_and_prompt_budget_are_enforced_before_assessment(tmp_path):
    lesson = _lesson(1)
    with pytest.raises(ValueError, match="this repository"):
        prepare(_context(), (replace(lesson, repository="another/widget"),), 2)
    with pytest.raises(ValueError, match="published before"):
        prepare(_context(), (lesson,), 1)
    same_task = replace(lesson.card, source_task_id="target")
    with pytest.raises(ValueError, match="other tasks"):
        prepare(_context(), (replace(lesson, card=same_task),), 2)
    with pytest.raises(ValueError, match="input budget"):
        prepare(_context(), (lesson,), 2, max_prompt_bytes=100)
    empty = prepare(_context(), (), 2)

    def unexpected_assessor(*_):
        pytest.fail("empty bank called the assessor")

    assert select(empty, tmp_path, str.split, assess=unexpected_assessor).status == "empty_bank"
