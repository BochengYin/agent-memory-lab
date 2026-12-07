"""Writer orchestration boundary tests with real bundle/collector and a fake provider."""

from dataclasses import replace
import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import prepare_probe_sandbox_directories
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator import pandas_probe_writer_run as runner
from agent_memory_lab.experiment_orchestrator.pandas_memory_writer import evidence_bytes
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    CuratorDecision, CuratorExecutionAborted, CuratorRequest,
)
from tests.unit.test_pandas_memory_bank import card
from tests.unit.test_pandas_memory_writer import capture


_DEFAULT = object()


def setup_run(tmp_path, monkeypatch, *, status="completed", target_pass=True,
              regression_pass=True, cleanup=True, diagnostics=_DEFAULT,
              payload=None, reader_effort="low", extractor_error=None):
    evidence = {
        "schema_version": "pandas-source-evidence/v1",
        "evidence_kind": "verified_source_candidate_history_not_raw_trajectory",
        "source": {"task_id": "source-task", "task_entry_snapshot_sha256": "a" * 64,
                   "successful_candidate_sha256": "b" * 64, "session_id": "coding-source-session",
                   "upstream_revision": "pandas-upstream-1"},
        "supported_symbols": ["DataFrame.groupby"],
        "production_diff_allowlist": ["pandas/core/groupby/groupby.py", "pandas/core/groupby/generic.py"],
        "public_issue": {"text": "A verified source-only public issue"},
    }
    source_cell = {"cell_id": "source-cell-17"}
    calls, evidence_calls = [], []
    def extract(output, cell):
        evidence_calls.append((output, cell))
        if extractor_error:
            raise extractor_error
        return evidence
    monkeypatch.setattr(runner, "build_pandas_source_evidence", extract)
    monkeypatch.setattr(runner, "_implementation_manifest", lambda: {"test_archive": "no provider"})
    monkeypatch.setattr(runner, "_archive_implementation_sources", lambda directory, manifest: None)
    plan = ProbePlan("pandas-writer-test", (
        ProbeEpisode("pair", ProbeTask("pandas", "source"), ProbeTask("pandas", "target")),
    ), arms=("none",), reader_effort=reader_effort, writer_effort="low", reader_timeout_seconds=600)
    class Backend:
        profile = SimpleNamespace(profile_content_sha256="pinned-minimum-profile")
        scenario_store = "original-scenarios"
        catalog_builder = "original-catalog-builder"
        success_capture = True

        def execute(self, *, task, run_id, source, memory, memory_text, work_root, delivery):
            assert source is False and memory is None and memory_text is None
            assert self.success_capture is False
            assert task.scenario_id == delivery.bundle.scenario_id
            assert task.coding_task_id == "writer-capture"
            entry = work_root / "snapshots/task-entry"
            entry.mkdir(parents=True)
            (entry / "evidence.json").write_bytes(evidence_bytes(evidence))
            prepare_probe_sandbox_directories(entry.resolve())
            candidate = work_root / "snapshots/candidate-1"
            shutil.copytree(entry, candidate)
            (candidate / "memory.txt").write_text(json.dumps(capture() if payload is None else payload))
            position = SimpleNamespace(_snapshot_root=work_root / "snapshots",
                _candidate_snapshots={"candidate-1": candidate}, session_id="independent-writer-session",
                _last_phase_evidence=SimpleNamespace(authoritative_gateway_close=SimpleNamespace(
                    model_request_count=1, input_tokens=321, output_tokens=123)))
            delivery.bind_secret_filter(lambda _: None)
            observation = delivery.observe(position)
            observed_diagnostics = ({"cleanup_proven": cleanup, "delivery": observation,
                "phases": [{"phase": "diagnostic", "elapsed_seconds": 12.5}]}
                if diagnostics is _DEFAULT else diagnostics)
            calls.append({"plan": self.plan, "backend": self, "delivery": delivery,
                          "run_id": run_id, "observation": observation})
            return ProbeExecution(status, target_pass, regression_pass, diagnostics=observed_diagnostics)
    backend = Backend()
    backend.plan = plan
    study = SimpleNamespace(output=tmp_path / "study", backend=backend, plan=plan,
                            encode=lambda text: text.split())
    return study, source_cell, evidence, calls, evidence_calls


def execute(study, source_cell):
    return runner.run_capture(study, source_cell, writer_id="capture-01", upstream_revision="pandas-upstream-1")


def result(study):
    return json.loads((study.output / "writers/capture-01/result.json").read_text())


