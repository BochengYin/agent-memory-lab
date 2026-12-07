"""Offline lineage fixtures: no provider, target repository or reference code."""

import copy
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.learning_production_application import load_frozen_learning_runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import (
    build_writer_bundle, source_evidence_bytes, writer_catalog, writer_prompt,
)
from tests.unit.test_rsi_source_evidence import source as verified_source
from tools.rsi_memory_study import writer_admission as admission
from tools.rsi_memory_study.source_evidence import admit_source_memory, build_source_evidence


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")


@pytest.fixture(scope="module")
def runtime():
    # Runtime metadata only; this does not create a session or an evaluator.
    return load_frozen_learning_runtime()


@pytest.fixture(scope="module")
def encode():
    tiktoken = pytest.importorskip("tiktoken")
    assert tiktoken.__version__ == "0.9.0"
    encoding = tiktoken.get_encoding("o200k_base")
    return lambda text: encoding.encode(text, disallowed_special=())


@pytest.fixture
def writer_fixture(verified_source, tmp_path, monkeypatch, runtime, encode):
    source, cell, _, card, request_hash = verified_source
    project = tmp_path / "project"
    source_relative = "artifacts/rsi-memory-v1/source/unit"
    source_root = project / source_relative
    shutil.copytree(source, source_root)
    monkeypatch.setattr(admission, "ROOT", project)
    monkeypatch.setattr(admission.run_writer, "ROOT", project)
    monkeypatch.setattr(admission, "load_frozen_learning_runtime", lambda: runtime)
    card, proof = admit_source_memory(source_root, cell["memory_file"], card.content_sha256,
        target_scenario_id=cell["scenario_id"], target_task_id="rel-222", arm="matched",
        declared_edges_path=source_root / "discovery.json")
    evidence = build_source_evidence(source_root, cell, production_allowlist=("package/core.py",))
    raw = source_evidence_bytes(card, evidence)
    root = project / "artifacts/rsi-memory-v1/writers/unit"
    config = admission.run_writer.validate_config({"schema": "rsi-memory-v1.writer-config/v1",
        "source": {"root": source_relative, "stage": cell["stage"], "cell_id": cell["cell_id"],
                   "memory_file": cell["memory_file"], "sha256": card.content_sha256,
                   "request_sha256": request_hash}, "production_allowlist": ["package/core.py"],
        "proxy_token_budget": 256, "purpose": "Unit source-only independent writer lineage."})
    bundle = build_writer_bundle(root / "writers/scenarios", card, token_ceiling=256, source_evidence=evidence)
    for name, value in [("config-input.json", config), ("request.json", config), ("source-cell.json", cell),
                        ("original-card.json", card.to_dict())]:
        _write(root / name, value)
    (root / "source-evidence.json").write_bytes(raw)
    helpers = {"run_writer.py", "profiles.py", "diagnostics.py", "source_evidence.py"}
    for name in helpers:
        (root / name).write_bytes(Path(admission.__file__).with_name(name).read_bytes())
    package = Path(admission.safe.__file__).resolve().parents[1]
    files = {name: _sha((package / name).read_bytes()) for name in admission._CRITICAL_RUNTIME}
    implementation = {"schema_version": "memory-probe-local-implementation-v1",
                      "source_archive": "implementation-source", "files": files}
    for prefix in [root, root / "writers"]:
        _write(prefix / "implementation.json", implementation)
        for name in files:
            path = prefix / "implementation-source" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((package / name).read_bytes())
    profile = {"schema": "rsi-memory-v1.model-effort-profile/v1", "role": "writer",
        "profile_id": "codex-pinned-low", "agent_id": "codex", "expected_provider_effort": "low",
        "inline_capture_requested": False, "plan_diagnostic_effort": "low",
        "profile_content_sha256": "c" * 64,
        "expected_diagnostic_wire": {"requested_model_id": "gpt-5.6-sol", "resolved_model_id": "gpt-5.6-sol",
                                     "parameters": {"reasoning_effort": "low"}}}
    _write(root / "model-profile.json", profile)
    base = runtime.execution_environment_runtime.construction_spec.evaluator.catalog
    selected_runtime = {"schema": "rsi-memory-v1.writer-selected-runtime/v1",
        "profile_content_sha256": "c" * 64, "image": "sha256:" + "f" * 64,
        "model_runtime": {"requested_model_id": "gpt-5.6-sol", "resolved_model_id": "gpt-5.6-sol",
                          "parameters": {"reasoning_effort": "high"}},
        "base_evaluator_catalog_sha256": base.content_sha256, "tokenizer": admission.TOKENIZER_ID}
    _write(root / "selected-runtime.json", selected_runtime)
    _write(root / "solver-image.lock.json", {"image_content_id": selected_runtime["image"]})
    policy = {"bounded_unit_policy": True}
    _write(root / "budget-evidence.json", {"schema": "rsi-memory-v1.writer-effective-policy/v1",
        "profile_content_sha256": "c" * 64, "proxy_token_budget": 256, "writer_max_attempts": 1,
        "source_max_attempts": 0, "diagnostic_no_progress_seconds": config["idle_seconds"],
        "evaluation_cap_seconds": 120, "plan": {"evaluation_timeout_seconds": 120,
            "writer_effort": "low", "capture_timeout_seconds": 180, "reader_timeout_seconds": 180},
        "attempt_policy": policy, "attempt_policy_sha256": _sha(admission.safe._canonical(policy))})
    input_names = {"config-input.json", "request.json", "source-cell.json", "original-card.json",
                   "source-evidence.json", "implementation.json", *helpers}
    first = {"schema": "rsi-memory-v1.writer-input-seal/v1",
        "request_sha256": _sha(admission.safe._canonical(config)), "source_memory_sha256": card.content_sha256,
        "source_evidence_sha256": _sha(raw), "files": {n: _sha((root / n).read_bytes()) for n in input_names}}
    _write(root / "input-seal.json", first)
    names = input_names | {"model-profile.json", "budget-evidence.json", "selected-runtime.json",
                           "solver-image.lock.json", "input-seal.json"}
    seal = {"schema": "rsi-memory-v1.writer-seal/v1", "source_only": True, "coding_metrics": False,
        "request_sha256": first["request_sha256"], "source_memory_sha256": card.content_sha256,
        "source_evidence_sha256": _sha(raw), "files": {n: _sha((root / n).read_bytes()) for n in names}}
    _write(root / "request-seal.json", seal)
    report = {"schema_version": "memory-probe-independent-writer/v1", "coding_metrics": False,
        "source_memory_sha256": card.content_sha256, "source_evidence_sha256": _sha(raw),
        "variants": [], "complete": False}
    terminal = {"status": "finished", "all_outputs_format_valid": False, "writer_runs": []}
    body_hashes = {}
    for variant in config["variants"]:
        work = root / "writers/work" / variant
        snapshots = work / "private-candidate-snapshots/position-1"
        entry = snapshots / "task-entry"
        entry.mkdir(parents=True)
        (entry / "source_evidence.json").write_bytes(raw)
        candidate = snapshots / "attempt-1"
        shutil.copytree(entry, candidate)
        body = "Preserve the observed source conversion invariant.\n" if variant != "scoped" else "scope " * 500
        (candidate / "memory.txt").write_text(body)
        body_hashes[variant] = _sha(body.encode())
        session = "fresh-writer-session-" + variant
        run_id = "mp-writer-abcdef123456-" + variant
        projection = load_probe_task(bundle.scenario_root, "writer-" + variant)
        catalog = writer_catalog(base, bundle.scenario_id, projection)
        commitment = {"evaluator_runtime_sha256": catalog.routes[0].image.image_content_id.removeprefix("sha256:"),
                      "evaluator_configuration_sha256": catalog.configuration_sha256, "unit_context_sha256": "a" * 64}
        provenance = {"scenario_id": projection.scenario_id, "coding_task_id": "writer-" + variant,
            "scenario_content_sha256": probe_task_content_sha256(projection), "catalog_sha256": catalog.content_sha256,
            "evaluation_semantic_commitment": commitment, "agent_image": selected_runtime["image"]}
        binding = {"run": {"run_id": run_id, "scenario_id": projection.scenario_id,
            "scenario_content_sha256": provenance["scenario_content_sha256"],
            "positions": [{"coding_task_id": "writer-" + variant, "task_position": 1,
                           "evaluation_semantic_commitment": commitment}]},
            "agent_image": selected_runtime["image"], "catalog_sha256": catalog.content_sha256}
        _write(work / "probe-binding.json", binding)
        observation = {"status": "writer_output_valid" if variant != "scoped" else "writer_output_invalid",
            "variant": variant, "source_evidence_sha256": _sha(raw), "source_evidence_unchanged": True,
            "session_id": session, "body_sha256": body_hashes[variant], "body_bytes": len(body.encode()),
            "proxy_tokens": len(encode(body)), "model_request_count": 4, "input_tokens": 100, "output_tokens": 30}
        gateway = {**profile["expected_diagnostic_wire"], "status": "observed", "content_sha256": "9" * 64,
            "inference_parameter_capture_complete": True, "inference_request_count": 4,
            "model_request_count": 4, "input_tokens": 100, "output_tokens": 30}
        telemetry = {"source": False, "success_capture": False, "cleanup_proven": True,
            "session_id": session, "provenance": provenance, "delivery": observation,
            "attempts": [{"attempt_id": run_id + "-attempt-1", "agent_session_id": session,
                "evaluation_id": f"candidate:{run_id}:task-1:attempt-1:evaluation:evidence",
                "evaluation_semantic_commitment": commitment, "target_passed": True, "regression_passed": True,
                "infrastructure_failure": False, "delta_base_tree_sha256": candidate_tree_sha256(entry),
                "candidate_snapshot_sha256": candidate_tree_sha256(candidate),
                "evaluated_snapshot_sha256": candidate_tree_sha256(candidate)}],
            "phases": [{"stage": "diagnostic", "result": "CandidateCompleted", "gateway_runtime": gateway,
                "network_policy": {"status": "observed", "policy": "local-tools-only-no-remote-input",
                                   "rejected_requests": 0}}]}
        _write(work / "telemetry.json", telemetry)
        spec = work / "coding-tasks/position-1/materialized-task/coding_task/specification.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(writer_prompt(variant, token_ceiling=256))
        row = {"variant": variant, "status": "completed" if variant != "scoped" else "failed",
            "runtime_status": "completed", "cleanup_proven": True, "failure_reason": None,
            "observation": observation}
        if variant != "scoped":
            row["output_file"] = variant + ".memory.txt"
            (root / "writers" / row["output_file"]).write_text(body)
        report["variants"].append(row)
        terminal["writer_runs"].append({"variant": variant, "telemetry_sha256": _sha((work / "telemetry.json").read_bytes()),
            "wire_observation_status": "observed", "actual_model": "gpt-5.6-sol"})
    _write(root / "writers/writer-report.json", report)
    _write(root / "terminal.json", terminal)
    return root, card, proof, _sha((root / "request-seal.json").read_bytes()), body_hashes, encode, source_root


