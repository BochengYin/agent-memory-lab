"""Read sealed RSI stage metadata into a coverage-aware interim report.

Request/seal/plan, cells, telemetry and hash-pinned audit/render metadata are
read. Memory inputs may be integrity-hashed but never copied into the report.
No provider calls, private tests, snapshots or reference patches are needed.
Every requested assignment is retained, including absent results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticControlStep,
    DiagnosticControlStepEvidence,
    DiagnosticControlStepStatus,
    DiagnosticStopLifecycleEvidence,
)
from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseStopEvidence,
    AgentPhaseStopReason,
    TrustedProgressKind,
)
from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import validate_goal_evidence
from agent_memory_lab.experiment_orchestrator.rsi_memory_metrics import (
    BudgetEvidence,
    RunEvidence,
    budgeted_safe_completion,
    compare_conditions,
    safe_success,
    summarize_budgeted_completion,
    summarize_runs,
)
from agent_memory_lab.model_gateway.policy import parse_attempt_gateway_policy_payload

SCHEMA = "rsi-memory-v1.interim-report/v1"
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")
_SEMANTIC_FIELDS = {
    "evaluator_id", "evaluator_runtime_sha256", "evaluator_configuration_sha256",
    "invocation_plan_sha256", "authoritative_guard_assets_sha256",
    "evaluation_request_context_sha256",
}
_USAGE = ("model_request_count", "inference_request_count", "input_tokens", "output_tokens",
          "cost_usd")
_ROLES = ("source", "calibration", "target", "retention")
_RENDER_IDS = {"original-card-v1", "successful-diff-v1", "failure-success-diff-v1"}
_MANUAL_IDS = {"manual-selected-source-v1", "manual-selected-source-v1.empty"}
_LESSON_BASE_IDS = {
    "transferable-lesson-v2", "transferable-lesson-paths-v1", "transferable-lesson-parameter-v1",
}
_LESSON_EMPTY_IDS = {variant + ".empty" for variant in _LESSON_BASE_IDS}
_LESSON_IDS = _LESSON_BASE_IDS | _LESSON_EMPTY_IDS


def canonical_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _objects(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _number(value: object, *, integer: bool = False) -> int | float | None:
    kinds = (int,) if integer else (int, float)
    return value if type(value) in kinds and math.isfinite(value) and value >= 0 else None


def _read(path: Path, boundary: Path, issues: list, *, required: bool = False):
    if not path.resolve().is_relative_to(boundary.resolve()) or path.is_symlink():
        issues.append({"code": "artifact_path_unsafe", "path": str(path)})
        return None
    if not path.is_file():
        if required:
            issues.append({"code": "artifact_missing", "path": str(path)})
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        issues.append({"code": "artifact_unreadable", "path": str(path)})
        return None


def _metric(values: list) -> dict:
    known = [value for value in values if value is not None]
    return {"known_sum": sum(known), "known_count": len(known),
            "missing_count": len(values) - len(known),
            "total": sum(known) if len(values) == len(known) else None}


def _complete_sum(values: list) -> int | float | None:
    return sum(values) if values and all(value is not None for value in values) else None


def _verdict(value: object) -> str:
    return "pass" if value is True else "fail" if value is False else "unknown"


def _gateway_identity(gateways: list[dict]) -> tuple[str, str | None, dict]:
    """Use actual diagnostic request observations, never configured phase tiers."""
    observed = [gateway for gateway in gateways if gateway.get("status") == "observed"]
    models = sorted({model for gateway in observed
                     if (model := _text(gateway.get("resolved_model_id")))})
    efforts = sorted({effort for gateway in observed
                      if (effort := _text(_object(gateway.get("parameters")).get(
                          "reasoning_effort", _object(gateway.get("parameters")).get("effort"))))})
    complete = bool(gateways) and all(
        gateway.get("status") == "observed"
        and gateway.get("inference_parameter_capture_complete") is True
        and (_number(gateway.get("inference_request_count"), integer=True) or 0) > 0
        for gateway in gateways
    )
    model_known = complete and len(models) == 1 and all(
        _text(gateway.get("resolved_model_id")) == models[0] for gateway in gateways
    )
    effort_known = complete and len(efforts) == 1 and all(
        _object(gateway.get("parameters")).get(
            "reasoning_effort", _object(gateway.get("parameters")).get("effort")) == efforts[0]
        for gateway in gateways
    )
    return (
        models[0] if model_known else "unknown",
        efforts[0] if effort_known else None,
        {"observed_model_ids": models, "observed_efforts": efforts,
         "all_diagnostic_request_parameters_observed": complete},
    )


def _exposure(telemetry: dict) -> bool | None:
    delivery = _object(telemetry.get("delivery"))
    count = _number(delivery.get("forwarded_injection_request_count"), integer=True)
    positive = (delivery.get("exposed") is True or telemetry.get("exposed") is True
                or (count is not None and count > 0)
                or any(event.get("event_type") == "memory_exposed"
                       for event in _objects(telemetry.get("events"))))
    if positive:
        return True
    if delivery.get("status") in {"not_assigned", "not_triggered"}:
        return False
    if telemetry.get("exposure_status") in {"not_assigned", "not_triggered"}:
        return False
    if (delivery.get("status") == "forwarded" and delivery.get("exposed") is False
            and count == 0):
        return None  # contradictory intervention metadata is not a negative observation
    return None


def _semantic_signature(telemetry: dict, assignment: dict, plan: dict) -> str | None:
    provenance = _object(telemetry.get("provenance"))
    semantic = _object(provenance.get("evaluation_semantic_commitment"))
    commitment = _object(_object(plan.get("task_commitments")).get(
        assignment["scenario_id"] + "/" + assignment["task_id"]))
    if (set(semantic) != _SEMANTIC_FIELDS or not _text(semantic.get("evaluator_id"))
            or not all(isinstance(value, str) and _HEX.fullmatch(value)
                       for key, value in semantic.items() if key != "evaluator_id")
            or provenance.get("coding_task_id") != assignment["task_id"]
            or not _text(provenance.get("source_revision"))
            or provenance.get("scenario_content_sha256") != commitment.get("projection_sha256")
            or provenance.get("catalog_sha256") != commitment.get("catalog_sha256")
            or not commitment.get("projection_sha256") or not commitment.get("catalog_sha256")):
        return None
    # The request context also commits run-specific policy-resolution IDs.
    # Keep it for provenance, but compare fixed test semantics independently.
    fixed_semantic = {key: value for key, value in semantic.items()
                      if key != "evaluation_request_context_sha256"}
    return canonical_hash({"semantic": fixed_semantic, "task": commitment,
                           "source_revision": provenance["source_revision"]})


def _task_asset_fingerprint(telemetry: dict, assignment: dict, plan: dict) -> dict | None:
    """Bind later audit annotations to the exact executed task/assets, not its name."""
    if _semantic_signature(telemetry, assignment, plan) is None:
        return None
    provenance = telemetry["provenance"]
    commitment = plan["task_commitments"][assignment["scenario_id"] + "/" + assignment["task_id"]]
    return {"scenario_id": assignment["scenario_id"], "task_id": assignment["task_id"],
            "projection_sha256": commitment["projection_sha256"],
            "catalog_sha256": commitment["catalog_sha256"],
            "source_revision": provenance["source_revision"],
            "fixed_evaluation_semantic_commitment": {
                key: value for key, value in provenance["evaluation_semantic_commitment"].items()
                if key != "evaluation_request_context_sha256"}}


def _final_evaluation(telemetry: dict) -> tuple[dict, list[str]]:
    attempts = _objects(telemetry.get("attempts"))
    if not attempts:
        return {}, ["final_candidate_missing"]
    final = attempts[-1]
    reasons = []
    if not _text(final.get("evaluation_id")):
        reasons.append("final_candidate_evaluation_missing")
    if final.get("infrastructure_failure") is not False:
        reasons.append("evaluation_infrastructure_status_unproven")
    hashes = [final.get(key) for key in ("candidate_snapshot_sha256", "evaluated_snapshot_sha256")]
    if not all(isinstance(value, str) and _HEX.fullmatch(value) for value in hashes):
        reasons.append("snapshot_identity_unproven")
    elif hashes[0] != hashes[1]:
        reasons.append("snapshot_identity_mismatch")
    if not all(type(final.get(key)) is bool for key in ("target_passed", "regression_passed")):
        reasons.append("partition_verdict_unobserved")
    return final, reasons


def _bounded_bytes(path: Path, boundary: Path, limit: int) -> bytes | None:
    if (path.is_symlink() or not path.resolve().is_relative_to(boundary.resolve())
            or not path.is_file() or path.stat().st_size > limit):
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _memory_render_index(directory: Path, plan: dict, assignments: list[dict], issues: list) -> dict | None:
    path = directory / "memory-renders.json"
    notes = _object(plan.get("notes"))
    required = path.exists() or "memory_renders_sha256" in notes or any(
        "render" in _object(row.get("memory")) or "manual" in _object(row.get("memory"))
        or _text(_object(row.get("memory")).get("variant_id")) in _LESSON_BASE_IDS
        or "memory_control" in row for row in assignments)
    if not required:
        return None  # legacy stages retain their original evidence semantics
    raw = _bounded_bytes(path, directory, 1_048_576)
    index = _object(_read(path, directory, issues))
    valid = (raw is not None and notes.get("memory_renders_sha256") == hashlib.sha256(raw).hexdigest()
             and index.get("schema") == "rsi-memory-v1.memory-renders/v1"
             and set(_object(index.get("cells"))) == {row.get("cell_id") for row in assignments})
    for name, key in (("memory-admissions.json", "memory_admissions_sha256"),
                      ("discovery-descriptor.json", "discovery_descriptor_sha256")):
        content = _bounded_bytes(directory / name, directory, 1_048_576)
        valid = valid and content is not None and (
            index.get(key) == notes.get(key) == hashlib.sha256(content).hexdigest())
    if not valid:
        issues.append({"code": "memory_render_index_unproven"})
        return {"status": "unproven"}
    return {"status": "verified", "index": index,
            "admissions": _object(_read(directory / "memory-admissions.json", directory, issues))}


def _stage_task_origin(directory: Path, request: dict, plan: dict, *, seals_valid: bool,
                       issues: list) -> dict:
    """Authored source admission never becomes official or held-out coverage.

    Verify only archived JSON metadata. The runtime admission remains responsible
    for package contents; the reporter never opens its guard or candidate trees.
    """
    origin = {"kind": "benchmark_task_development", "selection_scope": "development",
              "official_benchmark_score_eligible": False, "held_out_confirmation_eligible": False,
              "metadata_verified": seals_valid}
    if "source_package" not in request:
        return origin
    origin.update(kind="target_aware_authored_development", selection_scope="target_aware_development",
                  metadata_verified=False)
    package = _object(request.get("source_package"))
    admission_path = directory / "source-package-admission.json"
    admission_raw = _bounded_bytes(admission_path, directory, 1_048_576)
    admission = _object(_read(admission_path, directory, issues))
    archive = directory / "source-package"
    metadata = {}
    for name in ("package-seal.json", "lineage.json", "qualification/result.json"):
        path = archive / name
        raw = _bounded_bytes(path, directory, 1_048_576)
        metadata[name] = (_object(_read(path, directory, issues)),
                          hashlib.sha256(raw).hexdigest() if raw is not None else None)
    seal, seal_hash = metadata["package-seal.json"]
    lineage, lineage_hash = metadata["lineage.json"]
    qualification, qualification_hash = metadata["qualification/result.json"]
    assignments = _objects(request.get("cells"))
    valid = (seals_valid and admission_raw is not None
             and _object(plan.get("notes")).get("source_package_admission_sha256")
             == hashlib.sha256(admission_raw).hexdigest()
             and admission.get("schema_version") == "rsi-memory-v1.authored-source-package-admission/v1"
             and admission.get("root") == package.get("root")
             and admission.get("package_seal_sha256") == package.get("seal_sha256") == seal_hash
             and seal.get("schema") == "rsi-memory-v1.curriculum-package/v1"
             and admission.get("lineage_sha256") == seal.get("lineage_sha256") == lineage_hash
             and admission.get("qualification_result_sha256") == qualification_hash
             and admission.get("development_only") is True
             and bool(assignments) and all(row.get("role") == "source"
                 and row.get("scenario_id") == admission.get("scenario_id")
                 and row.get("task_id") == admission.get("task_id") for row in assignments)
             and lineage.get("schema") == "rsi-memory-v1.equality-curriculum-lineage/v1"
             and lineage.get("development_only") is True
             and lineage.get("original_score_unchanged") is True
             and lineage.get("reference_solution_used") is False
             and lineage.get("provider_called") is False
             and "target-aware" in (_text(lineage.get("selection")) or "").lower()
             and admission.get("source_revision") == "authored-equality-curriculum-v2:sha256:" + canonical_hash(lineage)
             and qualification.get("schema") == "rsi-memory-v1.curriculum-baseline-admission/v1"
             and qualification.get("status") == "admitted"
             and qualification.get("package_seal_sha256") == seal_hash
             and qualification.get("benchmark_score_eligible") is False
             and qualification.get("provider_called") is False
             and qualification.get("private_output_exported") is False)
    origin.update(metadata_verified=bool(valid),
        metadata_status="verified_archived_authored_admission" if valid else "authored_declared_admission_unproven",
        source_package_root=_text(package.get("root")), package_seal_sha256=_text(package.get("seal_sha256")),
        package_source_revision=_text(admission.get("source_revision")),
        repository=_text(admission.get("repository")) if valid else None,
        metadata_hashes={"admission_sha256": hashlib.sha256(admission_raw).hexdigest()
            if admission_raw is not None else None, "archived_package_seal_sha256": seal_hash,
            "lineage_sha256": lineage_hash, "qualification_sha256": qualification_hash},
        interpretation="Target-aware authored DEVELOPMENT source, separate from original benchmark "
            "tasks and scores. Source formation is not target transfer or held-out confirmation.")
    if not valid:
        issues.append({"code": "authored_source_origin_metadata_unproven"})
    return origin


def _manual_memory_variant(assignment, actual, telemetry, *, directory, root, seal, render_index):
    """Check sealed public metadata without loading snapshots or helper code."""
    cell_id = assignment["cell_id"]
    memory = _object(assignment.get("memory"))
    empty = "memory_control" in assignment
    config = _object(memory.get("manual"))
    entry = _object(render_index["index"]["cells"].get(cell_id))
    prefix = f"memory-renders/{cell_id}/"
    mechanism = "manual-selected-source-v1.empty" if empty else "manual-selected-source-v1"
    if (entry.get("mechanism_id") != mechanism
            or entry.get("renderer_kind") != "verified_manual_source_selection"
            or entry.get("manifest_path") != prefix + "manifest.json"
            or entry.get("body_path") != prefix + "body.txt"):
        raise ValueError
    raw = _bounded_bytes(directory / entry["manifest_path"], directory, 1_048_576)
    body = _bounded_bytes(directory / entry["body_path"], directory, 6000)
    if raw is None or body is None or hashlib.sha256(raw).hexdigest() != entry.get("manifest_sha256"):
        raise ValueError
    manifest = _object(json.loads(raw))
    metadata = _object(manifest.get("render_metadata"))
    body_hash = hashlib.sha256(body).hexdigest()
    helpers = _object(manifest.get("helpers"))
    expected_helpers = {"manual_stage.py", "manual_memory.py", "source_tools_evidence.py"}
    files = _object(manifest.get("files"))
    expected_files = {prefix + "body.txt"}
    if not empty:
        expected_files.update(prefix + name for name in ("original-card.json", "selection.json", "source-evidence.json"))
    if (manifest.get("schema") != "rsi-memory-v1.manual-stage-render/v1"
            or manifest.get("cell") != {**assignment, "dataset": "rsi-development"}
            or set(helpers) != expected_helpers
            or set(files) != expected_files or manifest.get("renderer_helper") != "manual_memory.py"
            or manifest.get("renderer_sha256") != helpers.get("manual_memory.py")
            or metadata.get("schema_version") != "rsi-memory-v1.manual-selected-render/v1"
            or metadata.get("mechanism_id") != mechanism
            or metadata.get("renderer_sha256") != manifest.get("renderer_sha256")
            or metadata.get("tokenizer_id") != manifest.get("tokenizer_id")
            or not _text(manifest.get("tokenizer_id"))
            or _number(manifest.get("proxy_tokens"), integer=True) is None
            or metadata.get("proxy_tokens") != manifest.get("proxy_tokens")
            or metadata.get("byte_count") != manifest.get("byte_count")
            or manifest.get("byte_count") != len(body)
            or metadata.get("token_count_kind") != "caller_frozen_proxy_not_provider_billing"
            or type(metadata.get("max_bytes")) is not int or not 256 <= metadata["max_bytes"] <= 6000
            or type(metadata.get("max_tokens")) is not int or not 16 <= metadata["max_tokens"] <= 1024
            or len(body) > metadata["max_bytes"] or manifest["proxy_tokens"] > metadata["max_tokens"]
            or metadata.get("truncated") is not False
            or not _HEX.fullmatch(str(manifest.get("procedure_sha256")))
            or metadata.get("procedure_sha256") != manifest.get("procedure_sha256")
            or any(manifest.get(key) != entry.get(key) for key in (
                "mechanism_id", "source_memory_sha256", "body_sha256", "body_path", "body_file_sha256"))
            or any(value != body_hash for value in (entry.get("body_sha256"), entry.get("body_file_sha256"),
                                                    metadata.get("body_sha256")))):
        raise ValueError
    verified_contents = {}
    for name, digest in {**helpers, **files}.items():
        content = _bounded_bytes(directory / name, directory, 1_048_576)
        if (not _HEX.fullmatch(str(digest)) or content is None
                or hashlib.sha256(content).hexdigest() != digest
                or name in helpers and _object(seal.get("execution_helpers")).get(name) != digest):
            raise ValueError
        verified_contents[name] = content
    admission = _object(render_index["admissions"].get(cell_id))
    source_task = source_revision = None
    if empty:
        if (assignment.get("arm") != "none" or memory or admission
                or assignment.get("memory_control") != {"variant_id": mechanism, "applicability_prefix": True}
                or entry.get("source_memory_sha256") is not None
                or manifest.get("source_memory_file_sha256") is not None
                or metadata.get("source_memory_sha256") is not None
                or metadata.get("source_evidence_sha256") is not None
                or metadata.get("selection_sha256") is not None or metadata.get("citations") != []
                or metadata.get("applicability_prefix") is not True
                or any(key in entry or key in manifest for key in (
                    "source_evidence_path", "source_evidence_sha256", "selection_path", "selection_file_sha256"))):
            raise ValueError
    else:
        if (assignment.get("arm") not in {"matched", "mismatched"} or "render" in memory
                or admission.get("schema_version") != "rsi-memory-v1.source-admission/v1"
                or admission.get("audience") != "harness_only_never_writer"
                or admission.get("arm") != assignment["arm"]
                or admission.get("target_scenario_id") != assignment["scenario_id"]
                or admission.get("target_task_id") != assignment["task_id"]
                or admission.get("source_memory_file") != memory.get("relative_path")
                or admission.get("source_memory_sha256") != memory.get("sha256")
                or entry.get("source_memory_sha256") != memory.get("sha256")
                or metadata.get("source_memory_sha256") != memory.get("sha256")
                or admission.get("descriptor_sha256") != render_index["index"]["discovery_descriptor_sha256"]
                or not all(admission.get(key) is True for key in (
                    "source_target_passed", "source_regression_passed", "source_cleanup_proven",
                    "source_capture_candidate_unchanged"))):
            raise ValueError
        parts = Path(memory.get("root", "")).parts
        relative = Path(memory.get("relative_path", ""))
        if (parts[:2] != ("artifacts", "rsi-memory-v1") or ".." in parts
                or relative.is_absolute() or ".." in relative.parts or "memories" not in relative.parts):
            raise ValueError
        card_raw = _bounded_bytes(root.joinpath(*parts[2:]) / relative, root, 1_048_576)
        if (card_raw is None or hashlib.sha256(card_raw).hexdigest() != manifest.get("source_memory_file_sha256")
                or files[prefix + "original-card.json"] != manifest.get("source_memory_file_sha256")):
            raise ValueError
        card = _object(json.loads(card_raw))
        payload = _object(card.get("card"))
        source_task, source_revision = admission.get("source_task_id"), admission.get("source_revision")
        if (card.get("content_sha256") != memory["sha256"] or canonical_hash(payload) != memory["sha256"]
                or payload.get("source_task_id") != source_task or payload.get("source_revision") != source_revision):
            raise ValueError
        for name, path_key, hash_key, expected in (
            ("source-evidence.json", "source_evidence_path", "source_evidence_sha256", config.get("source_evidence_sha256")),
            ("selection.json", "selection_path", "selection_file_sha256", _object(config.get("selection")).get("sha256")),
        ):
            if (manifest.get(path_key) != prefix + name or manifest.get(hash_key) != files[prefix + name]
                    or manifest.get(hash_key) != expected):
                raise ValueError
        if (entry.get("source_evidence_path") != manifest["source_evidence_path"]
                or entry.get("source_evidence_sha256") != config.get("source_evidence_sha256")
                or metadata.get("source_evidence_sha256") != config.get("source_evidence_sha256")):
            raise ValueError
        evidence = _object(json.loads(verified_contents[manifest["source_evidence_path"]]))
        source = _object(evidence.get("source"))
        if (evidence.get("source_memory_sha256") != memory["sha256"]
                or evidence.get("source_task_id") != source_task
                or source.get("scenario_id") != admission.get("source_scenario_id")
                or source.get("run_id") != admission.get("source_run_id")
                or source.get("cell_id") != admission.get("source_cell_id")
                or source.get("request_sha256") != admission.get("source_request_sha256")
                or source.get("stage_plan_sha256") != admission.get("source_stage_plan_sha256")
                or source.get("task_entry_snapshot_sha256") != admission.get("source_task_entry_snapshot_sha256")
                or not _objects(evidence.get("attempts"))
                or evidence["attempts"][-1].get("candidate_snapshot_sha256") != admission.get("source_evaluated_snapshot_sha256")):
            raise ValueError
        tools = _object(evidence.get("public_tool_observations"))
        if (bool(tools) != ("public_tools" in config)
                or tools and tools.get("trace_index_sha256") != _object(config["public_tools"]).get("trace_index_sha256")
                or metadata.get("max_bytes") != config.get("max_bytes")
                or metadata.get("max_tokens") != config.get("max_tokens")):
            raise ValueError
        selection = _object(json.loads(verified_contents[manifest["selection_path"]]))
        if (metadata.get("selection_sha256") != canonical_hash(selection)
                or selection.get("source_memory_sha256") != memory["sha256"]
                or selection.get("source_evidence_sha256") != config.get("source_evidence_sha256")
                or selection.get("applicability_prefix") != metadata.get("applicability_prefix")
                or not _objects(metadata.get("citations"))):
            raise ValueError
    if (actual.get("memory_content_sha256") is not None and actual["memory_content_sha256"] != body_hash
            or _object(telemetry.get("delivery")).get("memory_sha256") not in (None, body_hash)):
        raise ValueError
    return {"status": "verified", "mechanism_id": mechanism, "body_sha256": body_hash,
            "source_memory_sha256": entry.get("source_memory_sha256"),
            "source_evidence_sha256": metadata.get("source_evidence_sha256"),
            "selection_sha256": metadata.get("selection_sha256"),
            "applicability_prefix": metadata.get("applicability_prefix"),
            "procedure_sha256": manifest["procedure_sha256"],
            "manifest_sha256": entry["manifest_sha256"], "source_task_id": source_task,
            "source_revision": source_revision, "historical_bank_entries": 0 if empty else 1,
            "source_origin_kind": "none" if empty else "target_aware_authored_development"
                if _object(admission.get("source_package")).get("kind") == "authored_equality_curriculum_v2"
                else "benchmark_task_development",
            "renderer_kind": entry["renderer_kind"], "renderer_helper": "manual_memory.py",
            "renderer_sha256": manifest["renderer_sha256"], "tokenizer_id": manifest["tokenizer_id"],
            "proxy_tokens": manifest["proxy_tokens"], "byte_count": len(body),
            "interpretation": "fixed_generic_procedure_with_empty_history" if empty else
                "analyst_curated_source_excerpts; changes_content_and_representation; not_human_ground_truth"}


def _lesson_memory_variant(assignment, actual, telemetry, *, directory, root, seal, render_index,
                           native_client_id=None):
    """Join the sealed bank/selection archive without exporting lesson contents."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
        concept_overlap,
        read_transferable_memory_card,
    )

    memory = assignment["memory"]
    if (set(memory) != {"variant_id", "cards", "max_bytes", "max_tokens"}
            or memory["variant_id"] not in _LESSON_BASE_IDS
            or type(memory["cards"]) is not list or not 1 <= len(memory["cards"]) <= 16
            or type(memory["max_bytes"]) is not int or not 256 <= memory["max_bytes"] <= 6000
            or type(memory["max_tokens"]) is not int or not 16 <= memory["max_tokens"] <= 16384):
        raise ValueError
    cell_id = assignment["cell_id"]
    variant_id = memory["variant_id"]
    prefix = f"memory-renders/{cell_id}/"
    entry = _object(render_index["index"]["cells"].get(cell_id))
    if (entry.get("mechanism_id") != variant_id
            or entry.get("manifest_path") != prefix + "manifest.json"
            or entry.get("body_path") != prefix + "body.txt"):
        raise ValueError
    raw = _bounded_bytes(directory / entry["manifest_path"], directory, 1_048_576)
    if raw is None or hashlib.sha256(raw).hexdigest() != entry.get("manifest_sha256"):
        raise ValueError
    manifest = _object(json.loads(raw))
    expected_files = {f"card-{i}.json" for i in range(len(memory["cards"]))} | {
        "public-task.txt", "body.txt", "source-admissions.json"}
    if (manifest.get("schema") != "rsi-memory-v1.transferable-lesson-render/v2"
            or manifest.get("cell_id") != cell_id
            or manifest.get("scenario_id") != assignment["scenario_id"]
            or manifest.get("task_id") != assignment["task_id"]
            or manifest.get("mechanism_id") != variant_id
            or manifest.get("render_config") != memory
            or manifest.get("renderer_helper") != "transferable_lessons.py"
            or set(_object(manifest.get("files"))) != expected_files):
        raise ValueError
    helpers = _object(seal.get("execution_helpers"))
    for helper, key in (("transferable_lessons.py", "renderer_sha256"),
                        ("lesson_stage.py", "stage_helper_sha256")):
        content = _bounded_bytes(directory / helper, directory, 1_048_576)
        if (content is None or hashlib.sha256(content).hexdigest()
                != manifest.get(key) or helpers.get(helper) != manifest.get(key)):
            raise ValueError
    archived = {}
    for name, digest in manifest["files"].items():
        content = _bounded_bytes(directory / prefix / name, directory, 1_048_576)
        if content is None or not _HEX.fullmatch(str(digest)) or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError
        archived[name] = content
    admission = _object(render_index["admissions"].get(cell_id))
    if (admission.get("schema") != "rsi-memory-v1.transferable-bank-admission/v2"
            or json.loads(archived["source-admissions.json"]) != admission
            or type(admission.get("cards")) is not list
            or len(admission["cards"]) != len(memory["cards"])):
        raise ValueError
    metadata = _object(manifest.get("render_metadata"))
    body_hash = hashlib.sha256(archived["body.txt"]).hexdigest()
    public_hash = hashlib.sha256(archived["public-task.txt"]).hexdigest()
    selected_ids = metadata.get("selected_memory_ids")
    if (metadata.get("schema_version") != "rsi-memory-v1.transferable-lessons-render/v2"
            or metadata.get("variant_id") != variant_id
            or metadata.get("renderer_sha256") != manifest["renderer_sha256"]
            or metadata.get("body_sha256") != manifest.get("body_sha256")
            or metadata["body_sha256"] != entry.get("body_sha256")
            or metadata["body_sha256"] != body_hash
            or metadata.get("public_task_sha256") != manifest.get("public_task_sha256")
            or metadata["public_task_sha256"] != public_hash
            or metadata.get("bank_sha256") != entry.get("bank_sha256")
            or metadata.get("max_bytes") != memory["max_bytes"]
            or metadata.get("max_tokens") != memory["max_tokens"]
            or metadata.get("max_selected_cards") != 2 or metadata.get("truncated") is not False
            or metadata.get("byte_count") != len(archived["body.txt"])
            or metadata["byte_count"] > memory["max_bytes"]
            or _number(metadata.get("proxy_tokens"), integer=True) is None
            or metadata["proxy_tokens"] > memory["max_tokens"]
            or not _text(metadata.get("tokenizer_id"))
            or metadata.get("token_count_kind") != "caller_frozen_proxy_not_provider_billing"
            or type(selected_ids) is not list or len(selected_ids) > 2
            or len(set(selected_ids)) != len(selected_ids)
            or selected_ids != entry.get("selected_memory_ids")
            or type(manifest.get("exposed")) is not bool
            or manifest["exposed"] is not metadata.get("exposed")
            or manifest["exposed"] is not entry.get("exposed")
            or manifest["exposed"] is not bool(selected_ids)
            or bool(archived["body.txt"]) is not bool(selected_ids)):
        raise ValueError
    module_relative = "experiment_orchestrator/memory_probe_memory_v2.py"
    request_raw = _bounded_bytes(directory / "request.json", directory, 1_048_576)
    request = _object(json.loads(request_raw))
    stage = request.get("stage")
    if type(stage) is not str or not _COMPONENT.fullmatch(stage):
        raise ValueError
    implementation_path = directory / stage / "implementation.json"
    implementation_raw = _bounded_bytes(implementation_path, directory, 1_048_576)
    if implementation_raw is None:
        raise ValueError
    implementation = _object(json.loads(implementation_raw))
    module_raw = _bounded_bytes(implementation_path.parent / "implementation-source" / module_relative,
                                directory, 1_048_576)
    if (implementation.get("schema_version") != "memory-probe-local-implementation-v1"
            or implementation.get("source_archive") != "implementation-source"
            or module_raw is None or hashlib.sha256(module_raw).hexdigest()
            != _object(implementation.get("files")).get(module_relative)
            or metadata.get("lesson_module_sha256") != hashlib.sha256(module_raw).hexdigest()):
        raise ValueError
    records, cards, bank = metadata.get("admitted_cards"), [], []
    if type(records) is not list or len(records) != len(memory["cards"]):
        raise ValueError
    query = archived["public-task.txt"].decode("utf-8")
    selected_hashes = {}
    for index, (spec, proof, record) in enumerate(zip(memory["cards"], admission["cards"], records)):
        if type(spec) is not dict or set(spec) != {"root", "relative_path", "sha256"}:
            raise ValueError
        parts, relative = Path(spec["root"]).parts, Path(spec["relative_path"])
        if (parts[:2] != ("artifacts", "rsi-memory-v1") or ".." in parts
                or Path(spec["root"]).is_absolute() or relative.is_absolute()
                or ".." in relative.parts or "memories" not in relative.parts):
            raise ValueError
        source_root = root.joinpath(*parts[2:])
        original = _bounded_bytes(source_root / relative, root, 6500)
        if original != archived[f"card-{index}.json"]:
            raise ValueError
        card = read_transferable_memory_card(source_root, str(relative))
        if (card.content_sha256 != spec["sha256"]
                or proof.get("schema_version") != "rsi-memory-v1.transferable-source-admission/v2"
                or proof.get("capture_format") != "transferable-lesson-v2"
                or proof.get("selection_rule") != "public_concept_overlap"
                or proof.get("audience") != "harness_only_never_writer"
                or proof.get("arm") != assignment["arm"]
                or proof.get("target_scenario_id") != assignment["scenario_id"]
                or proof.get("target_task_id") != assignment["task_id"]
                or proof.get("source_memory_file") != spec["relative_path"]
                or proof.get("source_memory_sha256") != card.content_sha256
                or proof.get("source_task_id") != card.source_task_id
                or proof.get("source_revision") != card.source_revision
                or proof.get("descriptor_sha256") != render_index["index"]["discovery_descriptor_sha256"]
                or not all(proof.get(key) is True for key in (
                    "source_target_passed", "source_regression_passed", "source_cleanup_proven",
                    "source_capture_candidate_unchanged"))):
            raise ValueError
        hits = list(concept_overlap(card, query))
        selected = card.memory_id in selected_ids
        reason = record.get("exclusion_reason")
        if (set(record) != {"memory_id", "source_task_id", "source_revision", "card_sha256",
                           "matched_concepts", "selected", "exclusion_reason"}
                or record.get("memory_id") != card.memory_id
                or record.get("source_task_id") != card.source_task_id
                or record.get("source_revision") != card.source_revision
                or record.get("card_sha256") != card.content_sha256
                or record.get("matched_concepts") != hits
                or record.get("selected") is not selected
                or (selected and (not hits or reason is not None))
                or (not selected and reason not in {"zero_concept_overlap", "budget", "selection_limit"})
                or (not hits and reason != "zero_concept_overlap")
                or (hits and reason == "zero_concept_overlap")):
            raise ValueError
        bank.append({"memory_id": card.memory_id, "source_task_id": card.source_task_id,
                     "source_revision": card.source_revision, "card_sha256": card.content_sha256})
        cards.append(card)
        if selected:
            selected_hashes[card.memory_id] = card.content_sha256
    if (len({card.memory_id for card in cards}) != len(cards)
            or metadata["bank_sha256"] != canonical_hash(bank)
            or set(selected_ids) != set(selected_hashes)
            or metadata.get("selected_card_sha256s") != [selected_hashes[key] for key in selected_ids]):
        raise ValueError
    for field, reason in (("dropped_zero_overlap_ids", "zero_concept_overlap"),
                          ("dropped_budget_ids", "budget"),
                          ("dropped_selection_limit_ids", "selection_limit")):
        recorded = metadata.get(field)
        expected = {record["memory_id"] for record in records if record["exclusion_reason"] == reason}
        if type(recorded) is not list or len(recorded) != len(set(recorded)) or set(recorded) != expected:
            raise ValueError
    delivery = _object(telemetry.get("delivery"))
    delivery_body_hash = delivery.get("body_sha256" if native_client_id == "claude2185-lessons-v1"
                                      else "memory_sha256")
    if manifest["exposed"]:
        if actual and actual.get("memory_content_sha256") != body_hash:
            raise ValueError
        if actual.get("status") == "completed" and (
                delivery_body_hash != body_hash
                or delivery.get("assigned") is not True or delivery.get("exposed") is not True):
            raise ValueError
        if delivery_body_hash is not None and delivery_body_hash != body_hash:
            raise ValueError
    else:
        if metadata["proxy_tokens"] != 0 or actual.get("memory_content_sha256") is not None:
            raise ValueError
        if telemetry and (delivery.get("status") != "not_assigned"
                or delivery.get("assigned") is not False or delivery.get("exposed") is not False
                or delivery.get("memory_sha256") is not None
                or (native_client_id != "claude2185-lessons-v1"
                    and delivery.get("forwarded_injection_request_count") != 0)):
            raise ValueError
    return {"status": "verified", "mechanism_id": variant_id
            if manifest["exposed"] else variant_id + ".empty",
            "body_sha256": body_hash if manifest["exposed"] else None,
            "rendered_body_sha256": body_hash, "bank_sha256": metadata["bank_sha256"],
            "source_memory_sha256": None, "manifest_sha256": entry["manifest_sha256"],
            "admitted_cards": records, "selected_memory_ids": selected_ids,
            "selected_card_sha256s": metadata["selected_card_sha256s"],
            "selection_nonempty": manifest["exposed"], "renderer_helper": "transferable_lessons.py",
            "renderer_sha256": manifest["renderer_sha256"],
            "lesson_module_sha256": metadata["lesson_module_sha256"],
            "public_task_sha256": public_hash, "tokenizer_id": metadata["tokenizer_id"],
            "proxy_tokens": metadata["proxy_tokens"], "byte_count": metadata["byte_count"],
            "source_origin_kind": "benchmark_task_development",
            "interpretation": "transferable_lesson_development; disclosed_sympy_design; not_held_out_evidence"}


