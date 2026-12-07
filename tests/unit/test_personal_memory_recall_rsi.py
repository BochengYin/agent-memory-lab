from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from tools.personal_memory.ranking import RecallPolicy, recall_ranked
from tools.personal_memory.recall_rsi import RecallCase, search
from tools.personal_memory.retrieval import Evidence, TaskContext, recall, retrieve
from tools.personal_memory.store import MemoryRecord, MemorySource

_REPO = "team/parser"
_FOREIGN_REPO = "other/project"
_REFERENCES = RecallPolicy(prioritize_references=True)


def _lesson(task_id, *, repo=_REPO, concepts=("layout",), imported=False, transferable=False):
    return MemoryRecord(
        kind="lesson",
        scope="transferable" if transferable else "repository",
        rule="Keep interpretation consistent.",
        applies_when="A behavior is shared across stages.",
        avoid_when="The format expressly distinguishes behaviors.",
        verification="Compare the observable outcomes.",
        concepts=concepts,
        source=MemorySource(
            kind="task",
            reference=f"v2:{task_id}:sha" if imported else "source-checks.json",
            evidence="The target and regression checks passed.",
            repository=repo,
            revision="source-revision",
            task_id=task_id,
            target_passed=True,
            regression_passed=True,
        ),
    )


def _context(objective, repo=_REPO):
    return TaskContext(repo, "current", "current-revision", objective, ())


def _first(records, context, *, policy=_REFERENCES):
    return recall_ranked(records, context, policy=policy, limit=1).candidates[0].record


def test_default_policy_matches_the_existing_candidate_order_and_request():
    context = _context("Fix command parser behavior #12.")
    records = (
        _lesson("12"),
        _lesson("decoy", concepts=("parser", "command")),
        _lesson("12", repo=_FOREIGN_REPO, concepts=("parser", "command")),
    )
    expected = recall(records, context, limit=2)
    observed = recall_ranked(records, context, policy=RecallPolicy(), limit=2)
    assert observed == expected
    assert observed.request_sha256 == expected.request_sha256


def test_reference_ranks_the_entire_bank_before_truncation_and_keeps_scope():
    context = _context("The command parser bug follows #12.")
    decoys = tuple(_lesson(f"decoy-{i}", concepts=("command", "parser")) for i in range(38))
    relevant = _lesson("seq-12", imported=True)
    foreign = _lesson("12", repo=_FOREIGN_REPO, concepts=("command", "parser", "bug"))
    same_task = _lesson(context.task_id, concepts=("command", "parser", "bug"))
    records = (*decoys, relevant, foreign, same_task)

    baseline = recall(records, context, limit=32)
    assert relevant not in tuple(row.record for row in baseline.candidates)
    request = recall_ranked(records, context, policy=_REFERENCES, limit=32)
    exposed = tuple(item.record for item in request.candidates)
    assert len(exposed) == 32
    assert exposed[0] == relevant
    assert foreign not in exposed and same_task not in exposed


@pytest.mark.parametrize(
    ("objective", "expected"),
    [
        ("Fix command parser after #12.", "own-12"),
        ("Fix command parser after #123.", "own-123"),
        ("Fix command parser after seq-12.", "own-12"),
        ("Fix command parser after seq-12.extra.", "decoy"),
        ("Fix command parser after other/project#12.", "other-12"),
        ("Fix command parser after https://forge.example/other/project/pull/12.", "other-12"),
        (
            "Fix command parser after https://forge.example/other/project/-/issues/12.",
            "other-12",
        ),
        ("Fix command parser after https://bad／host/a/b/pull/12 and #123.", "own-123"),
        ("Command parser had 12 operations and 2024 failures.", "decoy"),
        ("Command parser relates to #2024.", "decoy"),
    ],
)
def test_reference_resolves_complete_ids_in_the_right_repo(objective, expected):
    cards = {
        "decoy": _lesson("incidental", concepts=("command", "parser")),
        "own-12": _lesson("seq-12", imported=True),
        "own-123": _lesson("exp-123", imported=True),
        "other-12": _lesson("rel-12", repo=_FOREIGN_REPO, imported=True, transferable=True),
        "untyped-2024": _lesson("seq-2024"),
    }
    assert _first(cards.values(), _context(objective)) == cards[expected]


