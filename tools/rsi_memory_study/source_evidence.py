"""Export bounded, verified source history from a sealed RSI Study cell.

The caller admits production paths explicitly. Only the source public issue,
recorded submission diffs and released verdict booleans cross this boundary;
card prose, private transcripts and future task material never do.
"""

from __future__ import annotations

import difflib
from dataclasses import asdict
from pathlib import Path, PurePosixPath
import re

import yaml

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import read_memory_card
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes

PUBLIC_SCENARIO_ROOT = safe.PUBLIC_SCENARIO_ROOT
PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAX_PRODUCTION_FILES = 16
_NON_PRODUCTION = re.compile(
    r"(?:^|[_.-])(?:tests?|testing|private|reference|references|hidden)(?:[_.-]|$)",
    re.IGNORECASE,
)
_SOURCE_SUFFIXES = frozenset({
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java",
    ".rb", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".sh",
})


class SourceEvidenceError(ValueError):
    """A source cell cannot be safely verified or exported."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise SourceEvidenceError(reason)


def _allowlist(paths: tuple[str, ...]) -> tuple[str, ...]:
    _require(type(paths) is tuple and 1 <= len(paths) <= MAX_PRODUCTION_FILES,
             "an explicit bounded production allowlist is required")
    _require(all(type(value) is str for value in paths), "invalid production path")
    _require(len(set(paths)) == len(paths), "duplicate production path")
    for value in paths:
        path = PurePosixPath(value)
        _require(0 < len(value) <= 512 and not path.is_absolute()
                 and path.as_posix() == value and "\\" not in value
                 and all(part not in (".", "..") and not part.startswith(".")
                         and not _NON_PRODUCTION.search(part) for part in path.parts)
                 and path.suffix in _SOURCE_SUFFIXES, "non-production or unsafe allowlist path")
    return paths


def verify_authored_source_package(package_spec: dict, *, expected_scenario_id: str | None = None,
                                   expected_task_id: str | None = None) -> dict:
    """Verify only an explicitly selected, qualified version-2 source package.

    This is harness metadata. Neither qualification selectors nor this proof
    are exported to a writer; normal source evidence keeps its existing schema.
    The original static benchmark package lookup remains the default.
    """
    try:
        from tools.rsi_memory_study import equality_curriculum as curriculum
        _require(type(package_spec) is dict and set(package_spec) == {"root", "seal_sha256"},
                 "authored source package requires exact root and seal")
        relative = package_spec["root"]
        _require(type(relative) is str, "invalid authored package root")
        path = PurePosixPath(relative)
        _require(not path.is_absolute() and path.as_posix() == relative and "\\" not in relative
                 and len(path.parts) == 4
                 and path.parts[:3] == ("artifacts", "rsi-memory-v1", "curriculum")
                 and safe._COMPONENT.fullmatch(path.parts[3]), "invalid authored package root")
        root = PROJECT_ROOT.joinpath(*path.parts)
        digest = package_spec["seal_sha256"]
        _require(type(digest) is str and safe._HASH.fullmatch(digest), "authored package must be content pinned")
        scenario, requirements = curriculum.verify_curriculum_package(root, digest)
        lineage = safe._json(root, "lineage.json")
        seal = safe._json(root, "package-seal.json")
        lineage_raw = safe._read(root, "lineage.json", safe.MAX_JSON_BYTES)
        _require(lineage.get("schema") == "rsi-memory-v1.equality-curriculum-lineage/v1"
                 and lineage.get("development_only") is True
                 and lineage.get("original_score_unchanged") is True
                 and lineage.get("reference_solution_used") is False
                 and lineage.get("provider_called") is False
                 and lineage.get("nonproduction_source_changes") == []
                 and lineage.get("reconstructed_matches_filtered_final") is True
                 and seal["lineage_sha256"] == safe._sha(lineage_raw)
                 and scenario.source_revision == "authored-equality-curriculum-v2:sha256:"
                     + safe._sha(safe._canonical(lineage)), "authored source lineage is not verified version 2")
        _require(len(scenario.coding_tasks) == 1 and scenario.code_state_policy.value == "reset",
                 "authored source needs one isolated reset task")
        task = scenario.coding_tasks[0]
        source = task.repository_source
        _require(task.coding_task_id == "equality-binary-assumptions-v2"
                 and task.reference_solution_path is None and source is not None
                 and source.revision == lineage["new_revision"] == requirements["repository_revision"]
                 and requirements["scenario_id"] == scenario.scenario_id
                 and lineage["authored_tests_sha256"] == safe._sha(curriculum.AUTHORED_TESTS.encode())
                 and lineage["new_target_selectors"] == list(curriculum.TARGET_TESTS)
                 and safe._read(root, "equality_curriculum.py", safe.MAX_FILE_BYTES)
                     == Path(curriculum.__file__).read_bytes(), "authored source version, task or builder differs")
        if expected_scenario_id is not None:
            _require(scenario.scenario_id == expected_scenario_id, "authored source scenario differs")
        if expected_task_id is not None:
            _require(task.coding_task_id == expected_task_id, "authored source task differs")
        from agent_memory_lab.experiment_orchestrator.learning_production_application import load_frozen_learning_runtime
        catalog = load_frozen_learning_runtime().execution_environment_runtime.construction_spec.evaluator.catalog
        routes = [route for route in catalog.routes
                  if route.binding_id == requirements["parent_binding_id"]
                  and route.scenario_id == requirements["parent_scenario_id"]
                  and requirements["parent_repository_revision"] in route.repository_revisions]
        _require(len(routes) == 1 and catalog.content_sha256 == requirements["parent_catalog_sha256"]
                 and catalog.evaluator_id == requirements["evaluator_id"]
                 and catalog.configuration_sha256 == requirements["evaluator_configuration_sha256"],
                 "authored source parent evaluator catalog differs")
        route = routes[0]
        _require(route.image.image_content_id == requirements["image_content_id"]
                 and route.image.image_reference == requirements["image_reference"]
                 and asdict(route.resources) == requirements["resources"], "authored source evaluator route differs")
        qualification_raw = safe._read(root, "qualification/result.json", safe.MAX_JSON_BYTES)
        qualification = safe._json(root, "qualification/result.json")
        _require(qualification.get("schema") == "rsi-memory-v1.curriculum-baseline-admission/v1"
                 and qualification.get("status") == "admitted"
                 and qualification.get("provider_called") is False
                 and qualification.get("private_output_exported") is False
                 and qualification.get("benchmark_score_eligible") is False
                 and qualification.get("exception_type") is None
                 and qualification.get("package_seal_sha256") == digest
                 and qualification.get("partition_statuses") == {"target": "fail", "regression": "pass"}
                 and all(qualification.get(key) is True for key in (
                     "evaluation_evidence_verified", "snapshot_unchanged", "owned_cleanup_proven")),
                 "authored source lacks a qualified failing baseline")
        containers = qualification.get("owned_evaluator_cleanup")
        _require(type(containers) is list and 2 <= len(containers) <= 16
                 and all(type(row) is dict and all(row.get(key) is True for key in
                         ("created", "removed", "network_none"))
                         and type(row.get("container_id")) is str
                         and safe._HASH.fullmatch(row["container_id"]) for row in containers)
                 and len({row["container_id"] for row in containers}) == len(containers),
                 "authored baseline cleanup or network isolation is unproven")
        baseline = safe._path(root, "qualification/candidate", directory=True)
        baseline_hash = safe._tree_hash(baseline)
        _require(baseline_hash == qualification["snapshot_sha256"] == lineage["filtered_seed_tree_sha256"],
                 "authored source qualified seed changed")
        allowed = _allowlist(tuple(lineage["production_allowlist"]))
        public_issue = safe._read(scenario.bundle_root, task.specification_path, safe.MAX_ISSUE_BYTES)
        return {
            "schema_version": "rsi-memory-v1.authored-source-package-admission/v1",
            "root": relative, "package_seal_sha256": digest,
            "lineage_sha256": safe._sha(lineage_raw),
            "qualification_result_sha256": safe._sha(qualification_raw),
            "scenario_id": scenario.scenario_id, "task_id": task.coding_task_id,
            "scenario_yaml_sha256": safe._sha(safe._read(root, "scenario/scenario.yaml", safe.MAX_JSON_BYTES)),
            "public_specification_sha256": safe._sha(public_issue), "repository": "sympy/sympy",
            "snapshot_revision": source.revision, "upstream_revision": source.upstream_revision,
            "source_revision": scenario.source_revision, "baseline_snapshot_sha256": baseline_hash,
            "production_file_sha256": {name: safe._sha(safe._read(baseline, name, safe.MAX_FILE_BYTES))
                                       for name in allowed}, "development_only": True,
        }
    except SourceEvidenceError:
        raise
    except Exception:
        raise SourceEvidenceError("authored source package admission unavailable or invalid") from None


def _source_package_context(root: Path, cell: dict, request: dict, stage: dict):
    if "source_package" not in request:
        return PUBLIC_SCENARIO_ROOT / cell["scenario_id"], None
    proof = verify_authored_source_package(request["source_package"],
        expected_scenario_id=cell["scenario_id"], expected_task_id=cell["task_id"])
    raw = safe._read(root, "source-package-admission.json", safe.MAX_JSON_BYTES)
    _require(safe._sha(raw) == stage["config"]["notes"]["source_package_admission_sha256"]
             and safe._json(root, "source-package-admission.json") == proof,
             "source stage authored package admission differs")
    _require(safe._sha(safe._read(root, "source-package/package-seal.json", safe.MAX_JSON_BYTES))
             == proof["package_seal_sha256"]
             and safe._sha(safe._read(root, "source-package/qualification/result.json", safe.MAX_JSON_BYTES))
             == proof["qualification_result_sha256"], "archived authored package lineage differs")
    archived_seal = safe._json(root, "source-package/package-seal.json")
    for name, digest in archived_seal["files"].items():
        limit = safe.MAX_TREE_BYTES if name.endswith("repository.bundle") else safe.MAX_FILE_BYTES
        _require(safe._sha(safe._read(root, "source-package/" + name, limit)) == digest,
                 "archived authored source package changed")
    return safe._path(root, "source-package/scenario", directory=True), proof


def _sealed_stage(root: Path, cell: dict, expected_request_sha256: str | None) -> tuple[dict, dict]:
    request = safe._json(root, "request.json")
    seal = safe._json(root, "request-seal.json")
    _require(request.get("schema") == "rsi-memory-v1.stage-config/v1"
             and request.get("stage") == cell["stage"], "source request identity differs")
    request_hash = safe._sha(safe._canonical(request))
    _require(request_hash == seal["request_sha256"], "source request seal differs")
    if expected_request_sha256 is not None:
        _require(isinstance(expected_request_sha256, str)
                 and safe._HASH.fullmatch(expected_request_sha256)
                 and request_hash == expected_request_sha256, "caller request commitment differs")
    runner_hash = safe._sha(safe._read(root, "run_stage.py", safe.MAX_FILE_BYTES))
    _require(runner_hash == seal["runner_sha256"], "frozen source runner differs")
    _require(safe._sha(safe._read(root, "diagnostics.py", safe.MAX_FILE_BYTES))
             == seal["diagnostics_sha256"], "frozen source diagnostics differ")
    helpers = seal.get("execution_helpers")
    legacy_four = {"run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py"}
    old_five = legacy_four | {"source_trace.py"}
    current_six = old_five | {"mechanisms.py"}
    if helpers is None:
        _require("source_package" not in request and "task_environment" not in request
                 and "capture_strategy" not in request,
                 "explicit source environment requires a complete helper seal")
    else:
        if "source_package" in request:
            expected = (current_six | {"equality_curriculum.py"},)
        elif request.get("native_client") == "codex01591-memory-v2":
            expected = (current_six | {"codex01591_image.py", "lesson_stage.py", "transferable_lessons.py",
                                       "legacy_source.py"},)
        elif "task_environment" in request:
            expected = (current_six | {"task_environment.py"},)
        else:
            expected = (legacy_four, old_five, current_six)
        _require(type(helpers) is dict and set(helpers) in expected,
                 "source execution helper inventory differs")
        for name, digest in helpers.items():
            _require(type(digest) is str and safe._HASH.fullmatch(digest)
                     and safe._sha(safe._read(root, name, safe.MAX_FILE_BYTES)) == digest,
                     "frozen source execution helper differs")
        _require(helpers["run_stage.py"] == runner_hash
                 and helpers["diagnostics.py"] == seal["diagnostics_sha256"],
                 "source execution helper commitments disagree")
    stage = safe._json(root, cell["stage"] + "/plan.json")
    config = stage["config"]
    _require(stage["sha256"] == safe._sha(safe._canonical(config))
             and config.get("schema") == "memory-probe-v2.stage/v1"
             and config["stage"] == cell["stage"]
             and config.get("success_capture") is True, "source stage seal differs")
    _require(config["notes"]["request_sha256"] == request_hash
             and config["notes"]["runner_sha256"] == runner_hash,
             "source stage does not bind the sealed request")
    if "task_environment" in request:
        from tools.rsi_memory_study.task_environment import verify_task_environment
        proof = verify_task_environment(PROJECT_ROOT, request["task_environment"],
            expected_scenario_id=cell["scenario_id"], expected_task_ids=(cell["task_id"],))
        raw = safe._read(root, "task-environment-admission.json", safe.MAX_JSON_BYTES)
        _require(safe._sha(raw) == config["notes"]["task_environment_admission_sha256"]
                 and safe._json(root, "task-environment-admission.json") == proof,
                 "source task environment admission differs")
    requested = request["cells"]
    _require(type(requested) is list and 1 <= len(requested) <= 12
             and all(type(row) is dict for row in requested), "invalid request assignments")
    _require(config["assignments"] == [{**row, "dataset": "rsi-development"} for row in requested],
             "source stage assignments differ from request")
    matching = [row for row in requested if row.get("cell_id") == cell["cell_id"]]
    _require(len(matching) == 1 and matching[0].get("role") == "source"
             and matching[0].get("arm") == "source" and matching[0].get("memory") is None
             and all(cell.get(key) == value for key, value in matching[0].items()),
             "source cell is not the request's unconditioned source")
    budget = config["budget"]
    for requested_key, budget_key in (
        ("source_seconds", "source_timeout_seconds"),
        ("reader_seconds", "reader_timeout_seconds"),
        ("source_attempts", "source_max_attempts"),
        ("evaluation_seconds", "evaluation_timeout_seconds"),
    ):
        _require(type(request[requested_key]) is int
                 and request[requested_key] == budget[budget_key], "source request budget differs")
    _require(1 <= request["source_attempts"] <= 3, "source submission budget is invalid")
    return request, stage


def build_source_evidence(
    study_root: Path,
    cell: dict,
    *,
    production_allowlist: tuple[str, ...],
    expected_request_sha256: str | None = None,
) -> dict:
    """Return writer-compatible source-only evidence; never run or write a writer.

    ``cell`` must exactly match its persisted RSI row. Optional caller pinning
    binds extraction to a request hash stored outside the study directory.
    Integrity hashing covers full source trees, but exports only admitted paths.
    """
    return _build_source_evidence(
        study_root, cell, _allowlist(production_allowlist), expected_request_sha256,
    )


def _capture_payload(card) -> dict:
    body = card.to_dict()
    if body.get("schema") == "memory-probe/transferable-lesson/v2":
        return {"schema": "memory-probe/transferable-capture/v2", **{
            key: body[key] for key in (
                "invariant", "concepts", "affected_surfaces", "trigger", "verification_contexts",
                "change_summary", "preserve", "do_not_apply_when",
            )
        }}
    return {"schema": "memory-probe/success-capture/v1", **{
        key: body[key] for key in (
            "trigger", "scope", "failed_approach", "correction", "explanation",
            "preserve", "do_not_apply_when",
        )
    }}


def _source_capture_strategy_proof(root, cell, request, config, telemetry, card, *, capture_format):
    """Verify only the explicit new source strategy; legacy proofs keep their shape."""
    notes = config.get("notes", {})
    phases = telemetry.get("phases", [])
    _require(type(notes) is dict and type(phases) is list, "invalid source capture metadata")
    strategy_phase_keys = {"capture_strategy_id", "capture_strategy_sha256", "capture_prompt_sha256", "capture_evidence"}
    if "capture_strategy" not in request:
        native = telemetry.get("native_client")
        _require("capture_strategy" not in config and "capture_strategy" not in notes
                 and "capture_strategy" not in telemetry
                 and not (type(native) is dict and "capture_strategy" in native)
                 and not any(type(row) is dict and strategy_phase_keys.intersection(row) for row in phases),
                 "source contains an unrequested capture strategy")
        return None
    from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_router as strategy
    from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as derived_v3
    from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as memory_v2
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_memory as client
    strategy_id = strategy.validate_capture_strategy(request["capture_strategy"], capture_format=capture_format)
    _require(strategy_id is not None, "explicit capture strategy cannot be empty")
    client.require_memory_client_config(request)
    descriptor = strategy.capture_strategy_descriptor(strategy_id)
    prompt_builder = strategy.capture_prompt_builder(strategy_id)
    if strategy_id == derived_v3.CAPTURE_STRATEGY_ID:
        _require(prompt_builder is derived_v3.build_derived_laws_capture_prompt,
                 "source strategy must use its original v3 prompt builder")
        builder_modules = (derived_v3, memory_v2)
    else:
        from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_bounded as bounded
        _require(strategy_id == strategy.BOUNDED_CAPTURE_STRATEGY_ID == bounded.CAPTURE_STRATEGY_ID
                 and prompt_builder is bounded.build_bounded_derived_laws_capture_prompt,
                 "source strategy must use its finite bounded-v4 prompt builder")
        builder_modules = (derived_v3, memory_v2, bounded)
    _require(config.get("capture_strategy") == strategy_id
             and safe._canonical(notes.get("capture_strategy")) == safe._canonical(descriptor)
             and safe._canonical(telemetry.get("capture_strategy")) == safe._canonical(descriptor),
             "source capture strategy does not bind request, plan and actual runtime")
    budget = config["budget"]
    for key, value in {"source_timeout_seconds": 900, "reader_timeout_seconds": 900,
                       "evaluation_timeout_seconds": 120, "source_max_attempts": 1,
                       "capture_timeout_seconds": 90}.items():
        _require(type(budget.get(key)) is int and budget[key] == value,
                 "source strategy requires MED/900 once and separate LOW/90 capture")
    _require(budget.get("agent_id") == "codex" and budget.get("source_effort") == "medium"
             and budget.get("reader_effort") == "medium" and budget.get("writer_effort") == "low"
             and config["image"] == client.IMAGE_ID
             and len(telemetry["attempts"]) == 1 and card.source_outcome == "first_try_success",
             "source strategy solver identity or success sequence differs")
    native = telemetry["native_client"]
    _require(type(native) is dict and native.get("client_id") == client.CLIENT_ID
             and native.get("profile_id") == client.PROFILE_ID
             and native.get("capture_format") == capture_format
             and safe._canonical(native.get("capture_strategy")) == safe._canonical(descriptor),
             "source strategy requires its explicit capture-capable native binding")
    captures = [row for row in phases if type(row) is dict and row.get("stage") == "capture"]
    diagnostics = [row for row in phases if type(row) is dict and row.get("stage") == "diagnostic"]
    _require(len(captures) == len(diagnostics) == 1
             and all(type(row) is dict for row in phases)
             and [(row.get("stage"), row.get("result")) for row in phases] == [
                 ("diagnostic", "CandidateCompleted"), ("evaluation", "LearningOperationCompleted"),
                 ("capture", "LearningOperationCompleted"), ("close", "LearningOperationCompleted")],
             "source strategy requires its complete ordered solver, evaluation, capture and close lifecycle")
    capture = captures[0]
    expected_parameters = {"parallel_tool_calls": False, "reasoning_context": "all_turns",
                           "reasoning_effort": "medium", "verbosity": "low"}
    for phase, effort in ((diagnostics[0], "medium"), (capture, "low")):
        gateway = phase["gateway_runtime"]
        parameters = {**expected_parameters, "reasoning_effort": effort}
        _require(type(gateway) is dict and gateway.get("status") == "observed"
                 and gateway.get("requested_model_id") == "gpt-6.1-sol"
                 and gateway.get("resolved_model_id") == "gpt-6.1-sol"
                 and safe._canonical(gateway.get("parameters")) == safe._canonical(parameters)
                 and gateway.get("inference_parameter_capture_complete") is True
                 and type(gateway.get("inference_request_count")) is int
                 and 1 <= gateway["inference_request_count"] <= 100
                 and type(gateway.get("model_request_count")) is int
                 and gateway["inference_request_count"] == gateway["model_request_count"]
                 and type(gateway.get("content_sha256")) is str
                 and safe._HASH.fullmatch(gateway["content_sha256"]),
                 "source strategy actual solver/capture wire is unproven")
    _require(safe._canonical(native.get("expected_capture_parameters")) ==
             safe._canonical({**expected_parameters, "reasoning_effort": "low"}),
             "source strategy capture wire declaration differs")
    # Actual prompt suppliers must match the archive before replay. v4 also
    # archives its new router, without adding that selector to the supplier map
    # or requiring historical v3 archives to contain a future module.
    implementation = safe._json(root, cell["stage"] + "/implementation.json")
    _require(implementation.get("schema_version") == "memory-probe-local-implementation-v1"
             and implementation.get("source_archive") == "implementation-source",
             "source strategy builder archive is unavailable")
    builder_sources = {}
    archived_modules = builder_modules + ((strategy,) if strategy_id == strategy.BOUNDED_CAPTURE_STRATEGY_ID else ())
    for module in archived_modules:
        module_path = Path(module.__file__).absolute()
        relative = "experiment_orchestrator/" + module_path.name
        current = safe._read(module_path.parent, module_path.name, safe.MAX_FILE_BYTES)
        digest = safe._sha(current)
        _require(implementation["files"].get(relative) == digest
                 and safe._read(root, cell["stage"] + "/implementation-source/" + relative,
                                safe.MAX_FILE_BYTES) == current,
                 "source strategy prompt builder differs from the recorded source")
        if module in builder_modules:
            builder_sources[relative] = digest
    prompt_sha256 = safe._sha(prompt_builder(
        output_path="memory-probe/capture.json", source_outcome=card.source_outcome).encode("utf-8"))
    _require(capture.get("capture_strategy_id") == strategy_id
             and capture.get("capture_strategy_sha256") == descriptor["sha256"]
             and capture.get("capture_prompt_sha256") == prompt_sha256,
             "source strategy actual capture prompt differs from the recorded builder")
    evidence = capture["capture_evidence"]
    attempt = telemetry["attempts"][0]
    capture_id = cell["run_id"] + "-capture"
    expected_evidence = {
        "capture_id": capture_id, "source_attempt_id": attempt["attempt_id"],
        "source_feedback_id": "validated-success:" + attempt["evaluation_id"],
        "agent_session_id": telemetry["session_id"],
        "read_only_workspace_lease_id": "capture-read-only-lease:" + capture_id,
        "read_only_workspace_enforcement_evidence_id": "capture-read-only-enforcement:" + capture_id,
        "candidate_tree_before_sha256": attempt["candidate_snapshot_sha256"],
        "candidate_tree_after_sha256": attempt["candidate_snapshot_sha256"],
        "reasoning_effort": "low",
    }
    evidence_flags = {"read_only_workspace_lease_activated_before_agent", "candidate_write_capability_absent_throughout",
                      "read_only_workspace_lease_closed", "grant_revoked", "process_reaped", "streams_drained"}
    _require(type(evidence) is dict
             and set(evidence) == set(expected_evidence) | evidence_flags |
                 {"task_position", "absolute_timeout_seconds", "candidate_write_attempt_count"}
             and all(evidence.get(key) == value for key, value in expected_evidence.items())
             and type(evidence.get("task_position")) is int and evidence["task_position"] == 1
             and type(evidence.get("absolute_timeout_seconds")) is int and evidence["absolute_timeout_seconds"] == 90
             and type(evidence.get("candidate_write_attempt_count")) is int and evidence["candidate_write_attempt_count"] == 0
             and all(evidence.get(key) is True for key in evidence_flags),
             "source strategy read-only capture identity or typed close is unproven")
    expected_card = {"schema": memory_v2.MEMORY_SCHEMA_V2, "memory_id": card.memory_id,
                     "content_sha256": card.content_sha256, "source_task_id": card.source_task_id,
                     "source_revision": card.source_revision}
    _require(telemetry.get("capture_card") == expected_card,
             "source strategy output card differs from actual capture")
    return {"strategy_id": strategy_id, "strategy_sha256": descriptor["sha256"],
            "capture_prompt_sha256": prompt_sha256,
            "capture_evidence_sha256": safe._sha(safe._canonical(evidence)),
            "prompt_builder_sources": builder_sources}


def _build_source_evidence(study_root, cell, allowed, expected_request_sha256=None,
                           *, capture_format="original-card-v1"):
    """Shared source verifier; retrieval may verify without exporting any diff."""
    try:
        root = Path(study_root).absolute()
        _require(type(cell) is dict, "source cell must be a recorded object")
        for key in ("stage", "cell_id", "run_id", "scenario_id", "task_id"):
            _require(isinstance(cell.get(key), str) and safe._COMPONENT.fullmatch(cell[key]),
                     "invalid source identity")
        rows = safe._json(root, "cells.json")
        _require(type(rows) is list and len(rows) <= 12, "invalid recorded cells")
        matches = [row for row in rows if row.get("stage") == cell["stage"]
                   and row.get("cell_id") == cell["cell_id"]]
        _require(len(matches) == 1 and matches[0] == cell, "source cell differs from recorded identity")
        _require(cell.get("status") == "completed" and cell.get("role") == "source"
                 and cell.get("arm") == "source"
                 and all(cell.get(key) is True for key in
                         ("source", "target_pass", "regression_pass", "cleanup_proven")),
                 "source must have completed safely")
        request, stage = _sealed_stage(root, cell, expected_request_sha256)
        config = stage["config"]
        public_package, _ = _source_package_context(root, cell, request, stage)
        prefix = f"{cell['stage']}/work/{cell['cell_id']}"
        telemetry = safe._json(root, prefix + "/telemetry.json")
        binding = safe._json(root, prefix + "/probe-binding.json")
        provenance, run = telemetry["provenance"], binding["run"]
        projected = f"memory-probe-v1-{cell['scenario_id']}-{cell['task_id']}"
        session = telemetry["session_id"]
        _require(isinstance(session, str) and safe._COMPONENT.fullmatch(session),
                 "invalid source session")
        _require(all(telemetry.get(key) is True for key in
                     ("source", "success_capture", "cleanup_proven", "capture_candidate_unchanged")),
                 "source lifecycle is unproven")
        _require(run["run_id"] == cell["run_id"] and run["scenario_id"] == projected
                 and provenance["scenario_id"] == projected
                 and provenance["coding_task_id"] == cell["task_id"], "source provenance differs")
        positions = run["positions"]
        _require(type(positions) is list and len(positions) == 1
                 and positions[0]["coding_task_id"] == cell["task_id"]
                 and positions[0]["task_position"] == 1, "source position differs")
        commitment = positions[0]["evaluation_semantic_commitment"]
        _require(type(commitment) is dict and bool(commitment)
                 and commitment == provenance["evaluation_semantic_commitment"],
                 "source evaluator commitment differs")
        planned = config["task_commitments"][cell["scenario_id"] + "/" + cell["task_id"]]
        _require(planned["projection_sha256"] == run["scenario_content_sha256"]
                 == provenance["scenario_content_sha256"]
                 and planned["catalog_sha256"] == binding["catalog_sha256"]
                 == provenance["catalog_sha256"]
                 and config["image"] == binding["agent_image"] == provenance["agent_image"],
                 "source runtime commitment differs")
        memory_file = f"{cell['stage']}/memories/{cell['cell_id']}.json"
        _require(cell["memory_file"] == memory_file, "source capture location differs")
        safe._read(root, memory_file, safe.MAX_JSON_BYTES)
        if capture_format == "transferable-lesson-v2":
            from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
            _require(request.get("capture_format") == capture_format
                     and config.get("notes", {}).get("capture_format") == capture_format
                     and telemetry.get("capture_format") == capture_format,
                     "v2 capture format must bind request, plan and actual runtime")
            card = read_transferable_memory_card(root, memory_file)
        else:
            _require(capture_format == "original-card-v1", "unknown source capture format")
            card = read_memory_card(root, memory_file)
        _require(card.source_task_id == cell["task_id"]
                 and card.source_revision == provenance["source_revision"]
                 and card.memory_id == cell["run_id"] + "-memory", "source capture identity differs")
        capture_file = prefix + f"/memory-state/{cell['run_id']}/memory-probe/capture.json"
        _require(safe._json(root, capture_file) == _capture_payload(card),
                 "source card differs from its recorded capture")
        issue = safe._read(root, prefix + "/coding-tasks/position-1/materialized-task/"
                           "coding_task/specification.md", safe.MAX_ISSUE_BYTES)
        public_issue = safe._read(public_package,
                                 f"public/coding_tasks/{cell['task_id']}.md",
                                 safe.MAX_ISSUE_BYTES)
        _require(issue == public_issue, "source public specification differs")
        snapshots = prefix + "/private-candidate-snapshots/position-1"
        baseline = safe._path(root, snapshots + "/task-entry", directory=True)
        baseline_hash = safe._tree_hash(baseline)
        attempts = telemetry["attempts"]
        _require(type(attempts) is list and 1 <= len(attempts) <= request["source_attempts"],
                 "invalid source submission count")
        previous, exported = baseline_hash, []
        for number, attempt in enumerate(attempts, 1):
            candidate_hash = attempt["candidate_snapshot_sha256"]
            attempt_id = f"{cell['run_id']}-attempt-{number}"
            _require(isinstance(candidate_hash, str) and safe._HASH.fullmatch(candidate_hash)
                     and attempt["attempt_id"] == attempt_id
                     and attempt["agent_session_id"] == session
                     and attempt["delta_base_tree_sha256"] == previous
                     and attempt["evaluated_snapshot_sha256"] == candidate_hash
                     and attempt["evaluation_id"] ==
                     f"candidate:{cell['run_id']}:task-1:attempt-{number}:evaluation:evidence"
                     and attempt["evaluation_semantic_commitment"] == commitment
                     and attempt["infrastructure_failure"] is False
                     and all(type(attempt.get(key)) is bool for key in
                             ("target_passed", "regression_passed")),
                     "source attempt provenance or verdict differs")
            candidate = safe._path(root, snapshots + f"/attempt-{number}", directory=True)
            _require(safe._tree_hash(candidate) == candidate_hash, "source snapshot hash differs")
            changes = []
            for relative in allowed:
                before = safe._read(baseline, relative, safe.MAX_FILE_BYTES)
                after = safe._read(candidate, relative, safe.MAX_FILE_BYTES)
                if before == after:
                    continue
                diff = "".join(difflib.unified_diff(
                    safe._text(before).splitlines(keepends=True),
                    safe._text(after).splitlines(keepends=True),
                    fromfile="task-entry/" + relative, tofile=f"attempt-{number}/" + relative, n=3,
                ))
                _require(len(diff.encode("utf-8")) <= safe.MAX_DIFF_BYTES,
                         "source production diff exceeds budget")
                changes.append({"path": relative, "before_sha256": safe._sha(before),
                                "after_sha256": safe._sha(after), "diff": diff})
            _require(safe._tree_hash(candidate) == candidate_hash,
                     "source candidate changed during extraction")
            exported.append({"attempt_number": number, "attempt_id": attempt_id,
                             "candidate_snapshot_sha256": candidate_hash,
                             "evaluation_id": attempt["evaluation_id"],
                             "target_passed": attempt["target_passed"],
                             "regression_passed": attempt["regression_passed"],
                             "production_changes_from_task_entry": changes})
            previous = candidate_hash
        _require(exported[-1]["target_passed"] and exported[-1]["regression_passed"]
                 and not any(item["target_passed"] and item["regression_passed"]
                             for item in exported[:-1]), "source success sequence differs")
        _require(card.source_outcome ==
                 ("first_try_success" if len(exported) == 1 else "success_after_failure"),
                 "source capture outcome differs")
        _require(safe._tree_hash(baseline) == baseline_hash, "source entry changed during extraction")
        _require(safe._tree_hash(safe._path(root, snapshots + "/capture-after", directory=True))
                 == previous, "read-only capture changed source candidate")
        strategy_proof = _source_capture_strategy_proof(root, cell, request, config, telemetry, card,
                                                        capture_format=capture_format)
        result = {
            "schema_version": safe.SCHEMA, "evidence_kind": safe.EVIDENCE_KIND,
            "source_task_id": cell["task_id"], "source_memory_sha256": card.content_sha256,
            "source": {"scenario_id": cell["scenario_id"], "run_id": cell["run_id"],
                       "stage": cell["stage"], "cell_id": cell["cell_id"], "session_id": session,
                       "source_revision": card.source_revision, "source_memory_id": card.memory_id,
                       "request_sha256": safe._sha(safe._canonical(request)),
                       "stage_plan_sha256": stage["sha256"],
                       "task_entry_snapshot_sha256": baseline_hash},
            "public_issue": {"text": safe._text(issue), "sha256": safe._sha(issue)},
            "production_diff_allowlist": list(allowed), "attempts": exported,
            "limitations": [
                "Only recorded source submissions; internal trial-and-error is unobserved.",
                "Verdicts do not identify hidden failures; no evaluator test bodies are exported.",
                "Only explicitly admitted production diffs are supplied; full trees are integrity-hashed.",
                "The source card supplies identity and hash only; its prose is not evidence.",
            ],
        }
        if strategy_proof is not None:
            result["source_capture_strategy"] = strategy_proof
        safe.canonical_writer_source_evidence_bytes(result)
        if capture_format == "original-card-v1":
            source_evidence_bytes(card, result)
        return result
    except SourceEvidenceError:
        raise
    except safe.WriterSourceEvidenceError as error:
        raise SourceEvidenceError(str(error)) from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SourceEvidenceError("source evidence unavailable or invalid") from None


def _edge_identity(row: dict, side: str) -> tuple[str, str]:
    item = row[side]
    scenario = item.get("scenario_id", row.get("scenario_id"))
    task = item["coding_task_id"]
    _require(all(isinstance(value, str) and safe._COMPONENT.fullmatch(value)
                 for value in (scenario, task)), "invalid declared edge identity")
    return scenario, task


def _source_package_proof(root: Path, cell: dict, declared_source: dict, repository: str) -> dict:
    """Bind the declared historical source to its package and verified entry tree."""
    _require(isinstance(repository, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository),
             "declared source repository is missing")
    request, stage = _sealed_stage(root, cell, None)
    package, authored = _source_package_context(root, cell, request, stage)
    if authored is not None:
        _require(declared_source.get("authored_package_root") == authored["root"]
                 and declared_source.get("authored_package_seal_sha256") == authored["package_seal_sha256"]
                 and repository == authored["repository"], "declared authored source package differs")
    else:
        _require("authored_package_root" not in declared_source
                 and "authored_package_seal_sha256" not in declared_source,
                 "static source cannot be relabeled as an authored package")
    raw_scenario = safe._read(package, "scenario.yaml", safe.MAX_JSON_BYTES)
    scenario = yaml.safe_load(raw_scenario)
    _require(type(scenario) is dict and scenario.get("scenario_id") == cell["scenario_id"],
             "source package identity differs")
    tasks = [task for task in scenario["coding_tasks"]
             if task.get("coding_task_id") == cell["task_id"]]
    _require(len(tasks) == 1, "source package does not uniquely contain the source")
    source = tasks[0]["repository_source"]
    _require(source["revision"] == declared_source["snapshot_revision"]
             and source["upstream_revision"] == declared_source["upstream_revision"],
             "declared source repository revision differs")
    public_issue = safe._read(package, tasks[0]["specification_path"], safe.MAX_ISSUE_BYTES)
    _require(safe._sha(public_issue) == declared_source["public_specification_sha256"],
             "declared source specification differs")
    files = declared_source["production_file_sha256"]
    _require(type(files) is dict and bool(files), "declared source lacks production commitments")
    allowed = _allowlist(tuple(files))
    prefix = f"{cell['stage']}/work/{cell['cell_id']}"
    baseline = safe._path(root, prefix + "/private-candidate-snapshots/position-1/task-entry",
                          directory=True)
    for relative in allowed:
        digest = files[relative]
        _require(isinstance(digest, str) and safe._HASH.fullmatch(digest)
                 and safe._sha(safe._read(baseline, relative, safe.MAX_FILE_BYTES)) == digest,
                 "declared source production commitment differs")
    result = {"repository": repository, "snapshot_revision": source["revision"],
            "upstream_revision": source["upstream_revision"],
            "scenario_yaml_sha256": safe._sha(raw_scenario),
            "public_specification_sha256": safe._sha(public_issue),
            "verified_production_files": list(allowed)}
    if authored is not None:
        result.update(kind="authored_equality_curriculum_v2", authored_package_root=authored["root"],
                      authored_package_seal_sha256=authored["package_seal_sha256"],
                      lineage_sha256=authored["lineage_sha256"],
                      qualification_result_sha256=authored["qualification_result_sha256"],
                      development_only=True)
    return result


def _admit_source_memory(
    root: Path,
    relative_path: str,
    expected_sha256: str,
    *,
    target_scenario_id: str,
    target_task_id: str,
    arm: str,
    declared_edges_path: Path,
    expected_descriptor_sha256: str | None = None,
    capture_format: str = "original-card-v1",
):
    """Return a historical source card and a harness-only admission proof.

    A card/hash pair alone is insufficient: it must be the exact capture owned
    by one recorded, safe source cell. Matched reads require a declared edge;
    mismatched reads intentionally permit unrelated historical sources. Never
    give this target-aware audit or discovery descriptor to a source writer.
    """
    try:
        root = Path(root).absolute()
        _require(isinstance(relative_path, str)
                 and PurePosixPath(relative_path).as_posix() == relative_path
                 and not PurePosixPath(relative_path).is_absolute()
                 and "\\" not in relative_path
                 and all(part not in (".", "..") for part in PurePosixPath(relative_path).parts),
                 "invalid source memory path")
        _require(isinstance(expected_sha256, str) and safe._HASH.fullmatch(expected_sha256),
                 "invalid expected source memory hash")
        _require(arm in ("matched", "mismatched"), "admission requires a memory comparison arm")
        _require(all(isinstance(value, str) and safe._COMPONENT.fullmatch(value)
                     for value in (target_scenario_id, target_task_id)), "invalid target identity")
        rows = safe._json(root, "cells.json")
        _require(type(rows) is list and len(rows) <= 12 and all(type(row) is dict for row in rows),
                 "invalid recorded source cells")
        matches = [row for row in rows if row.get("memory_file") == relative_path]
        _require(len(matches) == 1, "source memory must belong to exactly one recorded source cell")
        cell = matches[0]
        source_identity = (cell["scenario_id"], cell["task_id"])
        target_identity = (target_scenario_id, target_task_id)
        _require(source_identity != target_identity, "target cannot be its own source memory")
        # No production diff is exported at retrieval; all lifecycle, snapshot
        # and capture invariants still pass the same verifier as writer inputs.
        verified = _build_source_evidence(root, cell, (), capture_format=capture_format)
        if capture_format == "transferable-lesson-v2":
            from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
            card = read_transferable_memory_card(root, relative_path)
        else:
            card = read_memory_card(root, relative_path)
        _require(card.content_sha256 == expected_sha256 == verified["source_memory_sha256"],
                 "expected source memory hash differs")
        descriptor_path = Path(declared_edges_path).absolute()
        descriptor_bytes = safe._read(descriptor_path.parent, descriptor_path.name, safe.MAX_JSON_BYTES)
        descriptor_hash = safe._sha(descriptor_bytes)
        if expected_descriptor_sha256 is not None:
            _require(isinstance(expected_descriptor_sha256, str)
                     and safe._HASH.fullmatch(expected_descriptor_sha256)
                     and descriptor_hash == expected_descriptor_sha256,
                     "declared edge descriptor commitment differs")
        descriptor = safe._json(descriptor_path.parent, descriptor_path.name)
        _require(safe._read(descriptor_path.parent, descriptor_path.name, safe.MAX_JSON_BYTES)
                 == descriptor_bytes, "declared edge descriptor changed during admission")
        _require(descriptor.get("schema_version") == "agent-memory-lab.rsi-task-discovery/v1"
                 and type(descriptor.get("candidates")) is list
                 and 1 <= len(descriptor["candidates"]) <= 128, "unsupported declared edge descriptor")
        sources, edges = [], []
        for row in descriptor["candidates"]:
            _require(type(row) is dict, "invalid declared edge")
            if _edge_identity(row, "source") == source_identity:
                sources.append(row)
                if _edge_identity(row, "target") == target_identity:
                    edges.append(row)
        _require(bool(sources), "historical source is not in the declared source pool")
        if capture_format == "transferable-lesson-v2":
            # A v2 bank is retrieved by public concepts, not a predeclared target edge.
            # The frozen source pool and source package are still independently verified.
            chosen = edges[0] if len(edges) == 1 else sources[0]
        elif arm == "matched":
            _require(len(edges) == 1, "matched source requires exactly one declared source-to-target edge")
            chosen = edges[0]
        else:
            _require(not edges, "mismatched arm cannot use a declared matched edge")
            chosen = sources[0]
        repository = chosen["source"].get("repository", chosen.get("repository"))
        package_proof = _source_package_proof(root, cell, chosen["source"], repository)
        capture_relative = (f"{cell['stage']}/work/{cell['cell_id']}/memory-state/"
                            f"{cell['run_id']}/memory-probe/capture.json")
        audit = {
            "schema_version": "rsi-memory-v1.source-admission/v1",
            "audience": "harness_only_never_writer", "arm": arm,
            "source_scenario_id": cell["scenario_id"], "source_task_id": cell["task_id"],
            "target_scenario_id": target_scenario_id, "target_task_id": target_task_id,
            "source_memory_file": relative_path, "source_memory_sha256": card.content_sha256,
            "source_cell_id": cell["cell_id"], "source_run_id": cell["run_id"],
            "source_revision": card.source_revision,
            "source_request_sha256": verified["source"]["request_sha256"],
            "source_stage_plan_sha256": verified["source"]["stage_plan_sha256"],
            "source_task_entry_snapshot_sha256": verified["source"]["task_entry_snapshot_sha256"],
            "source_evaluated_snapshot_sha256": verified["attempts"][-1]["candidate_snapshot_sha256"],
            "source_capture_sha256": safe._sha(safe._read(root, capture_relative, safe.MAX_JSON_BYTES)),
            "source_target_passed": True, "source_regression_passed": True,
            "source_cleanup_proven": True, "source_capture_candidate_unchanged": True,
            "descriptor_path": descriptor_path.as_posix(), "descriptor_sha256": descriptor_hash,
            "declared_edge_id": chosen.get("candidate_id") if arm == "matched" else None,
            "declared_source_pool_entry_id": chosen.get("candidate_id"),
            "source_package": package_proof,
        }
        if capture_format == "transferable-lesson-v2":
            audit.update(schema_version="rsi-memory-v1.transferable-source-admission/v2",
                         capture_format=capture_format, selection_rule="public_concept_overlap",
                         declared_edge_id=edges[0].get("candidate_id") if len(edges) == 1 else None)
        if "source_capture_strategy" in verified:
            audit["source_capture_strategy"] = verified["source_capture_strategy"]
        return card, audit
    except SourceEvidenceError:
        raise
    except safe.WriterSourceEvidenceError as error:
        raise SourceEvidenceError(str(error)) from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        raise SourceEvidenceError("source memory admission unavailable or invalid") from None


def admit_source_memory(root, relative_path, expected_sha256, **kwargs):
    """Admit only the original v1 capture under its unchanged declared-edge rules."""
    if "capture_format" in kwargs:
        raise SourceEvidenceError("v1 source admission cannot select another capture format")
    return _admit_source_memory(root, relative_path, expected_sha256, **kwargs)


def admit_transferable_source_memory(root, relative_path, expected_sha256, **kwargs):
    """Verify a v2 source capture before concept retrieval; never read future private data."""
    return _admit_source_memory(root, relative_path, expected_sha256,
                                capture_format="transferable-lesson-v2", **kwargs)
