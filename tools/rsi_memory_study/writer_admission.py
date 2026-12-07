"""Admit one independent writer body by verified source-only lineage.

The caller must first admit the original source card for its intended target.
This verifier never receives or mounts a target issue, repository or evaluator.
Format and lineage do not certify factual faithfulness or coding usefulness.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.learning_production_application import load_frozen_learning_runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceValidatedMemory, read_memory_card
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import (
    MAX_WRITER_BODY_BYTES, WRITER_VARIANTS, source_evidence_bytes, writer_catalog, writer_prompt,
)
from tools.rsi_memory_study import run_writer
from tools.rsi_memory_study.source_evidence import build_source_evidence

ROOT = Path(__file__).resolve().parents[2]
TOKENIZER_ID = "tiktoken-0.9.0/o200k_base-proxy-not-provider-billing"
_CRITICAL_RUNTIME = {
    "experiment_orchestrator/memory_probe_writer.py",
    "experiment_orchestrator/memory_probe_runtime.py",
    "experiment_orchestrator/memory_probe_scenarios.py",
    "experiment_orchestrator/memory_probe_bindings.py",
    "execution/learning_production_source.py",
}


class WriterAdmissionError(ValueError):
    """A writer body has no complete, pinned source-only lineage proof."""


@dataclass(frozen=True, slots=True)
class AdmittedWriterMemory:
    body: str
    body_sha256: str
    source_memory_sha256: str
    writer_input_sha256: str
    canonical_source_evidence_sha256: str
    variant_id: str
    writer_profile_metadata: dict
    audit: dict


def _require(condition, reason):
    if not condition:
        raise WriterAdmissionError(reason)


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return isinstance(value, str) and safe._HASH.fullmatch(value) is not None


def _study_path(value):
    _require(isinstance(value, str), "source study path must be text")
    path = PurePosixPath(value)
    _require(path.as_posix() == value and not path.is_absolute() and "\\" not in value
             and path.parts[:2] == ("artifacts", "rsi-memory-v1") and len(path.parts) >= 3
             and all(part not in (".", "..") for part in path.parts), "invalid source study path")
    return ROOT.joinpath(*path.parts)


def _verify_implementation(root, prefix=""):
    manifest = safe._json(root, prefix + "implementation.json")
    _require(manifest.get("schema_version") == "memory-probe-local-implementation-v1"
             and manifest.get("source_archive") == "implementation-source"
             and type(manifest.get("files")) is dict
             and _CRITICAL_RUNTIME <= set(manifest["files"])
             and len(manifest["files"]) <= 128, "writer implementation archive is incomplete")
    package = Path(safe.__file__).resolve().parents[1]
    for name, digest in manifest["files"].items():
        _require(_digest(digest), "invalid writer implementation commitment")
        raw = safe._read(root, prefix + "implementation-source/" + name, safe.MAX_FILE_BYTES)
        _require(_hash(raw) == digest, "archived writer implementation changed")
        if name in _CRITICAL_RUNTIME:
            _require(_hash((package / name).read_bytes()) == digest,
                     "current lineage verifier cannot rederive this historical runtime")
    return manifest


def _source_history(config, card, admission, frozen_cell):
    source = config["source"]
    root = _study_path(source["root"])
    rows = safe._json(root, "cells.json")
    matches = [row for row in rows if row.get("stage") == source["stage"]
               and row.get("cell_id") == source["cell_id"]]
    _require(len(matches) == 1 and matches[0] == frozen_cell
             and frozen_cell["memory_file"] == source["memory_file"], "writer source cell differs")
    cell = matches[0]
    _require(type(card) is SourceValidatedMemory
             and card == read_memory_card(root, source["memory_file"])
             and source["sha256"] == card.content_sha256, "original admitted source card differs")
    _require(type(admission) is dict
             and admission.get("schema_version") == "rsi-memory-v1.source-admission/v1"
             and admission.get("audience") == "harness_only_never_writer"
             and all(admission.get(key) is True for key in (
                 "source_target_passed", "source_regression_passed", "source_cleanup_proven",
                 "source_capture_candidate_unchanged")), "original source admission is mandatory")
    expected = {"source_scenario_id": cell["scenario_id"], "source_task_id": cell["task_id"],
        "source_cell_id": cell["cell_id"], "source_run_id": cell["run_id"],
        "source_memory_file": source["memory_file"], "source_memory_sha256": card.content_sha256,
        "source_revision": card.source_revision, "source_request_sha256": source["request_sha256"]}
    _require(all(admission.get(key) == value for key, value in expected.items()),
             "writer source does not match original source admission")
    kwargs = {"production_allowlist": tuple(config["production_allowlist"]),
              "expected_request_sha256": source["request_sha256"]}
    if "public_tools" in config:
        from tools.rsi_memory_study.source_tools_evidence import build_source_evidence_with_tools
        tools = config["public_tools"]
        evidence = build_source_evidence_with_tools(root, cell, **kwargs,
            expected_trace_index_sha256=tools["trace_index_sha256"],
            allow_legacy_task_bound_trace=tools["allow_legacy_task_bound_trace"])
    else:
        evidence = build_source_evidence(root, cell, **kwargs)
    _require(evidence["source"]["stage_plan_sha256"] == admission["source_stage_plan_sha256"]
             and evidence["source"]["task_entry_snapshot_sha256"] == admission["source_task_entry_snapshot_sha256"]
             and evidence["attempts"][-1]["candidate_snapshot_sha256"] == admission["source_evaluated_snapshot_sha256"],
             "writer source history differs from original admission")
    return evidence


def admit_writer_output(
    writer_root: Path, variant_id: str, expected_body_sha256: str, *,
    expected_writer_seal_sha256: str, source_card: SourceValidatedMemory,
    source_admission: dict, encode, tokenizer_id: str = TOKENIZER_ID,
) -> AdmittedWriterMemory:
    """Verify one selected variant, even when a sibling failed its output budget.

    Pins identify the immutable writer request seal and exact chosen body.
    The returned body hash never replaces the original source card hash. The
    caller retains responsibility for the source-to-target edge and factual
    review; no arbitrary body or new SourceValidatedMemory is constructed.
    """
    try:
        root = Path(writer_root).absolute()
        relative = root.relative_to(ROOT)
        _study_path(relative.as_posix())
        _require(variant_id in WRITER_VARIANTS and _digest(expected_body_sha256)
                 and _digest(expected_writer_seal_sha256) and callable(encode), "invalid writer output pins")
        seal_raw = safe._read(root, "request-seal.json", safe.MAX_JSON_BYTES)
        _require(_hash(seal_raw) == expected_writer_seal_sha256, "writer request seal pin differs")
        seal = safe._json(root, "request-seal.json")
        _require(seal.get("schema") == "rsi-memory-v1.writer-seal/v1"
                 and seal.get("source_only") is True and seal.get("coding_metrics") is False,
                 "writer request is not a sealed source-only run")
        config = safe._json(root, "request.json")
        normalized = run_writer.validate_config(safe._json(root, "config-input.json"))
        _require(config == normalized and _hash(safe._canonical(config)) == seal["request_sha256"]
                 and variant_id in config["variants"], "writer config or selected variant differs")
        helpers = {"run_writer.py", "profiles.py", "diagnostics.py", "source_evidence.py"}
        if "public_tools" in config:
            helpers |= {"source_tools_evidence.py", "source_trace.py"}
        input_names = {"config-input.json", "request.json", "source-cell.json", "original-card.json",
                       "source-evidence.json", "implementation.json", *helpers}
        sealed_names = input_names | {"model-profile.json", "budget-evidence.json", "selected-runtime.json",
                                      "solver-image.lock.json", "input-seal.json"}
        _require(type(seal.get("files")) is dict and set(seal["files"]) == sealed_names,
                 "writer seal has unexpected or missing files")
        for name, digest in seal["files"].items():
            _require(_digest(digest) and _hash(safe._read(root, name, safe.MAX_JSON_BYTES)) == digest,
                     "sealed writer input or helper changed")
        first = safe._json(root, "input-seal.json")
        _require(first.get("schema") == "rsi-memory-v1.writer-input-seal/v1"
                 and set(first["files"]) == input_names
                 and all(first["files"][name] == seal["files"][name] for name in input_names)
                 and first["request_sha256"] == seal["request_sha256"], "initial writer seal differs")
        implementation = _verify_implementation(root)
        _require(_verify_implementation(root, "writers/") == implementation,
                 "writer variant runtime differs from sealed campaign")
        evidence = _source_history(config, source_card, source_admission, safe._json(root, "source-cell.json"))
        original = safe._json(root, "original-card.json")
        raw = safe._read(root, "source-evidence.json", safe.MAX_EVIDENCE_BYTES)
        expected_raw = source_evidence_bytes(source_card, evidence)
        input_hash = _hash(raw)
        _require(original == source_card.to_dict()
                 and first["source_memory_sha256"] == seal["source_memory_sha256"] == source_card.content_sha256
                 and first["source_evidence_sha256"] == seal["source_evidence_sha256"] == input_hash
                 and raw == expected_raw, "writer input is not the exact rederived source record")
        if "evidence_file" in config:
            selected = config["evidence_file"]
            external = _study_path(selected["path"])
            file_raw = safe._read(external.parent, external.name, safe.MAX_EVIDENCE_BYTES)
            _require(file_raw == raw and _hash(file_raw) == selected["sha256"], "pinned writer evidence file differs")
        profile = safe._json(root, "model-profile.json")
        runtime = safe._json(root, "selected-runtime.json")
        budget = safe._json(root, "budget-evidence.json")
        spec = run_writer.get_profile_spec(config["writer_profile_id"])
        _require(profile.get("schema") == "rsi-memory-v1.model-effort-profile/v1"
                 and profile["role"] == "writer" and profile["profile_id"] == spec.profile_id
                 and profile["agent_id"] == spec.agent_id
                 and profile["expected_provider_effort"] == spec.provider_effort
                 and profile["inline_capture_requested"] is False
                 and runtime.get("schema") == "rsi-memory-v1.writer-selected-runtime/v1"
                 and runtime["profile_content_sha256"] == budget["profile_content_sha256"]
                 == profile["profile_content_sha256"], "selected writer model profile differs")
        expected_wire = profile["expected_diagnostic_wire"]
        _require(expected_wire["requested_model_id"] == expected_wire["resolved_model_id"] == spec.model_id
                 and expected_wire["parameters"].get("reasoning_effort",
                     expected_wire["parameters"].get("effort")) == spec.provider_effort
                 and profile["plan_diagnostic_effort"] == spec.plan_diagnostic_effort
                 and safe._json(root, "solver-image.lock.json")["image_content_id"] == runtime["image"],
                 "writer model, effort or solver image does not match declared profile")
        plan = budget["plan"]
        _require(budget.get("schema") == "rsi-memory-v1.writer-effective-policy/v1"
                 and budget["proxy_token_budget"] == config["proxy_token_budget"]
                 and budget["writer_max_attempts"] == 1 and budget["source_max_attempts"] == 0
                 and budget["diagnostic_no_progress_seconds"] == config["idle_seconds"]
                 and budget["evaluation_cap_seconds"] == plan["evaluation_timeout_seconds"] == config["evaluation_seconds"]
                 and plan["writer_effort"] == profile["plan_diagnostic_effort"]
                 and plan["capture_timeout_seconds"] == plan["reader_timeout_seconds"] == config["writer_seconds"]
                 and _hash(safe._canonical(budget["attempt_policy"])) == budget["attempt_policy_sha256"],
                 "writer effective budget differs")
        _require(tokenizer_id == runtime["tokenizer"] == TOKENIZER_ID, "writer tokenizer identity differs")
        report = safe._json(root, "writers/writer-report.json")
        terminal = safe._json(root, "terminal.json")
        _require(terminal.get("status") == "finished"
                 and report.get("schema_version") == "memory-probe-independent-writer/v1"
                 and report["coding_metrics"] is False
                 and report["source_memory_sha256"] == source_card.content_sha256
                 and report["source_evidence_sha256"] == input_hash
                 and [r["variant"] for r in report["variants"]] == config["variants"],
                 "writer campaign has no terminal source-only report")
        telemetry_by_variant = {}
        for name in config["variants"]:
            t = safe._json(root, f"writers/work/{name}/telemetry.json")
            _require(t.get("cleanup_proven") is True and t.get("source") is False
                     and t.get("success_capture") is False and isinstance(t.get("session_id"), str),
                     "writer lifecycle or fresh session is unproven")
            telemetry_by_variant[name] = t
        sessions = [t["session_id"] for t in telemetry_by_variant.values()]
        _require(len(set(sessions)) == len(sessions) and evidence["source"]["session_id"] not in sessions,
                 "writer reused a source or sibling session")
        row = next(r for r in report["variants"] if r["variant"] == variant_id)
        telemetry = telemetry_by_variant[variant_id]
        observation = row["observation"]
        _require(row["status"] == row["runtime_status"] == "completed" and row["cleanup_proven"] is True
                 and row["failure_reason"] is None and observation.get("status") == "writer_output_valid"
                 and observation.get("source_evidence_unchanged") is True
                 and observation["variant"] == variant_id and observation["session_id"] == telemetry["session_id"]
                 and observation["source_evidence_sha256"] == input_hash and telemetry["delivery"] == observation
                 and row["output_file"] == variant_id + ".memory.txt", "selected writer output is invalid")
        body_raw = safe._read(root, "writers/" + row["output_file"], MAX_WRITER_BODY_BYTES)
        body = safe._text(body_raw)
        _require(body.strip() and not any(ord(c) < 32 and c not in "\n\t" for c in body), "invalid writer body text")
        tokens = len(encode(body))
        _require(_hash(body_raw) == expected_body_sha256 == observation["body_sha256"]
                 and len(body_raw) == observation["body_bytes"]
                 and tokens == observation["proxy_tokens"] <= config["proxy_token_budget"],
                 "writer body commitment or proxy ceiling differs")
        prefix = f"writers/work/{variant_id}"
        binding = safe._json(root, prefix + "/probe-binding.json")
        run, provenance = binding["run"], telemetry["provenance"]
        scenario_id = "memory-probe-writer-" + input_hash[:16]
        projected = "memory-probe-v1-" + scenario_id + "-writer-" + variant_id
        attempts = telemetry["attempts"]
        _require(len(attempts) == 1 and len(run["positions"]) == 1, "writer must have one independent submission")
        attempt, position = attempts[0], run["positions"][0]
        commitment = position["evaluation_semantic_commitment"]
        _require(provenance["scenario_id"] == run["scenario_id"] == projected
                 and position["coding_task_id"] == provenance["coding_task_id"] == "writer-" + variant_id
                 and position["task_position"] == 1
                 and attempt["attempt_id"] == run["run_id"] + "-attempt-1"
                 and run["run_id"].endswith("-" + variant_id)
                 and attempt["agent_session_id"] == telemetry["session_id"]
                 and attempt["evaluation_id"] == f"candidate:{run['run_id']}:task-1:attempt-1:evaluation:evidence"
                 and attempt["evaluation_semantic_commitment"] == provenance["evaluation_semantic_commitment"] == commitment
                 and attempt["target_passed"] is True and attempt["regression_passed"] is True
                 and attempt["infrastructure_failure"] is False, "writer submission provenance differs")
        snapshots = prefix + "/private-candidate-snapshots/position-1"
        entry = safe._path(root, snapshots + "/task-entry", directory=True)
        candidate = safe._path(root, snapshots + "/attempt-1", directory=True)
        entry_hash, candidate_hash = safe._tree_hash(entry), safe._tree_hash(candidate)
        _require(entry_hash == attempt["delta_base_tree_sha256"]
                 and candidate_hash == attempt["candidate_snapshot_sha256"] == attempt["evaluated_snapshot_sha256"]
                 and safe._read(entry, "source_evidence.json", safe.MAX_EVIDENCE_BYTES)
                 == safe._read(candidate, "source_evidence.json", safe.MAX_EVIDENCE_BYTES) == raw
                 and safe._read(candidate, "memory.txt", MAX_WRITER_BODY_BYTES) == body_raw,
                 "writer evaluated snapshot or immutable input differs")
        _require(set(p.name for p in entry.iterdir()) <= {"source_evidence.json", ".agents", ".codex"}
                 and set(p.name for p in candidate.iterdir()) <= {"source_evidence.json", "memory.txt", ".agents", ".codex"},
                 "writer repository contains unexpected mounted material")
        scenario_root = root / "writers/scenarios" / scenario_id
        manifest = safe._json(scenario_root, "writer-input-manifest.json")
        _require(manifest["source_memory_sha256"] == source_card.content_sha256
                 and manifest["evidence_sha256"] == input_hash and manifest["variants"] == config["variants"]
                 and manifest["token_ceiling"] == config["proxy_token_budget"], "writer bundle source identity differs")
        prompt = writer_prompt(variant_id, token_ceiling=config["proxy_token_budget"]).encode()
        _require(safe._read(scenario_root, f"public/coding_tasks/writer-{variant_id}.md", safe.MAX_ISSUE_BYTES) == prompt
                 and safe._read(root, prefix + "/coding-tasks/position-1/materialized-task/coding_task/specification.md",
                                 safe.MAX_ISSUE_BYTES) == prompt
                 and manifest["writer_prompt_sha256"][variant_id] == _hash(prompt), "writer prompt was not source-only")
        projection = load_probe_task(scenario_root, "writer-" + variant_id)
        source = projection.coding_tasks[0].repository_source
        _require(source is not None and source.revision == manifest["repository_revision"]
                 and _hash(safe._read(scenario_root, source.bundle_path, safe.MAX_FILE_BYTES))
                 == source.content_sha256 == manifest["repository_bundle_sha256"],
                 "writer repository bundle changed")
        for guard in projection.authoritative_guards:
            _require(_hash(safe._read(scenario_root, guard.source_path, safe.MAX_FILE_BYTES)) == guard.content_sha256,
                     "writer contract asset commitment differs")
        base = load_frozen_learning_runtime().execution_environment_runtime.construction_spec.evaluator.catalog
        _require(base.content_sha256 == runtime["base_evaluator_catalog_sha256"], "historical writer evaluator catalog unavailable")
        catalog = writer_catalog(base, scenario_id, projection)
        route = catalog.routes[0]
        _require(probe_task_content_sha256(projection) == run["scenario_content_sha256"] == provenance["scenario_content_sha256"]
                 and catalog.content_sha256 == binding["catalog_sha256"] == provenance["catalog_sha256"]
                 and route.image.image_content_id.removeprefix("sha256:") == commitment["evaluator_runtime_sha256"]
                 and catalog.configuration_sha256 == commitment["evaluator_configuration_sha256"]
                 and runtime["image"] == binding["agent_image"] == provenance["agent_image"], "writer runtime binding differs")
        phases = [p for p in telemetry["phases"] if p.get("stage") == "diagnostic"]
        _require(len(phases) == 1, "writer must have one observed diagnostic session")
        phase = phases[0]
        actual, expected = phase["gateway_runtime"], expected_wire
        _require(phase["result"] == "CandidateCompleted" and actual.get("status") == "observed"
                 and actual.get("inference_parameter_capture_complete") is True
                 and type(actual.get("inference_request_count")) is int and actual["inference_request_count"] > 0
                 and _digest(actual.get("content_sha256"))
                 and all(actual[k] == expected[k] for k in ("requested_model_id", "resolved_model_id", "parameters"))
                 and all(actual[k] == observation[k] for k in ("model_request_count", "input_tokens", "output_tokens")),
                 "writer actual gateway model or effort differs")
        network = phase["network_policy"]
        _require(network.get("status") == "observed" and network.get("policy") == "local-tools-only-no-remote-input"
                 and network.get("rejected_requests") == 0, "writer offline diagnostic boundary is unproven")
        terminal_rows = [r for r in terminal["writer_runs"] if r["variant"] == variant_id]
        telemetry_raw = safe._read(root, prefix + "/telemetry.json", safe.MAX_JSON_BYTES)
        _require(len(terminal_rows) == 1 and terminal_rows[0]["telemetry_sha256"] == _hash(telemetry_raw)
                 and terminal_rows[0]["wire_observation_status"] == "observed"
                 and terminal_rows[0]["actual_model"] == actual["resolved_model_id"], "terminal writer observation differs")
        _require(safe._tree_hash(entry) == entry_hash and safe._tree_hash(candidate) == candidate_hash,
                 "writer snapshots changed during admission")
        _require(safe._read(root, "request-seal.json", safe.MAX_JSON_BYTES) == seal_raw
                 and all(_hash(safe._read(root, name, safe.MAX_JSON_BYTES)) == digest
                         for name, digest in seal["files"].items()), "writer inputs changed during admission")
        metadata = {"profile_id": profile["profile_id"], "declared_effort": spec.provider_effort,
                    "actual_model": actual["resolved_model_id"], "actual_parameters": actual["parameters"],
                    "selected_base_model_runtime": runtime["model_runtime"],
                    "profile_content_sha256": runtime["profile_content_sha256"],
                    "tokenizer_id": tokenizer_id, "proxy_tokens": tokens}
        canonical_hash = _hash(safe.canonical_writer_source_evidence_bytes(evidence))
        audit = {"schema_version": "rsi-memory-v1.writer-admission/v1", "variant_id": variant_id,
                 "writer_root": relative.as_posix(), "writer_request_seal_sha256": _hash(seal_raw),
                 "writer_report_sha256": _hash(safe._read(root, "writers/writer-report.json", safe.MAX_JSON_BYTES)),
                 "writer_terminal_sha256": _hash(safe._read(root, "terminal.json", safe.MAX_JSON_BYTES)),
                 "writer_telemetry_sha256": _hash(telemetry_raw), "source_memory_sha256": source_card.content_sha256,
                 "writer_input_sha256": input_hash, "canonical_source_evidence_sha256": canonical_hash,
                 "input_encoding": "UTF8_json_sort_keys_indent2_plus_LF", "body_sha256": expected_body_sha256,
                 "writer_session_id": telemetry["session_id"], "writer_run_id": run["run_id"],
                 "candidate_snapshot_sha256": candidate_hash, "source_cell_id": config["source"]["cell_id"],
                 "source_request_sha256": config["source"]["request_sha256"],
                 "campaign_all_outputs_valid": report.get("complete") is True,
                 "selected_variant_lineage_valid": True, "source_input_unchanged": True, "cleanup_proven": True,
                 "source_to_target_edge": "delegated_to_original_source_admission_caller",
                 "semantic_faithfulness": "not_automatically_certified", "coding_metrics": False,
                 "verifier_sha256": _hash(Path(__file__).read_bytes())}
        return AdmittedWriterMemory(body, expected_body_sha256, source_card.content_sha256, input_hash,
                                    canonical_hash, variant_id, metadata, audit)
    except WriterAdmissionError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration):
        raise WriterAdmissionError("writer output admission unavailable or invalid") from None
