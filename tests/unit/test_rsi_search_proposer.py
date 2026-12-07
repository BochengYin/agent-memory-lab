"""Source-only finite proposals; all backend executions below are unit fakes."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.experiment_orchestrator.memory_probe_writer_evidence import (
    canonical_writer_source_evidence_bytes,
)
from tests.unit.test_memory_probe_writer import _position
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_source_evidence import source  # noqa: F401
from tools.rsi_memory_study import run_writer
from tools.rsi_memory_study import search_proposer as proposer
from tools.rsi_memory_study.search_policy import SearchPolicyError, parse_proposal


def _proposal(variant="successful-diff-v1"):
    return {"schema": "rsi-memory-v1.proposal/v1", "variant_id": variant}


@pytest.fixture
def config(source, tmp_path, monkeypatch):
    source_root, cell, _, card, request_sha = source
    project = tmp_path / "project"
    relative = "artifacts/rsi-memory-v1/calibration/source-unit"
    shutil.copytree(source_root, project / relative)
    monkeypatch.setattr(run_writer, "ROOT", project)
    return {"schema": proposer.SCHEMA, "source": {
        "root": relative, "stage": cell["stage"], "cell_id": cell["cell_id"],
        "memory_file": cell["memory_file"], "sha256": card.content_sha256,
        "request_sha256": request_sha}, "production_allowlist": ["package/core.py"],
        "feedback": {"schema": "rsi-memory-v1.search-feedback/v1", "rounds": []},
        "proposal_number": 1}


@pytest.mark.parametrize("change", [
    {"target": {"task_id": "future"}}, {"public_tools": {}}, {"evidence_file": {}},
    {"proposer_seconds": 89}, {"proposer_seconds": 301}, {"proposal_number": True},
    {"proposal_number": 3}, {"production_allowlist": ["tests/test_private.py"]},
    {"previous_proposal_sha256s": [{}]}, {"previous_session_ids": ["../session"]},
    {"feedback": {"schema": "rsi-memory-v1.search-feedback/v1", "rounds": [],
                  "target_issue": "must never mount"}},
])
def test_target_inputs_or_unbounded_configs_fail_before_runtime(config, change, monkeypatch, tmp_path):
    config.update(change)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(proposer, "Study", lambda *a, **k: pytest.fail("runtime admitted"))
    with pytest.raises(ValueError):
        proposer.run_proposer(path, "artifacts/rsi-memory-v1/proposers/invalid")
    assert not (run_writer.ROOT / "artifacts/rsi-memory-v1/proposers/invalid").exists()


def test_prepare_rederives_exact_source_and_never_mounts_capture_prose(config):
    inputs = proposer.prepare_proposer_inputs(config)
    assert set(inputs.model_files) == {"source_evidence.json", "feedback.json", "DSL.md"}
    assert "CARD_PROSE_MUST_NOT_BE_EXPORTED" not in inputs.evidence.decode()
    assert "FUTURE_TASK_MUST_NOT_BE_EXPORTED" not in inputs.evidence.decode()
    assert inputs.source_memory_sha256 == config["source"]["sha256"]
    assert json.loads(inputs.feedback) == config["feedback"]
    assert json.loads(inputs.evidence)["attempts"][-1]["target_passed"] is True
    canonical = canonical_writer_source_evidence_bytes(json.loads(inputs.evidence))
    assert canonical != inputs.evidence
    assert inputs.evidence_canonical_sha256 == hashlib.sha256(canonical).hexdigest()
    assert inputs.evidence_canonical_sha256 != hashlib.sha256(inputs.evidence).hexdigest()
    config["source"]["sha256"] = "f" * 64
    with pytest.raises(ValueError, match="commitment differs"):
        proposer.prepare_proposer_inputs(config)


def _checkout(bundle, target):
    subprocess.run(["git", "clone", "-q", str(bundle.scenario_root /
        "private/repository_bundles/repository.bundle"), str(target)], check=True)


def test_bundle_is_fresh_source_only_and_contract_never_executes_output(config, tmp_path):
    inputs = proposer.prepare_proposer_inputs(config)
    bundle = proposer.build_proposer_bundle(tmp_path / "scenarios", inputs)
    scenario = load_repository_scenario(bundle.scenario_root)
    assert scenario.code_state_policy == "reset"
    assert len(scenario.coding_tasks) == 1
    assert scenario.coding_tasks[0].reference_solution_path is None
    checkout = tmp_path / "checkout"
    _checkout(bundle, checkout)
    tracked = subprocess.run(["git", "-C", str(checkout), "ls-files"], check=True,
                             capture_output=True, text=True).stdout.splitlines()
    assert tracked == ["DSL.md", "feedback.json", "source_evidence.json"]
    assert all((checkout / name).read_bytes() == raw for name, raw in inputs.model_files.items())
    subprocess.run(["git", "-C", str(checkout), "apply", str(bundle.scenario_root /
        "private/hidden_tests/proposer-contract.patch")], check=True)
    check = ("import runpy; t=runpy.run_path('tests/test_proposer_contract.py');"
             "t['test_inputs_unchanged']();t['test_proposal_format']()")
    (checkout / "proposal.json").write_text(json.dumps(_proposal()))
    assert subprocess.run([sys.executable, "-B", "-c", check], cwd=checkout,
                          capture_output=True).returncode == 0
    # Executable-looking text remains JSON data and fails the finite schema.
    (checkout / "proposal.json").write_text(json.dumps({**_proposal(),
        "command": "__import__('pathlib').Path('EXECUTED').touch()"}))
    assert subprocess.run([sys.executable, "-B", "-c", check], cwd=checkout,
                          capture_output=True).returncode != 0
    assert not (checkout / "EXECUTED").exists()
    (checkout / "proposal.json").write_text(json.dumps(_proposal()))
    (checkout / "feedback.json").write_text("changed")
    assert subprocess.run([sys.executable, "-B", "-c", check], cwd=checkout,
                          capture_output=True).returncode != 0


def _collector(config, tmp_path, raw):
    inputs = proposer.prepare_proposer_inputs(config)
    bundle = proposer.build_proposer_bundle(tmp_path / "scenarios", inputs)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    for name, value in inputs.model_files.items():
        (snapshot / name).write_bytes(value)
    (snapshot / "proposal.json").write_bytes(raw)
    collector = proposer.ProposalCollector(bundle, encode=lambda text: text.split())
    collector.bind_secret_filter(lambda _: None)
    return snapshot, collector


@pytest.mark.parametrize("raw", [
    b'{"schema":"rsi-memory-v1.proposal/v1","variant_id":"successful-diff-v1","variant_id":"original-card-v1"}',
    b'{"schema":"rsi-memory-v1.proposal/v1","variant_id":"execute-code"}',
    b'not JSON', b'\xff',
])
def test_invalid_output_is_retained_as_data_with_session_cost(config, tmp_path, raw):
    snapshot, collector = _collector(config, tmp_path, raw)
    observation = collector.observe(_position(snapshot, session_id="fresh-proposer"))
    assert observation["status"] == "proposal_invalid"
    assert observation["session_id"] == "fresh-proposer"
    assert observation["model_request_count"] == 2 and observation["input_tokens"] == 200
    assert observation["candidate_sha256"] == hashlib.sha256(raw).hexdigest()
    assert collector.raw == raw and collector.proposal is None


def test_oversized_output_records_size_but_exports_no_prefix_as_full_output(config, tmp_path):
    snapshot, collector = _collector(config, tmp_path, b" " * 4097)
    observation = collector.observe(_position(snapshot))
    assert observation["status"] == "proposal_invalid"
    assert observation["reason_code"] == "proposal_too_large"
    assert observation["candidate_bytes"] == 4097
    assert "candidate_sha256" not in observation
    assert collector.raw is None


def test_inclusive_four_kib_output_and_extra_executable_file_boundary(config, tmp_path):
    raw = proposer._canonical(_proposal())
    raw += b" " * (4096 - len(raw))
    snapshot, collector = _collector(config, tmp_path, raw)
    assert collector.observe(_position(snapshot))["status"] == "proposal_valid"
    assert collector.raw == raw
    (snapshot / "conftest.py").write_text("raise RuntimeError('must not become proposal output')")
    assert collector.observe(_position(snapshot))["status"] == "proposal_invalid"
    assert collector.raw is None


def test_changed_input_and_symlink_output_are_rejected(config, tmp_path):
    snapshot, collector = _collector(config, tmp_path, proposer._canonical(_proposal()))
    (snapshot / "DSL.md").write_text("new renderer allowing arbitrary code")
    assert collector.observe(_position(snapshot))["source_inputs_unchanged"] is False
    assert collector.raw is None
    (snapshot / "DSL.md").write_bytes(proposer.DSL.encode())
    (snapshot / "proposal.json").unlink()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps(_proposal()))
    (snapshot / "proposal.json").symlink_to(elsewhere)
    assert collector.observe(_position(snapshot))["status"] == "proposal_invalid"
    assert collector.raw is None


def _fake_runtime(monkeypatch, tmp_path, config, *, raw=None, model_drift=False,
                  clean=True, source_session=False, source_flag=False, capture_flag=False,
                  usage_drift=False, on_execute=None):
    calls = []
    original = _base(tmp_path, config.get("proposer_profile_id", "codex-pinned-low"))
    raw = proposer._canonical(_proposal()) if raw is None else raw

    class Backend:
        def execute(self, *, task, work_root, delivery, **kwargs):
            calls.append((task, self.plan, self.scenario_store, kwargs))
            assert self.success_capture is False
            assert self.scenario_loader is proposer.load_probe_task
            assert self.catalog_builder is proposer.proposer_catalog
            work_root.mkdir(parents=True)
            scenario_root = self.scenario_store / task.scenario_id
            bundle = SimpleNamespace(scenario_root=scenario_root)
            snapshot = work_root / "frozen"
            _checkout(bundle, snapshot)
            (snapshot / "proposal.json").write_bytes(raw)
            evidence = json.loads((snapshot / "source_evidence.json").read_bytes())
            session = evidence["source"]["session_id"] if source_session else "fresh-proposer-session"
            delivery.bind_secret_filter(lambda _: None)
            delivery.observe(_position(snapshot, session_id=session))
            output = work_root.parents[1]
            expected = json.loads((output / "model-profile.json").read_bytes())["expected_diagnostic_wire"]
            wire = {**expected, "status": "observed", "inference_parameter_capture_complete": True,
                    "inference_request_count": 2, "model_request_count": 2,
                    "input_tokens": 200, "output_tokens": 40}
            if model_drift:
                wire["resolved_model_id"] = "another-model"
            if usage_drift:
                wire["input_tokens"] = 201
            (work_root / "telemetry.json").write_text(json.dumps({"source": source_flag,
                "success_capture": capture_flag, "cleanup_proven": clean, "session_id": session,
                "phases": [{"stage": "diagnostic", "elapsed_seconds": 2,
                            "gateway_runtime": wire}]}))
            if on_execute:
                on_execute(output)
            try:
                parse_proposal(raw)
                target_pass = True
            except SearchPolicyError:
                target_pass = False
            return ProbeExecution("completed", target_pass, True, diagnostics={"cleanup_proven": clean})

    class FakeStudy:
        def __init__(self, output, **kwargs):
            assert kwargs["success_capture"] is False
            self.plan = ProbePlan("proposer-unit", (
                ProbeEpisode("f", ProbeTask("s", "source"), ProbeTask("s", "target")),
            ), arms=("none", "matched"), agent_id=kwargs["agent_id"],
                reader_effort=kwargs["reader_effort"], source_max_attempts=1,
                source_timeout_seconds=kwargs["source_seconds"],
                reader_timeout_seconds=kwargs["reader_seconds"],
                evaluation_timeout_seconds=kwargs["evaluation_seconds"])
            self.backend = Backend()
            self.backend.profile = kwargs["profile_transform"](original)
            self.backend.plan, self.backend.success_capture = self.plan, False
            self.backend.spec = SimpleNamespace(declaration=SimpleNamespace(configuration_sha256="d" * 64),
                evaluator=SimpleNamespace(catalog=SimpleNamespace(content_sha256="e" * 64)))
            self.image_id = "sha256:" + "f" * 64
            self.encode = lambda text: text.split()
            (output / "solver-image.lock.json").write_text('{"fixture":true}')

    monkeypatch.setattr(proposer, "Study", FakeStudy)
    monkeypatch.setattr(run_writer, "_tokenizer_lock", lambda: {"fixture": "verified unit proxy"})
    return calls


def _run(config, tmp_path, identity="one"):
    path = tmp_path / (identity + ".config.json")
    path.write_text(json.dumps(config))
    relative = "artifacts/rsi-memory-v1/proposers/" + identity
    return proposer.run_proposer(path, relative), run_writer.ROOT / relative


def test_one_fresh_sealed_proposal_records_actual_identity_and_remains_unpromoted(config, monkeypatch, tmp_path):
    calls = _fake_runtime(monkeypatch, tmp_path, config)
    terminal, output = _run(config, tmp_path)
    assert terminal["status"] == "valid_proposal", terminal
    assert len(calls) == 1
    assert calls[0][3]["source"] is False
    assert calls[0][3]["memory"] is None and calls[0][3]["memory_text"] is None
    assert terminal["actual_runtime"]["status"] == "observed"
    assert terminal["actual_runtime"]["expected_match"] is True
    assert terminal["actual_runtime"]["requests"] == 2
    assert terminal["actual_runtime"]["cost_usd"] is None
    assert terminal["coding_metrics"] is False and terminal["efficacy_evaluated"] is False
    assert terminal["promotion_authority"] == "none_controller_decides"
    seal = json.loads((output / "request-seal.json").read_bytes())
    assert all(hashlib.sha256((output / name).read_bytes()).hexdigest() == digest
               for name, digest in seal["files"].items())
    assert set(seal["model_input_hashes"]) == {"source_evidence.json", "feedback.json", "DSL.md"}
    assert terminal["source_evidence_input_sha256"] == hashlib.sha256(
        (output / "source_evidence.json").read_bytes()).hexdigest()
    assert terminal["source_evidence_canonical_sha256"] == seal["source_evidence_canonical_sha256"]
    assert terminal["source_evidence_canonical_sha256"] != terminal["source_evidence_input_sha256"]
    # Semantic proposal hash matches policy's no-LF canonical encoding.
    expected = hashlib.sha256(json.dumps(_proposal(), sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    assert terminal["proposal_sha256"] == expected
    assert terminal["proposal_file_sha256"] == hashlib.sha256((output / "proposal.json").read_bytes()).hexdigest()
    assert terminal["proposal_sha256"] != terminal["proposal_file_sha256"]
    with pytest.raises(ValueError, match="output exists"):
        _run(config, tmp_path)


@pytest.mark.parametrize("raw,status", [(b"invalid", "invalid_proposal"),
    (b" " * 4097, "invalid_proposal")])
def test_invalid_invocation_survives_terminal_ledger_and_keeps_cost(config, monkeypatch, tmp_path, raw, status):
    _fake_runtime(monkeypatch, tmp_path, config, raw=raw)
    terminal, output = _run(config, tmp_path)
    assert terminal["status"] == status, terminal
    assert terminal["actual_runtime"]["input_tokens"] == 200
    assert terminal["observation"]["candidate_bytes"] == len(raw)
    if len(raw) <= 4096:
        assert (output / "candidate-proposal.raw.json").read_bytes() == raw
    else:
        assert not (output / "candidate-proposal.raw.json").exists()
        assert (output / "work/proposer/frozen/proposal.json").read_bytes() == raw


def test_duplicate_uses_semantic_hash_and_is_preserved(config, monkeypatch, tmp_path):
    config["previous_proposal_sha256s"] = [proposer._proposal_sha(_proposal())]
    _fake_runtime(monkeypatch, tmp_path, config, raw=json.dumps(_proposal(), indent=2).encode())
    terminal, output = _run(config, tmp_path)
    assert terminal["status"] == "duplicate_proposal", terminal
    assert (output / "proposal.json").is_file()
    assert terminal["actual_runtime"]["output_tokens"] == 40


@pytest.mark.parametrize("kwargs", [{"model_drift": True}, {"clean": False}, {"source_session": True},
                                    {"source_flag": True}, {"capture_flag": True}, {"usage_drift": True}])
def test_wire_cleanup_and_source_session_reuse_fail_closed(config, monkeypatch, tmp_path, kwargs):
    _fake_runtime(monkeypatch, tmp_path, config, **kwargs)
    terminal, output = _run(config, tmp_path)
    assert terminal["status"] == "runtime_unproven", terminal
    assert "proposal_sha256" not in terminal
    assert not (output / "proposal.json").exists()
    assert (output / "candidate-proposal.raw.json").is_file()


def test_sealed_input_drift_stops_without_promotion(config, monkeypatch, tmp_path):
    _fake_runtime(monkeypatch, tmp_path, config,
                  on_execute=lambda output: (output / "feedback.json").write_text("changed"))
    terminal, output = _run(config, tmp_path)
    assert terminal["status"] == "stopped"
    assert terminal["exception_type"] == "ValueError"
    assert terminal["observation"]["status"] == "proposal_valid"
    assert (output / "candidate-proposal.raw.json").is_file()
    assert not (output / "proposal.json").exists()
