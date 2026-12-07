"""Validate the multi-lesson capture contract without invoking a provider."""

from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import CAPTURE_SCHEMA_V2
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence
from tools.memory_rule_search.loop import canonical
from tools.personal_memory import semantic_memory_writeback as writeback

SOURCE = {
    "issue": "Preserve row ordering and empty fields on conversion.",
    "public_diff": "- rows.sort()\n+ rows = keep_order(rows)\n+ fields = keep_empty(fields)",
    "public_checks": ("Round-trip conversion preserves empty fields.",),
}


@pytest.fixture
def source_evidence():
    return SourceCaptureEvidence(
        source_task_id="source-task",
        source_run_id="qualifying-run",
        source_revision="source-revision",
        source_outcome="first_try_success",
        target_passed=True,
        regression_passed=True,
        cleanup_proven=True,
        candidate_unchanged=True,
        capture_completed=True,
        evidence_sha256="a" * 64,
    )


def _lesson(subject, quote="+ rows = keep_order(rows)", evidence_source="diff"):
    return {
        "lesson": {
            "schema": CAPTURE_SCHEMA_V2,
            "invariant": f"Preserve {subject} in conversion.",
            "concepts": ["conversion"],
            "affected_surfaces": ["converter.transform"],
            "trigger": "The converter accepts an ordered input.",
            "verification_contexts": ["Round-trip conversion", "Unsorted inputs"],
            "change_summary": f"Retained {subject}.",
            "preserve": "Keep compatible options.",
            "do_not_apply_when": "The caller requests an explicit sort.",
        },
        "evidence": [{"source": evidence_source, "quote": quote}],
    }


def _response(*lessons):
    return canonical({"schema": writeback.SCHEMA, "lessons": list(lessons)}).encode()


def test_valid_cards_are_unique_ordered_and_tied_to_source(source_evidence):
    first = _lesson("input order")
    second = _lesson("empty fields", SOURCE["public_checks"][0], "check:1")
    duplicate = _lesson("input order", "+ fields = keep_empty(fields)")
    result = writeback.admit_lessons(_response(first, second, duplicate), source_evidence, **SOURCE)

    assert result.reason == "admitted"
    assert [decision.reason for decision in result.decisions] == [
        "source_validated_capture",
        "source_validated_capture",
        "duplicate_lesson",
    ]
    assert [card.invariant for card in result.cards] == [
        "Preserve input order in conversion.",
        "Preserve empty fields in conversion.",
    ]
    assert result.cards[0].memory_id != result.cards[1].memory_id
    assert all(card.source_task_id == source_evidence.source_task_id for card in result.cards)
    assert all(card.source_revision == source_evidence.source_revision for card in result.cards)
    assert result.metadata()["decisions"][1]["citations"] == second["evidence"]

    reordered = writeback.admit_lessons(_response(second, first), source_evidence, **SOURCE)
    assert reordered.cards == result.cards[::-1]
    new_run = replace(source_evidence, source_run_id="other-qualified-run")
    another = writeback.admit_lessons(_response(first, second), new_run, **SOURCE)
    assert {card.memory_id for card in another.cards}.isdisjoint(
        card.memory_id for card in result.cards
    )


def test_invalid_lessons_are_skipped_without_discarding_grounded_ones(source_evidence):
    forged_quote = _lesson("unobserved behavior", "The diff does not contain this.")
    only_issue = _lesson("claimed behavior", SOURCE["issue"], "issue")
    forged_id = _lesson("forged identity")
    forged_id["lesson"]["source_task_id"] = "invented-by-model"
    good = _lesson("ordering")
    result = writeback.admit_lessons(
        _response(forged_quote, only_issue, forged_id, good),
        source_evidence,
        **SOURCE,
    )

    assert len(result.cards) == 1
    assert result.cards[0].invariant == good["lesson"]["invariant"]
    assert [decision.reason for decision in result.decisions] == [
        "unverified_source_quote",
        "unverified_source_quote",
        "capture_invalid_v2",
        "source_validated_capture",
    ]


@pytest.mark.parametrize(
    "field",
    [
        "target_passed",
        "regression_passed",
        "cleanup_proven",
        "candidate_unchanged",
        "capture_completed",
    ],
)
def test_source_gate_precedes_model_evidence(field, source_evidence):
    blocked = replace(source_evidence, **{field: False})
    result = writeback.admit_lessons(_response(_lesson("ordering")), blocked, **SOURCE)
    assert not result.cards and not result.decisions
    assert result.reason.endswith(("unproven", "not_proven_pass"))


@pytest.mark.parametrize("raw", [b"[]", b'{"lessons": [], "lessons": []}', b"\xff"])
def test_malformed_capture_envelope_does_not_create_memory(raw, source_evidence):
    result = writeback.admit_lessons(raw, source_evidence, **SOURCE)
    assert result.reason == "invalid_capture_envelope"
    assert not result.cards


def test_empty_list_is_an_explicit_abstention(source_evidence):
    result = writeback.admit_lessons(_response(), source_evidence, **SOURCE)
    assert result.reason == "no_admitted_lessons"
    assert not result.cards


def test_write_count_is_not_limited_by_delivery_count(source_evidence):
    capture = _response(*(_lesson(f"rule {index}") for index in range(6)))
    result = writeback.admit_lessons(capture, source_evidence, **SOURCE)
    assert len(result.cards) == 6


def test_capture_uses_one_read_only_role_with_diff_and_reused_schema(monkeypatch, tmp_path):
    calls = []

    def fake_reply(role: str, cwd: Path, prompt: str, limit: int):
        calls.append((role, cwd, prompt, limit))
        return _response(), {"completed": True}

    monkeypatch.setattr(writeback, "_reply", fake_reply)
    response, terminal = writeback.capture(cwd=tmp_path, **SOURCE)

    assert (response, terminal) == (_response(), {"completed": True})
    assert len(calls) == 1
    role, workspace, prompt, limit = calls[0]
    assert (role, workspace, limit) == ("capture", tmp_path, writeback.MAX_REPLY_BYTES)
    assert SOURCE["issue"] in prompt and '"check:1"' in prompt and CAPTURE_SCHEMA_V2 in prompt
    assert "+ rows = keep_order(rows)" in prompt and '"verification_contexts"' in prompt
    assert "Write the declared file" not in prompt
