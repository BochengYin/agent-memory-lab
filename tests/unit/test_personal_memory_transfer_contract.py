import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from tools.personal_memory.retrieval import Evidence, RetrievalRequest, TaskContext, recall, retrieve
from tools.personal_memory.store import MemoryRecord, MemorySource


@pytest.fixture
def lesson():
    return MemoryRecord(
        kind="lesson",
        scope="repository",
        rule="Preserve explicit readings when the fallback handles only missing values.",
        applies_when="A configured default fills unreported sensor readings.",
        avoid_when="The current caller explicitly requests missing-only readings.",
        verification="Compare explicit zero and a missing reading.",
        concepts=("sensor", "reading", "default"),
        source=MemorySource(
            kind="task",
            reference="source-checks.json",
            evidence="Both source validations passed.",
            repository="example/telemetry",
            revision="earlier-revision",
            task_id="sensor-default",
            target_passed=True,
            regression_passed=True,
        ),
    )


@pytest.fixture
def context():
    return TaskContext(
        repository="example/telemetry",
        task_id="merge-readings",
        revision="current-revision",
        objective="Merge reported sensor readings with defaults, preserving explicit zero.",
        evidence=(
            Evidence("merge", "code", "decode.py:4", "return default if value is None else value"),
            Evidence("notes", "documentation", "merge.md", "Fallback values are configurable."),
        ),
    )


def _strict(context, *records):
    return replace(recall(records, context), require_transfer_contract=True)


def _decision(record, *, coverage="direct"):
    return {
        "memory_id": record.memory_id,
        "verdict": "applicable",
        "reason": "The merge applies a default only when a reading is missing.",
        "action": "Check that the merge keeps explicit zero.",
        "evidence": [{"evidence_id": "merge", "quote": "value is None"}],
        "transfer": {
            "rule_quote": record.rule,
            "scope": {"status": "established", "reason": "The objective describes the same merge."},
            "exclusion": {
                "status": "clear",
                "reason": "The current branch keeps values other than None.",
            },
            "coverage": coverage,
            "mechanism": "The original missing-values rule requires keeping reported zero.",
        },
    }


def _batch(request, *decisions):
    return {"request_sha256": request.request_sha256, "decisions": list(decisions)}