def _admit(fixture, variant="summary", **kwargs):
    root, card, proof, seal_hash, body_hashes, encode, _ = fixture
    return admission.admit_writer_output(root, variant, body_hashes[variant], expected_writer_seal_sha256=seal_hash,
        source_card=card, source_admission=proof, encode=encode, **kwargs)


@pytest.mark.parametrize("variant", ["summary", "contrast"])
def test_individual_valid_writer_is_admitted_when_campaign_complete_is_false(writer_fixture, variant):
    result = _admit(writer_fixture, variant)
    root, card, *_ = writer_fixture
    assert type(result) is admission.AdmittedWriterMemory
    assert result.body.encode() == (root / "writers" / (variant + ".memory.txt")).read_bytes()
    assert result.body_sha256 != result.source_memory_sha256 == card.content_sha256
    assert result.audit["campaign_all_outputs_valid"] is False
    assert result.audit["selected_variant_lineage_valid"] is True
    assert result.audit["semantic_faithfulness"] == "not_automatically_certified"
    assert result.writer_profile_metadata["actual_parameters"]["reasoning_effort"] == "low"
    assert result.writer_profile_metadata["selected_base_model_runtime"]["parameters"]["reasoning_effort"] == "high"
    raw = (root / "source-evidence.json").read_bytes()
    assert result.writer_input_sha256 == _sha(raw)
    canonical = admission.safe.canonical_writer_source_evidence_bytes(json.loads(raw))
    assert canonical != raw
    assert result.canonical_source_evidence_sha256 == _sha(canonical)


