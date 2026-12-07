from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import initialize_bank
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import freeze_selection
from tests.unit.test_memory_probe_runtime import fake_backend, plan
from tests.unit.test_pandas_memory_bank import card, count, query


def test_bank_selection_reaches_new_session_and_records_all_selected_ids(monkeypatch, tmp_path):
    cards = (card("c1"), card("c2"))
    bank = initialize_bank("append", cards, count)
    selection, audit = freeze_selection(bank, query(), count)
    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    result = backend.execute(task=plan().episodes[0].target, run_id="bank-target", source=False,
        memory=selection, memory_text=selection.body, work_root=tmp_path / "work")
    assert result.target_pass and result.regression_pass and result.exposed
    assert not captures and result.card is None
    assert factories[0]["agent_runtime"].agent.memory_text == selection.body
    assert audit["bank_sha256"] == bank.content_sha256
    for event in result.diagnostics["events"]:
        assert event["memory_ids"] == ["c1", "c2"]
        assert event["content_sha256"] == audit["body_sha256"]
        assert event["stage"] == "task_start"


def test_changed_body_is_rejected_before_a_position_opens(monkeypatch, tmp_path):
    selection, _ = freeze_selection(initialize_bank("fixed", (card(),), count), query(), count)
    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    result = backend.execute(task=plan().episodes[0].target, run_id="changed-bank", source=False,
        memory=selection, memory_text=selection.body + "override", work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed" and not factories
    assert result.exposed is False


def test_abstention_has_no_exposure_object():
    selection, audit = freeze_selection(initialize_bank("none", (card(),), count), query(), count)
    assert selection is None and audit["body"] == "" and audit["selected_ids"] == ()
