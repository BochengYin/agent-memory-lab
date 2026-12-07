"""Export source-only Pandas experience after verified success and clean shutdown.

This exporter has no legacy capture/card dependency. It exports public task text,
allowlisted candidate diffs and recorded evaluator verdicts, never test bodies,
reference implementations, provider transcripts or invented internal failures.
"""
from __future__ import annotations

import ast
import difflib
import hashlib
import json
from pathlib import Path
import re

import yaml

from agent_memory_lab.experiment_orchestrator.memory_probe_writer_evidence import (
    _path, _read, _text, _tree_hash,
)

SCHEMA = "pandas-source-evidence/v1"
EVIDENCE_KIND = "verified_source_candidate_history_not_raw_trajectory"
PUBLIC_SCENARIO_ROOT = Path(__file__).resolve().parents[3] / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_PUBLIC_ISSUE_BYTES = 128 * 1024
MAX_PRODUCTION_FILE_BYTES = 1024 * 1024
MAX_DIFF_BYTES = 128 * 1024
MAX_EVIDENCE_BYTES = 512 * 1024
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_ATTEMPTS = 4
SCENARIO_ID = "featurebench-pandas-large-3"
TASK_ID = "large-test-all-methods"
PRODUCTION_PATHS = ("pandas/core/groupby/groupby.py", "pandas/core/groupby/generic.py")
UPSTREAM_REVISION = "82fa27153e5b646ecdb78cfc6ecf3e1750443892"
SOURCE_REVISIONS = {
    "large-test-all-methods": "d4b6dbfb135a2405e5989d844a635c2d77c54b89",
    "large-test-describe": "1cff5efc49266c5e1668c4aa406db77ea94f0f43",
}
SOURCE_PRODUCTION_PATHS = {
    "large-test-all-methods": PRODUCTION_PATHS,
    "large-test-describe": (
        "pandas/core/common.py", "pandas/core/dtypes/cast.py", "pandas/core/dtypes/concat.py",
        "pandas/core/dtypes/inference.py", "pandas/core/groupby/generic.py",
        "pandas/core/groupby/groupby.py", "pandas/core/groupby/ops.py",
        "pandas/core/internals/concat.py", "pandas/core/reshape/concat.py",
        "pandas/core/reshape/reshape.py", "pandas/io/formats/printing.py",
    ),
}
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")


class PandasSourceEvidenceError(ValueError):
    """The source history is incomplete, changed, unproven or outside scope."""


def _require(condition, reason):
    if not condition:
        raise PandasSourceEvidenceError(reason)


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _json(root: Path, relative: str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, "duplicate evidence JSON key")
            result[key] = value
        return result
    raw = _read(root, relative, MAX_JSON_BYTES)
    return json.loads(raw, object_pairs_hook=unique), _sha(raw)


def canonical_pandas_source_evidence_bytes(evidence: dict) -> bytes:
    """Exact bounded bytes suitable for the independent Pandas writer input."""
    _require(type(evidence) is dict and evidence.get("schema_version") == SCHEMA
             and evidence.get("evidence_kind") == EVIDENCE_KIND, "unsupported Pandas evidence")
    raw = (json.dumps(evidence, sort_keys=True, indent=2, ensure_ascii=False,
                      allow_nan=False) + "\n").encode("utf-8")
    _require(len(raw) <= MAX_EVIDENCE_BYTES, "Pandas source evidence exceeds total budget")
    return raw


def _declared_symbols(source: str, production_path: str) -> set[str]:
    """Admit declarations, never narrative words, strings or arbitrary AST names."""
    tree = ast.parse(source, filename=production_path)
    module = production_path.removesuffix(".py").replace("/", ".")
    result = set()

    def visit(body, parents=()):
        for node in body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = ".".join((*parents, node.name))
                result.update((node.name, qualified, module + "." + qualified))
                if isinstance(node, ast.ClassDef):
                    visit(node.body, (*parents, node.name))

    visit(tree.body)
    return result


def _public_interface_symbols(issue: str, production_paths=PRODUCTION_PATHS) -> set[str]:
    result = set()
    for block in re.finditer(r"```python\s*\n(.*?)```", issue, re.DOTALL):
        declarations = list(re.finditer(r"(?m)^Path:\s*`([^`]+)`", issue[:block.start()]))
        if not declarations:
            continue
        production_path = declarations[-1].group(1).removeprefix("/testbed/")
        if production_path in production_paths:
            result.update(_declared_symbols(block.group(1), production_path))
    return result