def _legacy_pilot_admission(admission, memory, assignment, directory, root, seal):
    """Accept only the original pilot bridge, preserving its historical confounds."""
    from tools.rsi_memory_study.legacy_source import (
        PILOT_MEMORY, PILOT_MEMORY_SHA256, PILOT_PLAN_SEAL, PILOT_ROOT, PILOT_RUN,
        _CAPTURE, _ISSUE, _PINNED_METADATA, _PREFIX,
    )
    if (memory != {"root": PILOT_ROOT, "relative_path": PILOT_MEMORY,
                   "sha256": PILOT_MEMORY_SHA256, "legacy_pilot": True}
            or type(memory["legacy_pilot"]) is not bool
            or (assignment["scenario_id"], assignment["task_id"], assignment["arm"])
            != ("swe-context-sympy-10", "rel-19484", "matched")
            or admission.get("schema_version") != "rsi-memory-v1.legacy-pilot-source-admission/v1"
            or admission.get("audience") != "harness_only_never_writer"
            or admission.get("legacy_pilot") is not True
            or admission.get("development_only") is not True
            or admission.get("qualification_not_claimed") is not True
            or admission.get("source_origin_kind") != "legacy_pilot_capture_development_only"
            or admission.get("source_root") != PILOT_ROOT
            or admission.get("source_memory_file") != PILOT_MEMORY
            or admission.get("source_memory_sha256") != PILOT_MEMORY_SHA256
            or admission.get("source_memory_id") != PILOT_RUN + "-memory"
            or admission.get("source_run_id") != PILOT_RUN
            or admission.get("source_plan_seal") != PILOT_PLAN_SEAL
            or admission.get("source_task_id") != "exp-19487"
            or admission.get("source_scenario_id") != "swe-context-sympy-10"
            or admission.get("target_scenario_id") != assignment["scenario_id"]
            or admission.get("target_task_id") != assignment["task_id"]
            or admission.get("arm") != assignment["arm"]
            or not all(admission.get(key) is True for key in (
                "source_target_passed", "source_regression_passed", "source_cleanup_proven",
                "source_capture_candidate_unchanged"))
            or admission.get("source_budget") != {"model": "gpt-5.6-sol", "diagnostic_effort": "medium",
                "writer_effort": "low", "diagnostic_seconds": 300, "capture_seconds": 90}
            or type(admission.get("confounds")) is not list or not admission["confounds"]
            or not all(_text(text) for text in admission["confounds"])):
        raise ValueError
    helper = _bounded_bytes(directory / "legacy_source.py", directory, 1_048_576)
    if helper is None or hashlib.sha256(helper).hexdigest() != _object(seal.get("execution_helpers")).get("legacy_source.py"):
        raise ValueError
    source_root = root.parent / "memory-probe-v1" / "20260918-pilot-001"
    keys = {"plan.json": "source_plan_file_sha256", "report.json": "source_report_sha256",
            "implementation.json": "source_implementation_sha256",
            _PREFIX + "/telemetry.json": "source_telemetry_sha256",
            _PREFIX + "/probe-binding.json": "source_binding_sha256",
            _CAPTURE: "source_capture_sha256", _ISSUE: "source_public_spec_sha256",
            PILOT_MEMORY: None}
    for relative, key in keys.items():
        raw = _bounded_bytes(source_root / relative, root.parent, 1_048_576)
        if (raw is None or hashlib.sha256(raw).hexdigest() != _PINNED_METADATA[relative]
                or (key is not None and admission.get(key) != _PINNED_METADATA[relative])):
            raise ValueError
    if (admission.get("source_capture_after_snapshot_sha256")
            != admission.get("source_evaluated_snapshot_sha256")
            or not all(_HEX.fullmatch(str(admission.get(key))) for key in (
                "source_task_entry_snapshot_sha256", "source_evaluated_snapshot_sha256"))):
        raise ValueError
    return source_root