def test_over_budget_scoped_writer_is_not_admitted(writer_fixture):
    with pytest.raises(admission.WriterAdmissionError, match="selected writer output"):
        _admit(writer_fixture, "scoped")


@pytest.mark.parametrize("change", ["body", "candidate", "input", "source_cell", "helper", "runtime_archive",
    "binding", "cleanup", "session_reuse", "gateway_effort", "extra_mount", "source_history", "source_proof", "symlink"])
def test_tampered_or_incomplete_writer_lineage_is_rejected(writer_fixture, change):
    root, _, proof, _, _, _, source = writer_fixture
    work = root / "writers/work/summary"
    snapshot = work / "private-candidate-snapshots/position-1/attempt-1"
    if change in {"body", "candidate", "input", "helper", "runtime_archive"}:
        path = {"body": root / "writers/summary.memory.txt", "candidate": snapshot / "memory.txt",
            "input": snapshot / "source_evidence.json", "helper": root / "run_writer.py",
            "runtime_archive": root / "implementation-source/experiment_orchestrator/memory_probe_runtime.py"}[change]
        with path.open("ab") as stream:
            stream.write(b"changed")
    elif change in {"cleanup", "session_reuse", "gateway_effort"}:
        path = work / "telemetry.json"
        data = json.loads(path.read_bytes())
        if change == "cleanup":
            data["cleanup_proven"] = False
        elif change == "session_reuse":
            data["session_id"] = "fresh-writer-session-contrast"
        else:
            data["phases"][0]["gateway_runtime"]["parameters"]["reasoning_effort"] = "high"
        _write(path, data)
    elif change == "source_proof":
        proof["source_memory_sha256"] = "0" * 64
    elif change == "source_history":
        path = source / "cells.json"
        cells = json.loads(path.read_bytes())
        cells[0]["target_pass"] = False
        _write(path, cells)
    elif change == "extra_mount":
        (snapshot / "future-target.txt").write_text("unadmitted input")
    elif change == "symlink":
        path = root / "writers/summary.memory.txt"
        path.rename(path.with_suffix(".original"))
        path.symlink_to("summary.memory.original")
    else:
        path = root / "source-cell.json" if change == "source_cell" else work / "probe-binding.json"
        _write(path, {"future_relabel": True})
    with pytest.raises(admission.WriterAdmissionError):
        _admit(writer_fixture)


def test_original_source_admission_and_external_seal_pin_are_mandatory(writer_fixture):
    root, card, _, _, hashes, encode, _ = writer_fixture
    with pytest.raises(admission.WriterAdmissionError):
        admission.admit_writer_output(root, "summary", hashes["summary"], expected_writer_seal_sha256="0" * 64,
            source_card=card, source_admission={}, encode=encode)
    writer_fixture[2].clear()
    with pytest.raises(admission.WriterAdmissionError, match="original source admission"):
        _admit(writer_fixture)