def _source_repository_metadata(public: Path, task_id: str, issue_sha256: str, solver_lock: dict):
    """Inspect source metadata and hash bundle bytes; no Git objects/test bodies are opened."""
    root = _path(public, SCENARIO_ID, directory=True)
    raw = _read(root, "scenario.yaml", MAX_JSON_BYTES)
    scenario = yaml.safe_load(raw)
    _require(scenario.get("schema_version") == 2 and scenario.get("scenario_id") == SCENARIO_ID,
             "source scenario identity differs")
    tasks = [row for row in scenario["coding_tasks"] if row.get("coding_task_id") == task_id]
    _require(len(tasks) == 1 and tasks[0]["specification_path"] == f"public/coding_tasks/{task_id}.md",
             "source task metadata differs")
    source = tasks[0]["repository_source"]
    _require(source.get("bundle_path") == "private/repository_bundles/repository.bundle"
             and source.get("revision") == SOURCE_REVISIONS[task_id]
             and source.get("upstream_revision") == UPSTREAM_REVISION,
             "source repository revision differs from frozen Pandas task")
    _require(solver_lock.get("pandas_native_upstream_revision") == source["upstream_revision"],
             "source upstream differs from solver native runtime")
    bundle_hash = _sha(_read(root, source["bundle_path"], MAX_BUNDLE_BYTES))
    _require(bundle_hash == source["content_sha256"], "source bundle hash differs")
    metadata, metadata_hash = _json(root, "private/source_metadata.json")
    steps = [row for row in metadata["steps"] if row.get("coding_task_id") == task_id]
    _require(metadata.get("source_world") == SCENARIO_ID and len(steps) == 1
             and steps[0].get("upstream_revision") == source["upstream_revision"]
             and scenario.get("source_revision") == "membench-chain-sha256:" + metadata["source_chain_sha256"],
             "source upstream metadata is inconsistent")
    _require(_sha(_read(root, tasks[0]["specification_path"], MAX_PUBLIC_ISSUE_BYTES)) == issue_sha256,
             "source public issue changed during metadata verification")
    return {"upstream_revision": source["upstream_revision"], "repository_revision": source["revision"],
            "repository_bundle_sha256": bundle_hash, "scenario_metadata_sha256": _sha(raw),
            "source_metadata_sha256": metadata_hash}


def _verify_implementation(root: Path, stage: str) -> str:
    manifest, digest = _json(root, stage + "/implementation.json")
    _require(manifest.get("schema_version") == "memory-probe-local-implementation-v1"
             and manifest.get("source_archive") == "implementation-source"
             and type(manifest.get("files")) is dict and 1 <= len(manifest["files"]) <= 128,
             "source implementation archive is not frozen")
    required = {"experiment_orchestrator/memory_probe_runtime.py",
                "experiment_orchestrator/memory_probe_study_run.py"}
    _require(required.issubset(manifest["files"]), "source implementation archive lacks runtime")
    for relative, expected in manifest["files"].items():
        _require(type(expected) is str and _HASH.fullmatch(expected), "invalid implementation file hash")
        data = _read(root, stage + "/implementation-source/" + relative, MAX_PRODUCTION_FILE_BYTES)
        _require(_sha(data) == expected, "source implementation archive hash differs")
    return digest