def _memory_variant(
    assignment: dict, actual: dict, telemetry: dict, *, directory: Path, root: Path,
    seal: dict, render_index: dict | None, issues: list, native_client_id=None,
) -> dict:
    """Release finite mechanism/body identities only after verifying their seals."""
    if render_index is None:
        return {"status": "legacy_no_render_index", "source_memory_sha256":
                _text(_object(assignment.get("memory")).get("sha256"))}
    failure = {"status": "unproven", "source_memory_sha256":
               _text(_object(assignment.get("memory")).get("sha256"))}
    cell_id = assignment["cell_id"]
    try:
        if render_index["status"] != "verified":
            raise ValueError
        if "memory_control" in assignment or "manual" in _object(assignment.get("memory")):
            return _manual_memory_variant(assignment, actual, telemetry, directory=directory,
                root=root, seal=seal, render_index=render_index)
        if _object(assignment.get("memory")).get("variant_id") in _LESSON_BASE_IDS:
            return _lesson_memory_variant(assignment, actual, telemetry, directory=directory,
                root=root, seal=seal, render_index=render_index, native_client_id=native_client_id)
        entry = _object(render_index["index"]["cells"].get(cell_id))
        memory = _object(assignment.get("memory"))
        if not memory:
            if entry != {"mechanism_id": "none", "body_sha256": None, "source_memory_sha256": None}:
                raise ValueError
            return {"status": "verified", "mechanism_id": "none", "body_sha256": None,
                    "source_memory_sha256": None}
        prefix = f"memory-renders/{cell_id}/"
        if entry.get("manifest_path") != prefix + "manifest.json" or entry.get("body_path") != prefix + "body.txt":
            raise ValueError
        manifest_raw = _bounded_bytes(directory / entry["manifest_path"], directory, 1_048_576)
        body_raw = _bounded_bytes(directory / entry["body_path"], directory, 6000)
        if manifest_raw is None or body_raw is None or hashlib.sha256(manifest_raw).hexdigest() != entry.get("manifest_sha256"):
            raise ValueError
        manifest = _object(json.loads(manifest_raw))
        body_hash = hashlib.sha256(body_raw).hexdigest()
        helper = {"native_original_card_prompt": "run_stage.py",
                  "verified_source_renderer": "mechanisms.py"}.get(manifest.get("renderer_kind"))
        helper_raw = _bounded_bytes(directory / helper, directory, 1_048_576) if helper else None
        mechanism = manifest.get("mechanism_id")
        expected_mechanism = _object(memory.get("render")).get("variant_id", "original-card-v1")
        if (manifest.get("schema") != "rsi-memory-v1.memory-render-manifest/v1"
                or manifest.get("cell_id") != cell_id or mechanism not in _RENDER_IDS
                or mechanism != expected_mechanism or manifest.get("render_config") != memory.get("render")
                or manifest.get("renderer_helper") != helper or helper_raw is None
                or manifest.get("renderer_sha256") != hashlib.sha256(helper_raw).hexdigest()
                or _object(seal.get("execution_helpers")).get(helper) != manifest.get("renderer_sha256")
                or manifest.get("byte_count") != len(body_raw)
                or _number(manifest.get("proxy_tokens"), integer=True) is None
                or not _text(manifest.get("tokenizer_id"))
                or any(manifest.get(key) != entry.get(key) for key in (
                    "mechanism_id", "source_memory_sha256", "body_sha256", "body_path", "body_file_sha256"))
                or entry.get("body_sha256") != body_hash or entry.get("body_file_sha256") != body_hash
                or entry.get("source_memory_sha256") != memory.get("sha256")):
            raise ValueError
        if ((manifest["renderer_kind"] == "native_original_card_prompt")
                != (memory.get("render") is None)):
            raise ValueError
        metadata = _object(manifest.get("render_metadata"))
        if (metadata.get("variant_id") != mechanism
                or metadata.get("proxy_tokens") != manifest["proxy_tokens"]
                or metadata.get("tokenizer_id") != manifest["tokenizer_id"]
                or any(metadata[key] != value for key, value in (
                    ("body_sha256", body_hash), ("source_memory_sha256", memory["sha256"]),
                    ("renderer_sha256", manifest["renderer_sha256"])) if key in metadata)):
            raise ValueError
        admission = _object(render_index["admissions"].get(cell_id))
        legacy = memory.get("legacy_pilot") is True
        if legacy:
            source_root = _legacy_pilot_admission(admission, memory, assignment,
                                                 directory, root, seal)
        elif (admission.get("schema_version") != "rsi-memory-v1.source-admission/v1"
                or admission.get("audience") != "harness_only_never_writer"
                or admission.get("arm") != assignment["arm"]
                or admission.get("target_scenario_id") != assignment["scenario_id"]
                or admission.get("target_task_id") != assignment["task_id"]
                or admission.get("source_memory_sha256") != memory["sha256"]
                or admission.get("source_memory_file") != memory.get("relative_path")
                or admission.get("descriptor_sha256") != render_index["index"]["discovery_descriptor_sha256"]
                or not all(admission.get(key) is True for key in (
                    "source_target_passed", "source_regression_passed", "source_cleanup_proven",
                    "source_capture_candidate_unchanged"))):
            raise ValueError
        source_parts = Path(memory.get("root", "")).parts
        relative = Path(memory.get("relative_path", ""))
        if not legacy:
            if (source_parts[:2] != ("artifacts", "rsi-memory-v1") or ".." in source_parts
                    or relative.is_absolute() or ".." in relative.parts or "memories" not in relative.parts):
                raise ValueError
            source_root = root.joinpath(*source_parts[2:])
        card_raw = _bounded_bytes(source_root / relative, root.parent if legacy else root, 1_048_576)
        if card_raw is None or hashlib.sha256(card_raw).hexdigest() != manifest.get("source_memory_file_sha256"):
            raise ValueError
        card = _object(json.loads(card_raw))
        if card.get("content_sha256") != memory["sha256"] or canonical_hash(card.get("card")) != memory["sha256"]:
            raise ValueError
        payload = _object(card.get("card"))
        if (admission.get("source_task_id") != payload.get("source_task_id")
                or admission.get("source_revision") != payload.get("source_revision")):
            raise ValueError
        if memory.get("render") is not None:
            if entry.get("source_evidence_path") != prefix + "source-evidence.json":
                raise ValueError
            evidence_raw = _bounded_bytes(directory / entry["source_evidence_path"], directory, 196608)
            evidence_hash = hashlib.sha256(evidence_raw).hexdigest() if evidence_raw is not None else None
            if (not evidence_hash or evidence_hash != entry.get("source_evidence_sha256")
                    or evidence_hash != manifest.get("source_evidence_sha256")
                    or manifest.get("source_evidence_path") != entry["source_evidence_path"]
                    or evidence_hash != memory["render"].get("source_evidence_sha256")):
                raise ValueError
        if (actual.get("memory_content_sha256") is not None
                and actual["memory_content_sha256"] != body_hash):
            raise ValueError
        delivery_hash = _object(telemetry.get("delivery")).get("memory_sha256")
        if delivery_hash is not None and delivery_hash != body_hash:
            raise ValueError
        authored_source = _object(admission.get("source_package")).get("kind") == "authored_equality_curriculum_v2"
        return {"status": "verified", "mechanism_id": mechanism, "body_sha256": body_hash,
                "source_memory_sha256": memory["sha256"], "manifest_sha256": entry["manifest_sha256"],
                "source_task_id": admission["source_task_id"], "source_revision": admission["source_revision"],
                "source_origin_kind": "legacy_pilot_capture_development_only" if legacy else
                    "target_aware_authored_development" if authored_source else "benchmark_task_development",
                **({"source_budget": admission["source_budget"], "confounds": admission["confounds"],
                    "development_only": True, "qualification_not_claimed": True} if legacy else {}),
                "renderer_kind": manifest["renderer_kind"], "renderer_helper": helper,
                "renderer_sha256": manifest["renderer_sha256"],
                "tokenizer_id": manifest["tokenizer_id"], "proxy_tokens": manifest["proxy_tokens"],
                "byte_count": manifest["byte_count"],
                "interpretation": "original_source_card" if mechanism == "original-card-v1"
                    else "changes_source_content_and_representation; not_a_pure_format_comparison"}
    except (ValueError, KeyError, TypeError, AttributeError):
        issues.append({"code": "memory_render_evidence_unproven", "cell_id": cell_id})
        return failure


def _budget_policy(
    document: dict, plan: dict, request: dict, *, seals_valid: bool,
    document_file_sha256: str | None,
) -> dict | None:
    """Validate the entire policy; never round-trip an incomplete projection."""
    expected = {"schema", "profile_content_sha256", "attempt_policy", "attempt_policy_sha256",
                "diagnostic_no_progress_seconds", "source_seconds", "reader_seconds",
                "source_max_attempts", "target_max_attempts", "capture_seconds",
                "evaluation_seconds"}
    if (not seals_valid or set(document) != expected
            or document.get("schema") != "rsi-memory-v1.effective-policy/v1"
            or not isinstance(document.get("profile_content_sha256"), str)
            or not _HEX.fullmatch(document["profile_content_sha256"])
            or document["profile_content_sha256"] != plan.get("base_gateway_profile_sha256")):
        return None
    budget = _object(plan.get("budget"))
    committed_hash = _object(plan.get("notes")).get("budget_evidence_sha256")
    if committed_hash is not None and committed_hash != document_file_sha256:
        return None
    fields = {"source_seconds": "source_timeout_seconds",
              "reader_seconds": "reader_timeout_seconds",
              "source_max_attempts": "source_max_attempts",
              "capture_seconds": "capture_timeout_seconds",
              "evaluation_seconds": "evaluation_timeout_seconds"}
    if (any(type(document.get(key)) is not int or document[key] <= 0
            or document[key] != budget.get(plan_key) for key, plan_key in fields.items())
            or type(document.get("diagnostic_no_progress_seconds")) is not int
            or document["diagnostic_no_progress_seconds"] <= 0
            or type(document.get("target_max_attempts")) is not int
            or document["target_max_attempts"] != 1
            or any(document.get(key) != request.get(key)
                   for key in ("source_seconds", "reader_seconds", "evaluation_seconds"))
            or document["source_max_attempts"] != request.get("source_attempts")):
        return None
    try:
        policy = parse_attempt_gateway_policy_payload(document["attempt_policy"])
    except (TypeError, ValueError):
        return None
    if policy.canonical_sha256 != document["attempt_policy_sha256"]:
        return None
    # A future policy schema must be rejected by the parser until every new
    # dimension is understood, rather than silently omitted from this hash.
    if json.loads(policy.canonical_bytes) != document["attempt_policy"]:
        return None
    return document


def _budget_evidence(role: str, plan: dict, verified: dict | None) -> tuple[BudgetEvidence, dict]:
    budget = _object(plan.get("budget"))
    field = "source_timeout_seconds" if role == "source" else "reader_timeout_seconds"
    seconds = _number(budget.get(field))
    if verified is None:
        return BudgetEvidence(seconds_limit=seconds), {}
    constraints = {
        "attempt_policy": verified["attempt_policy"],
        "diagnostic_seconds_per_attempt": verified["source_seconds" if role == "source"
                                                    else "reader_seconds"],
        "diagnostic_no_progress_seconds": verified["diagnostic_no_progress_seconds"],
        "max_diagnostic_attempts": verified["source_max_attempts" if role == "source"
                                              else "target_max_attempts"],
        "capture_seconds": verified["capture_seconds"] if role == "source" else None,
        "capture_enabled": plan.get("success_capture") if role == "source" else False,
        "evaluation_seconds": verified["evaluation_seconds"],
        "campaign_total_wall_seconds": budget.get("total_wall_seconds"),
        "max_memory_chars": budget.get("max_memory_chars"),
    }
    if (type(constraints["campaign_total_wall_seconds"]) is not int
            or constraints["campaign_total_wall_seconds"] <= 0
            or type(constraints["max_memory_chars"]) is not int
            or constraints["max_memory_chars"] <= 0
            or (role == "source" and type(constraints["capture_enabled"]) is not bool)):
        return BudgetEvidence(seconds_limit=seconds), {}
    requests = _object(verified["attempt_policy"].get("model")).get(
        "max_provider_requests_per_attempt")
    token_limit = _object(verified["attempt_policy"].get("budget")).get("token_limit")
    return BudgetEvidence(
        signature=canonical_hash(constraints), seconds_limit=seconds,
        request_limit=requests, token_limit=token_limit,
    ), constraints


