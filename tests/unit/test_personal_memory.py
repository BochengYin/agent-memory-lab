from __future__ import annotations

import json
from dataclasses import asdict, replace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    write_transferable_memory_card,
)
from tools.personal_memory.__main__ import main
from tools.personal_memory.retrieval import Evidence, TaskContext, recall, retrieve
from tools.personal_memory.store import MemoryRecord, MemorySource, PersonalMemoryStore


@pytest.fixture
def lesson():
    return MemoryRecord(
        kind="lesson",
        scope="transferable",
        rule="Interpret command spellings consistently across parser stages.",
        applies_when="The command parser accepts lower and upper case spellings.",
        avoid_when="The grammar distinguishes spellings by case.",
        verification="Compare the results for STATUS and status.",
        concepts=("command", "parser", "case"),
        source=MemorySource(
            kind="task",
            reference="source-checks.json",
            evidence="The targeted case-variant and regression checks passed.",
            repository="team/old-parser",
            revision="source-revision",
            task_id="previous-task",
            target_passed=True,
            regression_passed=True,
        ),
    )


@pytest.fixture
def context():
    return TaskContext(
        repository="team/new-parser",
        task_id="normalize-status",
        revision="current-revision",
        objective="The command parser accepts lower and upper case spellings.",
        evidence=(
            Evidence("parser", "code", "parser.py:15", "match = re.fullmatch(command, re.I)"),
        ),
    )


