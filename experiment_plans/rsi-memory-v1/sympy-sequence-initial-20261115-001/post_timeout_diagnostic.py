"""Evaluate M6's retained post-close tree once, outside the original 20 cells.

No model, agent, capture, reference loader, or memory writer is invoked. This is
an observation of the tree retained after timeout/cleanup, not a submitted or
deadline-sealed candidate. The original timeout and unknown quality stay intact.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
SEQUENCE = ROOT / "artifacts/rsi-memory-v1/sympy-sequence-initial-20261115-001"
OUTPUT = ROOT / "artifacts/rsi-memory-v1/sympy-sequence-post-timeout-diagnostic-20261115-001"
CELL_ID = "p06-memory-rel-19558"
WORK = SEQUENCE / "stage5-sympy-online-sequence/work" / CELL_ID
SOURCE = WORK / "coding-tasks/position-1/materialized-task/candidate"
EXPECTED_SOURCE_TREE = "d61cb3b0e8388dcf2a45d0152998ed0cf7d765d8c3465c37adda8583100900d1"
EXPECTED_PROJECTION = "4b12d0f1bdef0fa64b331f90f6e62ca4b1580a121c2dd3fc06b84aedd9f9d537"
EXPECTED_CATALOG = "f26a2b90425b8e9478978d66c65eda45f628dbe4db334c51855d26185dc77cdd"
EXPECTED_REVISION = "memory-probe-v1:sha256:22bebe84d3eeae4e2d7be343aabe22eb70d9069cb5d29bd63574e34496cb17bd"
EXPECTED_FIXED = {
    "evaluator_id": "swebench",
    "evaluator_runtime_sha256": "6fcaa60b8e0bf8516f65723a6455b99cb5343ac351699a2f411b8e6370ed0d6c",
    "evaluator_configuration_sha256": "168f5a0411cf8ce663b543015f4fceac98c54cbb81978d6da2552285a3a67a70",
    "invocation_plan_sha256": "8365bed9353a000fd91fb2ff76a9e95dbf8f2b73a27c237fcaea91d21bd9f1bb",
    "authoritative_guard_assets_sha256": "3eebcaf4600b2c5e1806992e9dd8ec66037a58c7ff3951654a7d6223817d598a",
}
FORBIDDEN_ROOTS = frozenset({".claude", ".codex", ".agents", ".aws", ".ssh", ".gnupg",
    "git-control-home", "bundle-git-control-home", "native-home", "agent-home"})
EMPTY_SANDBOX_MARKERS = frozenset({".codex", ".agents"})
FORBIDDEN_FILES = frozenset({".credentials.json", ".netrc", ".env"})
SCOPE = ("Supplementary post-timeout/post-cleanup retained-tree observation only; "
    "not a formal candidate at the 900-second deadline, not a new model attempt, "
    "not part of the original 20-cell score, and never eligible for memory writeback.")


def require(condition, category):
    if not condition:
        raise ValueError(category)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def regular_json(path):
    require(not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode), "metadata_not_regular")
    require(path.stat().st_size <= 8 * 1024 * 1024, "metadata_too_large")
    return json.loads(path.read_text())


def owned(path):
    require(path.is_relative_to(ROOT), "input_outside_repository")
    current = ROOT
    for part in path.relative_to(ROOT).parts:
        current /= part
        require(not current.is_symlink(), "input_path_contains_symlink")


def tree_hash(path):
    from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
    return candidate_tree_sha256(path)


def tree_inventory(root):
    """Reject links/special files/native homes; hash opaque bytes, never print them."""
    require(not root.is_symlink() and root.is_dir(), "candidate_root_invalid")
    entries = []
    empty_native_markers = []
    for directory, names, files in os.walk(root, topdown=True, followlinks=False):
        base = Path(directory)
        if base == root:
            names[:] = [name for name in names if name != ".git"]
            files = [name for name in files if name != ".git"]
        for name in (set(names) | set(files)) & FORBIDDEN_ROOTS:
            marker = base / name
            require(name in EMPTY_SANDBOX_MARKERS and not marker.is_symlink()
                and marker.is_dir() and not any(marker.iterdir()),
                "native_home_in_candidate")
            # Preserve the known empty probe-sandbox .codex/.agents entries
            # after cleanup; never permit populated or other native homes.
            empty_native_markers.append(marker.relative_to(root).as_posix())
        require(not set(files) & FORBIDDEN_FILES, "credential_file_in_candidate")
        for name in sorted((*names, *files)):
            path = base / name
            relative = path.relative_to(root).as_posix()
            metadata = path.lstat()
            require(not stat.S_ISLNK(metadata.st_mode), "candidate_symlink_refused")
            require(stat.S_ISREG(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode),
                "candidate_special_file_refused")
            row = {"path": relative, "directory": stat.S_ISDIR(metadata.st_mode),
                "mode": stat.S_IMODE(metadata.st_mode)}
            if not row["directory"]:
                require(metadata.st_nlink == 1, "candidate_hardlink_refused")
                row.update(bytes=metadata.st_size, sha256=sha(path))
            entries.append(row)
    entries.sort(key=lambda item: os.fsencode(item["path"]))
    content = [{k: v for k, v in row.items() if k != "mode"} for row in entries]
    return {"entries": entries, "content_manifest_sha256": canonical(content),
        "empty_native_marker_directories": sorted(empty_native_markers),
        "file_count": sum(not row["directory"] for row in entries),
        "directory_count": sum(row["directory"] for row in entries)}


def copy_and_freeze(source, destination, expected_hash):
    require(not destination.exists() and not destination.is_symlink(), "copy_destination_exists")
    inventory = tree_inventory(source)
    source_hash = tree_hash(source)
    require(source_hash == expected_hash, "retained_source_hash_changed")

    def ignore(directory, names):
        return {".git"} if Path(directory) == source and ".git" in names else set()

    # Preserve links as links rather than following one if a race occurs. The
    # complete second inventory below rejects any such entry before evaluation.
    shutil.copytree(source, destination, symlinks=True, ignore=ignore)
    copied = tree_inventory(destination)
    copied_hash = tree_hash(destination)
    require(copied == inventory and copied_hash == source_hash, "copy_differs_from_retained_tree")
    require(tree_hash(source) == source_hash, "retained_tree_changed_during_copy")
    for path in (destination, *destination.rglob("*")):
        mode = stat.S_IMODE(path.lstat().st_mode)
        without_writes = mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
        path.chmod(without_writes | stat.S_IRUSR | (stat.S_IXUSR if path.is_dir() else 0))
    frozen = tree_inventory(destination)
    require(frozen["content_manifest_sha256"] == inventory["content_manifest_sha256"],
        "freezing_changed_candidate_content")
    require(all(not row["mode"] & 0o222 for row in frozen["entries"])
        and not stat.S_IMODE(destination.stat().st_mode) & 0o222, "snapshot_not_readonly")
    return {"retained_source_tree_sha256": source_hash,
        "copied_tree_before_mode_freeze_sha256": copied_hash,
        "frozen_snapshot_tree_sha256": tree_hash(destination),
        "content_manifest_sha256": inventory["content_manifest_sha256"],
        "content_unchanged_by_mode_freeze": True,
        "file_count": frozen["file_count"], "directory_count": frozen["directory_count"],
        "empty_native_marker_directories_copied": frozen["empty_native_marker_directories"],
        "git_control_metadata_copied": False, "native_homes_copied": False,
        "symlink_or_special_file_copied": False}


def fixed_semantics(value):
    fixed = dict(value)
    fixed.pop("evaluation_request_context_sha256", None)
    require(fixed == EXPECTED_FIXED, "fixed_evaluator_semantics_changed")
    return fixed


def admit_source():
    metadata = [SEQUENCE / name for name in ("sequence-seal.json", "cells.json", "bank.json",
        "sequence-closed.json", "sequence-independent-audit.json", "live-status.json",
        "expected-task-semantics.json")]
    metadata += [WORK / "telemetry.json", WORK / "probe-binding.json"]
    for path in (*metadata, SOURCE):
        owned(path)
    closed = regular_json(SEQUENCE / "sequence-closed.json")
    require(closed.get("status") == "COMPLETED" and closed.get("expected_cells") == 20
        and closed.get("completed_cells") == 20 and closed.get("source_pins_unchanged") is True,
        "main_20_cells_not_closed")
    require(regular_json(SEQUENCE / "live-status.json").get("status") == "COMPLETED",
        "main_sequence_still_running")
    require(regular_json(SEQUENCE / "sequence-independent-audit.json").get("proof_valid") is True,
        "main_sequence_audit_not_valid")
    require(closed.get("cells_sha256") == sha(SEQUENCE / "cells.json")
        and closed.get("bank_sha256") == sha(SEQUENCE / "bank.json"), "main_close_commitments_changed")
    cells = regular_json(SEQUENCE / "cells.json")
    require(len(cells) == 20 and not any(c.get("status") == "running" for c in cells),
        "main_cells_incomplete")
    matched = [cell for cell in cells if cell.get("cell_id") == CELL_ID]
    require(len(matched) == 1, "original_cell_identity_ambiguous")
    cell = matched[0]
    require(cell.get("status") == "timeout" and cell.get("cleanup_proven") is True
        and cell.get("target_pass") is None and cell.get("regression_pass") is None
        and cell.get("memory_written") is False, "original_timeout_state_changed")
    telemetry = regular_json(WORK / "telemetry.json")
    require(telemetry.get("cleanup_proven") is True and telemetry.get("attempts") == [],
        "original_candidate_or_cleanup_state_changed")
    phases = [p for p in telemetry.get("phases", []) if p.get("stage") == "diagnostic"]
    require(len(phases) == 1 and phases[0].get("result") == "DiagnosticStopped"
        and phases[0].get("stop_evidence", {}).get("reason") == "absolute_timeout"
        and phases[0].get("stop_evidence", {}).get("absolute_timeout_seconds") == 900,
        "original_absolute_timeout_unproven")
    require(all(step.get("status") == "completed" for step in
        phases[0].get("stop_lifecycle", {}).get("steps", []))
        and len(phases[0].get("stop_lifecycle", {}).get("steps", [])) == 4,
        "original_stop_lifecycle_unproven")
    snapshots = WORK / "private-candidate-snapshots/position-1"
    require({path.name for path in snapshots.iterdir()} == {"task-entry"},
        "unexpected_original_candidate_snapshot")
    provenance = telemetry["provenance"]
    require(provenance.get("scenario_content_sha256") == EXPECTED_PROJECTION
        and provenance.get("catalog_sha256") == EXPECTED_CATALOG
        and provenance.get("source_revision") == EXPECTED_REVISION, "original_task_identity_changed")
    fixed_semantics(provenance["evaluation_semantic_commitment"])
    expected = regular_json(SEQUENCE / "expected-task-semantics.json")["swe-context-sympy-10/rel-19558"]
    require(expected["source_revision"] == EXPECTED_REVISION, "precommitted_source_revision_changed")
    fixed_semantics(expected["fixed_evaluation"])
    for relative, expected_hash in regular_json(SEQUENCE / "sequence-seal.json")["source_pins"].items():
        path = ROOT / relative
        owned(path)
        require(sha(path) == expected_hash, "frozen_execution_source_changed")
    require(tree_hash(SOURCE) == EXPECTED_SOURCE_TREE, "retained_source_hash_changed")
    return {str(path.relative_to(ROOT)): sha(path) for path in metadata}


def build_evaluation_request(candidate, identity):
    from agent_memory_lab.experiment_orchestrator.learning_production_application import (
        SCENARIO_STORE_PATH, load_frozen_learning_runtime)
    from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import compile_evaluation_semantic_commitment
    from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import probe_policies, project_probe_catalog
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
    from agent_memory_lab.models.evaluation import EvaluationPhase, EvaluationPhaseRequest, EvaluatorSemanticDescriptor
    scenario = load_probe_task(SCENARIO_STORE_PATH / "swe-context-sympy-10", "rel-19558")
    runtime = load_frozen_learning_runtime()
    catalog = project_probe_catalog(runtime.execution_environment_runtime.construction_spec.evaluator.catalog,
        "swe-context-sympy-10", scenario)
    require(probe_task_content_sha256(scenario) == EXPECTED_PROJECTION
        and scenario.source_revision == EXPECTED_REVISION
        and catalog.content_sha256 == EXPECTED_CATALOG, "current_task_projection_changed")
    route = catalog.routes[0]
    source = scenario.coding_tasks[0].repository_source
    require(source is not None, "bundled_repository_revision_missing")
    invocations = scenario.learning_evaluation_invocation_plan_for_task(1)
    plan = ProbePlan("post-timeout-diagnostic", (ProbeEpisode("retained-tree",
        ProbeTask("swe-context-sympy-10", "diagnostic-unused-source"), ProbeTask("swe-context-sympy-10", "rel-19558")),),
        arms=("none",), source_timeout_seconds=900, reader_timeout_seconds=900,
        source_max_attempts=1, source_effort="high", reader_effort="high", evaluation_timeout_seconds=120)
    policies, _ = probe_policies(plan, source=False, diagnostic_idle_seconds=800,
        required_invocation_count=invocations.required_invocation_count, evaluation_cap_seconds=120)
    request = EvaluationPhaseRequest(snapshot_id=identity, phase=EvaluationPhase.ATTEMPT,
        task_position=1, attempt_number=1, candidate_snapshot=candidate,
        scenario_bundle_root=scenario.bundle_root, authoritative_guards=scenario.guards_for_task(1),
        invocation_plan=invocations, policy_resolution_id=identity + ":policy", policies=policies,
        candidate_python_path=scenario.candidate_python_path, repository_source=source,
        evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(evaluator_id=catalog.evaluator_id,
            evaluator_runtime_sha256=route.image.image_content_id.removeprefix("sha256:"),
            evaluator_configuration_sha256=catalog.configuration_sha256))
    fixed_semantics(asdict(compile_evaluation_semantic_commitment(request)))
    return request, route


def write_json(path, value):
    with path.open("x") as handle:
        handle.write(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n")


def execute():
    from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
    from agent_memory_lab.implementations.execution.docker import (
        DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding, _subprocess_runner)
    from agent_memory_lab.models.evaluation import derive_evaluation_partition_verdicts, validate_evaluation_result_for_request
    from tools.rsi_memory_study.qualify import _OwnedEvaluatorCommands

    require(not OUTPUT.exists() and not OUTPUT.is_symlink(), "diagnostic_output_already_exists")
    original_pins = admit_source()
    # A strict independent reservation; no existing main artifact is opened for writing.
    OUTPUT.mkdir(parents=True, exist_ok=False)
    identity = "rsi-post-timeout-" + uuid.uuid4().hex[:16]
    runner = _OwnedEvaluatorCommands(_subprocess_runner, identity)
    env = execution_result = freeze = None
    failure = None
    category = "copy_and_freeze"
    request_written = False
    started = time.monotonic()
    verdicts = {}
    try:
        freeze = copy_and_freeze(SOURCE, OUTPUT / "candidate", EXPECTED_SOURCE_TREE)
        category = "fixed_semantic_binding"
        request, route = build_evaluation_request(OUTPUT / "candidate", identity)
        write_json(OUTPUT / "request.json", {"schema": "rsi-memory-v1.post-timeout-diagnostic/v1",
            "created_at_utc": datetime.now(timezone.utc).isoformat(), "identity": identity,
            "original_cell_id": CELL_ID, "source_path": str(SOURCE.relative_to(ROOT)),
            "scenario_id": "swe-context-sympy-10", "task_id": "rel-19558",
            "projection_sha256": EXPECTED_PROJECTION, "catalog_sha256": EXPECTED_CATALOG,
            "source_revision": EXPECTED_REVISION,
            "scope": SCOPE, "original_artifact_hashes": original_pins,
            "original_primary_status": "timeout", "original_target": None, "original_regression": None,
            "script_sha256": sha(Path(__file__)), "freeze": freeze,
            "fixed_evaluation": EXPECTED_FIXED, "evaluation_seconds": 120,
            "provider_called": False, "reference_loaded": False, "memory_writeback_allowed": False})
        request_written = True
        env = DockerExecutionEnvironment(agent_image=route.image.image_reference,
            evaluator_bindings=(RepositoryRevisionEvaluatorBinding(repository_revision=request.repository_source.revision,
                evaluator_image=route.image.image_reference, evaluator=SWEBenchEvaluator(), resources=route.resources),),
            command_runner=runner, production_run_id=identity)
        category = "evaluation"
        execution_result = env.run_evaluation_phase(request).result
        category = "evaluation_evidence_validation"
        validate_evaluation_result_for_request(execution_result, request)
        verdicts = {v.partition.value: v.status.value for v in derive_evaluation_partition_verdicts(
            execution_result.private_result.snapshot.observations)}
    except Exception as error:
        failure = {"stage": category, "exception_type": type(error).__name__}
    finally:
        runner.cleanup()
    try:
        source_unchanged = tree_hash(SOURCE) == EXPECTED_SOURCE_TREE
        originals_unchanged = all(sha(ROOT / relative) == expected for relative, expected in original_pins.items())
        snapshot_unchanged = freeze is not None and tree_hash(OUTPUT / "candidate") == freeze["frozen_snapshot_tree_sha256"]
    except Exception as error:
        source_unchanged = originals_unchanged = snapshot_unchanged = False
        failure = failure or {"stage": "post_evaluation_hash_verification", "exception_type": type(error).__name__}
    guards = execution_result is not None and execution_result.guard_assets_verified is True
    quiescent = runner.cleanup_proven and env is not None and env.learning_evaluation_quiescent
    removed = runner.cleanup_proven and execution_result is not None and execution_result.evaluator_containers_removed is True
    no_network = bool(runner.records) and all(row["network_none"] for row in runner.records)
    no_infra = execution_result is not None and execution_result.infrastructure_failure_reason is None
    valid = failure is None and all((source_unchanged, originals_unchanged, snapshot_unchanged,
        guards, quiescent, removed, no_network, no_infra))
    result = {"schema": "rsi-memory-v1.post-timeout-diagnostic-result/v1", "scope": SCOPE,
        "status": "completed" if valid else "infrastructure_failed", "supplementary_only": True,
        "original_cell_id": CELL_ID, "original_primary_status_unchanged": "timeout",
        "primary_score_modified": False, "memory_written": False, "provider_called": False,
        "reference_loaded": False, "private_test_or_candidate_content_exported": False,
        "partition_statuses": verdicts if valid else {}, "failure": failure,
        "fixed_evaluation": EXPECTED_FIXED, "freeze": freeze,
        "original_artifacts_unchanged": originals_unchanged, "retained_source_unchanged": source_unchanged,
        "diagnostic_snapshot_unchanged": snapshot_unchanged, "guard_assets_verified": guards,
        "evaluator_containers_removed": removed, "evaluator_quiescent": quiescent,
        "owned_cleanup_proven": runner.cleanup_proven, "owned_evaluator_cleanup": runner.records,
        "all_evaluators_network_none": no_network, "evaluation_seconds": 120,
        "request_sha256": sha(OUTPUT / "request.json") if request_written else None,
        "elapsed_seconds": time.monotonic() - started}
    write_json(OUTPUT / "result.json", result)
    print(json.dumps({k: result[k] for k in ("status", "original_cell_id", "supplementary_only",
        "partition_statuses", "original_artifacts_unchanged", "owned_cleanup_proven", "failure")}, sort_keys=True))
    return 0 if valid else 1


def self_test():
    checks = []
    with tempfile.TemporaryDirectory(prefix="rsi-post-timeout-pure-fake-") as directory:
        root = Path(directory)
        source = root / "source"
        source.mkdir()
        (source / "pkg").mkdir()
        (source / "pkg/file.py").write_bytes(b"opaque fake candidate\n")
        (source / ".git").mkdir()
        (source / ".git/config").write_bytes(b"excluded fake git control\n")
        expected = tree_hash(source)
        info = copy_and_freeze(source, root / "frozen", expected)
        require(info["copied_tree_before_mode_freeze_sha256"] == expected
            and info["frozen_snapshot_tree_sha256"] != expected
            and not (root / "frozen/.git").exists() and tree_hash(source) == expected,
            "fake_copy_or_mode_hash_check_failed")
        checks.append("opaque_copy_readonly_freeze_separate_hashes_original_unchanged_git_excluded")
        for case in ("symlink", "native_home", "existing_destination", "wrong_source_hash", "semantic_drift"):
            try:
                if case == "symlink":
                    (source / "escape").symlink_to(root.parent)
                    tree_inventory(source)
                elif case == "native_home":
                    (source / ".codex").mkdir()
                    (source / ".codex/auth.json").write_bytes(b"fake forbidden credential marker\n")
                    tree_inventory(source)
                elif case == "existing_destination":
                    copy_and_freeze(source, root / "frozen", expected)
                elif case == "wrong_source_hash":
                    copy_and_freeze(source, root / "wrong", "0" * 64)
                else:
                    fixed_semantics(dict(EXPECTED_FIXED, invocation_plan_sha256="0" * 64))
            except ValueError:
                checks.append(case + "_rejected")
            else:
                raise AssertionError("fake refusal did not occur")
            finally:
                if case == "symlink":
                    (source / "escape").unlink()
                elif case == "native_home":
                    (source / ".codex/auth.json").unlink()
                    (source / ".codex").rmdir()
        fixed_semantics(dict(EXPECTED_FIXED, evaluation_request_context_sha256="new-context"))
        checks.append("run_context_excluded_fixed_five_preserved")
        # Temporary readonly fixtures are owned by this self-test only.
        for path in (root / "frozen", *(root / "frozen").rglob("*")):
            path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR)
    # The real request/semantic compiler with a fake runtime/catalog avoids the
    # production runtime loader's image-admission Docker inspection entirely.
    from types import SimpleNamespace
    from unittest.mock import patch
    fake_route = SimpleNamespace(image=SimpleNamespace(
        image_content_id="sha256:" + EXPECTED_FIXED["evaluator_runtime_sha256"],
        image_reference="fake-evaluator@sha256:" + EXPECTED_FIXED["evaluator_runtime_sha256"]))
    fake_catalog = SimpleNamespace(routes=(fake_route,), content_sha256=EXPECTED_CATALOG,
        evaluator_id=EXPECTED_FIXED["evaluator_id"],
        configuration_sha256=EXPECTED_FIXED["evaluator_configuration_sha256"])
    fake_runtime = SimpleNamespace(execution_environment_runtime=SimpleNamespace(
        construction_spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=object()))))
    with patch("agent_memory_lab.experiment_orchestrator.learning_production_application.load_frozen_learning_runtime",
            return_value=fake_runtime), patch(
            "agent_memory_lab.experiment_orchestrator.memory_probe_bindings.project_probe_catalog",
            return_value=fake_catalog):
        request, _ = build_evaluation_request(OUTPUT / "candidate", "rsi-post-timeout-pure-fake")
        require(request.policies.phase_deadline_policy.evaluation_phase_timeout_seconds == 120,
            "fake_request_budget_changed")
    checks.append("real_fixed_semantic_compiler_with_fake_runtime_no_docker_or_models")
    print(json.dumps({"self_test": "passed", "checks": checks,
        "docker_started": False, "provider_called": False, "main_artifacts_written": False}, sort_keys=True))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--self-test", action="store_true", help="Pure fake filesystem checks; no Docker/model calls")
    group.add_argument("--execute", action="store_true", help="One evaluator-only diagnostic after the main 20 cells close")
    args = parser.parse_args()
    try:
        return self_test() if args.self_test else execute()
    except Exception as error:
        # Never emit exception messages, candidate bytes, native output, or private tests.
        print(json.dumps({"status": "refused", "exception_type": type(error).__name__,
            "scope": SCOPE}, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
