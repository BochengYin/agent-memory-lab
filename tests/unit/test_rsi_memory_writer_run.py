"""Writer wrapper checks with verified source fixtures and no provider runtime."""

import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeEpisode, ProbePlan, ProbeTask,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
from tests.unit.test_memory_probe_writer import _position
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_source_evidence import source  # noqa: F401
from tools.rsi_memory_study import run_writer as writer


@pytest.fixture
def config(source, tmp_path, monkeypatch):
    source_root, cell, _, card, request_sha = source
    project = tmp_path / "project"
    relative = "artifacts/rsi-memory-v1/calibration/source-unit"
    target = project / relative
    shutil.copytree(source_root, target)
    monkeypatch.setattr(writer, "ROOT", project)
    return {"schema": writer.SCHEMA, "source": {
        "root": relative, "stage": cell["stage"], "cell_id": cell["cell_id"],
        "memory_file": cell["memory_file"], "sha256": card.content_sha256,
        "request_sha256": request_sha}, "production_allowlist": ["package/core.py"],
        "purpose": "Independent source representations; format checks only."}


@pytest.mark.parametrize("change", [
    {"target": {"task_id": "future"}}, {"writer_profile_id": "codex-pinned-ultra"},
    {"variants": []}, {"variants": ["summary"] * 2}, {"variants": ["gold"]},
    {"variants": ["summary", "contrast", "scoped", "summary"]},
    {"writer_seconds": 89}, {"writer_seconds": 301}, {"writer_seconds": True},
    {"evaluation_seconds": 301}, {"proxy_token_budget": 127}, {"proxy_token_budget": 1025},
    {"idle_seconds": 180}, {"production_allowlist": ["tests/test_core.py"]},
    {"public_tools": {"trace_index_sha256": "a" * 64}},
])
def test_unbounded_or_target_aware_configs_fail_before_runtime(config, change, monkeypatch, tmp_path):
    config.update(change)
    monkeypatch.setattr(writer, "Study", lambda *a, **k: pytest.fail("runtime admitted"))
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        writer.run_writer(path, "artifacts/rsi-memory-v1/writers/invalid")
    assert not (writer.ROOT / "artifacts/rsi-memory-v1/writers/invalid").exists()


def test_source_original_card_and_success_are_required_before_runtime(config, monkeypatch, tmp_path):
    monkeypatch.setattr(writer, "Study", lambda *a, **k: pytest.fail("runtime admitted"))
    normalized = writer.validate_config(config)
    card, cell, evidence, raw = writer.verified_source(normalized)
    assert evidence["attempts"][-1]["target_passed"] is True
    assert "CARD_PROSE_MUST_NOT_BE_EXPORTED" not in raw.decode()
    assert "FUTURE_TASK_MUST_NOT_BE_EXPORTED" not in raw.decode()
    assert raw == source_evidence_bytes(card, evidence)
    path = tmp_path / "config.json"
    config["source"]["sha256"] = "f" * 64
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="commitment differs"):
        writer.run_writer(path, "artifacts/rsi-memory-v1/writers/wrong-card")
    config["source"]["sha256"] = card.content_sha256
    cell["target_pass"] = False
    (writer.ROOT / config["source"]["root"] / "cells.json").write_text(json.dumps([cell]))
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="safely"):
        writer.run_writer(path, "artifacts/rsi-memory-v1/writers/failed-source")


def test_evidence_file_is_rederived_and_exactly_pinned(config):
    normalized = writer.validate_config(config)
    _, _, _, raw = writer.verified_source(normalized)
    relative = "artifacts/rsi-memory-v1/evidence/source-history.json"
    path = writer.ROOT / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    config["evidence_file"] = {"path": relative, "sha256": hashlib.sha256(raw).hexdigest()}
    assert writer.verified_source(writer.validate_config(config))[-1] == raw
    # A self-consistent arbitrary input is still rejected after rederivation.
    changed = raw.replace(b"Public source issue", b"Invented source issue")
    path.write_bytes(changed)
    config["evidence_file"]["sha256"] = hashlib.sha256(changed).hexdigest()
    with pytest.raises(ValueError, match="independently verified"):
        writer.verified_source(writer.validate_config(config))