def _write(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _assessment(request, record, *, verdict="applicable", evidence_id="parser", quote=None):
    return {
        "request_sha256": request.request_sha256,
        "decisions": [{
            "memory_id": record.memory_id,
            "verdict": verdict,
            "reason": "The parser already recognizes case variants in its first stage.",
            "action": "Inspect your downstream dispatch normalization.",
            "evidence": [{
                "evidence_id": evidence_id,
                "quote": quote if quote is not None else "re.fullmatch(command, re.I)",
            }],
        }],
    }


def test_cli_remember_is_durable_and_idempotent(tmp_path, capsys, lesson):
    path = tmp_path / "personal.sqlite3"
    assert PersonalMemoryStore(path).records() == ()
    assert not path.exists()
    record_file = _write(tmp_path / "record.json", lesson.to_dict())
    for _ in range(2):
        assert main(["--store", str(path), "remember", "--record", record_file]) == 0
        assert json.loads(capsys.readouterr().out) == {"memory_id": lesson.memory_id}
    assert PersonalMemoryStore(path).records() == (lesson,)


@pytest.mark.parametrize("field", ["target_passed", "regression_passed"])
def test_failed_task_cannot_write_memory(tmp_path, capsys, lesson, field):
    raw = lesson.to_dict()
    raw["source"][field] = False
    path = tmp_path / "personal.sqlite3"
    record_file = _write(tmp_path / "record.json", raw)
    assert main(["--store", str(path), "remember", "--record", record_file]) == 2
    assert "target and regression PASS" in capsys.readouterr().err
    assert not path.exists()


def test_v2_import_preserves_card_and_source_commitment(tmp_path, capsys):
    card = TransferableLessonMemory(
        memory_id="source-card",
        source_task_id="previous-task",
        source_revision="source-revision",
        source_target_passed=True,
        source_regression_passed=True,
        source_outcome="first_try_success",
        invariant="Interpret case variants consistently at every parser stage.",
        concepts=("parser", "command"),
        affected_surfaces=("parse_command",),
        trigger="A parser rejects a valid spelling of a command.",
        verification_contexts=("lower case", "upper case"),
        change_summary="Preserved case normalization during command conversion.",
        preserve="Preserve the unnormalized arguments.",
        do_not_apply_when="The command grammar is case sensitive.",
    )
    card_path = write_transferable_memory_card(tmp_path, "source.json", card)
    original = card_path.read_bytes()
    path = tmp_path / "personal.sqlite3"
    command = ["--store", str(path), "import-v2", "--card", str(card_path),
               "--repository", "team/old-parser"]
    assert main(command) == 0
    record, = PersonalMemoryStore(path).records()
    assert record.rule == card.invariant
    assert record.scope == "repository"
    assert record.source.task_id == card.source_task_id
    assert record.source.revision == card.source_revision
    assert record.source.reference == f"v2:{card.memory_id}:{card.content_sha256}"
    assert json.loads(capsys.readouterr().out)["memory_id"] == record.memory_id
    assert card_path.read_bytes() == original


def test_recall_scopes_before_exposing_candidates(context, lesson):
    other_repo = replace(lesson, scope="repository")
    own_repo = replace(other_repo, source=replace(lesson.source, repository=context.repository))
    same_task = replace(own_repo, source=replace(own_repo.source, task_id=context.task_id))
    preference = MemoryRecord(
        kind="preference",
        scope="personal",
        rule="Write summaries in Chinese.",
        applies_when="Summarizing a coding task.",
        avoid_when="",
        verification="Read the final summary.",
        concepts=(),
        source=MemorySource("user", "conversation:1", "Always finish with a Chinese summary."),
    )
    request = recall((other_repo, own_repo, same_task, preference, lesson), context)
    exposed = {item["memory_id"] for item in request.judge_input()["candidates"]}
    assert exposed == {own_repo.memory_id, preference.memory_id, lesson.memory_id}


def test_cross_repository_lesson_requires_current_code_quote(context, lesson):
    request = recall((lesson,), context)
    objective_only = _assessment(request, lesson, evidence_id="task", quote=context.objective)
    result = retrieve(request, objective_only)
    assert result["selected"] == []
    assert result["audit"][0]["status"] == "cross_repository_code_evidence_required"

    result = retrieve(request, _assessment(request, lesson))
    assert result["selected"] == [{"memory_id": lesson.memory_id, "memory": lesson.to_dict()}]


@pytest.mark.parametrize(("scenario", "status"), [
    ("missing", "unassessed"),
    ("uncertain", "uncertain"),
    ("negative", "not_applicable"),
    ("invented quote", "unverified_quote"),
])
def test_overlap_is_not_enough_for_delivery(context, lesson, scenario, status):
    request = recall((lesson,), context)
    assert request.candidates[0].matches
    assessments = {
        "missing": None,
        "uncertain": _assessment(request, lesson, verdict="uncertain"),
        "negative": _assessment(request, lesson, verdict="not_applicable"),
        "invented quote": _assessment(request, lesson, quote="re.fullmatch(other, re.I)"),
    }[scenario]
    result = retrieve(request, assessments)
    assert result["selected"] == []
    assert result["audit"][0]["status"] == status


def test_assessment_binds_revision_and_candidate_set(context, lesson):
    original = recall((lesson,), context)
    assessment = _assessment(original, lesson)
    requests = (
        recall((lesson,), replace(context, revision="new-revision")),
        recall((lesson, replace(lesson, rule="Other command parsing observation.")), context),
    )
    for request in requests:
        with pytest.raises(ValueError, match="stale"):
            retrieve(request, assessment)


def test_cli_retrieve_keeps_judge_text_and_rejected_cards_out_of_stdout(
    tmp_path, capsys, context, lesson,
):
    path = tmp_path / "personal.sqlite3"
    store = PersonalMemoryStore(path)
    rejected = replace(
        lesson,
        rule="Align columns when displaying command parser results.",
        applies_when="Formatting a table of accepted command names.",
        avoid_when="Changing how the parser recognizes command spellings.",
        verification="Check the displayed column widths.",
    )
    for record in (lesson, rejected):
        store.remember(record)
    context_file = _write(tmp_path / "context.json", asdict(context))

    assert main(["--store", str(path), "candidates", "--context", context_file]) == 0
    preview = json.loads(capsys.readouterr().out)
    request = recall(store.records(), context)
    assert preview["request_sha256"] == request.request_sha256
    assert {row["memory_id"] for row in preview["candidates"]} == {
        lesson.memory_id, rejected.memory_id,
    }
    assessment = _assessment(request, lesson)
    decision = _assessment(request, rejected, verdict="not_applicable")["decisions"][0]
    decision.update(
        reason="The task concerns token recognition, while the rule concerns table formatting.",
        action=None,
        evidence=[],
    )
    assessment["decisions"].append(decision)
    assessment_file = _write(tmp_path / "assessment.json", assessment)
    audit_path = tmp_path / "audit.json"

    assert main([
        "--store", str(path), "retrieve", "--context", context_file,
        "--assessments", assessment_file, "--audit", str(audit_path),
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "request_sha256": request.request_sha256,
        "selected": [{"memory_id": lesson.memory_id, "memory": lesson.to_dict()}],
    }
    audit = json.loads(audit_path.read_text(encoding="utf-8"))["decisions"]
    assert {row["memory_id"]: row["status"] for row in audit} == {
        lesson.memory_id: "selected", rejected.memory_id: "not_applicable",
    }
    selected = next(row for row in audit if row["status"] == "selected")
    assert selected["assessment"]["action"] == assessment["decisions"][0]["action"]