def _normal_model_stop(actual: dict, telemetry: dict, constraints: dict) -> tuple[str, list[str]]:
    """Require the typed stop and all four successful ownership-close steps."""
    if actual.get("status") not in {"timeout", "budget_exhausted"}:
        return "unknown", ["not_a_model_budget_stop"]
    if not constraints:
        return "unknown", ["effective_budget_unproven"]
    if (actual.get("cleanup_proven") is not True or telemetry.get("cleanup_proven") is not True
            or telemetry.get("infrastructure_failure") is True
            or telemetry.get("exception_type") or telemetry.get("exception_frames")
            or telemetry.get("diagnostic_failure_type") not in {
                None, "NoneType", "AgentPhasePauseRequested"}):
        return "unknown", ["cleanup_or_infrastructure_evidence_unproven"]
    delivery = _object(telemetry.get("delivery"))
    if (delivery.get("status") == "intervention_error" or delivery.get("error")
            or delivery.get("observation_error")):
        return "unknown", ["memory_intervention_invalid"]
    phases = [phase for phase in _objects(telemetry.get("phases"))
              if phase.get("stage") == "diagnostic"]
    phase = phases[-1] if phases else {}
    if phase.get("result") != "DiagnosticStopped":
        return "unknown", ["typed_diagnostic_stop_missing_or_blocked"]
    stop_raw = dict(_object(phase.get("stop_evidence")))
    lifecycle_raw = dict(_object(phase.get("stop_lifecycle")))
    try:
        stop_raw["reason"] = AgentPhaseStopReason(stop_raw.get("reason"))
        kind = stop_raw.get("last_trusted_progress_kind")
        stop_raw["last_trusted_progress_kind"] = TrustedProgressKind(kind) if kind else None
        stop = AgentPhaseStopEvidence(**stop_raw)
        if lifecycle_raw.pop("completed", True) is not True:
            return "unknown", ["stop_lifecycle_incomplete"]
        steps = []
        for raw in _objects(lifecycle_raw.pop("steps", None)):
            values = dict(raw)
            values["step"] = DiagnosticControlStep(values.get("step"))
            values["status"] = DiagnosticControlStepStatus(values.get("status"))
            steps.append(DiagnosticControlStepEvidence(**values))
        lifecycle = DiagnosticStopLifecycleEvidence(steps=tuple(steps), **lifecycle_raw)
    except (TypeError, ValueError):
        return "unknown", ["stop_or_lifecycle_proof_invalid"]
    if (not lifecycle.completed or lifecycle.aggregate_started_monotonic < stop.stopped_monotonic
            or stop.absolute_timeout_seconds != constraints["diagnostic_seconds_per_attempt"]
            or stop.no_progress_timeout_seconds != min(
                constraints["diagnostic_no_progress_seconds"], stop.absolute_timeout_seconds - 1)
            or len(phases) > constraints["max_diagnostic_attempts"]):
        return "unknown", ["stop_lifecycle_or_policy_mismatch"]
    goal = _object(telemetry.get("goal"))
    observed = _object(goal.get("budget"))
    payload = {key: value for key, value in observed.items() if key != "status"}
    try:
        goal_budget = validate_goal_evidence(json.dumps(payload, allow_nan=False))
    except (TypeError, ValueError):
        goal_budget = {}
    maximum = _number(observed.get("max_model_requests"), integer=True)
    forwarded = _number(observed.get("forwarded_model_requests"), integer=True)
    if (actual.get("status") == "budget_exhausted"
            and actual.get("failure_reason") == goal.get("stop_reason") == "model_request_limit"
            and observed.get("status") == "observed" and goal_budget
            and goal_budget["max_model_wall_seconds"] == goal.get("max_total_seconds")
            and maximum is not None and maximum > 0
            and maximum == _number(goal.get("max_model_requests"), integer=True)
            and maximum <= constraints["max_diagnostic_attempts"]
            * constraints["attempt_policy"]["model"]["max_provider_requests_per_attempt"]
            and forwarded == maximum and observed.get("remaining_model_requests") == 0
            and observed.get("request_limit_reached") is True):
        return "model_request_budget", []
    return "model_deadline", []


def _completion_budget_status(actual: dict, telemetry: dict, constraints: dict) -> bool | None:
    """Positive completion evidence covers the published task phase budgets."""
    if not constraints:
        return None
    phases = _objects(telemetry.get("phases"))
    diagnostics = [phase for phase in phases if phase.get("stage") == "diagnostic"]
    if not diagnostics:
        return None
    if len(diagnostics) > constraints["max_diagnostic_attempts"]:
        return False
    capture_required = constraints["capture_enabled"] and all(
        actual.get(key) is True for key in ("target_pass", "regression_pass"))
    captures = [phase for phase in phases if phase.get("stage") == "capture"]
    evaluations = [phase for phase in phases if phase.get("stage") == "evaluation"]
    if len(evaluations) != len(diagnostics) or (capture_required and len(captures) != 1):
        return None
    if captures and not constraints["capture_enabled"]:
        return False
    for phase in diagnostics + captures + evaluations:
        stage = phase["stage"]
        limit = (constraints["diagnostic_seconds_per_attempt"] if stage == "diagnostic" else
                 constraints["capture_seconds"] if stage == "capture" else
                 constraints["evaluation_seconds"])
        elapsed = _number(phase.get("elapsed_seconds"))
        if elapsed is None or limit is None:
            return None
        if elapsed > limit:
            # Observer wall time can include return/sealing overhead after a
            # typed pre-deadline completion. It is not proof of a late model.
            return None
        if phase.get("result") != (
            "CandidateCompleted" if stage == "diagnostic" else "LearningOperationCompleted"
        ):
            return None
        if stage != "evaluation":
            gateway = _object(phase.get("gateway_runtime"))
            requests = _number(gateway.get("model_request_count"), integer=True)
            if gateway.get("status") != "observed" or requests is None:
                return None
            maximum = constraints["attempt_policy"]["model"]["max_provider_requests_per_attempt"]
            if requests > maximum:
                return False
    elapsed = _number(actual.get("elapsed_seconds"))
    if elapsed is None:
        return None
    return elapsed <= constraints["campaign_total_wall_seconds"]


def _phase_records(run_id: str, role: str, telemetry: dict) -> list[dict]:
    result = []
    for index, phase in enumerate(_objects(telemetry.get("phases")), 1):
        stage = phase.get("stage")
        gateway = _object(phase.get("gateway_runtime"))
        model, effort, observation = _gateway_identity([gateway])
        phase_role = (role + "_solver" if stage == "diagnostic" else
                      "source_writer_capture" if stage == "capture" and role == "source" else
                      "unexpected_writer_capture" if stage == "capture" else
                      "evaluation" if stage == "evaluation" else
                      "cleanup" if stage == "close" else "other")
        usage = {
            field: _number(gateway.get(field), integer=field != "cost_usd")
            if gateway.get("status") == "observed" else None
            for field in _USAGE
        }
        result.append({"run_id": run_id, "phase_index": index, "stage": stage,
                       "role": phase_role, "result": phase.get("result"),
                       "elapsed_seconds": _number(phase.get("elapsed_seconds")),
                       "model_usage_applicable": stage in {"diagnostic", "capture"},
                       "model": model, "observed_effort": effort, "usage": usage,
                       "wire_parameters": {
                           key: value for key, value in _object(gateway.get("parameters")).items()
                           if key in {"reasoning_effort", "effort", "thinking_budget_tokens",
                                      "thinking_type", "max_tokens", "max_output_tokens",
                                      "parallel_tool_calls", "reasoning_context", "verbosity"}
                       }, **observation})
    return result


def _delivery_observation(telemetry: dict) -> dict:
    """Retain timing observations without claiming memory use or task benefit."""
    delivery = _object(telemetry.get("delivery"))
    if (_object(telemetry.get("native_client")).get("client_id") == "claude2185-lessons-v1"
            and delivery.get("delivery_channel") == "native_argument_messages_observed"):
        return {"provenance": "passive_native_argument_messages_observation",
            **{key: _text(delivery.get(key)) for key in ("status", "delivery_channel",
                "body_sha256", "context_sha256", "native_input_sha256", "base_input_sha256")},
            **{key: delivery.get(key) if type(delivery.get(key)) is bool else None
               for key in ("assigned", "exposed")},
            **{key: _number(delivery.get(key), integer=True) for key in (
                "observed_request_count", "prepared_request_count", "committed_request_count",
                "response_started_count", "response_completed_count", "closed_request_count",
                "first_inference_sequence", "first_committed_sequence", "history_anchor_checks")},
            "forwarded_injection_request_count": None,
            "gateway_injection": "not_applicable"}
    return {"provenance": "harness_timing_observation",
        **{key: _text(delivery.get(key)) for key in (
            "status", "application_status", "memory_sha256", "injected_text_sha256", "injection_channel")},
        **{key: delivery.get(key) if type(delivery.get(key)) is bool else None
           for key in ("assigned", "exposed")},
        **{key: _number(delivery.get(key), integer=True) for key in (
            "observed_request_count", "forwarded_injection_request_count", "first_exposure_request_sequence")}}


def _source_capture_format_observation(assignment, actual, telemetry, *, directory, request, plan, issues):
    """Keep write-back identity and LOW writer observations apart from solving."""
    if assignment["role"] != "source":
        return {"status": "not_applicable"}
    declared = request.get("capture_format", "original-card-v1")
    if declared == "original-card-v1" and "capture_format" not in request:
        return {"status": "legacy_default_v1", "declared_format": declared}
    result = {"status": "unproven", "declared_format": declared,
              "runtime_format": telemetry.get("capture_format", "original-card-v1"),
              "source_solver_and_writer_are_separate_phases": True}
    try:
        if (declared not in {"original-card-v1", "transferable-lesson-v2"}
                or _object(plan.get("notes")).get("capture_format") != declared):
            raise ValueError
        if not actual or actual.get("status") in {"not_started", "running"}:
            return {**result, "status": "awaiting_source_completion"}
        if result["runtime_format"] != declared:
            raise ValueError
        phases = [phase for phase in _objects(telemetry.get("phases")) if phase.get("stage") == "capture"]
        if not all(actual.get(key) is True for key in ("target_pass", "regression_pass")):
            if actual.get("memory_file"):
                raise ValueError
            return {**result, "status": "source_not_safe_no_card", "capture_phases": len(phases)}
        if declared == "original-card-v1":
            return {**result, "status": "verified_declared_v1", "capture_phases": len(phases)}
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
            MEMORY_SCHEMA_V2,
            read_transferable_memory_card,
        )
        relative = actual.get("memory_file")
        if (type(relative) is not str or Path(relative).is_absolute() or ".." in Path(relative).parts
                or len(phases) != 1 or phases[0].get("result") != "LearningOperationCompleted"
                or telemetry.get("capture_candidate_unchanged") is not True):
            raise ValueError
        card = read_transferable_memory_card(directory, relative)
        captured = _object(telemetry.get("capture_card"))
        expected = {"schema": MEMORY_SCHEMA_V2, "memory_id": card.memory_id,
                    "content_sha256": card.content_sha256, "source_task_id": card.source_task_id,
                    "source_revision": card.source_revision}
        if (captured != expected or card.source_task_id != assignment["task_id"]
                or card.memory_id != actual.get("run_id", "") + "-memory"
                or card.source_revision != _object(telemetry.get("provenance")).get("source_revision")):
            raise ValueError
        gateway = _object(phases[0].get("gateway_runtime"))
        writer_model, writer_effort, observed = _gateway_identity([gateway])
        native = _object(telemetry.get("native_client"))
        declared_parameters = native.get("expected_capture_parameters")
        parameters = _object(gateway.get("parameters"))
        if (native.get("client_id") == "codex01591-memory-v2" and (
                declared_parameters != {"parallel_tool_calls": False, "reasoning_context": "all_turns",
                    "reasoning_effort": "low", "verbosity": "low"}
                or parameters != declared_parameters or writer_effort != "low"
                or writer_model != "gpt-6.1-sol"
                or observed.get("all_diagnostic_request_parameters_observed") is not True)):
            raise ValueError
        return {**result, "status": "verified", "card_schema": MEMORY_SCHEMA_V2,
                "card_content_sha256": card.content_sha256, "card_memory_id": card.memory_id,
                "card_source_task_id": card.source_task_id, "card_source_revision": card.source_revision,
                "capture_phases": 1, "capture_candidate_unchanged": True,
                "writer_model": writer_model, "writer_observed_effort": writer_effort,
                "writer_wire_parameters": parameters,
                "writer_wire_observation": observed,
                "interpretation": "Source validation and capture only; solver MED does not describe the separate writer tier."}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        issues.append({"code": "source_capture_format_unproven", "cell_id": assignment["cell_id"]})
        return result


