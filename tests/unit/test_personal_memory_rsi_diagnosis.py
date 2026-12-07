from dataclasses import replace

import pytest

from tools.personal_memory.recall_rsi import RecallCase, search
from tools.personal_memory.retrieval import TaskContext, recall
from tools.personal_memory.store import MemoryRecord, MemorySource


def _lesson(repository, task_id, concepts):
    return MemoryRecord(
        kind="lesson",
        scope="repository",
        rule="Retain the format across entry points.",
        applies_when="A shared public contract defines the format.",
        avoid_when="The format expressly distinguishes entry points.",
        verification="Compare the observable outcomes.",
        concepts=concepts,
        source=MemorySource(
            kind="task",
            reference=f"v2:{task_id}:source",
            evidence="The original target and regression checks passed.",
            repository=repository,
            revision="original-revision",
            task_id=task_id,
            target_passed=True,
            regression_passed=True,
        ),
    )


def _development_case():
    context = TaskContext("team/development", "current", "target-revision", "Repair the parser.", ())
    card = _lesson(context.repository, "prior", ("parser",))
    return RecallCase(context, (card,), frozenset({card.memory_id}))


def _validation_case(reference, *, prior_was_delivered=False, prior_first=False):
    context = TaskContext("team/validation", "current", "target-revision",
                          f"Repair the command parser behavior after {reference}.", ())
    lexical = _lesson(context.repository, "seq-11", ("command", "parser"))
    concepts = ("command", "parser", "behavior") if prior_first else ("layout",)
    prior = _lesson(context.repository, "seq-12", concepts)
    historical_delivery = (prior if prior_was_delivered else lexical).memory_id,
    return RecallCase(context, (lexical, prior), frozenset({prior.memory_id}),
                      historical_delivery=historical_delivery)


def _assess(case):
    request = recall(case.records, case.context)
    return {
        "request_sha256": request.request_sha256,
        "decisions": [
            {
                "memory_id": record.memory_id,
                "verdict": "applicable",
                "reason": "The current parser still shares the public format.",
                "action": "Compare behavior across parser entry points.",
                "evidence": [{"evidence_id": "task", "quote": "Repair the command parser"}],
            }
            for record in case.records
        ],
    }


def test_historically_missed_card_reaches_delivery_limit_only_after_assessment():
    development = _development_case()
    validation = _validation_case("#12")
    candidate = validation.records[1].memory_id

    undecided = search((development,), (validation,))["diagnosis"]
    row = next(row for row in undecided["rows"] if row.get("memory_id") == candidate)
    assert row["historically_delivered"] is False
    assert row["candidate_rank"] == 2
    assert row["retrieval_status"] == "unassessed"
    assert row["next_action"] == "obtain_context_bound_assessment"
    assert undecided["delivery_limit_trials"] == []

    assessed = replace(validation, delivery_assessment=_assess(validation))
    reviewed = search((development,), (assessed,))["diagnosis"]
    row = next(row for row in reviewed["rows"] if row.get("memory_id") == candidate)
    assert row["historically_delivered"] is False
    assert row["candidate_rank"] == 2
    assert row["retrieval_status"] == "delivery_limit"
    assert row["next_action"] == "evaluate_delivery_limit"
    trial, = reviewed["delivery_limit_trials"]
    assert trial["changed_tasks"][0]["candidate"][-1] == candidate


@pytest.mark.parametrize(
    ("reference", "prior_was_delivered", "prior_first", "expected_replay"),
    [
        ("#12", False, False, True),
        ("#123", False, False, False),
        ("other/project#12", False, False, False),
        ("#12", True, False, False),
        ("#12", False, True, False),
    ],
)
def test_reference_repair_checks_exact_link_historical_omission_and_lower_rank(
    reference, prior_was_delivered, prior_first, expected_replay,
):
    validation = _validation_case(reference, prior_was_delivered=prior_was_delivered,
                                  prior_first=prior_first)
    report = search((_development_case(),), (validation,))
    replay = report["diagnosis"]["reference_replay"]
    if not expected_replay:
        assert replay is None
        return

    assert report["rounds"] == []
    assert report["validated_policy"]["prioritize_references"] is False
    assert replay["setting"] == "prioritize_references"
    assert replay["adopted"] is False
    assert replay["request_reassessment_required"] is True
    assert replay["paired_t_measured"] is False
    change, = replay["changes"]
    assert change["source_task_id"] == "seq-12"
    assert (change["before_rank"], change["after_rank"]) == (2, 1)
