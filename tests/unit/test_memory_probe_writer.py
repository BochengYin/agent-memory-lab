import hashlib
import json
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeEpisode, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import (
    MAX_SOURCE_EVIDENCE_BYTES, WRITER_VARIANTS, WriterOutputCollector, build_writer_bundle, run_writer_variants,
    source_evidence_bytes, writer_prompt,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from tests.unit.test_memory_probe_memory import _card


def _position(snapshot, *, session_id="fresh-writer-session"):
    return SimpleNamespace(_candidate_snapshots={"candidate-1": snapshot},
        session_id=session_id,
        _last_phase_evidence=SimpleNamespace(authoritative_gateway_close=SimpleNamespace(
            model_request_count=2, input_tokens=200, output_tokens=40)))


def _collector_fixture(tmp_path, **card_changes):
    card = _card(**card_changes)
    bundle = build_writer_bundle(tmp_path / "scenarios", card)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "source_evidence.json").write_bytes(source_evidence_bytes(card))
    (snapshot / "memory.txt").write_text("Observed correction and a bounded explanation.\n")
    collector = WriterOutputCollector(bundle, "summary", encode=lambda text: text.split())
    return bundle, snapshot, collector


def test_bundle_has_one_source_only_revision_and_independent_task_prompts(tmp_path):
    card = _card()
    bundle = build_writer_bundle(tmp_path, card)
    scenario = load_repository_scenario(bundle.scenario_root)
    assert [task.coding_task_id for task in scenario.coding_tasks] == ["writer-" + value for value in WRITER_VARIANTS]
    assert len({task.repository_source.revision for task in scenario.coding_tasks}) == 1
    assert all(task.reference_solution_path is None for task in scenario.coding_tasks)
    for task in scenario.coding_tasks:
        projected = load_probe_task(bundle.scenario_root, task.coding_task_id)
        assert len(projected.coding_tasks) == 1
        assert len(projected.guards_for_task(1)) == 1
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(bundle.scenario_root / "private/repository_bundles/repository.bundle"), str(checkout)], check=True)
    tracked = subprocess.run(["git", "-C", str(checkout), "ls-files"], capture_output=True, text=True, check=True).stdout.splitlines()
    assert tracked == ["source_evidence.json"]
    assert (checkout / "source_evidence.json").read_bytes() == source_evidence_bytes(card)
    assert not (checkout / "memory.txt").exists()


def test_source_record_is_identical_across_variants_and_contains_no_target_answers(tmp_path):
    bundle = build_writer_bundle(tmp_path, _card())
    manifest = json.loads((bundle.scenario_root / "writer-input-manifest.json").read_text())
    assert manifest["evidence_sha256"] == bundle.source_evidence_sha256
    assert len(set(manifest["writer_prompt_sha256"].values())) == 3
    assert manifest["coding_metrics"] is False
    assert "raw trajectory unavailable" in manifest["record_scope"]
    for variant in WRITER_VARIANTS:
        assert "no later task or other writer outputs" in writer_prompt(variant)
        assert "Do not invent attempts" in writer_prompt(variant)
    assert "explicitly say so; do not invent one" in writer_prompt("contrast")


def test_verified_source_history_replaces_card_prose_and_is_shared_by_writers(tmp_path):
    card = _card(correction="Original prose must not become writer evidence.")
    evidence = {"schema_version": "memory-probe-source-experience/v1",
                "source_task_id": card.source_task_id, "source_memory_sha256": card.content_sha256,
                "evidence_kind": "verified_source_candidate_history_not_raw_trajectory",
                "public_issue": "Source issue", "attempts": [{"production_diff": "+ corrected source code"}]}
    bundle = build_writer_bundle(tmp_path / "bundle", card, source_evidence=evidence)
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(bundle.scenario_root / "private/repository_bundles/repository.bundle"), str(checkout)], check=True)
    content = (checkout / "source_evidence.json").read_bytes()
    assert json.loads(content) == evidence
    assert card.correction.encode() not in content
    assert bundle.source_evidence_sha256 == hashlib.sha256(content).hexdigest()
    manifest = json.loads((bundle.scenario_root / "writer-input-manifest.json").read_text())
    assert "verified source candidate history" in manifest["record_scope"]