@pytest.mark.parametrize("changes", [
    {"target_pass": False}, {"target_pass": None}, {"target_pass": 1},
    {"regression_pass": False}, {"regression_pass": None}, {"regression_pass": 1},
    {"cleanup": False}, {"cleanup": "true"}, {"diagnostics": {}},
    {"status": "timeout"}, {"status": "infrastructure_failed"},
])
def test_no_cards_admitted_after_any_runtime_guard_failure_despite_valid_collector_value(tmp_path, monkeypatch, changes):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch, **changes)
    assert execute(study, cell) == ()
    assert len(calls) == 1
    assert calls[0]["delivery"].value is not None  # Valid writing alone must never grant admission.
    saved = result(study)
    assert saved["accepted"] is False and saved["cards"] == []
    assert saved["coding_metrics"] is False
    assert (study.output / "writers/capture-01/writer-output.json").exists()
    assert not (study.output / "bank").exists()


def test_missing_cleanup_diagnostics_is_rejected_and_recorded_without_crashing(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch, diagnostics=None)
    assert execute(study, cell) == ()
    assert len(calls) == 1 and calls[0]["delivery"].value is not None
    assert result(study)["accepted"] is False


def test_success_uses_exact_source_binding_one_writer_and_keeps_costs_outside_coding_metrics(tmp_path, monkeypatch):
    study, cell, evidence, calls, evidence_calls = setup_run(tmp_path, monkeypatch)
    original_plan = study.plan
    cards = execute(study, cell)
    assert len(cards) == 1 and cards[0].id == "capture-01-1"
    assert evidence_calls == [(study.output, cell)]
    assert len(calls) == 1
    assert cards[0].symbols == ("DataFrame.groupby",)
    assert cards[0].repo == "pandas" and cards[0].upstream_revision == "pandas-upstream-1"
    provenance, = cards[0].sources
    assert provenance.source_task == "source-task"
    assert provenance.session_id == "coding-source-session"
    assert provenance.source_baseline_hash == "a" * 64
    assert provenance.successful_candidate_hash == "b" * 64
    assert provenance.target_passed is True and provenance.regression_passed is True
    assert "writers/capture-01/source-evidence.json" in provenance.evidence_refs
    input_file = study.output / "writers/capture-01/source-evidence.json"
    assert "sha256:" + hashlib.sha256(input_file.read_bytes()).hexdigest() in provenance.evidence_refs
    assert json.loads(input_file.read_text()) == evidence
    saved = result(study)
    assert saved["accepted"] is True and saved["coding_metrics"] is False
    writer_cost = saved["diagnostics"]["delivery"]
    assert writer_cost["input_tokens"] == 321 and writer_cost["output_tokens"] == 123
    assert writer_cost["model_request_count"] == 1
    assert writer_cost["session_id"] != provenance.session_id
    assert writer_cost["coding_metrics"] is False
    assert saved["diagnostics"]["phases"][0]["elapsed_seconds"] == 12.5
    assert not (study.output / "cells.jsonl").exists()
    plan = json.loads((input_file.parent / "plan.json").read_text())
    assert plan["coding_metrics"] is False
    assert plan["input_sha256"] == hashlib.sha256(input_file.read_bytes()).hexdigest()
    assert study.plan is original_plan and study.backend.plan is original_plan
    assert study.backend.scenario_store == "original-scenarios"
    assert study.backend.catalog_builder == "original-catalog-builder"
    assert study.backend.success_capture is True
    assert calls[0]["backend"] is not study.backend
    assert calls[0]["plan"].reader_timeout_seconds == 180


def test_writer_uses_writer_effort_independently_of_reader_effort(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch, reader_effort="medium")
    execute(study, cell)
    assert calls[0]["plan"].reader_effort == study.plan.writer_effort == "low"
    assert study.plan.reader_effort == "medium"


def test_nonminimum_writer_effort_is_rejected_before_provider(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch)
    study.plan = replace(study.plan, writer_effort="medium")
    with pytest.raises(ValueError, match="minimum effort"):
        execute(study, cell)
    assert calls == []


@pytest.mark.parametrize("corruption", ["invented_symbol", "invented_path", "invented_provenance", "too_long"])
def test_engine_rejects_unbacked_or_oversized_writer_payload_even_after_evaluator_success(tmp_path, monkeypatch, corruption):
    payload = capture()
    if corruption == "invented_symbol":
        payload["cards"][0]["symbols"] = ["missing"]
    elif corruption == "invented_path":
        payload["cards"][0]["paths"] = ["pandas/io/csv.py"]
    elif corruption == "invented_provenance":
        payload["cards"][0]["sources"] = [{"source_task": "different-task"}]
    else:
        payload["cards"][0]["correction"] = "word " * 251
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch, payload=payload)
    assert execute(study, cell) == ()
    assert calls[0]["delivery"].value is None
    saved = result(study)
    assert saved["format_pass"] is True and saved["input_integrity_pass"] is True
    assert saved["diagnostics"]["cleanup_proven"] is True
    assert saved["accepted"] is False and saved["cards"] == []
    assert saved["diagnostics"]["delivery"]["status"] == "writer_output_invalid"