def build_pandas_source_evidence(campaign_root: Path, cell: dict, *,
                                 public_scenario_root: Path | None = None) -> dict:
    """Verify a deferred-capture source cell and export its real submissions.

    The source must be completed, safely evaluated and cleanly closed. Both the
    sealed stage and runtime must explicitly disable legacy success capture.
    Internal tool trials are not recorded here and must not be narrated as facts.
    """
    try:
        root = Path(campaign_root).absolute()
        public = Path(public_scenario_root or PUBLIC_SCENARIO_ROOT).absolute()
        _require(type(cell) is dict, "source cell must be a record")
        for key in ("stage", "cell_id", "run_id", "scenario_id", "task_id"):
            _require(type(cell.get(key)) is str and _IDENTIFIER.fullmatch(cell[key]), "invalid source identity")
        _require(cell["scenario_id"] == SCENARIO_ID and cell["task_id"] in SOURCE_PRODUCTION_PATHS,
                 "Pandas source task is not in the public production allowlist")
        production_paths = SOURCE_PRODUCTION_PATHS[cell["task_id"]]
        rows, cells_digest = _json(root, "cells.json")
        matching = [row for row in rows if row.get("stage") == cell["stage"] and row.get("cell_id") == cell["cell_id"]]
        _require(len(matching) == 1 and matching[0] == cell, "source cell differs from recorded row")
        _require(cell.get("status") == "completed" and cell.get("arm") == "source"
                 and all(cell.get(key) is True for key in ("source", "target_pass", "regression_pass", "cleanup_proven"))
                 and not cell.get("failure_reason") and not cell.get("memory_file"),
                 "Pandas evidence requires a completed healthy safe source without legacy capture")
        stage, stage_file_digest = _json(root, cell["stage"] + "/plan.json")
        config = stage["config"]
        _require(_sha(_canonical(config)) == stage["sha256"] and config["stage"] == cell["stage"],
                 "source stage seal differs")
        _require(config.get("success_capture") is False, "source stage did not freeze deferred capture")
        assigned = [row for row in config["assignments"] if row.get("cell_id") == cell["cell_id"]]
        _require(len(assigned) == 1 and all(cell.get(key) == value for key, value in assigned[0].items()),
                 "source assignment differs")
        budget = config["budget"]
        _require(type(budget["source_max_attempts"]) is int and 1 <= budget["source_max_attempts"] <= MAX_ATTEMPTS,
                 "source attempt budget is outside evidence bounds")
        implementation_digest = _verify_implementation(root, cell["stage"])
        solver_lock, solver_lock_digest = _json(root, "solver-image.lock.json")
        _require(solver_lock.get("image_content_id") == config["image"], "source solver lock differs from stage")
        prefix = f"{cell['stage']}/work/{cell['cell_id']}"
        telemetry, telemetry_digest = _json(root, prefix + "/telemetry.json")
        binding, binding_digest = _json(root, prefix + "/probe-binding.json")
        _require(telemetry.get("source") is True and telemetry.get("success_capture") is False
                 and telemetry.get("cleanup_proven") is True
                 and not any(telemetry.get(key) for key in ("exception_type", "close_exception_type", "emergency_cleanup_failed")),
                 "source lifecycle is not healthy deferred capture")
        _require(not any(phase.get("phase") == "capture" for phase in telemetry.get("phases", [])),
                 "legacy capture phase was executed")
        provenance, run = telemetry["provenance"], binding["run"]
        projected = f"memory-probe-v1-{cell['scenario_id']}-{cell['task_id']}"
        session = telemetry["session_id"]
        _require(type(session) is str and _IDENTIFIER.fullmatch(session), "invalid source session identity")
        _require(run["run_id"] == cell["run_id"] and run["scenario_id"] == projected
                 and provenance["scenario_id"] == projected and provenance["coding_task_id"] == cell["task_id"],
                 "source provenance differs")
        positions = run["positions"]
        _require(len(positions) == 1 and positions[0]["task_position"] == 1
                 and positions[0]["coding_task_id"] == cell["task_id"], "source position differs")
        commitment = positions[0]["evaluation_semantic_commitment"]
        _require(commitment == provenance["evaluation_semantic_commitment"], "source evaluator commitment differs")
        planned = config["task_commitments"][cell["scenario_id"] + "/" + cell["task_id"]]
        _require(planned["projection_sha256"] == run["scenario_content_sha256"] == provenance["scenario_content_sha256"]
                 and planned["catalog_sha256"] == binding["catalog_sha256"] == provenance["catalog_sha256"]
                 and config["image"] == binding["agent_image"] == provenance["agent_image"],
                 "source runtime differs from frozen commitments")
        issue_relative = prefix + "/coding-tasks/position-1/materialized-task/coding_task/specification.md"
        issue = _read(root, issue_relative, MAX_PUBLIC_ISSUE_BYTES)
        public_issue = _read(public, f"{cell['scenario_id']}/public/coding_tasks/{cell['task_id']}.md", MAX_PUBLIC_ISSUE_BYTES)
        _require(issue == public_issue, "materialized public issue differs from source issue")
        repository_metadata = _source_repository_metadata(public, cell["task_id"], _sha(issue), solver_lock)
        supported_symbols = _public_interface_symbols(_text(issue), production_paths)
        snapshots = prefix + "/private-candidate-snapshots/position-1"
        baseline = _path(root, snapshots + "/task-entry", directory=True)
        baseline_hash = _tree_hash(baseline)
        attempts = telemetry["attempts"]
        _require(type(attempts) is list and 1 <= len(attempts) <= budget["source_max_attempts"],
                 "source submission count differs from budget")
        previous, exported = baseline_hash, []
        for number, attempt in enumerate(attempts, 1):
            candidate_hash = attempt["candidate_snapshot_sha256"]
            _require(type(candidate_hash) is str and _HASH.fullmatch(candidate_hash)
                     and attempt["attempt_id"] == f"{cell['run_id']}-attempt-{number}"
                     and attempt["agent_session_id"] == session
                     and attempt["delta_base_tree_sha256"] == previous
                     and attempt["evaluated_snapshot_sha256"] == candidate_hash
                     and attempt["evaluation_id"] == f"candidate:{cell['run_id']}:task-1:attempt-{number}:evaluation:evidence"
                     and attempt["evaluation_semantic_commitment"] == commitment
                     and attempt["infrastructure_failure"] is False
                     and all(type(attempt.get(key)) is bool for key in ("target_passed", "regression_passed")),
                     "source attempt identity or evaluation differs")
            candidate = _path(root, snapshots + f"/attempt-{number}", directory=True)
            _require(_tree_hash(candidate) == candidate_hash, "evaluated candidate snapshot hash differs")
            changes = []
            for relative in production_paths:
                before = _read(baseline, relative, MAX_PRODUCTION_FILE_BYTES)
                after = _read(candidate, relative, MAX_PRODUCTION_FILE_BYTES)
                if number == 1:
                    supported_symbols.update(_declared_symbols(_text(before), relative))
                if number == len(attempts):
                    supported_symbols.update(_declared_symbols(_text(after), relative))
                if before == after:
                    continue
                diff = "".join(difflib.unified_diff(_text(before).splitlines(keepends=True),
                    _text(after).splitlines(keepends=True), fromfile="task-entry/" + relative,
                    tofile=f"attempt-{number}/" + relative, n=3))
                _require(len(diff.encode("utf-8")) <= MAX_DIFF_BYTES, "Pandas production diff exceeds budget")
                changes.append({"path": relative, "before_sha256": _sha(before), "after_sha256": _sha(after), "diff": diff})
            _require(_tree_hash(candidate) == candidate_hash, "candidate changed during evidence extraction")
            exported.append({"attempt_number": number, "attempt_id": attempt["attempt_id"],
                             "candidate_snapshot_sha256": candidate_hash, "evaluation_id": attempt["evaluation_id"],
                             "target_passed": attempt["target_passed"], "regression_passed": attempt["regression_passed"],
                             "production_changes_from_task_entry": changes})
            previous = candidate_hash
        _require(exported[-1]["target_passed"] and exported[-1]["regression_passed"], "final source submission did not pass")
        _require(not any(a["target_passed"] and a["regression_passed"] for a in exported[:-1]),
                 "source continued after an earlier successful submission")
        _require(_tree_hash(baseline) == baseline_hash, "source task entry changed during extraction")
        # Re-read changing control files after large snapshot hashing, preventing a
        # concurrently finishing/replaced cell from being mistaken for frozen proof.
        for relative, expected in ((prefix + "/telemetry.json", telemetry_digest),
                                   (prefix + "/probe-binding.json", binding_digest),
                                   (cell["stage"] + "/plan.json", stage_file_digest)):
            _require(_sha(_read(root, relative, MAX_JSON_BYTES)) == expected, "source artifact changed during extraction")
        evidence = {"schema_version": SCHEMA, "evidence_kind": EVIDENCE_KIND,
            "source_task_id": cell["task_id"],
            "source": {"scenario_id": cell["scenario_id"], "task_id": cell["task_id"],
                "run_id": cell["run_id"], "stage": cell["stage"], "cell_id": cell["cell_id"],
                "session_id": session, "source_revision": provenance["source_revision"],
                "upstream_revision": repository_metadata["upstream_revision"],
                "repository_revision": repository_metadata["repository_revision"],
                "stage_plan_sha256": stage["sha256"], "task_entry_snapshot_sha256": baseline_hash,
                "successful_candidate_sha256": previous, "source_outcome": "first_try_success" if len(exported) == 1 else "success_after_failure",
                "success_capture": False},
            "artifact_sha256": {"recorded_cell": _sha(_canonical(cell)), "cells_file_at_export": cells_digest,
                "stage_plan_file": stage_file_digest, "implementation_manifest": implementation_digest,
                "solver_lock": solver_lock_digest, "telemetry": telemetry_digest, "probe_binding": binding_digest,
                "repository_bundle": repository_metadata["repository_bundle_sha256"],
                "scenario_metadata": repository_metadata["scenario_metadata_sha256"],
                "source_metadata": repository_metadata["source_metadata_sha256"]},
            "public_issue": {"text": _text(issue), "sha256": _sha(issue)},
            "production_diff_allowlist": list(production_paths), "attempts": exported,
            "supported_symbols": sorted(supported_symbols),
            "supported_symbols_basis": "AST class/function declarations in allowlisted public interfaces, task-entry files and the final successful candidate; excludes narrative words and local variables.",
            "limitations": ["Only submitted candidates are observed; internal trial-and-error and tool output are unknown.",
                "Target/regression booleans are actual evaluator verdicts, not evidence of a particular failed assertion or cause.",
                "Only public task prose and explicit production-path diffs are exported; test and reference bodies are excluded.",
                "Full candidate trees are integrity-hashed but not supplied; diffs are cumulative from task entry.",
                "Success verifies this source task only; usefulness for another task has not been established."]}
        canonical_pandas_source_evidence_bytes(evidence)
        return evidence
    except PandasSourceEvidenceError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, SyntaxError, yaml.YAMLError) as error:
        raise PandasSourceEvidenceError("Pandas source evidence unavailable or invalid") from error