def test_legacy_contract_keeps_exact_hash_and_payload(context, lesson):
    request = recall((lesson,), context)
    original_hash_input = {
        "schema": "personal-memory/assessment/v1",
        "context": asdict(context),
        "candidates": [lesson.memory_id],
    }
    expected = sha256(json.dumps(
        original_hash_input, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()).hexdigest()
    assert request.request_sha256 == expected
    assert "has memory_id, verdict" in request.judge_input()["instructions"]
    decision = _decision(lesson)
    del decision["transfer"]
    assert retrieve(request, _batch(request, decision)) == {
        "request_sha256": expected,
        "selected": [{"memory_id": lesson.memory_id, "memory": lesson.to_dict()}],
        "audit": [{"memory_id": lesson.memory_id, "status": "selected", "assessment": decision}],
    }
    strict = _strict(context, lesson)
    assert strict.request_sha256 != expected
    assert "and transfer" in strict.judge_input()["instructions"]
    with pytest.raises(ValueError, match="stale"):
        retrieve(strict, _batch(request, decision))
    with pytest.raises(ValueError, match="transfer"):
        retrieve(strict, _batch(strict, decision))
    with pytest.raises(ValueError, match="Boolean"):
        RetrievalRequest(context, request.candidates, require_transfer_contract=1)


def test_direct_coverage_wins_and_audit_keeps_original_ranks(context, lesson):
    def variant(name):
        return replace(lesson, source=replace(lesson.source, reference=f"{name}.json"))

    supporting, direct_first, adjacent, direct_second = [variant(name) for name in (
        "verification", "direct-first", "same-topic", "direct-second"
    )]
    request = _strict(context, supporting, direct_first, adjacent, direct_second)
    decisions = _batch(
        request,
        _decision(direct_second),
        _decision(adjacent, coverage="adjacent"),
        _decision(direct_first),
        _decision(supporting, coverage="supporting"),
    )
    result = retrieve(request, decisions, limit=2)
    assert result["selected"] == [
        {"memory_id": item.memory_id, "memory": item.to_dict()}
        for item in (direct_first, direct_second)
    ]
    assert [(row["recall_rank"], row["admission_rank"], row["status"])
            for row in result["audit"]] == [
        (1, 3, "delivery_limit"),
        (2, 1, "selected"),
        (3, None, "adjacent_only"),
        (4, 2, "selected"),
    ]
    expanded = retrieve(request, decisions, limit=3)
    assert [row["memory_id"] for row in expanded["selected"]] == [
        direct_first.memory_id, direct_second.memory_id, supporting.memory_id
    ]


@pytest.mark.parametrize(("field", "value", "status"), [
    ("scope", {"status": "contradicted", "reason": "The input is a sentinel."}, "scope_contradicted"),
    ("scope", {"status": "unknown", "reason": "The scope is unclear."}, "scope_unknown"),
    ("exclusion", {"status": "matched", "reason": "The caller requested it."}, "exclusion_matched"),
    ("exclusion", {"status": "unknown", "reason": "No caller evidence."}, "exclusion_unknown"),
    ("rule_quote", "Discard explicit zero before merging.", "unverified_rule_quote"),
])
def test_strict_rejects_inapplicable_support_even_when_verdict_is_positive(
    context, lesson, field, value, status
):
    request = _strict(context, lesson)
    decision = _decision(lesson)
    decision["transfer"][field] = value
    result = retrieve(request, _batch(request, decision))
    assert result["selected"] == []
    assert result["audit"][0]["status"] == status
    assert result["audit"][0]["admission_rank"] is None


def test_rule_and_current_evidence_have_separate_provenance(context, lesson):
    request = _strict(context, lesson)
    decision = _decision(lesson)
    decision["evidence"] = [{"evidence_id": "notes", "quote": "Fallback values are configurable."}]
    assert retrieve(request, _batch(request, decision))["audit"][0]["status"] == (
        "missing_current_behavior_evidence"
    )
    decision["evidence"] = [{"evidence_id": "merge", "quote": "value is absent"}]
    assert retrieve(request, _batch(request, decision))["audit"][0]["status"] == "unverified_quote"
    decision["evidence"] = [{"evidence_id": "task", "quote": "preserving explicit zero"}]
    assert retrieve(request, _batch(request, decision))["selected"]

    foreign = replace(lesson, scope="transferable",
                      source=replace(lesson.source, repository="example/legacy-decoder"))
    foreign_request = _strict(context, foreign)
    decision["memory_id"] = foreign.memory_id
    assert retrieve(foreign_request, _batch(foreign_request, decision))["audit"][0]["status"] == (
        "cross_repository_code_evidence_required"
    )
    assert retrieve(foreign_request, _batch(foreign_request, _decision(foreign)))["selected"]


def test_negative_decision_cannot_leak_assessor_reason_into_payload(context, lesson):
    request = _strict(context, lesson)
    decision = _decision(lesson)
    decision["verdict"] = "not_applicable"
    decision["action"] = None
    decision["evidence"] = []
    decision["transfer"]["scope"] = {"status": "contradicted", "reason": "Different assumptions."}
    result = retrieve(request, _batch(request, decision))
    assert result["selected"] == []
    assert result["audit"] == [{
        "memory_id": lesson.memory_id,
        "status": "not_applicable",
        "recall_rank": 1,
        "admission_rank": None,
        "reported_transfer": {"scope": "contradicted", "exclusion": "clear", "coverage": "direct"},
    }]


def test_malformed_transfer_is_not_treated_as_an_abstention(context, lesson):
    request = _strict(context, lesson)
    decision = _decision(lesson)
    decision["verdict"] = "uncertain"
    decision["transfer"]["exclusion"]["status"] = "probably-clear"
    with pytest.raises(ValueError, match="invalid transfer exclusion status"):
        retrieve(request, _batch(request, decision))