def test_existing_writer_id_cannot_overwrite_or_silently_retry_an_accepted_output(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch)
    execute(study, cell)
    result_file = study.output / "writers/capture-01/result.json"
    frozen = result_file.read_bytes()
    with pytest.raises(FileExistsError):
        execute(study, cell)
    assert len(calls) == 1 and result_file.read_bytes() == frozen


def test_unverified_source_fails_before_any_writer_artifact_or_provider_call(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch,
        extractor_error=ValueError("source success evidence did not validate"))
    with pytest.raises(ValueError, match="did not validate"):
        execute(study, cell)
    assert calls == [] and not (study.output / "writers").exists()


def test_caller_cannot_assign_a_different_upstream_revision_to_verified_source(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="verified source revision"):
        runner.run_capture(study, cell, writer_id="capture-01", upstream_revision="unverified-other-revision")
    assert calls == [] and not (study.output / "writers").exists()


def test_valid_empty_extraction_has_no_cards_and_no_invented_learning(tmp_path, monkeypatch):
    study, cell, _, calls, _ = setup_run(tmp_path, monkeypatch, payload={"cards": []})
    assert execute(study, cell) == ()
    assert len(calls) == 1 and calls[0]["delivery"].value == ()
    assert result(study)["accepted"] is True
    assert result(study)["cards"] == []


@pytest.mark.parametrize("status,cleanup,format_pass", [
    ("completed", False, True), ("infrastructure_failed", True, True),
    ("completed", True, False), ("completed", True, True),
])
def test_curator_uses_only_requested_source_cards_and_requires_cleanup_for_valid_decision(tmp_path, monkeypatch, status, cleanup, format_pass):
    study, _, _, _, _ = setup_run(tmp_path, monkeypatch)
    study.future_probe_results = {"secret_future_probe": "must-not-enter-curator-evidence"}
    request = CuratorRequest(card("incoming", correction="Another observed correction"), (card("prior"),))
    observed = {}
    def execute_curator(self, *, task, run_id, source, memory, memory_text, work_root, delivery):
        assert task.coding_task_id == "writer-curate" and source is False
        assert memory is None and memory_text is None and self.success_capture is False
        assert self.plan.reader_effort == "low"
        entry = work_root / "snapshots/task-entry"
        entry.parent.mkdir(parents=True)
        # Inspect the actual frozen bundle passed to this provider, not a mock copy.
        subprocess.run(["git", "clone", "-q",
            str(delivery.bundle.scenario_root / "private/repository_bundles/repository.bundle"), str(entry)], check=True)
        prepare_probe_sandbox_directories(entry.resolve())
        actual_input = (entry / "evidence.json").read_bytes()
        observed["input"] = json.loads(actual_input)
        assert b"must-not-enter-curator-evidence" not in actual_input
        candidate = work_root / "snapshots/candidate-1"
        shutil.copytree(entry, candidate)
        (candidate / "memory.txt").write_text(json.dumps({"action": "KEEP", "card_ids": [],
            "merged_body": None, "rationale": "No supported semantic merge"}))
        position = SimpleNamespace(_snapshot_root=work_root / "snapshots",
            _candidate_snapshots={"candidate-1": candidate}, session_id="fresh-curator",
            _last_phase_evidence=SimpleNamespace(authoritative_gateway_close=SimpleNamespace(
                model_request_count=1, input_tokens=71, output_tokens=19)))
        delivery.bind_secret_filter(lambda _: None)
        telemetry = delivery.observe(position)
        observed["value"] = delivery.value
        return ProbeExecution(status, format_pass, True,
            diagnostics={"cleanup_proven": cleanup, "delivery": telemetry})
    monkeypatch.setattr(type(study.backend), "execute", execute_curator)
    accepted = status == "completed" and cleanup and format_pass
    if accepted:
        decision = runner.run_curator(study, request, writer_id="curator-01")
        assert decision.action == "KEEP"
    elif not cleanup or status == "infrastructure_failed":
        with pytest.raises(CuratorExecutionAborted):
            runner.run_curator(study, request, writer_id="curator-01")
    else:
        with pytest.raises(ValueError, match="did not pass admission"):
            runner.run_curator(study, request, writer_id="curator-01")
    assert isinstance(observed["value"], CuratorDecision)
    assert observed["input"] == json.loads(json.dumps({
        "kind": "source-only-curation", "new_card": request.new_card.to_dict(),
        "overlapping_cards": [request.overlapping_cards[0].to_dict()],
        "future_target_or_probe_results": "not_provided"}))
    saved = json.loads((study.output / "writers/curator-01/result.json").read_text())
    assert saved["format_pass"] is format_pass and saved["input_integrity_pass"] is True
    assert saved["accepted"] is accepted and saved["coding_metrics"] is False
    assert saved["diagnostics"]["delivery"]["input_tokens"] == 71
    if not accepted:
        assert saved["decision"] is None