def test_public_tools_uses_verifier_with_exact_trace_pin(config, monkeypatch):
    from tools.rsi_memory_study import source_tools_evidence
    base = writer.verified_source(writer.validate_config(config))[2]
    calls = []

    def verify(root, cell, **kwargs):
        calls.append((root, cell, kwargs))
        return {**base, "public_tool_observations": {"fixture": "bounded verified observations"}}

    monkeypatch.setattr(source_tools_evidence, "build_source_evidence_with_tools", verify)
    config["public_tools"] = {"trace_index_sha256": "b" * 64,
                              "allow_legacy_task_bound_trace": True}
    result = writer.verified_source(writer.validate_config(config))
    assert "public_tool_observations" in result[2]
    assert calls[0][2] == {"production_allowlist": ("package/core.py",),
        "expected_request_sha256": config["source"]["request_sha256"],
        "expected_trace_index_sha256": "b" * 64, "allow_legacy_task_bound_trace": True}


def _fake_runtime(monkeypatch, tmp_path, normalized, source_raw, *, on_execute=None):
    calls = []
    original = _base(tmp_path, normalized["writer_profile_id"])

    class Backend:
        def execute(self, *, task, work_root, delivery, **kwargs):
            calls.append((task, self.plan, self.scenario_store, kwargs))
            if on_execute is not None:
                on_execute(work_root)
            work_root.mkdir(parents=True)
            snapshot = work_root / "frozen"
            snapshot.mkdir()
            (snapshot / "source_evidence.json").write_bytes(source_raw)
            (snapshot / "memory.txt").write_text("Observed correction for " + task.coding_task_id)
            delivery.bind_secret_filter(lambda raw: None)
            delivery.observe(_position(snapshot, session_id=task.coding_task_id))
            (work_root / "telemetry.json").write_text(json.dumps({"phases": [
                {"stage": "diagnostic", "result": "CandidateCompleted", "elapsed_seconds": 2.0,
                 "gateway_runtime": {"status": "observed", "resolved_model_id": "observed-model",
                    "requested_model_id": "observed-model", "parameters": {"reasoning_effort": "high"},
                    "inference_request_count": 2, "inference_parameter_capture_complete": True,
                    "model_request_count": 2, "input_tokens": 200, "output_tokens": 40}}
            ]}))
            return ProbeExecution("completed", True, True, diagnostics={"cleanup_proven": True})

    class FakeStudy:
        def __init__(self, output, **kwargs):
            assert kwargs["success_capture"] is False
            input_seal = json.loads((output / "input-seal.json").read_bytes())
            assert all(hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
                       for name, digest in input_seal["files"].items())
            self.plan = ProbePlan("writer-unit", (
                ProbeEpisode("f", ProbeTask("s", "source"), ProbeTask("s", "target")),
            ), arms=("none", "matched"), agent_id=kwargs["agent_id"],
                reader_effort=kwargs["reader_effort"], source_max_attempts=1,
                source_timeout_seconds=kwargs["source_seconds"],
                reader_timeout_seconds=kwargs["reader_seconds"],
                evaluation_timeout_seconds=kwargs["evaluation_seconds"])
            self.backend = Backend()
            self.backend.profile = kwargs["profile_transform"](original)
            self.backend.plan = self.plan
            self.backend.spec = SimpleNamespace(
                declaration=SimpleNamespace(configuration_sha256="d" * 64),
                evaluator=SimpleNamespace(catalog=SimpleNamespace(content_sha256="e" * 64)))
            self.image_id = "sha256:" + "f" * 64
            self.encode = lambda text: text.split()
            (output / "solver-image.lock.json").write_text('{"fixture":true}')

    monkeypatch.setattr(writer, "Study", FakeStudy)
    monkeypatch.setattr(writer, "_tokenizer_lock", lambda: {"fixture": "verified unit proxy"})
    return calls