def test_source_evidence_input_and_collector_share_inclusive_byte_limit(tmp_path):
    card = _card()
    evidence = {"schema_version": "memory-probe-source-experience/v1",
                "source_task_id": card.source_task_id, "source_memory_sha256": card.content_sha256,
                "evidence_kind": "verified_source_candidate_history_not_raw_trajectory",
                "public_issue": ""}
    evidence["public_issue"] = "a" * (MAX_SOURCE_EVIDENCE_BYTES - len(source_evidence_bytes(card, evidence)))
    content = source_evidence_bytes(card, evidence)
    assert len(content) == MAX_SOURCE_EVIDENCE_BYTES
    bundle = build_writer_bundle(tmp_path / "bundle", card, source_evidence=evidence)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "source_evidence.json").write_bytes(content)
    (snapshot / "memory.txt").write_text("A bounded source observation.\n")
    collector = WriterOutputCollector(bundle, "summary", encode=lambda text: text.split())
    collector.bind_secret_filter(lambda _: None)
    assert collector.observe(_position(snapshot))["status"] == "writer_output_valid"

    evidence["public_issue"] += "a"
    with pytest.raises(ValueError, match="bounded input budget"):
        source_evidence_bytes(card, evidence)
    oversized = content + b" "
    (snapshot / "source_evidence.json").write_bytes(oversized)
    # Bind the oversized hash so rejection proves the byte limit, not a hash mismatch.
    collector.bundle = replace(bundle, source_evidence_sha256=hashlib.sha256(oversized).hexdigest())
    assert collector.observe(_position(snapshot))["status"] == "writer_output_invalid"
    assert collector.body is None


@pytest.mark.parametrize("field,value", [("source_task_id", "another-source"),
                                          ("source_memory_sha256", "f" * 64),
                                          ("evidence_kind", "unverified")])
def test_verified_source_history_rejects_wrong_source_binding(field, value):
    card = _card()
    evidence = {"schema_version": "memory-probe-source-experience/v1",
                "source_task_id": card.source_task_id, "source_memory_sha256": card.content_sha256,
                "evidence_kind": "verified_source_candidate_history_not_raw_trajectory"}
    evidence[field] = value
    with pytest.raises(ValueError, match="exact validated source"):
        source_evidence_bytes(card, evidence)


def test_writer_validation_patch_checks_only_format_and_frozen_input(tmp_path):
    bundle = build_writer_bundle(tmp_path / "bundle", _card())
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(bundle.scenario_root / "private/repository_bundles/repository.bundle"), str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "apply", str(bundle.scenario_root / "private/hidden_tests/writer-contract.patch")], check=True)
    script = "import runpy; tests=runpy.run_path('tests/test_writer_contract.py');tests['test_writer_input_unchanged']();tests['test_writer_output_format']()"
    missing = subprocess.run([sys.executable, "-B", "-c", script], cwd=checkout, capture_output=True)
    assert missing.returncode != 0
    (checkout / "memory.txt").write_text("A valid short representation.\n")
    valid = subprocess.run([sys.executable, "-B", "-c", script], cwd=checkout, capture_output=True)
    assert valid.returncode == 0
    (checkout / "source_evidence.json").write_text("changed")
    changed = subprocess.run([sys.executable, "-B", "-c", script], cwd=checkout, capture_output=True)
    assert changed.returncode != 0


def test_successful_collection_records_cost_and_hash_without_body_in_telemetry(tmp_path):
    bundle, snapshot, collector = _collector_fixture(tmp_path)
    inspected = []
    collector.bind_secret_filter(inspected.append)
    observed = collector.observe(_position(snapshot))
    assert observed["status"] == "writer_output_valid"
    assert observed["input_tokens"] == 200 and observed["output_tokens"] == 40
    assert observed["model_request_count"] == 2
    assert observed["source_evidence_sha256"] == bundle.source_evidence_sha256
    assert observed["source_evidence_unchanged"] is True
    assert observed["semantic_faithfulness"] == "not_automatically_certified"
    assert collector.body == inspected[0].decode()
    assert collector.body not in json.dumps(observed)


