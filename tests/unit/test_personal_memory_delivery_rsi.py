import json
from dataclasses import asdict, replace

import pytest

from tools.personal_memory.__main__ import main
from tools.personal_memory.delivery_rsi import propose_delivery
from tools.personal_memory.recall_rsi import RecallCase, search
from tools.personal_memory.retrieval import Evidence, TaskContext, recall
from tools.personal_memory.store import MemoryRecord, MemorySource, PersonalMemoryStore


def _lesson(repository, task_id, concept, *, scope="repository"):
    return MemoryRecord(
        kind="lesson",
        scope=scope,
        rule=f"Preserve {concept} when editing the parser.",
        applies_when=f"The parser shares its {concept} behavior across entry points.",
        avoid_when="",
        verification=f"Compare {concept} behavior across entry points.",
        concepts=(concept,),
        source=MemorySource(
            kind="task",
            reference=f"checks/{task_id}",
            evidence="The source target and regression checks passed.",
            repository=repository,
            revision="historical-revision",
            task_id=task_id,
            target_passed=True,
            regression_passed=True,
        ),
    )


def _context(repository="team/reader"):
    return TaskContext(
        repository, "current", "current-revision",
        "Update the parser while preserving whitespace and escaping.",
        (Evidence("parser", "code", "parser.py", "token = keep_escaping(raw)"),),
    )


def _decision(record, quote, *, evidence_id="task", verdict="applicable"):
    return {
        "memory_id": record.memory_id,
        "verdict": verdict,
        "reason": "The current parser still has this behavior.",
        "action": record.verification,
        "evidence": [{"evidence_id": evidence_id, "quote": quote}],
    }


def _batch(request, *decisions):
    return {"request_sha256": request.request_sha256, "decisions": list(decisions)}


def test_search_proposes_both_cap_increase_and_decrease_without_promoting_either():
    context = _context()
    first = _lesson(context.repository, "prior-whitespace", "whitespace")
    second = _lesson(context.repository, "prior-escaping", "escaping")
    rejected = _lesson(context.repository, "prior-end-of-file", "terminators")
    request = recall((first, second, rejected), context)
    first_id, second_id = first.memory_id, second.memory_id
    assessment = _batch(
        request,
        _decision(second, "escaping"),
        _decision(rejected, "parser", verdict="not_applicable"),
        _decision(first, "whitespace"),
    )

    expansion = propose_delivery(((request, assessment),))
    assert expansion["retained_limit"] == 1
    assert expansion["paired_t_measured"] is False
    increase, = expansion["proposals"]
    assert (increase["from"], increase["to"], increase["status"]) == (1, 2, "ready_for_paired_t")
    assert increase["changed_tasks"] == [{
        "repository": context.repository,
        "task_id": context.task_id,
        "request_sha256": request.request_sha256,
        "baseline": [first_id],
        "candidate": [first_id, second_id],
    }]

    contraction = propose_delivery(((request, assessment),), current_limit=2)
    assert contraction["retained_limit"] == 2
    assert contraction["paired_t_measured"] is False
    keep, decrease = contraction["proposals"]
    assert (keep["to"], keep["status"], keep["changed_tasks"]) == (3, "no_distinct_payload", [])
    assert (decrease["from"], decrease["to"], decrease["status"]) == (2, 1, "ready_for_paired_t")
    assert decrease["changed_tasks"][0]["baseline"] == [first_id, second_id]
    assert decrease["changed_tasks"][0]["candidate"] == [first_id]


def test_expansion_distinguishes_unassessed_cards_from_explicit_rejections():
    context = _context()
    first, second = (_lesson(context.repository, f"prior-{concept}", concept)
                     for concept in ("whitespace", "escaping"))
    request = recall((first, second), context)
    approved = _decision(first, "whitespace")
    excluded = _decision(second, "escaping", verdict="not_applicable")

    unresolved, = propose_delivery(((request, _batch(request, approved)),))["proposals"]
    settled, = propose_delivery(((request, _batch(request, approved, excluded)),))["proposals"]

    assert unresolved["status"] == "needs_applicability_evidence"
    assert unresolved["unresolved_tasks"] == 1
    assert settled["status"] == "no_distinct_payload"
    assert settled["unresolved_tasks"] == 0
    assert unresolved["changed_tasks"] == settled["changed_tasks"] == []