def _source_capture_strategy_observation(assignment, actual, telemetry, *, directory,
                                         request, plan, format_observation, issues):
    """Verify only the explicit v3 writer request and its typed close evidence."""
    notes = _object(plan.get("notes"))
    phases = _objects(telemetry.get("phases"))
    phase_keys = {"capture_strategy_id", "capture_strategy_sha256", "capture_prompt_sha256", "capture_evidence"}
    present = ("capture_strategy" in request or "capture_strategy" in notes
               or "capture_strategy" in plan or "capture_strategy" in telemetry
               or "capture_strategy" in _object(telemetry.get("native_client"))
               or any(phase_keys.intersection(phase) for phase in phases))
    if not present:
        return None
    observation = {"status": "unproven", "strategy_id": request.get("capture_strategy"),
                   "capture_prompt_observation_scope": "submitted_capture_request_not_provider_wire_prompt",
                   "model_application": "unknown"}
    try:
        from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_router as strategy
        from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as legacy_strategy
        from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import CAPTURE_WORKSPACE_PATH
        strategy_id = strategy.validate_capture_strategy(request.get("capture_strategy"),
                                                        capture_format=request.get("capture_format"))
        if strategy_id is None or assignment["role"] != "source":
            raise ValueError
        descriptor = strategy.capture_strategy_descriptor(strategy_id)
        definition = {key: value for key, value in descriptor.items() if key != "sha256"}
        if (descriptor.get("sha256") != canonical_hash(definition)
                or canonical_hash(notes.get("capture_strategy")) != canonical_hash(descriptor)
                or plan.get("capture_strategy") != strategy_id
                or plan.get("capture_format") != "transferable-lesson-v2"
                or canonical_hash(telemetry.get("capture_strategy")) != canonical_hash(descriptor)
                or notes.get("capture_format") != "transferable-lesson-v2"
                or request.get("native_client") != "codex01591-memory-v2"
                or request.get("profile_id") != "codex-sol61-medium-memory-v2"
                or plan.get("success_capture") is not True
                or any(_number(request.get(key), integer=True) != value for key, value in (
                    ("source_seconds", 900), ("reader_seconds", 900), ("idle_seconds", 800),
                    ("evaluation_seconds", 120), ("source_attempts", 1)))):
            raise ValueError
        from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2
        builder = strategy.capture_prompt_builder(strategy_id)
        sources = {"experiment_orchestrator/memory_probe_capture_strategy.py": legacy_strategy,
                   "experiment_orchestrator/memory_probe_memory_v2.py": memory_probe_memory_v2}
        router_source = None
        if strategy_id == legacy_strategy.CAPTURE_STRATEGY_ID:
            if builder is not legacy_strategy.build_derived_laws_capture_prompt:
                raise ValueError
        elif strategy_id == strategy.BOUNDED_CAPTURE_STRATEGY_ID:
            from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_bounded as bounded_strategy
            if builder is not bounded_strategy.build_bounded_derived_laws_capture_prompt:
                raise ValueError
            sources["experiment_orchestrator/memory_probe_capture_strategy_bounded.py"] = bounded_strategy
            router_source = "experiment_orchestrator/memory_probe_capture_strategy_router.py"
        else:
            raise ValueError
        implementation_path = directory / request["stage"] / "implementation.json"
        implementation = _object(_read(implementation_path, directory, issues))
        if (implementation.get("schema_version") != "memory-probe-local-implementation-v1"
                or implementation.get("source_archive") != "implementation-source"):
            raise ValueError
        builder_sources = {}
        for relative, module in sources.items():
            raw = _bounded_bytes(implementation_path.parent / "implementation-source" / relative,
                                 directory, 1_048_576)
            if (raw is None or hashlib.sha256(raw).hexdigest() != _object(implementation.get("files")).get(relative)
                    or raw != Path(module.__file__).read_bytes()):
                raise ValueError
            builder_sources[relative] = hashlib.sha256(raw).hexdigest()
        if router_source is not None:
            router_raw = _bounded_bytes(implementation_path.parent / "implementation-source" / router_source,
                                        directory, 1_048_576)
            if (router_raw is None or router_raw != Path(strategy.__file__).read_bytes()
                    or hashlib.sha256(router_raw).hexdigest() != _object(implementation.get("files")).get(router_source)):
                raise ValueError
        observation.update(strategy_id=strategy_id, strategy_sha256=descriptor["sha256"],
                           prompt_builder_sources=builder_sources,
                           source_validation_scope="current_frozen_strategy_and_sealed_implementation")
        captures = [phase for phase in phases if phase.get("stage") == "capture"]
        if not actual or actual.get("status") in {"not_started", "running"}:
            return {**observation, "status": "configured_only"}
        if not all(actual.get(key) is True for key in ("target_pass", "regression_pass")):
            if captures or actual.get("memory_file"):
                raise ValueError
            return {**observation, "status": "not_observed_source_not_safe"}
        if format_observation.get("status") != "verified" or len(captures) != 1:
            raise ValueError
        phase = captures[0]
        attempts = _objects(telemetry.get("attempts"))
        diagnostics = [item for item in phases if item.get("stage") == "diagnostic"]
        closes = [item for item in phases if item.get("stage") == "close"]
        if (len(attempts) != 1 or len(diagnostics) != 1 or len(closes) != 1
                or [(item.get("stage"), item.get("result")) for item in phases] != [
                    ("diagnostic", "CandidateCompleted"), ("evaluation", "LearningOperationCompleted"),
                    ("capture", "LearningOperationCompleted"), ("close", "LearningOperationCompleted")]):
            raise ValueError
        attempt = attempts[0]
        snapshot = attempt.get("evaluated_snapshot_sha256")
        capture_id = str(actual.get("run_id")) + "-capture"
        evidence = _object(phase.get("capture_evidence"))
        native = _object(telemetry.get("native_client"))
        card = memory_probe_memory_v2.read_transferable_memory_card(directory, actual["memory_file"])
        evidence_fields = {"capture_id", "task_position", "source_attempt_id", "source_feedback_id",
            "agent_session_id", "read_only_workspace_lease_id", "read_only_workspace_enforcement_evidence_id",
            "read_only_workspace_lease_activated_before_agent", "candidate_write_capability_absent_throughout",
            "candidate_write_attempt_count", "read_only_workspace_lease_closed", "candidate_tree_before_sha256",
            "candidate_tree_after_sha256", "absolute_timeout_seconds", "grant_revoked", "process_reaped",
            "streams_drained", "reasoning_effort"}
        if (set(evidence) != evidence_fields or card.source_outcome != "first_try_success"
                or native.get("client_id") != "codex01591-memory-v2"
                or native.get("profile_id") != "codex-sol61-medium-memory-v2"
                or canonical_hash(native.get("capture_strategy")) != canonical_hash(descriptor)
                or native.get("capture_format") != "transferable-lesson-v2"
                or attempt.get("target_passed") is not True or attempt.get("regression_passed") is not True
                or attempt.get("infrastructure_failure") is not False
                or phase.get("result") != "LearningOperationCompleted"
                or phase.get("capture_strategy_id") != strategy_id
                or phase.get("capture_strategy_sha256") != descriptor["sha256"]
                or not _text(attempt.get("attempt_id")) or not _text(telemetry.get("session_id"))
                or not _HEX.fullmatch(snapshot or "")
                or attempt.get("candidate_snapshot_sha256") != snapshot
                or evidence.get("capture_id") != capture_id
                or _number(evidence.get("task_position"), integer=True) != 1
                or evidence.get("source_attempt_id") != attempt["attempt_id"]
                or not _text(attempt.get("evaluation_id"))
                or evidence.get("source_feedback_id") != "validated-success:" + attempt["evaluation_id"]
                or evidence.get("agent_session_id") != telemetry["session_id"]
                or evidence.get("read_only_workspace_lease_id") != "capture-read-only-lease:" + capture_id
                or evidence.get("read_only_workspace_enforcement_evidence_id")
                    != "capture-read-only-enforcement:" + capture_id
                or evidence.get("candidate_tree_before_sha256") != snapshot
                or evidence.get("candidate_tree_after_sha256") != snapshot
                or _number(evidence.get("candidate_write_attempt_count"), integer=True) != 0
                or evidence.get("reasoning_effort") != "low"
                or _number(evidence.get("absolute_timeout_seconds"), integer=True) != 90
                or not all(evidence.get(key) is True for key in (
                    "read_only_workspace_lease_activated_before_agent",
                    "candidate_write_capability_absent_throughout", "read_only_workspace_lease_closed",
                    "grant_revoked", "process_reaped", "streams_drained"))
                or closes[0].get("result") != "LearningOperationCompleted"
                or actual.get("cleanup_proven") is not True or telemetry.get("cleanup_proven") is not True):
            raise ValueError
        low = {"parallel_tool_calls": False, "reasoning_context": "all_turns",
               "reasoning_effort": "low", "verbosity": "low"}
        medium = {**low, "reasoning_effort": "medium"}
        for gateway, parameters in ((_object(phase.get("gateway_runtime")), low),
                                    (_object(diagnostics[0].get("gateway_runtime")), medium)):
            count = _number(gateway.get("inference_request_count"), integer=True)
            if (gateway.get("status") != "observed"
                    or gateway.get("requested_model_id") != "gpt-6.1-sol"
                    or gateway.get("resolved_model_id") != "gpt-6.1-sol"
                    or canonical_hash(gateway.get("parameters")) != canonical_hash(parameters)
                    or gateway.get("inference_parameter_capture_complete") is not True
                    or not _HEX.fullmatch(gateway.get("content_sha256", ""))
                    or count is None or not 1 <= count <= 100
                    or _number(gateway.get("model_request_count"), integer=True) != count):
                raise ValueError
        prompt = builder(
            output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome="first_try_success")
        prompt_sha256 = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        if phase.get("capture_prompt_sha256") != prompt_sha256:
            raise ValueError
        return {**observation, "status": "verified", "capture_id": capture_id,
                "capture_prompt_sha256": prompt_sha256, "actual_prompt_sha256": prompt_sha256,
                "expected_prompt_sha256": prompt_sha256, "capture_evidence_sha256": canonical_hash(evidence),
                "capture_prompt_bytes": len(prompt.encode("utf-8")),
                "candidate_tree_before_sha256": snapshot, "candidate_tree_after_sha256": snapshot,
                "read_only_capture_closed": True, "writer_actual_model": "gpt-6.1-sol",
                "writer_actual_effort": "low", "capture_seconds": 90,
                "solver_actual_effort": "medium", "source_actual_attempts": 1}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        issues.append({"code": "source_capture_strategy_unproven", "cell_id": assignment["cell_id"]})
        return observation


def _source_capture_observation(assignment, actual, telemetry, *, directory, request, plan, issues):
    result = _source_capture_format_observation(assignment, actual, telemetry, directory=directory,
                                               request=request, plan=plan, issues=issues)
    strategy = _source_capture_strategy_observation(assignment, actual, telemetry, directory=directory,
        request=request, plan=plan, format_observation=result, issues=issues)
    if strategy is None:
        return result
    return {**result, "status": "unproven" if strategy["status"] == "unproven" else result["status"],
            "capture_strategy": strategy}


def _map_cell(
    assignment: dict, actual: dict, *, root: Path, directory: Path, request: dict,
    plan: dict, seal: dict, render_index: dict | None, task_origin: dict,
    seals_valid: bool, assignment_valid: bool, repo_names: dict,
    verified_budget: dict | None,
    issues: list,
) -> tuple[RunEvidence, dict, list[dict]]:
    stage, cell_id, role = request["stage"], assignment["cell_id"], assignment["role"]
    relative = directory.relative_to(root).as_posix()
    run_id = f"{relative}/{stage}/{cell_id}"
    telemetry_path = directory / stage / "work" / cell_id / "telemetry.json"
    telemetry_value = _read(telemetry_path, directory, issues)
    telemetry = _object(telemetry_value)
    variant = _memory_variant(assignment, actual, telemetry, directory=directory, root=root,
                              seal=seal, render_index=render_index, issues=issues,
                              native_client_id=request.get("native_client"))
    claude_lesson_chain = None
    if (request.get("native_client") == "claude2185-lessons-v1"
            or request.get("profile_id") == "claude-sonnet5-low-lessons-v1"):
        from tools.rsi_memory_study.claude_lessons_report import verify_claude_lesson_chain
        claude_lesson_chain = verify_claude_lesson_chain(
            assignment=assignment, actual=actual, telemetry=telemetry,
            directory=directory, root=root, seal=seal, variant=variant,
            request=request, plan=plan, verified_budget=verified_budget)
    public_challenge_chain = None
    challenge_workflow_id = _object(request.get("agent_workflow")).get("workflow_id")
    codex_low_review_workflow_chain = None
    if challenge_workflow_id == "codex-low-implement-review-v1":
        from tools.rsi_memory_study.codex_low_review_workflow_report import verify_codex_low_review_workflow_chain
        codex_low_review_workflow_chain = verify_codex_low_review_workflow_chain(
            assignment=assignment, actual=actual, telemetry=telemetry,
            directory=directory, root=root, seal=seal, variant=variant,
            request=request, plan=plan, verified_budget=verified_budget)
    claude_review_workflow_chain = None
    if challenge_workflow_id == "claude-low-implement-review-v1":
        from tools.rsi_memory_study.claude_review_workflow_report import verify_claude_review_workflow_chain
        claude_review_workflow_chain = verify_claude_review_workflow_chain(
            assignment=assignment, actual=actual, telemetry=telemetry,
            directory=directory, root=root, seal=seal, variant=variant,
            request=request, plan=plan, verified_budget=verified_budget)
    if challenge_workflow_id in {"codex-public-checker-challenges-v1", "codex-lessons-public-challenges-v1"}:
        if challenge_workflow_id == "codex-lessons-public-challenges-v1":
            from tools.rsi_memory_study.lessons_public_challenges_report import verify_lessons_public_challenge_chain as verify_public_challenge_chain
        else:
            from tools.rsi_memory_study.public_challenges_report import verify_public_challenge_chain
        public_challenge_chain = verify_public_challenge_chain(
            assignment=assignment, actual=actual, telemetry=telemetry,
            directory=directory, root=root, seal=seal, variant=variant,
            request=request, plan=plan, verified_budget=verified_budget)
    capture = _source_capture_observation(assignment, actual, telemetry, directory=directory,
                                          request=request, plan=plan, issues=issues)
    status = _text(actual.get("status")) or "not_started"
    if actual and not telemetry:
        issues.append({"code": "started_cell_telemetry_missing", "cell_id": cell_id})
    phases = _phase_records(run_id, role, telemetry)
    gateways = [_object(phase.get("gateway_runtime"))
                for phase in _objects(telemetry.get("phases"))
                if phase.get("stage") == "diagnostic"]
    model, effort, observed = _gateway_identity(gateways)
    semantic = _semantic_signature(telemetry, assignment, plan) if seals_valid else None
    origin = dict(task_origin)
    if origin["kind"] == "target_aware_authored_development":
        # load_probe_task assigns a diagnostic revision; it is deliberately
        # different from the package's authored lineage revision. Preserve both
        # and validate the actual projection through the sealed task commitment.
        provenance = _object(telemetry.get("provenance"))
        origin.update(runtime_source_revision=_text(provenance.get("source_revision")),
                      runtime_projection_sha256=_text(provenance.get("scenario_content_sha256")),
                      runtime_projection_verified=semantic is not None)
    final, evaluation_issues = _final_evaluation(telemetry)
    budget_plan = _object(plan.get("budget"))
    budget, constraints = _budget_evidence(role, plan if seals_valid else {}, verified_budget)
    stop_kind, stop_exclusions = _normal_model_stop(actual, telemetry, constraints)
    validity = "unknown"
    exclusion_reasons = []
    if status == "not_started" and not actual:
        validity = "unknown"
        exclusion_reasons.append("not_started")
    elif not seals_valid or not assignment_valid:
        validity = "infra_invalid"
        exclusion_reasons.append("sealed_assignment_or_request_invalid")
    elif status == "infrastructure_failed" or any(
        value is True for value in (telemetry.get("infrastructure_failure"),
                                   final.get("infrastructure_failure"))
    ):
        validity = "infra_invalid"
        exclusion_reasons.append("infrastructure_failed")
    elif status not in {"running", "not_started"} and (
        actual.get("cleanup_proven") is False or telemetry.get("cleanup_proven") is False
    ):
        validity = "infra_invalid"
        exclusion_reasons.append("cleanup_not_proven")
    elif status == "completed":
        exclusion_reasons.extend(evaluation_issues)
        if semantic is None:
            exclusion_reasons.append("evaluation_provenance_unproven")
        if actual.get("cleanup_proven") is not True or telemetry.get("cleanup_proven") is not True:
            exclusion_reasons.append("cleanup_evidence_missing")
        mismatch = any(
            type(actual.get(cell_key)) is bool and type(final.get(attempt_key)) is bool
            and actual[cell_key] != final[attempt_key]
            for cell_key, attempt_key in (("target_pass", "target_passed"),
                                          ("regression_pass", "regression_passed"))
        )
        if mismatch:
            validity = "infra_invalid"
            exclusion_reasons.append("cell_and_evaluator_verdict_conflict")
        elif not exclusion_reasons:
            validity = "valid"
    elif stop_kind != "unknown" and semantic is not None:
        validity = "valid"
    else:
        exclusion_reasons.append(status)
    if (claude_lesson_chain is not None
            and status != "running"
            and (status not in {"not_started", "source_unavailable"} or _text(actual.get("run_id")))
            and claude_lesson_chain.get("status") != "verified"):
        validity = "infra_invalid"
        exclusion_reasons.append("claude_lesson_chain_unproven")
        issues.extend({"code": "claude_lesson_" + code, "cell_id": cell_id}
                      for code in claude_lesson_chain.get("evidence_issues", []))
    if (public_challenge_chain is not None
            and not (validity == "valid" and stop_kind in {"model_deadline", "model_request_budget"})
            and status != "running"
            and (status not in {"not_started", "source_unavailable"} or _text(actual.get("run_id")))
            and public_challenge_chain.get("status") != "verified"):
        validity = "infra_invalid"
        exclusion_reasons.append("public_challenge_chain_unproven")
        issues.extend({"code": "public_challenge_" + code, "cell_id": cell_id}
                      for code in public_challenge_chain.get("evidence_issues", []))
    if (claude_review_workflow_chain is not None
            and not (validity == "valid" and stop_kind in {"model_deadline", "model_request_budget"})
            and status != "running"
            and (status not in {"not_started", "source_unavailable"} or _text(actual.get("run_id")))
            and claude_review_workflow_chain.get("status") != "verified"):
        validity = "infra_invalid"
        exclusion_reasons.append("claude_review_workflow_chain_unproven")
        issues.extend({"code": "claude_review_workflow_" + code, "cell_id": cell_id}
                      for code in claude_review_workflow_chain.get("evidence_issues", []))
    if (codex_low_review_workflow_chain is not None
            and not (validity == "valid" and stop_kind in {"model_deadline", "model_request_budget"})
            and status != "running"
            and (status not in {"not_started", "source_unavailable"} or _text(actual.get("run_id")))
            and codex_low_review_workflow_chain.get("status") != "verified"):
        validity = "infra_invalid"
        exclusion_reasons.append("codex_low_review_workflow_chain_unproven")
        issues.extend({"code": "codex_low_review_workflow_" + code, "cell_id": cell_id}
                      for code in codex_low_review_workflow_chain.get("evidence_issues", []))
    diagnostic_phases = [phase for phase in phases if phase["stage"] == "diagnostic"]
    solver_usage = {
        field: _complete_sum([phase["usage"][field] for phase in diagnostic_phases])
        for field in _USAGE
    }
    termination = ("completed" if status == "completed" and validity == "valid" else
                   stop_kind if stop_kind != "unknown" and validity == "valid" else
                   "infra_invalid" if validity == "infra_invalid" else
                   "not_started" if status == "not_started" else "unknown")
    termination_proven = termination != "unknown"
    in_budget = _completion_budget_status(actual, telemetry, constraints)
    memory = _object(assignment.get("memory"))
    manual_empty = "memory_control" in assignment
    manual_selection = "manual" in memory
    condition = ("procedure_empty" if manual_empty else
                 "procedure_unrelated" if manual_selection and assignment["arm"] == "mismatched" else
                 "procedure_manual" if manual_selection else assignment["arm"])
    mechanism = ("source_capture" if role == "source" else
                 "none" if assignment["arm"] == "none" else "frozen_source_card_at_task_start")
    memory_version = _text(memory.get("sha256"))
    if role != "source" and (memory or manual_empty):
        if variant["status"] == "verified":
            mechanism = variant["mechanism_id"]
            if mechanism in _LESSON_IDS:
                memory_version = canonical_hash({"bank_sha256": variant["bank_sha256"],
                                                 "body_sha256": variant["rendered_body_sha256"]})
                variant["memory_version_kind"] = "chronological_source_bank_and_rendered_body_sha256_pair"
            else:
                memory_version = canonical_hash({"source_memory_sha256": variant["source_memory_sha256"],
                                                 "body_sha256": variant["body_sha256"]})
                variant["memory_version_kind"] = "source_card_and_body_sha256_pair"
            if manual_selection and variant.get("applicability_prefix") is False:
                condition = "source_selection_without_procedure"
        elif variant["status"] == "unproven":
            mechanism = "unverified_memory_representation"
            memory_version = "unverified-assignment:" + canonical_hash({"stage": stage, "cell_id": cell_id})
    refs = [str(directory / "request.json"), str(directory / "request-seal.json")]
    if (directory / stage / "plan.json").is_file():
        refs.append(str(directory / stage / "plan.json"))
    if telemetry_value is not None:
        refs.append(str(telemetry_path))
    if actual:
        refs.append(str(directory / "cells.json"))
    if verified_budget is not None:
        refs.append(str(directory / "budget-evidence.json"))
    evidence = RunEvidence(
        run_id=run_id, experiment_id=f"{relative}/{stage}/{role}",
        repo=origin.get("repository") or repo_names.get(assignment["scenario_id"], assignment["scenario_id"]),
        task_id=assignment["task_id"], source_family=assignment.get("family"),
        model=model, observed_effort=effort, condition=condition,
        mechanism=mechanism, memory_version=memory_version, repetition=assignment["repetition"],
        target=_verdict(final.get("target_passed"))
        if validity == "valid" and status == "completed" else "unknown",
        regression=_verdict(final.get("regression_passed"))
        if validity == "valid" and status == "completed" else "unknown",
        validity=validity, evaluation_signature=semantic, budget=budget,
        termination=termination, termination_proven=termination_proven,
        completion_in_budget=in_budget if termination == "completed" else None,
        exposed=((claude_lesson_chain.get("exposed")
                  if claude_lesson_chain.get("status") == "verified" else None)
                 if claude_lesson_chain is not None else
                 False if variant.get("mechanism_id") in _LESSON_EMPTY_IDS | {
                     "manual-selected-source-v1.empty"} else
                 None if manual_empty else _exposure(telemetry)),
        duration_seconds=_number(actual.get("elapsed_seconds")),
        requests=solver_usage["model_request_count"], input_tokens=solver_usage["input_tokens"],
        output_tokens=solver_usage["output_tokens"], cost_usd=solver_usage["cost_usd"],
        artifact_refs=tuple(refs),
    )
    record = {"role": role, "status": status, "cell_id": cell_id,
              "runtime_run_id": _text(actual.get("run_id")),
              "scenario_id": assignment["scenario_id"], "assignment_arm": assignment["arm"],
              "evidence": asdict(evidence),
              "task_origin": origin,
              "memory_variant": variant,
              "source_capture_observation": capture,
              "memory_delivery_observation": _delivery_observation(telemetry),
              "body_delivery_observation": {
                  **_delivery_observation(telemetry),
                  "provenance": "harness_timing_observation_of_context_body_not_historical_entry_or_use",
                  "verified_body_sha256": variant.get("body_sha256") if variant["status"] == "verified" else None,
                  "matches_verified_body": (
                      _object(telemetry.get("delivery")).get("memory_sha256") == variant.get("body_sha256")
                      if variant["status"] == "verified" and variant.get("body_sha256")
                      and _object(telemetry.get("delivery")).get("memory_sha256") else None),
              },
              "historical_memory_exposure": evidence.exposed,
              "task_asset_fingerprint": _task_asset_fingerprint(telemetry, assignment, plan)
                  if seals_valid and assignment_valid else None,
              "safe_success": safe_success(evidence), "exclusion_reasons": exclusion_reasons,
              "budgeted_safe_completion": budgeted_safe_completion(evidence),
              "termination_exclusions": stop_exclusions
                  if status in {"timeout", "budget_exhausted"} else [],
              "failure_reason": _text(actual.get("failure_reason")),
              "diagnostic_failure_type": _text(telemetry.get("diagnostic_failure_type")),
              "cell_recorded_target": _verdict(actual.get("target_pass")),
              "cell_recorded_regression": _verdict(actual.get("regression_pass")),
              "memory_card_recorded": bool(_text(actual.get("memory_file"))),
              "memory_card_ref": _text(actual.get("memory_file")),
              "effective_budget_status": "structured_policy_validated_against_sealed_stage"
                  if budget.signature else "incomplete_evidence_signature_unknown",
              "budget_quantity_scope": "per_diagnostic_attempt; max attempts included in signature",
              "budget_signature_payload": constraints,
              "budget_document_provenance": "plan_hash_committed" if _object(plan.get("notes")).get(
                  "budget_evidence_sha256") else "runner_owned_metadata_cross_checked_with_plan",
              "evaluation_semantic_commitment": {
                  key: value for key, value in _object(_object(telemetry.get("provenance")).get(
                      "evaluation_semantic_commitment")).items() if key in _SEMANTIC_FIELDS
              },
              "sealed_budget_policy": budget_plan, **observed}
    if claude_lesson_chain is not None:
        record["claude_lesson_chain"] = claude_lesson_chain
        record["memory_delivery_observation"]["provenance"] = "passive_native_argument_messages_observation"
        record["body_delivery_observation"]["provenance"] = "passive_messages_text_observation_not_model_use"
        record["body_delivery_observation"]["matches_verified_body"] = (
            _object(telemetry.get("delivery")).get("body_sha256") == variant.get("body_sha256")
            if claude_lesson_chain.get("status") == "verified" and variant.get("body_sha256") else None)
    if public_challenge_chain is not None:
        record["public_challenge_chain"] = public_challenge_chain
        if challenge_workflow_id == "codex-lessons-public-challenges-v1":
            record["workflow_context_observation"] = public_challenge_chain.get("workflow_context_observation")
    if codex_low_review_workflow_chain is not None:
        record["codex_low_review_workflow_chain"] = codex_low_review_workflow_chain
    if claude_review_workflow_chain is not None:
        record["claude_review_workflow_chain"] = claude_review_workflow_chain
    return evidence, record, phases