@pytest.mark.parametrize("profile_id,neutral", [
    ("codex-pinned-medium", "medium"), ("claude-sonnet5-max", "high"),
])
def test_writer_is_sealed_and_fresh_with_correct_neutral_effort_and_caps(
    config, monkeypatch, tmp_path, profile_id, neutral,
):
    config.update(writer_profile_id=profile_id, variants=["summary", "contrast"],
                  writer_seconds=240, evaluation_seconds=90, proxy_token_budget=768)
    normalized = writer.validate_config(config)
    _, _, _, source_raw = writer.verified_source(normalized)
    calls = _fake_runtime(monkeypatch, tmp_path, normalized, source_raw)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    relative = "artifacts/rsi-memory-v1/writers/two-independent"
    terminal = writer.run_writer(path, relative)
    output = writer.ROOT / relative
    assert terminal["status"] == "finished", terminal
    assert terminal["all_outputs_format_valid"] is True
    assert len(calls) == 2
    assert all(plan.writer_effort == plan.reader_effort == neutral for _, plan, _, _ in calls)
    assert all(plan.capture_timeout_seconds == plan.reader_timeout_seconds == 240
               and plan.evaluation_timeout_seconds == 90 for _, plan, _, _ in calls)
    assert all(kwargs["source"] is False and kwargs["memory"] is None
               and kwargs["memory_text"] is None for _, _, _, kwargs in calls)
    assert all(Path(store).is_relative_to(output / "writers/scenarios") for _, _, store, _ in calls)
    seal = json.loads((output / "request-seal.json").read_bytes())
    assert all(hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
               for name, digest in seal["files"].items())
    assert seal["source_evidence_sha256"] == hashlib.sha256(source_raw).hexdigest()
    budget = json.loads((output / "budget-evidence.json").read_bytes())
    assert budget["plan"]["total_wall_seconds"] >= 2 * (240 + 90 + 240)
    assert budget["plan"]["writer_effort"] == neutral
    model = json.loads((output / "model-profile.json").read_bytes())
    assert model["role"] == "writer" and model["wire_observation_status"] == "not_observed"
    # The report retains wire identity; declared profile is not substituted.
    assert all(row["actual_model"] == "observed-model" and row["actual_effort"] == "high"
               for row in terminal["writer_runs"])
    assert terminal["coding_metrics"] is False and terminal["target_memory_admission"] == "not_performed"
    with pytest.raises(ValueError, match="output exists"):
        writer.run_writer(path, relative)


def test_sealed_input_drift_stops_before_second_writer(config, monkeypatch, tmp_path):
    config["variants"] = ["summary", "scoped"]
    normalized = writer.validate_config(config)
    source_raw = writer.verified_source(normalized)[-1]

    def change_seal(work_root):
        output = work_root.parents[2]
        (output / "source-evidence.json").write_text("changed after sealing")

    calls = _fake_runtime(monkeypatch, tmp_path, normalized, source_raw, on_execute=change_seal)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    terminal = writer.run_writer(path, "artifacts/rsi-memory-v1/writers/drift")
    assert terminal["status"] == "stopped" and terminal["exception_type"] == "ValueError"
    assert len(calls) == 1
    assert [row["status"] for row in terminal["writer_runs"]] == ["completed", "not_started"]


def test_missing_wire_is_unknown_for_every_assignment(tmp_path):
    path = tmp_path / "writers/work/summary/telemetry.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"provenance": {"resolved_model_id": "requested-only"},
                               "phases": [{"stage": "diagnostic", "gateway_runtime": None}]}))
    rows = writer.observed_writer_runs(tmp_path, ["summary", "contrast"])
    assert len(rows) == 2
    assert all(row["actual_model"] is None and row["actual_effort"] is None
               and row["wire_observation_status"] == "unknown" for row in rows)


@pytest.mark.parametrize("budget", [128, 217, 640, 1024])
def test_proxy_budget_allows_small_independent_summaries(config, budget):
    config["proxy_token_budget"] = budget
    assert writer.validate_config(config)["proxy_token_budget"] == budget


def test_truncated_telemetry_does_not_mask_original_failure(config, monkeypatch, tmp_path):
    config["variants"] = ["summary"]
    normalized = writer.validate_config(config)
    _fake_runtime(monkeypatch, tmp_path, normalized, writer.verified_source(normalized)[-1])

    def fail(backend, card, output, **kwargs):
        path = output / "work/summary/telemetry.json"
        path.parent.mkdir(parents=True)
        path.write_text("{")
        (output / "writer-report.json").write_text("{")
        raise RuntimeError("provider payload must not persist")

    monkeypatch.setattr(writer, "run_writer_variants", fail)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    relative = "artifacts/rsi-memory-v1/writers/truncated"
    result = writer.run_writer(path, relative)
    assert result["status"] == "stopped" and result["exception_type"] == "RuntimeError"
    row, = result["writer_runs"]
    assert row["artifact_read_failed"] is True and row["wire_observation_status"] == "unknown"
    assert row["actual_model"] is None and row["actual_effort"] is None
    saved = json.loads((writer.ROOT / relative / "terminal.json").read_bytes())
    assert saved == result
    assert "provider payload" not in json.dumps(result)