def test_expansion_reuses_code_evidence_gate_and_rejects_a_stale_request():
    context = _context()
    local = _lesson(context.repository, "prior-local", "whitespace")
    remote = _lesson("other/reader", "prior-remote", "escaping", scope="transferable")
    request = recall((local, remote), context)
    approved = _decision(local, "whitespace")

    for decision in (_decision(remote, "escaping"),
                     _decision(remote, "missing symbol", evidence_id="parser")):
        rejected, = propose_delivery(((request, _batch(request, approved, decision)),))["proposals"]
        assert rejected["status"] == "needs_applicability_evidence"
        assert rejected["changed_tasks"] == []

    cited_code = _decision(remote, "keep_escaping(raw)", evidence_id="parser")
    proved = _batch(request, approved, cited_code)
    confirmed, = propose_delivery(((request, proved),))["proposals"]
    assert confirmed["status"] == "ready_for_paired_t"
    assert set(confirmed["changed_tasks"][0]["candidate"]) == {local.memory_id, remote.memory_id}

    revised_request = recall((local, remote), replace(context, revision="later-revision"))
    with pytest.raises(ValueError, match="assessment is stale"):
        propose_delivery(((revised_request, proved),))


def test_recall_search_requires_bound_assessments_even_with_two_positive_labels():
    def make_case(repository):
        context = _context(repository)
        records = tuple(_lesson(repository, f"prior-{concept}", concept)
                        for concept in ("whitespace", "escaping"))
        return RecallCase(context, records, frozenset(record.memory_id for record in records))

    development = make_case("team/development")
    validation = make_case("team/validation")
    current_request = recall(development.records, development.context)
    assessment = _batch(current_request, _decision(development.records[0], "whitespace"),
                        _decision(development.records[1], "escaping"))

    no_assessment = search((development,), (validation,))["delivery_search"]
    assert no_assessment["tasks_with_multiple_labeled_cards"] == 2
    assert no_assessment["proposals"][0]["status"] == "needs_applicability_evidence"

    assessed = replace(development, delivery_assessment=assessment)
    stale = replace(validation, delivery_assessment=assessment)
    with_assessment = search((assessed,), (stale,))["delivery_search"]
    assert with_assessment["stale_assessments"] == 1
    proposal, = with_assessment["proposals"]
    assert proposal["status"] == "ready_for_paired_t"
    assert [row["repository"] for row in proposal["changed_tasks"]] == [development.context.repository]


def test_retrieve_writes_proposal_outside_the_delivery_payload(tmp_path, capsys):
    context = _context()
    store_path = tmp_path / "memory.sqlite"
    store = PersonalMemoryStore(store_path)
    records = tuple(_lesson(context.repository, f"prior-{concept}", concept)
                    for concept in ("whitespace", "escaping"))
    for record in records:
        store.remember(record)
    request = recall(store.records(), context)
    assessment = _batch(request, *(_decision(record, record.concepts[0]) for record in records))
    context_path = tmp_path / "context.json"
    assessment_path = tmp_path / "assessment.json"
    proposals_path = tmp_path / "proposals.json"
    context_path.write_text(json.dumps(asdict(context)), encoding="utf-8")
    assessment_path.write_text(json.dumps(assessment), encoding="utf-8")

    assert main(["--store", str(store_path), "retrieve", "--context", str(context_path),
                 "--assessments", str(assessment_path),
                 "--delivery-proposals", str(proposals_path)]) == 0

    delivered = json.loads(capsys.readouterr().out)
    proposal, = json.loads(proposals_path.read_text(encoding="utf-8"))["proposals"]
    assert set(delivered) == {"request_sha256", "selected"}
    assert [row["memory_id"] for row in delivered["selected"]] == [records[0].memory_id]
    assert proposal["changed_tasks"][0]["candidate"] == [record.memory_id for record in records]