def test_condition_policy_reads_current_evidence_as_well_as_the_objective():
    context = replace(
        _context("Repair command parser behavior."),
        evidence=(Evidence("parser", "code", "parser.py:2", "allow_whitespace = True"),),
    )
    top_for_keywords = replace(
        _lesson("decoy", concepts=("command", "parser")),
        applies_when="Only when response bodies are compressed.",
    )
    contextual = replace(_lesson("contextual"), applies_when="When whitespace is allowed.")
    bank = (top_for_keywords, contextual)
    assert _first(bank, context, policy=RecallPolicy()) == top_for_keywords
    assert _first(bank, context, policy=RecallPolicy(prioritize_conditions=True)) == contextual


def test_rare_term_policy_uses_frequency_within_the_visible_bank():
    context = _context("The command parser must handle surrogates.")
    decoys = tuple(_lesson(f"decoy-{index}", concepts=("command", "parser")) for index in range(4))
    relevant = _lesson("relevant", concepts=("surrogates",))
    invisible = _lesson("other", repo=_FOREIGN_REPO, concepts=("surrogates",))
    bank = (*decoys, relevant, invisible)
    assert _first(bank, context, policy=RecallPolicy()) == decoys[0]
    assert _first(bank, context, policy=RecallPolicy(weight_rare_terms=True)) == relevant


def test_ranked_cross_repository_card_still_needs_an_applicable_cited_judgment():
    context = replace(
        _context("The command parser follows other/project#12."),
        evidence=(Evidence("parser", "code", "parser.py:2", "token = parse(name)"),),
    )
    portable = _lesson("12", repo=_FOREIGN_REPO, transferable=True)
    other = _lesson("12", concepts=("command", "parser"))
    request = recall_ranked((other, portable), context, policy=_REFERENCES, limit=2)
    assert request.candidates[0].record == portable
    assert retrieve(request)["selected"] == []

    judgment = {
        "request_sha256": request.request_sha256,
        "decisions": [{
            "memory_id": portable.memory_id,
            "verdict": "applicable",
            "reason": "These stages operate on the same token.",
            "action": "Examine how parse returns the token.",
            "evidence": [{"evidence_id": "task", "quote": "command parser"}],
        }],
    }
    rejected = retrieve(request, judgment)
    assert rejected["selected"] == []
    assert rejected["audit"][0]["status"] == "cross_repository_code_evidence_required"
    judgment["decisions"][0]["evidence"] = [{"evidence_id": "parser", "quote": "parse(name)"}]
    selected = retrieve(request, judgment)
    assert selected["selected"] == [{"memory_id": portable.memory_id, "memory": portable.to_dict()}]
    assert [row["status"] for row in selected["audit"]] == ["selected", "unassessed"]


def _case(repository, *, regress=False):
    lexical = _lesson("11", repo=repository, concepts=("parser", "command"))
    reference = _lesson("12", repo=repository)
    context = _context("The command parser follows #12.", repo=repository)
    applicable, inapplicable = (lexical, reference) if regress else (reference, lexical)
    return RecallCase(
        context, (lexical, reference), frozenset({applicable.memory_id}),
        frozenset({inapplicable.memory_id}),
    )


def test_search_selects_on_development_and_rejects_aggregate_validation_gain_with_a_regression():
    development = (_case("team/development"),)
    clean_validation = (_case("team/validation-one"), _case("team/validation-two"))
    validation_with_regression = (*clean_validation, _case("team/validation-three", regress=True))
    clean = search(development, clean_validation, limit=1)
    guarded = search(development, validation_with_regression, limit=1)

    assert clean["rounds"] == guarded["rounds"]
    assert clean["finalist_policy"] == guarded["finalist_policy"] == asdict(_REFERENCES)
    assert clean["validated_improvement"] is True
    assert clean["validated_policy"] == asdict(_REFERENCES)
    assert guarded["validation"]["baseline"]["hit_at_limit"] == 1
    assert guarded["validation"]["finalist"]["hit_at_limit"] == 2
    assert guarded["validation"]["per_task_coverage_preserved"] is False
    assert guarded["validated_improvement"] is False
    assert guarded["validated_policy"] == asdict(RecallPolicy())


def test_search_refuses_shared_repositories_even_with_different_case():
    development = _case("team/development")
    validation = _case("TEAM/Development")
    with pytest.raises(ValueError, match="disjoint"):
        search((development,), (validation,))