def test_collection_refuses_without_active_run_secret_filter(tmp_path):
    _, snapshot, collector = _collector_fixture(tmp_path)
    observed = collector.observe(_position(snapshot))
    assert observed["status"] == "writer_output_invalid"
    assert collector.body is None


def test_registered_secret_output_is_rejected_without_exposing_exception_message(tmp_path):
    _, snapshot, collector = _collector_fixture(tmp_path)
    def reject(_):
        raise ValueError("sensitive-output-must-not-persist")
    collector.bind_secret_filter(reject)
    observed = collector.observe(_position(snapshot))
    assert collector.body is None
    assert "sensitive" not in json.dumps(observed)


@pytest.mark.parametrize("change", ["source", "empty", "oversized", "symlink", "control", "bad_utf8"])
def test_collection_rejects_changed_input_and_invalid_outputs(tmp_path, change):
    _, snapshot, collector = _collector_fixture(tmp_path)
    collector.bind_secret_filter(lambda _: None)
    path = snapshot / "memory.txt"
    if change == "source":
        (snapshot / "source_evidence.json").write_text("changed")
    elif change == "empty":
        path.write_text("\n")
    elif change == "oversized":
        path.write_text("a" * 5201)
    elif change == "symlink":
        path.unlink()
        path.symlink_to(snapshot / "source_evidence.json")
    elif change == "control":
        path.write_text("a\x00b")
    else:
        path.write_bytes(b"\xff")
    observed = collector.observe(_position(snapshot))
    assert observed["status"] == "writer_output_invalid"
    assert collector.body is None


def test_collection_rejects_token_budget_overflow_without_truncation(tmp_path):
    _, snapshot, collector = _collector_fixture(tmp_path)
    collector.bind_secret_filter(lambda _: None)
    (snapshot / "memory.txt").write_text("a " * 641)
    assert collector.observe(_position(snapshot))["status"] == "writer_output_invalid"
    assert collector.body is None


def test_bundle_cannot_overwrite_an_existing_experiment(tmp_path):
    build_writer_bundle(tmp_path, _card())
    with pytest.raises(FileExistsError):
        build_writer_bundle(tmp_path, _card())


def test_runner_isolates_sessions_and_counts_writer_costs_without_mutating_backend(tmp_path):
    card = _card()
    original_plan = ProbePlan("writer-unit", (
        ProbeEpisode("f", ProbeTask("s", "source"), ProbeTask("s", "target")),
    ), arms=("none", "matched"), reader_effort="medium", writer_effort="low")
    calls = []
    class FakeBackend:
        plan = original_plan
        scenario_store = "original-store"
        def execute(self, *, task, work_root, delivery, **kwargs):
            calls.append((task, self.plan.reader_effort, self.scenario_store))
            work_root.mkdir(parents=True)
            snapshot = work_root / "frozen"
            snapshot.mkdir()
            (snapshot / "source_evidence.json").write_bytes(source_evidence_bytes(card))
            (snapshot / "memory.txt").write_text("Output for " + task.coding_task_id)
            delivery.bind_secret_filter(lambda _: None)
            delivery.observe(_position(snapshot, session_id=task.coding_task_id))
            return ProbeExecution("completed", True, True, diagnostics={"cleanup_proven": True})
    backend = FakeBackend()
    report = run_writer_variants(backend, card, tmp_path / "writers", encode=lambda text: text.split())
    assert report["complete"] is True
    assert len(calls) == 3 and all(call[1] == "low" for call in calls)
    assert len({row["observation"]["session_id"] for row in report["variants"]}) == 3
    assert all(row["observation"]["input_tokens"] == 200 for row in report["variants"])
    assert backend.plan is original_plan and backend.scenario_store == "original-store"
    assert all((tmp_path / "writers" / row["output_file"]).is_file() for row in report["variants"])
    assert report["coding_metrics"] is False


def test_invalid_writer_variant_or_budget_fails_before_provider():
    with pytest.raises(ValueError):
        writer_prompt("gold")
    with pytest.raises(ValueError):
        writer_prompt("summary", token_ceiling=0)
