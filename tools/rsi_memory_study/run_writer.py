"""Seal and run independent source-only writers through the existing probe runtime.

The private writer evaluator checks output format and immutable input only.
Neither a valid writer output nor this wrapper certifies semantic faithfulness,
coding improvement, or admission as a later target memory.
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    _archive_implementation_sources, _implementation_manifest, _write_json,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import read_memory_card
from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import (
    MAX_SOURCE_EVIDENCE_BYTES, WRITER_VARIANTS, run_writer_variants, source_evidence_bytes,
)
from tools.rsi_memory_study.diagnostics import DiagnosticAgent
from tools.rsi_memory_study.profiles import build_rsi_profile, get_profile_spec
from tools.rsi_memory_study.source_evidence import _allowlist, build_source_evidence


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "rsi-memory-v1.writer-config/v1"
_HASH = re.compile(r"[0-9a-f]{64}")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _artifact_path(value: str) -> Path:
    if not isinstance(value, str):
        raise ValueError("artifact path must be a relative study path")
    path = PurePosixPath(value)
    if (path.is_absolute() or path.as_posix() != value or "\\" in value
            or len(path.parts) < 3 or path.parts[:2] != ("artifacts", "rsi-memory-v1")
            or any(part in (".", "..") for part in path.parts)):
        raise ValueError("artifact path must be a relative study path")
    result = ROOT.joinpath(*path.parts)
    if not result.resolve().is_relative_to((ROOT / "artifacts/rsi-memory-v1").resolve()):
        raise ValueError("artifact path escapes the study")
    return result


def validate_config(config: dict) -> dict:
    """Return bounded, explicit defaults before any runtime/provider admission."""
    required = {"schema", "source", "production_allowlist", "purpose"}
    optional = {"writer_profile_id", "variants", "writer_seconds", "evaluation_seconds",
                "idle_seconds", "proxy_token_budget", "public_tools", "evidence_file"}
    if type(config) is not dict or not required <= set(config) or set(config) - required - optional:
        raise ValueError("writer config has unexpected or missing fields")
    if config["schema"] != SCHEMA:
        raise ValueError("unsupported writer config")
    source = config["source"]
    if type(source) is not dict or set(source) != {
        "root", "stage", "cell_id", "memory_file", "sha256", "request_sha256",
    }:
        raise ValueError("source must pin one recorded source cell, original card and request")
    _artifact_path(source["root"])
    for key in ("stage", "cell_id"):
        if not isinstance(source[key], str) or not _COMPONENT.fullmatch(source[key]):
            raise ValueError("source identity must be a bounded component")
    for key in ("sha256", "request_sha256"):
        if not isinstance(source[key], str) or not _HASH.fullmatch(source[key]):
            raise ValueError("source commitments must be SHA256 values")
    memory = source["memory_file"]
    if (not isinstance(memory, str) or not memory or "\\" in memory
            or PurePosixPath(memory).as_posix() != memory or PurePosixPath(memory).is_absolute()
            or any(part in (".", "..") for part in PurePosixPath(memory).parts)):
        raise ValueError("source memory must be a relative original card path")
    if type(config["production_allowlist"]) is not list:
        raise ValueError("production_allowlist must be an explicit list")
    _allowlist(tuple(config["production_allowlist"]))
    result = {"writer_profile_id": "codex-pinned-low", "variants": list(WRITER_VARIANTS),
              "writer_seconds": 180, "evaluation_seconds": 120, "proxy_token_budget": 640,
              **copy.deepcopy(config)}
    result.setdefault("idle_seconds", min(120, result["writer_seconds"] - 1)
                      if type(result["writer_seconds"]) is int else 120)
    get_profile_spec(result["writer_profile_id"])
    variants = result["variants"]
    if (type(variants) is not list or not 1 <= len(variants) <= 3
            or any(type(value) is not str or value not in WRITER_VARIANTS for value in variants)
            or len(set(variants)) != len(variants)):
        raise ValueError("declare one to three unique existing writer variants")
    for name in ("writer_seconds", "evaluation_seconds"):
        if type(result[name]) is not int or not 90 <= result[name] <= 300:
            raise ValueError("writer and evaluation phase caps must be 90 to 300 seconds")
    if type(result["proxy_token_budget"]) is not int or not 128 <= result["proxy_token_budget"] <= 1024:
        raise ValueError("proxy token budget must be 128 to 1024")
    if type(result["idle_seconds"]) is not int or not 1 <= result["idle_seconds"] < result["writer_seconds"]:
        raise ValueError("idle cap must be positive and below the writer phase cap")
    if not isinstance(result["purpose"], str) or not 1 <= len(result["purpose"].strip()) <= 2000:
        raise ValueError("bounded purpose is required")
    if "public_tools" in result:
        tools = result["public_tools"]
        if (type(tools) is not dict or set(tools) != {
                "trace_index_sha256", "allow_legacy_task_bound_trace"}
                or not isinstance(tools["trace_index_sha256"], str)
                or not _HASH.fullmatch(tools["trace_index_sha256"])
                or type(tools["allow_legacy_task_bound_trace"]) is not bool):
            raise ValueError("public tools require an exact trace pin and explicit legacy choice")
    if "evidence_file" in result:
        evidence = result["evidence_file"]
        if (type(evidence) is not dict or set(evidence) != {"path", "sha256"}
                or not isinstance(evidence["sha256"], str) or not _HASH.fullmatch(evidence["sha256"])):
            raise ValueError("evidence file requires path and SHA256")
        _artifact_path(evidence["path"])
    return result


def verified_source(config: dict):
    """Rederive evidence from an exact successful source; no arbitrary JSON mount."""
    source = config["source"]
    root = _artifact_path(source["root"])
    rows = json.loads((root / "cells.json").read_bytes())
    matches = [row for row in rows if type(row) is dict
               and row.get("stage") == source["stage"] and row.get("cell_id") == source["cell_id"]]
    if len(matches) != 1 or matches[0].get("memory_file") != source["memory_file"]:
        raise ValueError("source must identify exactly one original recorded card")
    cell = matches[0]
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
    card = read_memory_card(root, source["memory_file"])
    if card.content_sha256 != source["sha256"] or evidence["source_memory_sha256"] != source["sha256"]:
        raise ValueError("original source card commitment differs")
    raw = source_evidence_bytes(card, evidence)
    if "evidence_file" in config:
        selected = config["evidence_file"]
        path = _artifact_path(selected["path"])
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_SOURCE_EVIDENCE_BYTES:
            raise ValueError("pinned evidence file is unavailable or unbounded")
        frozen = path.read_bytes()
        if _sha(frozen) != selected["sha256"] or frozen != raw:
            raise ValueError("pinned evidence file differs from independently verified source")
    return card, cell, evidence, raw


def writer_reservation_seconds(config: dict) -> int:
    """Every writer owns a diagnostic, whole evaluation phase and lifecycle slack."""
    return len(config["variants"]) * (config["writer_seconds"] + config["evaluation_seconds"] + 240)


def _tokenizer_lock() -> dict:
    directory = ROOT / "artifacts/memory-probe-v2/tokenizer"
    lock = json.loads((directory / "tokenizer.lock.json").read_bytes())
    for row in lock["cache_files"]:
        raw = (directory / "encoding-cache" / row["filename"]).read_bytes()
        if _sha(raw) != row["sha256"] or len(raw) != row["bytes"]:
            raise ValueError("tokenizer data differs from its frozen lock")
    return lock


def observed_writer_runs(output: Path, variants: list[str]) -> list[dict]:
    """Retain actual gateway evidence separately from declared writer settings."""
    def read(path):
        if not path.is_file():
            return {}, None, False
        try:
            raw = path.read_bytes()
            value = json.loads(raw)
            if type(value) is not dict:
                return {}, _sha(raw), True
            return value, _sha(raw), False
        except (OSError, ValueError):
            return {}, None, True

    result = []
    report_path = output / "writers/writer-report.json"
    report, _, report_failed = read(report_path)
    variant_rows = report.get("variants")
    report_failed = report_failed or (variant_rows is not None and type(variant_rows) is not list)
    rows = {row["variant"]: row for row in variant_rows if
            type(row) is dict and isinstance(row.get("variant"), str)} if type(variant_rows) is list else {}
    for variant in variants:
        path = output / "writers/work" / variant / "telemetry.json"
        telemetry, telemetry_sha, telemetry_failed = read(path)
        phase_rows = telemetry.get("phases")
        telemetry_failed = telemetry_failed or (phase_rows is not None and type(phase_rows) is not list)
        phases = [{"phase_index": index, **phase} for index, phase in
                  enumerate(phase_rows if type(phase_rows) is list else [], 1)
                  if type(phase) is dict and phase.get("stage") == "diagnostic"]
        observations = [phase.get("gateway_runtime") if type(phase.get("gateway_runtime")) is dict
                        else {} for phase in phases]
        complete = bool(observations) and all(
            row.get("status") == "observed" and row.get("inference_parameter_capture_complete") is True
            and type(row.get("inference_request_count")) is int and row["inference_request_count"] > 0
            and isinstance(row.get("resolved_model_id"), str) and row["resolved_model_id"]
            and type(row.get("parameters")) is dict for row in observations)
        models = {row["resolved_model_id"] for row in observations} if complete else set()
        efforts = [row["parameters"].get("reasoning_effort", row["parameters"].get("effort"))
                   for row in observations] if complete else []
        efforts = {value if isinstance(value, str) else None for value in efforts}
        result.append({"variant": variant, "status": rows.get(variant, {}).get(
                "status", "result_unavailable" if path.is_file() else "not_started"),
            "actual_model": next(iter(models)) if len(models) == 1 else None,
            "actual_effort": next(iter(efforts)) if len(efforts) == 1 else None,
            "wire_observation_status": "observed" if complete else "unknown",
            "diagnostic_phases": phases,
            "telemetry_path": path.relative_to(output).as_posix() if path.is_file() else None,
            "telemetry_sha256": telemetry_sha,
            "artifact_read_failed": report_failed or telemetry_failed,
            "coding_metrics": False, "semantic_faithfulness": "not_automatically_certified"})
    return result


class _SealedBackend:
    """Guard each independent writer while allowing the existing runner's copy."""
    def __init__(self, backend, guard, deadline, config):
        self.delegate, self.plan, self.guard = backend, backend.plan, guard
        self.deadline, self.config = deadline, config

    def execute(self, **kwargs):
        self.guard()
        reserve = self.config["writer_seconds"] + self.config["evaluation_seconds"] + 240
        if time.monotonic() + reserve > self.deadline:
            raise RuntimeError("complete next writer does not fit the remaining wall reservation")
        backend = copy.copy(self.delegate)
        backend.plan, backend.scenario_store = self.plan, self.scenario_store
        backend.catalog_builder = self.catalog_builder
        backend.agent_wrapper = lambda agent: DiagnosticAgent(
            agent, kwargs["work_root"] / "transport-diagnostics.json")
        return backend.execute(**kwargs)