def _stage_comparisons(runs: list[RunEvidence]) -> list[dict]:
    """Keep procedure interventions out of legacy stored-memory gain tables."""
    if any(run.condition.startswith("procedure_") for run in runs):
        runs = [run for run in runs if not run.condition.startswith("procedure_")
                and run.condition != "source_selection_without_procedure"]
    return [asdict(row) for row in compare_conditions(runs)]


def _diagnostic_contrasts(runs: list[RunEvidence], records: list[dict]) -> list[dict]:
    if not any(run.condition.startswith("procedure_") for run in runs):
        return []
    by_id = {row["evidence"]["run_id"]: row for row in records}
    specs = (
        ("native_vs_plain_none", "none", lambda run: run.condition in {"matched", "mismatched"}),
        ("generic_procedure_vs_plain_none", "none", lambda run: run.condition == "procedure_empty"),
        ("source_information_vs_procedure_empty", "procedure_empty", lambda run: run.condition == "procedure_manual"),
        ("forced_unrelated_vs_procedure_empty", "procedure_empty", lambda run: run.condition == "procedure_unrelated"),
    )
    contrasts = []
    for contrast_id, baseline_condition, select in specs:
        candidates = [run for run in runs if select(run)]
        if not candidates:
            continue
        baselines = [run for run in runs if run.condition == baseline_condition]
        identities = [by_id[run.run_id].get("runtime_run_id") for run in baselines]
        procedure_block = None
        if baseline_condition == "procedure_empty" and baselines:
            variants = [by_id[run.run_id]["memory_variant"] for run in candidates + baselines]
            hashes = {variant.get("procedure_sha256") for variant in variants}
            if (len(hashes) != 1 or not all(variant.get("status") == "verified"
                    and variant.get("applicability_prefix") is True
                    and _HEX.fullmatch(str(variant.get("procedure_sha256"))) for variant in variants)):
                procedure_block = "generic_procedure_commitment_unproven_or_different"
        contrasts.append({"contrast_id": contrast_id, "baseline_condition": baseline_condition,
            "candidate_conditions": sorted({run.condition for run in candidates}),
            "assigned_candidate_count": len(candidates), "assigned_baseline_count": len(baselines),
            "unique_physical_baseline_runs": len(set(identities)) if all(identities) else None,
            "procedure_comparability_block": procedure_block,
            "comparisons_metric": "evaluated_patch_safe_success; budgeted completion remains primary in the condition matrix",
            "comparisons": [] if procedure_block else [asdict(row) for row in compare_conditions(
                candidates + baselines, baseline_condition=baseline_condition)],
            "interpretation": "Preregistered development contrast; shared controls are one physical run per block, not independent replication. No causal benefit follows from delivery or a single block."})
    return contrasts


def _assigned_completion_rows(evidence_by_role: dict, seal: dict) -> list[dict]:
    """ITT groups follow sealed assignments, retaining unknown wire settings."""
    groups = defaultdict(list)
    for role, runs in evidence_by_role.items():
        for run in runs:
            groups[(role, run.repo, run.condition, run.mechanism, run.memory_version,
                    run.budget)].append(run)
    result = []
    for (role, repo, condition, mechanism, version, budget), runs in groups.items():
        settings = Counter((run.model, run.observed_effort) for run in runs)
        result.append({
            "role": role, "repo": repo, "condition": condition, "mechanism": mechanism,
            "memory_version": version, "budget": asdict(budget),
            "requested_model": _text(seal.get("model")),
            "requested_effort": _text(seal.get("requested_effort")),
            "distinct_tasks": len({run.task_id for run in runs}),
            "budgeted_completion": asdict(summarize_budgeted_completion(runs)),
            "observed_settings_counts": [
                {"model": model, "effort": effort, "runs": count}
                for (model, effort), count in settings.items()
            ], "run_ids": [run.run_id for run in runs],
        })
    return result


def summarize_stage(directory: Path, root: Path, *, repo_names: dict | None = None) -> dict:
    directory, root = directory.resolve(), root.resolve()
    issues: list[dict] = []
    request = _object(_read(directory / "request.json", root, issues, required=True))
    seal = _object(_read(directory / "request-seal.json", root, issues, required=True))
    terminal = _object(_read(directory / "terminal.json", root, issues))
    assignments = _objects(request.get("cells"))
    stage = request.get("stage")
    if not isinstance(stage, str) or not _COMPONENT.fullmatch(stage):
        raise ValueError("request has no safe stage identity")
    plan_document = _object(_read(directory / stage / "plan.json", directory, issues))
    plan = _object(plan_document.get("config"))
    request_ok = bool(request) and seal.get("request_sha256") == canonical_hash(request)
    plan_ok = bool(plan) and plan_document.get("sha256") == canonical_hash(plan)
    notes = _object(plan.get("notes"))
    linked = (notes.get("request_sha256") == seal.get("request_sha256")
              and notes.get("runner_sha256") == seal.get("runner_sha256") and bool(notes))
    runner_path = directory / "run_stage.py"
    runner_ok = (runner_path.is_file() and not runner_path.is_symlink()
                 and runner_path.resolve().is_relative_to(directory)
                 and hashlib.sha256(runner_path.read_bytes()).hexdigest()
                 == seal.get("runner_sha256"))
    seals_valid = request_ok and plan_ok and linked and runner_ok
    if not seals_valid:
        issues.append({"code": "stage_seal_missing_or_mismatch", "request_valid": request_ok,
                       "plan_valid": plan_ok, "plan_linked": linked, "runner_valid": runner_ok})
    budget_path = directory / "budget-evidence.json"
    budget_document = _object(_read(budget_path, directory, issues))
    budget_sha256 = (
        hashlib.sha256(budget_path.read_bytes()).hexdigest() if budget_document else None
    )
    verified_budget = _budget_policy(
        budget_document, plan, request, seals_valid=seals_valid,
        document_file_sha256=budget_sha256,
    )
    if budget_document and verified_budget is None:
        issues.append({"code": "structured_budget_evidence_invalid"})
    actual_value = _read(directory / "cells.json", directory, issues)
    actual_rows = _objects(actual_value)
    actual_index: dict[str, list[dict]] = defaultdict(list)
    for row in actual_rows:
        if isinstance(row.get("cell_id"), str):
            actual_index[row["cell_id"]].append(row)
    planned = _objects(plan.get("assignments"))
    render_index = _memory_render_index(directory, plan, assignments, issues)
    task_origin = _stage_task_origin(directory, request, plan, seals_valid=seals_valid, issues=issues)
    evidence_by_role: dict[str, list[RunEvidence]] = defaultdict(list)
    records, phases = [], []
    for assignment in assignments:
        if (not all(isinstance(assignment.get(key), str) and _COMPONENT.fullmatch(assignment[key])
                    for key in ("cell_id", "scenario_id", "task_id", "family"))
                or assignment.get("role") not in _ROLES
                or type(assignment.get("repetition")) is not int or assignment["repetition"] < 1):
            issues.append({"code": "assignment_malformed", "cell_id": assignment.get("cell_id")})
            continue
        matches = actual_index.get(assignment["cell_id"], [])
        actual = matches[0] if len(matches) == 1 else {}
        assignment_valid = len(matches) <= 1 and any(
            all(candidate.get(key) == value for key, value in assignment.items())
            for candidate in planned
        )
        if actual:
            assignment_valid = assignment_valid and actual.get("stage") == stage and all(
                actual.get(key) == value for key, value in assignment.items())
        if not assignment_valid and (actual or planned):
            issues.append({"code": "assignment_evidence_mismatch",
                           "cell_id": assignment["cell_id"]})
        evidence, record, phase_rows = _map_cell(
            assignment, actual, root=root, directory=directory, request=request, plan=plan,
            seal=seal, render_index=render_index, task_origin=task_origin,
            seals_valid=seals_valid, assignment_valid=assignment_valid,
            repo_names=repo_names or {}, verified_budget=verified_budget, issues=issues,
        )
        evidence_by_role[assignment["role"]].append(evidence)
        records.append(record)
        phases.extend(phase_rows)
    requested_ids = {row.get("cell_id") for row in assignments}
    for row in actual_rows:
        if row.get("cell_id") not in requested_ids:
            issues.append({"code": "unassigned_result_not_counted", "cell_id": row.get("cell_id")})
    matrices, comparisons, diagnostic_contrasts = {}, {}, {}
    for role, evidence_rows in evidence_by_role.items():
        try:
            matrices[role] = [asdict(row) for row in summarize_runs(evidence_rows)]
            if role != "source":
                comparisons[role] = _stage_comparisons(evidence_rows)
                diagnostic_contrasts[role] = _diagnostic_contrasts(evidence_rows, records)
        except ValueError as error:
            issues.append({"code": "ambiguous_metrics_group", "role": role,
                           "reason": str(error)})
    source_selection_context = ("target_aware_development" if any(
        row["memory_variant"].get("source_origin_kind") == "target_aware_authored_development"
        for row in records) else "development")
    return {"request_path": str(directory / "request.json"), "stage": stage,
            "terminal_status": _text(terminal.get("status")) or "unknown",
            "stage_elapsed_seconds": _number(terminal.get("elapsed_seconds")),
            "assigned_count": len(request.get("cells") or []), "mapped_count": len(records),
            "request_and_plan_seals_valid": seals_valid,
            "requested_model": _text(seal.get("model")),
            "requested_effort": _text(seal.get("requested_effort")),
            "task_origin": task_origin,
            "memory_source_selection_context": source_selection_context,
            "records": records, "matrix_by_role": matrices,
            "budgeted_completion_by_condition": _assigned_completion_rows(evidence_by_role, seal),
            "condition_comparisons_by_role": comparisons,
            "diagnostic_contrasts_by_role": diagnostic_contrasts,
            "condition_comparisons_metric": "evaluated_patch_safe_success",
            "phase_usage": phases, "issues": issues}


def _request_directories(root: Path):
    """Stop at stage roots: never walk into solver workspaces or snapshots."""
    for directory, subdirs, files in os.walk(root, followlinks=False):
        subdirs[:] = sorted(
            name for name in subdirs if name != "work" and not name.startswith("private")
        )
        if "request.json" in files:
            yield Path(directory)
            subdirs[:] = []


