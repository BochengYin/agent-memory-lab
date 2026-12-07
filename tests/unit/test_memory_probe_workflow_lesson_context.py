from dataclasses import FrozenInstanceError, replace
import hashlib

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_workflow_lesson_context import (
    CONTEXT_PREFIX, CONTEXT_SUFFIX, EMPTY_SHA256, WorkflowLessonContext, context_definition,
)


def dto(**changes):
    values = dict(mode="none", selection_status="not_assigned", public_task_sha256="a" * 64,
        manifest_path="workflow-contexts/cell-1/manifest.json", manifest_sha256="b" * 64,
        body=None, bank_sha256=None, selected_memory_ids=(), selected_card_sha256s=(),
        source_admission_sha256=None, render_metadata_sha256=None)
    values.update(changes)
    return WorkflowLessonContext(**values)


def selected():
    return dto(mode="lesson", selection_status="selected", body="A bounded conditional lesson.",
        bank_sha256="c" * 64, selected_memory_ids=("source-memory",), selected_card_sha256s=("d" * 64,),
        source_admission_sha256="e" * 64, render_metadata_sha256="f" * 64)


def test_none_and_assigned_abstention_have_identical_empty_input_but_distinct_provenance():
    absent = dto()
    zero = dto(mode="lesson", selection_status="abstained", bank_sha256="c" * 64,
               source_admission_sha256="e" * 64, render_metadata_sha256="f" * 64)
    assert absent.frame_text == zero.frame_text == ""
    assert absent.body_sha256 == zero.body_sha256 == EMPTY_SHA256
    assert absent.metadata()["assigned"] is False
    assert zero.metadata()["assigned"] is True
    assert zero.metadata()["bank_sha256"] == "c" * 64


def test_selected_frame_is_exactly_once_and_metadata_cannot_claim_provider_exposure():
    value = selected()
    assert value.frame_text == CONTEXT_PREFIX + value.body + CONTEXT_SUFFIX
    metadata = value.metadata()
    assert "body" not in metadata and value.body not in repr(metadata)
    assert metadata["context_sha256"] == hashlib.sha256(value.frame_text.encode()).hexdigest()
    assert metadata["provider_user_message_observation"] == "not_observed"
    assert metadata["model_application"] == "unknown"
    assert "exposed" not in metadata
    assert context_definition()["max_body_bytes"] == 6000
    metadata["selected_memory_ids"].append("untrusted-change")
    assert value.selected_memory_ids == ("source-memory",)
    with pytest.raises(FrozenInstanceError):
        value.body = "changed"


@pytest.mark.parametrize("changes", [
    {"body": "cannot inject into NONE"}, {"selection_status": "selected"},
    {"manifest_path": "workflow-contexts/../cell-1/manifest.json"},
    {"manifest_sha256": "unknown"}, {"selected_memory_ids": []},
    {"selected_memory_ids": ({},)},
])
def test_invalid_or_mutable_none_commitments_are_rejected(changes):
    with pytest.raises(ValueError):
        dto(**changes)


@pytest.mark.parametrize("changes", [
    {"body": ""}, {"body": "é" * 3001}, {"body": "a\x00b"},
    {"selected_card_sha256s": ()}, {"selection_status": "abstained"},
    {"source_admission_sha256": None},
])
def test_selected_context_cannot_lose_identity_or_exceed_byte_budget(changes):
    with pytest.raises(ValueError):
        replace(selected(), **changes)