def run_writer(config_path: Path, output_path: str) -> dict:
    """Execute only when invoked by an authorized caller; directories never resume."""
    config_raw = Path(config_path).read_bytes()
    config = validate_config(json.loads(config_raw))
    output = _artifact_path(output_path)
    if output.exists():
        raise ValueError("writer output exists; use a new identity after inspecting its evidence")
    card, cell, evidence, evidence_raw = verified_source(config)
    helpers = {name: Path(__file__).with_name(name).read_bytes() for name in (
        "run_writer.py", "profiles.py", "diagnostics.py", "source_evidence.py")}
    if "public_tools" in config:
        for name in ("source_tools_evidence.py", "source_trace.py"):
            helpers[name] = Path(__file__).with_name(name).read_bytes()
    implementation = _implementation_manifest()
    output.mkdir(parents=True, exist_ok=False)
    for name, raw in helpers.items():
        (output / name).write_bytes(raw)
    (output / "config-input.json").write_bytes(config_raw)
    _write_json(output / "request.json", config)
    _write_json(output / "source-cell.json", cell)
    _write_json(output / "original-card.json", card.to_dict())
    (output / "source-evidence.json").write_bytes(evidence_raw)
    _write_json(output / "implementation.json", implementation)
    _archive_implementation_sources(output, implementation)
    input_files = ["config-input.json", "request.json", "source-cell.json", "original-card.json",
                   "source-evidence.json", "implementation.json", *helpers]
    inputs = {name: (output / name).read_bytes() for name in input_files}
    _write_json(output / "input-seal.json", {
        "schema": "rsi-memory-v1.writer-input-seal/v1",
        "request_sha256": _sha(_canonical(config)), "source_memory_sha256": card.content_sha256,
        "source_evidence_sha256": _sha(evidence_raw),
        "files": {name: _sha(raw) for name, raw in inputs.items()}, "coding_metrics": False})

    def guard_inputs():
        if any((output / name).read_bytes() != raw for name, raw in inputs.items()):
            raise ValueError("writer sealed input changed; use a new identity")
        if any(Path(__file__).with_name(name).read_bytes() != raw for name, raw in helpers.items()):
            raise ValueError("writer execution helper changed after sealing")
        if _implementation_manifest() != implementation:
            raise ValueError("probe implementation changed after writer sealing")

    started = time.monotonic()
    terminal = {"status": "running", "coding_metrics": False,
                "semantic_faithfulness": "not_automatically_certified",
                "target_memory_admission": "not_performed"}
    _write_json(output / "terminal.json", terminal)
    try:
        resolution = None

        def transform(profile):
            nonlocal resolution
            resolution = build_rsi_profile(profile, config["writer_profile_id"], role="writer")
            return resolution.gateway_profile

        spec = get_profile_spec(config["writer_profile_id"])
        guard_inputs()
        study = Study(output, source_seconds=config["writer_seconds"],
            reader_seconds=config["writer_seconds"], source_attempts=1,
            reader_effort=spec.plan_diagnostic_effort, agent_id=spec.agent_id,
            evaluation_seconds=config["evaluation_seconds"], profile_transform=transform,
            success_capture=False)
        if resolution is None:
            raise RuntimeError("writer profile was not resolved")
        reservation = writer_reservation_seconds(config)
        # The existing writer runner maps writer_effort -> reader_effort and
        # capture_timeout_seconds -> reader_timeout_seconds. Set BOTH explicitly.
        study.plan = replace(study.plan, writer_effort=resolution.plan_diagnostic_effort,
            capture_timeout_seconds=config["writer_seconds"], total_wall_seconds=reservation + 240)
        study.backend.plan = study.plan
        study.backend.diagnostic_idle_seconds = config["idle_seconds"]
        study.backend.evaluation_cap_seconds = config["evaluation_seconds"]
        sealed_plan = study.plan
        profile = study.backend.profile
        _write_json(output / "model-profile.json", resolution.metadata())
        _write_json(output / "budget-evidence.json", {
            "schema": "rsi-memory-v1.writer-effective-policy/v1", "plan": asdict(study.plan),
            "attempt_policy": json.loads(profile.attempt_gateway_policy.canonical_bytes),
            "attempt_policy_sha256": profile.attempt_gateway_policy.canonical_sha256,
            "profile_content_sha256": profile.profile_content_sha256,
            "diagnostic_no_progress_seconds": config["idle_seconds"],
            "writer_phase_control": "capture_timeout_seconds_mapped_to_reader_by_existing_runner",
            "evaluation_cap_seconds": study.backend.evaluation_cap_seconds,
            "source_max_attempts": 0, "writer_max_attempts": 1,
            "proxy_token_budget": config["proxy_token_budget"], "reserved_seconds": reservation})
        selected_runtime = {"schema": "rsi-memory-v1.writer-selected-runtime/v1",
            "model_runtime": asdict(profile.model_runtime), "image": study.image_id,
            "runtime_configuration_sha256": study.backend.spec.declaration.configuration_sha256,
            "base_evaluator_catalog_sha256": study.backend.spec.evaluator.catalog.content_sha256,
            "profile_content_sha256": profile.profile_content_sha256,
            "tokenizer_lock": _tokenizer_lock(),
            "tokenizer": "tiktoken-0.9.0/o200k_base-proxy-not-provider-billing"}
        _write_json(output / "selected-runtime.json", selected_runtime)
        files = ["config-input.json", "request.json", "source-cell.json", "original-card.json",
                 "source-evidence.json", "implementation.json", "model-profile.json",
                 "budget-evidence.json", "selected-runtime.json", "solver-image.lock.json",
                 "input-seal.json", *helpers]
        frozen = {name: (output / name).read_bytes() for name in files}
        seal = {"schema": "rsi-memory-v1.writer-seal/v1", "request_sha256": _sha(_canonical(config)),
            "source_memory_sha256": card.content_sha256, "source_evidence_sha256": _sha(evidence_raw),
            "files": {name: _sha(raw) for name, raw in frozen.items()},
            "source_only": True, "coding_metrics": False,
            "semantic_faithfulness": "not_automatically_certified",
            "target_memory_admission": "requires_separate_verified_lineage_admission"}
        _write_json(output / "request-seal.json", seal)

        def guard():
            guard_inputs()
            if any((output / name).read_bytes() != raw for name, raw in frozen.items()):
                raise ValueError("writer sealed input changed; use a new identity")
            if (study.backend.profile != profile or study.backend.plan != sealed_plan
                    or study.plan != sealed_plan
                    or study.backend.diagnostic_idle_seconds != config["idle_seconds"]
                    or study.backend.evaluation_cap_seconds != config["evaluation_seconds"]
                    or asdict(study.backend.profile.model_runtime) != selected_runtime["model_runtime"]
                    or study.backend.spec.declaration.configuration_sha256
                    != selected_runtime["runtime_configuration_sha256"]
                    or study.backend.spec.evaluator.catalog.content_sha256
                    != selected_runtime["base_evaluator_catalog_sha256"]):
                raise ValueError("selected writer runtime changed after sealing")

        backend = _SealedBackend(study.backend, guard, started + study.plan.total_wall_seconds,
                                 config)
        report = run_writer_variants(backend, card, output / "writers", encode=study.encode,
            token_ceiling=config["proxy_token_budget"], variants=tuple(config["variants"]),
            source_evidence=evidence)
        guard()
        terminal.update(status="finished", all_outputs_format_valid=report.get("complete") is True)
    except Exception as error:
        terminal.update(status="stopped", exception_type=type(error).__name__)
    finally:
        terminal["elapsed_seconds"] = time.monotonic() - started
        terminal["writer_runs"] = observed_writer_runs(output, config["variants"])
        _write_json(output / "terminal.json", terminal)
    return terminal


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = run_writer(args.config, args.output)
    print(json.dumps(result, sort_keys=True), flush=True)
    if result["status"] != "finished" or result.get("all_outputs_format_valid") is not True:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