def _audit_reference(root: Path, reference: dict, issues: list) -> Path | None:
    relative, expected = reference.get("path"), reference.get("sha256")
    if (not isinstance(relative, str) or not isinstance(expected, str)
            or not _HEX.fullmatch(expected)):
        return None
    path = root / relative
    # Audit JSON and sealed task metadata only; never traverse candidate trees,
    # test bodies, source cards or private snapshots for a reporting overlay.
    parts = Path(relative).parts
    allowed = (bool(parts) and parts[0] in {"diagnostics", "discovery"}) or path.name in {
        "plan.json", "telemetry.json", "request.json", "request-seal.json", "cells.json"}
    if (not allowed or Path(relative).is_absolute() or ".." in parts
            or any(part.startswith("private") for part in parts) or path.suffix != ".json"
            or path.is_symlink() or not path.resolve().is_relative_to(root)
            or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
        issues.append({"code": "task_validity_audit_reference_invalid", "path": relative})
        return None
    return path


def _task_validity_document(root: Path, path: Path, issues: list) -> tuple[list[dict], dict]:
    overlay = _object(_read(path, root, issues))
    if not overlay:
        return [], {"status": "not_supplied"}
    provenance = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    audit_ref = _object(overlay.get("metadata_audit"))
    audit_path = _audit_reference(root, audit_ref, issues)
    if (overlay.get("schema") != "rsi-memory-v1.task-validity-overlays/v1" or audit_path is None):
        issues.append({"code": "task_validity_overlay_invalid"})
        return [], {**provenance, "status": "rejected"}
    audit = _object(_read(audit_path, root, issues))
    if audit.get("schema") != "rsi-memory-v1.task-contract-metadata-audit/v1":
        issues.append({"code": "task_validity_metadata_audit_schema_invalid"})
        return [], {**provenance, "status": "rejected"}
    tasks = defaultdict(list)
    for scenario in _objects(audit.get("scenarios")):
        for task in _objects(scenario.get("tasks")):
            tasks[(_text(scenario.get("scenario_id")), _text(task.get("task_id")))].append(task)
    native_contract_counts = Counter(task.get("evaluation_alias_fingerprint")
        for rows in tasks.values() for task in rows)
    entries = []
    identities = Counter((_text(entry.get("scenario_id")), _text(entry.get("task_id")))
                         for entry in _objects(overlay.get("entries")))
    for entry in _objects(overlay.get("entries")):
        identity = _text(entry.get("scenario_id")), _text(entry.get("task_id"))
        matches = tasks[identity]
        references = _objects(entry.get("evidence_refs"))
        fingerprints = _objects(entry.get("expected_runtime_fingerprints"))
        assessment = entry.get("assessment")
        excluded = entry.get("exclude_from_primary_efficacy", False)
        valid = (
            identities[identity] == 1 and len(matches) == 1 and bool(fingerprints)
            and all(isinstance(value, str) and _COMPONENT.fullmatch(value) for value in identity)
            and assessment in {"metadata_contract_audited",
                "evaluation_alias_confirmed_issue_level_coverage_unproven",
                "evaluation_alias_confirmed_public_example_gold_alignment_confirmed_full_issue_coverage_unproven",
                "native_metadata_nonalias_runtime_mapping_unproven",
                "public_spec_coverage_insufficient"}
            and type(excluded) is bool
            and (not excluded or assessment == "public_spec_coverage_insufficient")
            and bool(references)
            and all(_audit_reference(root, ref, issues) is not None for ref in references)
        )
        native = matches[0] if len(matches) == 1 else {}
        if assessment == "native_metadata_nonalias_runtime_mapping_unproven":
            valid = valid and native_contract_counts[native.get("evaluation_alias_fingerprint")] == 1
        valid = valid and all(
            isinstance(entry.get(key), str) and _HEX.fullmatch(entry[key])
            and entry[key] == native.get(native_key)
            for key, native_key in (("public_issue_sha256", "public_spec_sha256"),
                                    ("native_evaluation_contract_sha256", "evaluation_alias_fingerprint"))
        )
        if not valid:
            issues.append({"code": "task_validity_overlay_entry_invalid",
                           "scenario_id": identity[0], "task_id": identity[1]})
            continue
        entries.append({**entry, "metadata_audit": audit_ref})
    return entries, {**provenance, "status": "validated", "validated_entries": len(entries),
                     "metadata_audit": audit_ref}


def _task_validity_entries(root: Path, issues: list) -> tuple[list[dict], dict]:
    """Append immutable audit documents without replacing older annotations."""
    primary = root / "diagnostics/task-validity-overlays.json"
    paths = ([primary] if primary.exists() else []) + sorted(
        (root / "diagnostics").glob("task-validity-overlays-*.json"))
    if not paths:
        return [], {"status": "not_supplied"}
    documents = [_task_validity_document(root, path, issues) for path in paths]
    if len(documents) == 1:
        return documents[0]
    entries = [entry for rows, _ in documents for entry in rows]
    counts = Counter((row["scenario_id"], row["task_id"]) for row in entries)
    repeated = {key for key, count in counts.items() if count > 1}
    for scenario, task in sorted(repeated):
        issues.append({"code": "task_validity_followup_identity_conflict",
                       "scenario_id": scenario, "task_id": task})
    entries = [row for row in entries if (row["scenario_id"], row["task_id"]) not in repeated]
    provenance = [document for _, document in documents]
    return entries, {"status": "validated" if not repeated and all(
        row["status"] == "validated" for row in provenance) else "partially_rejected",
        "validated_entries": len(entries), "documents": provenance,
        "interpretation": "Immutable followups supplement disjoint task identities; "
            "conflicting identities are not silently overridden."}


def _task_independence(records: list[dict]) -> dict:
    """Count public issue identities and audited fixed contracts separately."""
    result = {}
    for role in _ROLES:
        rows = [row for row in records if row["role"] == role]
        if not rows:
            continue
        identities = {(row["scenario_id"], row["evidence"]["task_id"]) for row in rows}
        contracts = defaultdict(set)
        contract_origins = defaultdict(set)
        public_hashes = set()
        for row in rows:
            identity = row["scenario_id"], row["evidence"]["task_id"]
            annotation = row["task_construct_validity"]
            if annotation.get("public_issue_sha256"):
                public_hashes.add(annotation["public_issue_sha256"])
            key = annotation.get("evaluator_contract_sha256")
            if not key:
                # Never merge a changed revision into an audited alias merely
                # because it reused a public task ID in a later stage.
                fingerprint = row["task_asset_fingerprint"]
                if fingerprint is None:
                    continue  # an unstarted assignment adds no evaluated contract
                key = "unverified-task:" + canonical_hash(fingerprint)
            contracts[key].add(identity)
            contract_origins[key].add(_object(row.get("task_origin")).get("kind", "unknown"))
        excluded = [row for row in rows
                    if row["task_construct_validity"]["exclude_from_primary_efficacy"]]
        result[role] = {
            "public_issue_identity_count": len(identities),
            "verified_public_issue_content_count": len(public_hashes),
            "evaluator_contract_cluster_count": len(contracts),
            "benchmark_origin_public_issue_identity_count": len({
                (row["scenario_id"], row["evidence"]["task_id"]) for row in rows
                if _object(row.get("task_origin")).get("kind") == "benchmark_task_development"}),
            "authored_development_task_identity_count": len({
                (row["scenario_id"], row["evidence"]["task_id"]) for row in rows
                if _object(row.get("task_origin")).get("kind") == "target_aware_authored_development"}),
            "benchmark_origin_evaluator_contract_cluster_count": sum(
                "benchmark_task_development" in origins for origins in contract_origins.values()),
            "authored_development_evaluator_contract_cluster_count": sum(
                "target_aware_authored_development" in origins for origins in contract_origins.values()),
            "official_benchmark_score_eligible_assignment_count": 0,
            "held_out_confirmation_assignment_count": 0,
            "unverified_public_task_clusters": sum(key.startswith("unverified-task:")
                                                    for key in contracts),
            "independently_audited_runtime_contract_cluster_count": sum(
                not key.startswith("unverified-task:") for key in contracts),
            "unobserved_asset_assignment_count": sum(row["task_asset_fingerprint"] is None
                                                      for row in rows),
            "public_issues_without_observed_asset_fingerprint": sum(
                not any(row["task_asset_fingerprint"] is not None
                        and (row["scenario_id"], row["evidence"]["task_id"]) == identity
                        for row in rows) for identity in identities),
            "excluded_assignment_count": len(excluded),
            "excluded_public_issue_count": len({(row["scenario_id"], row["evidence"]["task_id"])
                                                 for row in excluded}),
            "alias_groups": [{"evaluator_contract_sha256": key,
                              "public_issue_identities": [list(item) for item in sorted(members)]}
                             for key, members in sorted(contracts.items()) if len(members) > 1],
        }
    return result


def _apply_task_validity(root: Path, stages: list[dict], issues: list) -> dict:
    entries, provenance = _task_validity_entries(root, issues)
    index = {(entry["scenario_id"], entry["task_id"]): entry for entry in entries}
    records = [record for stage in stages for record in stage["records"]]
    for record in records:
        entry = index.get((record["scenario_id"], record["evidence"]["task_id"]))
        annotation = {"status": "not_audited", "exclude_from_primary_efficacy": False,
                      "raw_score_and_infrastructure_validity_unchanged": True}
        if entry:
            fingerprint = record["task_asset_fingerprint"]
            if fingerprint is None:
                annotation["status"] = "audit_not_applied_assets_unobserved"
            elif fingerprint not in entry["expected_runtime_fingerprints"]:
                annotation["status"] = "audit_fingerprint_mismatch_not_applied"
                issues.append({"code": "task_validity_overlay_fingerprint_mismatch",
                               "cell_id": record["cell_id"], "task_id": record["evidence"]["task_id"]})
            else:
                semantic = fingerprint["fixed_evaluation_semantic_commitment"]
                contract = {"native_evaluation_contract_sha256": entry["native_evaluation_contract_sha256"],
                            "evaluator_id": semantic["evaluator_id"],
                            "evaluator_runtime_sha256": semantic["evaluator_runtime_sha256"],
                            "evaluator_configuration_sha256": semantic["evaluator_configuration_sha256"]}
                annotation.update(status=entry["assessment"],
                    exclude_from_primary_efficacy=entry.get("exclude_from_primary_efficacy", False),
                    public_issue_sha256=entry["public_issue_sha256"],
                    evidence_refs=entry["evidence_refs"], metadata_audit=entry["metadata_audit"],
                    interpretation="Evaluation aliasing does not establish misbinding; "
                        "a passing public example does not establish complete issue coverage.")
                if entry["assessment"] == "native_metadata_nonalias_runtime_mapping_unproven":
                    annotation.update(native_metadata_nonalias_verified=True,
                        native_evaluation_contract_sha256=entry["native_evaluation_contract_sha256"],
                        independent_native_runtime_projection_rederivation=False,
                        interpretation="Native task metadata and nonalias identity are audited; "
                            "original stage seals and executed task mapping remain valid. "
                            "Exact native-to-runtime projection was not independently rederived "
                            "because body-derived file-path metadata were not retained. "
                            "This limits independent audit coverage, not raw run validity.")
                else:
                    annotation["evaluator_contract_sha256"] = canonical_hash(contract)
        record["task_construct_validity"] = annotation
    for stage in stages:
        eligible = defaultdict(list)
        excluded_ids = []
        unproven_mechanism_ids = []
        for record in stage["records"]:
            if record["task_construct_validity"]["exclude_from_primary_efficacy"]:
                excluded_ids.append(record["evidence"]["run_id"])
                continue
            values = dict(record["evidence"])
            if values["mechanism"] == "unverified_memory_representation":
                # Keep the assignment denominator and raw patch score. A
                # mechanism whose body/admission is unproved cannot be ranked
                # from that score as if its intervention had been verified.
                values["validity"] = "unknown"
                unproven_mechanism_ids.append(values["run_id"])
            values["budget"] = BudgetEvidence(**values["budget"])
            values["artifact_refs"] = tuple(values["artifact_refs"])
            eligible[record["role"]].append(RunEvidence(**values))
        # Existing all-assignment/raw fields above remain untouched. This view
        # is the only place an explicitly audited construct exclusion applies.
        stage["primary_efficacy"] = {
            "eligible_assignment_count": sum(map(len, eligible.values())),
            "excluded_run_ids": excluded_ids,
            "mechanism_unverified_run_ids": unproven_mechanism_ids,
            "budgeted_completion_by_condition": _assigned_completion_rows(eligible, {
                "model": stage["requested_model"], "requested_effort": stage["requested_effort"]}),
        }
        comparisons, diagnostic_contrasts = {}, {}
        for role, runs in eligible.items():
            if role == "source":
                continue
            try:
                comparisons[role] = _stage_comparisons(runs)
                diagnostic_contrasts[role] = _diagnostic_contrasts(runs, stage["records"])
            except ValueError:
                issues.append({"code": "ambiguous_primary_efficacy_pairs", "stage": stage["stage"],
                               "role": role})
        stage["primary_efficacy"]["condition_comparisons_by_role"] = comparisons
        stage["primary_efficacy"]["diagnostic_contrasts_by_role"] = diagnostic_contrasts
        stage["task_independence_by_role"] = _task_independence(stage["records"])
    return {"overlay": provenance, "by_role": _task_independence(records),
            "raw_assignments_scores_and_costs_preserved": True,
            "independence_scope": "Fixed evaluation-contract clusters, not a statistical "
                "independence guarantee; unverified task clusters remain explicitly counted."}


def _retention_block_summaries(stages: list[dict]) -> list[dict]:
    """Descriptive fixed-task interference repeats, with every block retained.

    Only exact observed task/evaluator/budget/model/memory identities share a
    group. A separate capability calibration never supplies these baselines.
    These repeats do not measure memory accumulation or independent task count.
    """
    groups = {}
    for stage in stages:
        records = {row["evidence"]["run_id"]: row for row in stage["records"]}
        positions = {row["evidence"]["run_id"]: index for index, row in enumerate(stage["records"], 1)}
        comparisons = stage["primary_efficacy"]["condition_comparisons_by_role"].get("retention", [])
        for comparison in comparisons:
            for pair in comparison["pairs"]:
                candidate = records[pair["candidate_run_id"]]
                evidence = candidate["evidence"]
                block_id = evidence["experiment_id"]
                key = {"repo": evidence["repo"], "scenario_id": candidate["scenario_id"],
                    "task_id": evidence["task_id"], "source_family": evidence["source_family"],
                    "model": evidence["model"], "observed_effort": evidence["observed_effort"],
                    "condition": evidence["condition"], "mechanism": evidence["mechanism"],
                    "memory_version": evidence["memory_version"],
                    "effective_budget_signature": evidence["budget"]["signature"],
                    "evaluation_signature": evidence["evaluation_signature"]}
                # Unknown grouping identities are never evidence of equality.
                if (key["model"] == "unknown" or any(key[field] is None for field in (
                        "observed_effort", "memory_version", "effective_budget_signature", "evaluation_signature"))):
                    key["unproven_identity_block"] = block_id
                group = groups.setdefault(canonical_hash(key), {"key": key, "blocks": []})
                group["blocks"].append({"stage": stage["stage"], "block_id": block_id,
                    "terminal_status": stage["terminal_status"], **pair,
                    "candidate_budgeted_completion": candidate["budgeted_safe_completion"],
                    "baseline_budgeted_completion": records.get(pair["baseline_run_id"], {}).get(
                        "budgeted_safe_completion", "unknown"),
                    "candidate_assignment_position": positions[pair["candidate_run_id"]],
                    "baseline_assignment_position": positions.get(pair["baseline_run_id"])})
    result = []
    for group in groups.values():
        blocks = group["blocks"]
        comparable = [row for row in blocks if row["comparable"]]
        known = [row for row in comparable if "unknown" not in (
            row["baseline_budgeted_completion"], row["candidate_budgeted_completion"])]
        safe = [row for row in comparable if row["baseline_budgeted_completion"] == "pass"]
        opportunities = [row for row in known if row["baseline_budgeted_completion"] == "pass"]
        result.append({**group, "assigned_pairs": len(blocks), "known_pairs": len(known),
            "metric": "budgeted_safe_completion",
            "block_count": len({row["block_id"] for row in blocks}),
            "distinct_public_tasks": 1, "observed_evaluator_contract_count":
                1 if group["key"]["evaluation_signature"] else 0,
            "missing_baseline_pairs": sum(row["baseline_run_id"] is None for row in blocks),
            "incomparable_pairs": sum(not row["comparable"] and row["baseline_run_id"] is not None for row in blocks),
            "unknown_outcome_pairs": len(comparable) - len(known),
            "baseline_safe_opportunities": len(safe),
            "baseline_budgeted_completed": sum(row["baseline_budgeted_completion"] == "pass" for row in known),
            "candidate_budgeted_completed": sum(row["candidate_budgeted_completion"] == "pass" for row in known),
            "completion_discordances": {
                "baseline_pass_candidate_fail": sum(row["baseline_budgeted_completion"] == "pass"
                    and row["candidate_budgeted_completion"] == "fail" for row in known),
                "baseline_fail_candidate_pass": sum(row["baseline_budgeted_completion"] == "fail"
                    and row["candidate_budgeted_completion"] == "pass" for row in known)},
            "negative_transfer_count": sum(row["candidate_budgeted_completion"] == "fail" for row in opportunities),
            "negative_transfer_denominator": len(opportunities),
            "negative_transfer_unknown": len(safe) - len(opportunities),
            "interpretation": "Descriptive repeated fixed-task forced-memory interference; "
                "not a causal population rate, retrieval quality, long-term retention, "
                "memory accumulation or independent-task expansion."})
    return result


def _comparison_control_usage(stage: dict) -> dict:
    """Count shared controls once while preserving each variant's contrast."""
    result = {}
    records = {row["evidence"]["run_id"]: row for row in stage["records"]}
    for role, comparisons in stage["primary_efficacy"]["condition_comparisons_by_role"].items():
        assigned = [row for row in stage["records"] if row["role"] == role]
        baseline = [row for row in assigned if row["evidence"]["condition"] == "none"]
        candidate = [row for row in assigned if row["evidence"]["condition"] != "none"
                     and row["evidence"]["condition"] != "procedure_empty"]
        uses = defaultdict(set)
        for comparison in comparisons:
            for pair in comparison["pairs"]:
                if pair["baseline_run_id"]:
                    uses[pair["baseline_run_id"]].add(pair["candidate_run_id"])
        identities = [row["runtime_run_id"] for row in baseline]
        known = {identity for identity in identities if identity is not None}
        result[role] = {"assigned_runs": len(assigned), "assigned_memory_runs": len(candidate),
            "assigned_none_runs": len(baseline),
            "assigned_procedure_empty_runs": sum(row["evidence"]["condition"] == "procedure_empty"
                                                  for row in assigned),
            "per_variant_pair_entries": sum(len(row["pairs"]) for row in comparisons),
            "known_physical_none_runs": len(known),
            "unique_physical_none_runs": len(known) if all(identities) else None,
            "unproven_none_runtime_identities": sum(identity is None for identity in identities),
            "shared_controls": [{"baseline_run_id": run_id,
                "baseline_runtime_run_id": records[run_id]["runtime_run_id"],
                "comparison_uses": len(candidates), "candidate_run_ids": sorted(candidates)}
                for run_id, candidates in sorted(uses.items()) if len(candidates) > 1],
            "interpretation": "Per-variant contrasts may share one none execution; "
                "reusing it does not create additional independent controls or tasks."}
    return result


def build_report(root: Path) -> dict:
    root = root.resolve()
    issues: list[dict] = []
    discovery = _object(_read(root / "discovery" / "task-candidates.json", root, issues))
    repo_names = {}
    for candidate in _objects(discovery.get("candidates")):
        scenario, repo = _text(candidate.get("scenario_id")), _text(candidate.get("repository"))
        if scenario and repo:
            if scenario in repo_names and repo_names[scenario] != repo:
                raise ValueError("discovery gives conflicting repository identities")
            repo_names[scenario] = repo
    stages, non_stage_requests = [], []
    for directory in _request_directories(root):
        request = _object(_read(directory / "request.json", root, issues))
        if request.get("schema") != "rsi-memory-v1.stage-config/v1":
            non_stage_requests.append(str(directory / "request.json"))
            continue
        stages.append(summarize_stage(directory, root, repo_names=repo_names))
    task_validity = _apply_task_validity(root, stages, issues)
    for stage in stages:
        stage["comparison_control_usage_by_role"] = _comparison_control_usage(stage)
    phases = [phase for stage in stages for phase in stage["phase_usage"]]
    by_role = defaultdict(list)
    for phase in phases:
        by_role[phase["role"]].append(phase)
    usage = [{"role": role, "phase_count": len(rows),
              "elapsed_seconds": _metric([row["elapsed_seconds"] for row in rows]),
              "usage": {
                  field: _metric([row["usage"][field] for row in rows
                                  if row["model_usage_applicable"]])
                  for field in _USAGE
              }} for role, rows in sorted(by_role.items())]
    return {"schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(),
            "root": str(root), "stage_count": len(stages),
            "assigned_count": sum(stage["assigned_count"] for stage in stages),
            "mapped_count": sum(stage["mapped_count"] for stage in stages),
            "progress": {"in_progress_stages": [stage["stage"] for stage in stages
                if stage["terminal_status"] == "running" or any(
                    row["status"] == "running" for row in stage["records"])],
                "scope": "Assigned/in-progress rows remain explicit; unfinished stages are not final comparisons."},
            "matrix_usage_scope": "diagnostic_solver_only; capture recorded under phase roles",
            "interpretation": {
                "completion": "target AND regression pass in a valid evaluated candidate",
                "primary_metric": "primary_efficacy.budgeted_completion_by_condition; "
                    "all raw assignments remain in budgeted_completion_by_condition; "
                    "single assigned success rate requires full effective coverage",
                "unknown": "raw tests on timeout remain unknown; a lifecycle-proven normal "
                    "budget stop fails budgeted completion; infra/unstarted remain unknown",
                "budget": "a complete verified effective budget signature is required for pairing",
                "exposure": "forwarded memory does not prove the solver used it",
                "scope": "development diagnostic; historical campaigns not imported or pooled",
                "sampling": "runs, public issue identities and fixed evaluator-contract clusters "
                    "are separate; no causal or zero-risk claim",
            }, "usage_by_phase_role": usage, "stages": stages, "task_validity": task_validity,
            "retention_interference_block_summaries": _retention_block_summaries(stages),
            "non_stage_metadata_requests": non_stage_requests, "issues": issues}


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _outcome(summary: dict) -> str:
    return f"{summary['passed']}/{summary['denominator']}（未知 {summary['unknown']}）"


def _condition_label(condition: str, mechanism: str | None, version: str | None = None) -> str:
    if mechanism in _RENDER_IDS | _MANUAL_IDS | _LESSON_IDS:
        return f"{condition} / {mechanism}" + (f" / v {version[:8]}" if version else "")
    return f"{condition} / {mechanism}" if mechanism == "unverified_memory_representation" else condition


def _role_label(stage: dict, role: str, names: dict) -> str:
    label = names[role]
    if _object(stage.get("task_origin")).get("kind") == "target_aware_authored_development":
        label += " [target-aware authored development]"
    elif stage.get("memory_source_selection_context") == "target_aware_development":
        label += " [target-aware development source]"
    return label


def render_markdown(report: dict) -> str:
    lines = ["**RSI 记忆实验：当前证据**", "",
             f"已封存阶段 {report['stage_count']}；预定运行 {report['assigned_count']}；"
             f"已列入报告 {report['mapped_count']}。生成时间：{report['generated_at']}。", "",
             ]
    pending = _object(report.get("progress")).get("in_progress_stages") or []
    if pending:
        lines.extend(["**进度快照，含进行中阶段：** " + "、".join(_cell(stage) for stage in pending)
            + "。预定及未完成单元保留为未知，尚不能用作这些阶段的最终配对结论。", ""])
    lines.extend(["主指标是预算内安全完成：正常且有完整停止/清理证据的模型超时或请求预算耗尽计为任务未完成；"
             "基础设施无效、未开始或停止证据不完整保持未知。超时的原始测试结果仍然未知。"
             "未知项保留在全部预定分母中；覆盖不完整时不提供可用于排名的单一成功率。", "",
             ])
    task_validity = _object(report.get("task_validity"))
    target_scope = _object(_object(task_validity.get("by_role")).get("target"))
    authored = [stage for stage in report["stages"] if _object(stage.get("task_origin")).get("kind")
                == "target_aware_authored_development"]
    if authored:
        source_scope = _object(_object(task_validity.get("by_role")).get("source"))
        lines.extend([
            f"明确标注 target-aware authored development 阶段 {len(authored)} 个。它们计入原有执行分母，"
            "source 形成结果与 target 迁移收益分列，不增加原始 benchmark 任务数量、官方计分或 held-out 确认覆盖。",
            f"来源学习任务身份：benchmark 来源 {source_scope.get('benchmark_origin_public_issue_identity_count', 0)}；"
            f"自编开发任务 {source_scope.get('authored_development_task_identity_count', 0)}。"
            "这些执行均属于开发研究，官方 benchmark 计分资格与 held-out 确认覆盖仍为 0。", ""])
    if target_scope:
        lines.extend([
            f"迁移任务覆盖 {target_scope['public_issue_identity_count']} 个公开 issue 身份；"
            f"固定评测合约簇 {target_scope['evaluator_contract_cluster_count']} 个"
            f"（独立 native→runtime 映射审计已完成 {target_scope['independently_audited_runtime_contract_cluster_count']}；"
            f"尚未完成 {target_scope['unverified_public_task_clusters']}；"
            f"尚无任务资产观测的 issue {target_scope['public_issues_without_observed_asset_fingerprint']}）。"
            f"任务构念审计排除 {target_scope['excluded_assignment_count']} 个预定运行；"
            "全部原始分数、基础设施状态及成本仍保留。", "",
            "共享评测合约的不同 issue 不增加独立评测覆盖。合约别名本身不构成错绑或排除理由；"
            "单个公开示例通过也不证明完整 issue 覆盖。", ""])
        alias_assessments = sorted({
            (record["scenario_id"], record["evidence"]["task_id"],
             record["task_construct_validity"]["status"])
            for stage in report["stages"] for record in stage["records"]
            if record["task_construct_validity"]["status"].startswith("evaluation_alias_confirmed")
        })
        for scenario, task, status in alias_assessments:
            observed = ("已观察到封存参考通过精确公开示例；" if "gold_alignment_confirmed" in status else "")
            lines.append(f"- {_cell(scenario)}/{_cell(task)}：已核验评测合约别名；"
                         + observed + "完整 issue 覆盖仍未证实，保留描述性对照。")
        if alias_assessments:
            lines.append("")
        limited = sorted({(row["scenario_id"], row["evidence"]["task_id"])
            for stage in report["stages"] for row in stage["records"]
            if row["task_construct_validity"]["status"] == "native_metadata_nonalias_runtime_mapping_unproven"})
        for scenario, task in limited:
            lines.extend([f"{_cell(scenario)}/{_cell(task)}：原始任务元数据及其与旧目标非别名的关系已核验。"
                "原阶段封存与执行任务映射有效；完整 native→runtime projection 尚未独立重推导，"
                "因为未保留从 test patch 派生的文件路径元数据。该限制仅影响独立审计覆盖，"
                "不改变原始运行有效性或测试结果。", ""])
    lines.extend(["| 阶段/用途 | 条件 | 任务/预定运行 | 预算内成功/未完成/未知 | 有效覆盖 | 全部预定成功率 |",
                  "|---|---|---:|---:|---:|---:|"])
    role_names = {"source": "来源学习", "calibration": "难度校准", "target": "迁移任务",
                  "retention": "旧能力检查"}
    for stage in report["stages"]:
        for row in stage.get("primary_efficacy", stage)["budgeted_completion_by_condition"]:
            metric = row["budgeted_completion"]
            rate = metric["pass_rate_all_assigned"]
            bounds = metric["pass_rate_bounds_all_assigned"]
            rate_text = (f"{rate:.1%}" if rate is not None else
                         f"未知 [{bounds[0]:.1%}, {bounds[1]:.1%}]" if bounds else "未知")
            lines.append("| " + " | ".join(_cell(value) for value in (
                f"{stage['stage']} / {_role_label(stage, row['role'], role_names)}", _condition_label(row["condition"], row["mechanism"], row["memory_version"]),
                f"{row['distinct_tasks']}/{metric['assigned']}",
                f"{metric['passed']}/{metric['failed']}/{metric['unknown']}",
                f"{metric['known_outcomes']}/{metric['assigned']}", rate_text,
            )) + " |")
    lines.extend(["", "原始测试与已评测 patch 指标另列；其已知结果成功率不能替代上述主指标。"
                  "重复次数不等于独立任务数。", "",
                  "| 阶段/用途 | Repo | 实测模型 / effort | 条件 | 任务/运行 | 目标通过 | 回归通过 | 安全 patch | 基础设施无效 |",
                  "|---|---|---|---|---:|---:|---:|---:|---:|"])
    for stage in report["stages"]:
        for role, rows in stage["matrix_by_role"].items():
            for row in rows:
                key = row["key"]
                model = key["model"] if key["model"] != "unknown" else "未观测"
                effort = key["observed_effort"] or "未观测"
                lines.append("| " + " | ".join(_cell(value) for value in (
                    f"{stage['stage']} / {_role_label(stage, role, role_names)}", key["repo"], f"{model} / {effort}",
                    _condition_label(key["condition"], key["mechanism"], key["memory_version"]), f"{row['distinct_tasks']}/{row['run_count']}",
                    _outcome(row["target"]), _outcome(row["regression"]),
                    _outcome(row["safe_success"]), row["infra_invalid_runs"],
                )) + " |")
    records = [record for stage in report["stages"] for record in stage["records"]]
    statuses = Counter(record["status"] for record in records)
    status_text = "；".join(f"{key}={value}" for key, value in sorted(statuses.items()))
    lines.extend(["", "运行状态：" + status_text
                  + "。", "",
                  "来源任务只用于形成历史经验，不计入迁移收益。矩阵用量只含求解阶段；"
                  "来源记忆写入、评测和清理在 JSON 的 phase roles 中分列，缺失用量不会补成零。",
                  "", "请求配置中的模型和 effort 不会替代实际 wire 观测；曝光也不证明记忆被采用。"])
    known_budgets = sum(bool(record["evidence"]["budget"]["signature"]) for record in records)
    lines.extend(["", f"完整预算策略已验证 {known_budgets}/{len(records)} 个运行；"
                  "其余预算签名未知，配对保持不可比。每次诊断的请求/时间上限与最大尝试次数在 JSON 分列。"])
    comparisons = [(stage, role, row) for stage in report["stages"]
                   for role, rows in stage.get("primary_efficacy", stage)[
                       "condition_comparisons_by_role"].items() for row in rows]
    if comparisons:
        lines.extend(["", "| 阶段/用途/条件 | 场景/task | 实测模型/effort | 已知配对/任务 | "
                      "观测增益次数 | 负迁移/可观察机会 | 结果未知/不可比/缺对照 |",
                      "|---|---|---|---:|---:|---:|---:|"])
        for stage, role, row in comparisons:
            scenarios = {record["evidence"]["run_id"]: record["scenario_id"]
                         for record in stage["records"]}
            tasks = sorted({f"{scenarios.get(pair['candidate_run_id'], '未记录场景')}/{pair['task_id']}"
                            for pair in row["pairs"]})
            model = row["key"]["model"]
            model = model if model != "unknown" else "未观测"
            effort = row["key"]["observed_effort"] or "未观测"
            lines.append("| " + " | ".join(_cell(value) for value in (
                f"{stage['stage']}/{_role_label(stage, role, role_names)}/" + _condition_label(
                    row['key']['condition'], row['key'].get('mechanism'), row['key'].get('memory_version')),
                "; ".join(tasks) or "未记录任务", f"{model}/{effort}",
                f"{row['known_pairs']}/{row['distinct_tasks_with_known_pairs']}",
                row["observed_gain_count"],
                f"{row['negative_transfer_count']}/{row['negative_transfer_denominator']}",
                f"{row['unknown_outcome_pairs']}/{row['incomparable_pairs']}/"
                f"{row['missing_baseline_runs']}",
            )) + " |")
    diagnostic = [(stage, role, row) for stage in report["stages"]
                  for role, rows in stage.get("primary_efficacy", stage).get(
                      "diagnostic_contrasts_by_role", {}).items() for row in rows]
    if diagnostic:
        lines.extend(["", "预注册流程诊断单列。procedure_empty 包含通用流程、历史条目为零；"
                      "body 送达与历史记忆曝光分别记录，均不证明被采用或有用。"
                      "下表是已评测 patch 的配对观察，预算内完成仍以上方全部分配矩阵为主。", "",
                      "| 阶段/用途 | 对照问题 | 候选/对照分配 | 已核对物理对照 | 已知配对 | 观测改善/损失 | 限制 |",
                      "|---|---|---:|---:|---:|---:|---|"])
        for stage, role, contrast in diagnostic:
            comparisons = contrast["comparisons"]
            known = sum(row["known_pairs"] for row in comparisons)
            gains = sum(row["observed_gain_count"] for row in comparisons)
            losses = sum(row["negative_transfer_count"] for row in comparisons)
            physical = contrast["unique_physical_baseline_runs"]
            lines.append("| " + " | ".join(_cell(value) for value in (
                f"{stage['stage']}/{_role_label(stage, role, role_names)}", contrast["contrast_id"],
                f"{contrast['assigned_candidate_count']}/{contrast['assigned_baseline_count']}",
                physical if physical is not None else "未知", known, f"{gains}/{losses}",
                contrast["procedure_comparability_block"] or "development；共享对照不增加独立重复",
            )) + " |")
    shared = [(stage, role, usage) for stage in report["stages"] for role, usage in
              stage.get("comparison_control_usage_by_role", {}).items() if usage["shared_controls"]]
    if shared:
        lines.extend(["", "多机制共享对照单列；每个机制的比较保留，同一个 none 执行只计一次：", ""])
        for stage, role, usage in shared:
            physical = usage["unique_physical_none_runs"]
            lines.append(f"- {_cell(stage['stage'])}/{_role_label(stage, role, role_names)}："
                f"{usage['per_variant_pair_entries']} 个机制配对，{usage['assigned_runs']} 个运行分配；"
                f"none 分配 {usage['assigned_none_runs']} 个，已核对 physical none "
                f"{physical if physical is not None else '未知'} 个。共享对照不增加独立任务数。")
    retention_blocks = report.get("retention_interference_block_summaries", [])
    if retention_blocks:
        lines.extend(["", "固定任务干扰测试的重复块另行汇总；仅合并相同实测模型/effort、"
            "预算、评测合约与记忆版本。保留各块原始配对及分配顺序；重复块不增加独立任务数。", "",
            "| 场景/task / 条件 | 实测模型/effort | 块/已知配对/任务 | none完成/配对 | 记忆完成/配对 | none过→记忆败 / none败→记忆过 | 损失/安全机会 | 未知/不可比/缺对照 |",
            "|---|---|---:|---:|---:|---:|---:|---:|"])
        for row in retention_blocks:
            key = row["key"]
            values = [f"{key['scenario_id']}/{key['task_id']} / {key['condition']}",
                f"{key['model']}/{key['observed_effort'] or '未观测'}",
                f"{row['block_count']}/{row['known_pairs']}/{row['distinct_public_tasks']}",
                f"{row['baseline_budgeted_completed']}/{row['known_pairs']}",
                f"{row['candidate_budgeted_completed']}/{row['known_pairs']}",
                f"{row['completion_discordances']['baseline_pass_candidate_fail']} / "
                f"{row['completion_discordances']['baseline_fail_candidate_pass']}",
                f"{row['negative_transfer_count']}/{row['negative_transfer_denominator']}",
                f"{row['unknown_outcome_pairs']}/{row['incomparable_pairs']}/{row['missing_baseline_pairs']}"]
            lines.append("| " + " | ".join(_cell(value) for value in values) + " |")
        if any(all(row["completion_discordances"].values()) for row in retention_blocks):
            lines.extend(["", "存在双向不一致的重复组；单块损失不能单独作为稳定负迁移结论，"
                "反方向的无关记忆组完成也不证明学习收益。"])
        lines.extend(["", "完成损失表示无记忆组安全完成、该记忆组未安全完成的配对观测；"
            "其回归测试可能仍通过。这些计数不构成总体因果率、检索效果、长期保留或累积学习结论。"])
    failures = [record for record in records
                if record["failure_reason"] or record["diagnostic_failure_type"]]
    if failures:
        lines.extend(["", "已记录的停止原因：", ""])
        for record in failures:
            reason = record["diagnostic_failure_type"] or record["failure_reason"]
            lines.append(f"- {_cell(record['cell_id'])}：{_cell(reason)}（{record['status']}）。")
    issue_count = len(report["issues"]) + sum(len(stage["issues"]) for stage in report["stages"])
    lines.extend(["", f"结构与证据问题 {issue_count} 项；原始 artifact 引用及逐运行证据见 interim.json。", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("artifacts/rsi-memory-v1"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = build_report(args.root)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "interim.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    (args.output / "interim.zh.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"stages": report["stage_count"], "assigned": report["assigned_count"],
                      "mapped": report["mapped_count"], "output": str(args.output)},
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
