from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_memory_lab.cli.main import (
    _load_stable_experiment_manifest,
    _required_run_path,
    main,
)
from agent_memory_lab.experiment_orchestrator.manifest import (
    build_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    PlannedExperiment,
    plan_experiment,
)
from agent_memory_lab.models.experiment import ExperimentManifest
from agent_memory_lab.models.metrics import BenchmarkRunIdentity
from agent_memory_lab.repository_scenario.executable_validation import (
    RepositoryScenarioExecutionValidationError,
)
from agent_memory_lab.run_records.summary import (
    benchmark_run_summary_semantic_sha256,
    load_benchmark_run_summary,
    write_benchmark_run_summary,
)
from tests.helpers.run_record_sources import (
    produce_committed_completed_run_evidence,
    write_synthetic_run_record_source,
)
from tests.unit.test_reports import experiment_manifest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SUITE_MANIFEST = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "core-v1"
    / "suite.yaml"
)
SCENARIO_STORE = (
    REPOSITORY_ROOT / "benchmarks" / "coding_agent_memory_continuity" / "repository_scenarios"
)
FLASK_SCENARIO = SCENARIO_STORE / "flask-extension-sequence"
PINNED_EVALUATOR_IMAGE = "swe-chain@sha256:" + "a" * 64


class RecordingScenarioExecutionValidator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []

    def __call__(self, *, scenario, policies, evaluator_image: str) -> None:
        self.calls.append((scenario.scenario_id, evaluator_image, policies.canonical))


def write_plan(path: Path) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "plan_id": "cli-contract-plan",
                "suite_id": "core-v1",
                "suite_version": "1.0.0",
                "suite_content_sha256": hashlib.sha256(SUITE_MANIFEST.read_bytes()).hexdigest(),
                "scenario_ids": ["flask-extension-sequence"],
                "coding_agent_ids": ["claude-code"],
                "variants": [
                    {
                        "variant_id": "none-calibration",
                        "mechanism_id": "none",
                        "role": "calibration",
                    },
                    {
                        "variant_id": "seeded-diagnostic",
                        "mechanism_id": "seeded-readonly",
                        "role": "diagnostic",
                    },
                ],
                "repetitions": 1,
                "scheduling_policy": "balanced_interleaved",
                "randomization_seed": 731,
                "max_replacement_blocks": 0,
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path


def invoke(
    *arguments: str,
    scenario_execution_validator: Callable[..., None] | None = None,
    formal_runtime_loader: Callable[[PlannedExperiment], object] | None = None,
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    kwargs = {"stdout": stdout, "stderr": stderr}
    if scenario_execution_validator is not None:
        kwargs["scenario_execution_validator"] = scenario_execution_validator
    if formal_runtime_loader is not None:
        kwargs["formal_runtime_loader"] = formal_runtime_loader
    result = main(list(arguments), **kwargs)
    return result, stdout.getvalue(), stderr.getvalue()


def test_formal_run_paths_are_resolved_before_harness_owned_surfaces_are_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    resolved = _required_run_path(Path("relative/artifacts"), "--artifact-root")

    assert resolved == tmp_path / "relative/artifacts"
    assert resolved.is_absolute()


def run_identity(manifest: ExperimentManifest, ordinal: int) -> BenchmarkRunIdentity:
    scheduled = manifest.schedule.runs[ordinal - 1]
    variant = next(
        item for item in manifest.plan.variants if item.variant_id == scheduled.variant_id
    )
    scenario_pin = next(
        item for item in manifest.scenario_content_pins if item.scenario_id == scheduled.scenario_id
    )
    return BenchmarkRunIdentity(
        run_id=scheduled.run_id,
        plan_id=manifest.plan.plan_id,
        suite_id=manifest.plan.suite_id,
        suite_version=manifest.plan.suite_version,
        suite_content_sha256=manifest.plan.suite_content_sha256 or "",
        scenario_id=scheduled.scenario_id,
        scenario_content_sha256=scenario_pin.content_sha256,
        coding_agent_id=scheduled.coding_agent_id,
        variant_id=scheduled.variant_id,
        mechanism_id=variant.mechanism_id,
        block_id=scheduled.block_id,
        repetition=scheduled.repetition,
        planned_ordinal=scheduled.planned_ordinal,
        scenario_task_count=scenario_pin.coding_task_count,
    )


def write_committed_score_inputs(
    tmp_path: Path,
) -> tuple[tuple[str, ...], list[Path], list[Path]]:
    manifest = experiment_manifest()
    manifest_path = tmp_path / "manifest.json"
    write_experiment_manifest(manifest, manifest_path)
    summary_paths = []
    record_paths = []
    for ordinal in (1, 2):
        run_summary, record_path = produce_committed_completed_run_evidence(
            tmp_path / f"run-{ordinal}",
            run_identity(manifest, ordinal),
        )
        summary_path = tmp_path / f"summary-{ordinal}.json"
        write_benchmark_run_summary(run_summary, summary_path)
        summary_paths.append(summary_path)
        record_paths.append(record_path)
    arguments = (
        "--experiment-manifest",
        str(manifest_path),
        "--run-summary",
        str(summary_paths[0]),
        "--run-summary",
        str(summary_paths[1]),
        "--run-record-file",
        str(record_paths[0]),
        "--run-record-file",
        str(record_paths[1]),
    )
    return arguments, summary_paths, record_paths


def tamper_completed_to_exhausted(wire: dict[str, Any]) -> None:
    failure = {"type": "Exhausted", "max_attempts": 10}
    raw_result = wire["raw"]["coding_task_results"][0]
    raw_result["first_green_attempt"] = None
    raw_result["primary_failure_event_id"] = "fabricated-failure"
    raw_result["outcome"] = failure
    wire["raw"]["benchmark_run_outcome"] = {
        "type": "FailedAt",
        "task_position": 1,
        "outcome": failure,
    }
    effective_result = wire["effective"]["coding_task_results"][0]
    effective_result["first_green_attempt"] = None
    effective_result["outcome"] = failure
    wire["effective"]["benchmark_run_outcome"] = {
        "type": "EffectiveFailedAt",
        "task_position": 1,
        "outcome": failure,
    }


def tamper_regression_evidence(wire: dict[str, Any]) -> None:
    wire["regression_evidence"]["coverage_incomplete_guard_ids"] = ["fabricated-guard"]


def tamper_efficiency_evidence(wire: dict[str, Any]) -> None:
    wire["agent_phase_efficiency_evidence"][0]["model_turn_count"] = 9
    wire["efficiency_evidence"]["agent_model_turn_count"] = 9


def tamper_disposition(wire: dict[str, Any]) -> None:
    wire["disposition"] = "ExperimentContaminated"
    wire["audit_verdict"].update(
        {
            "status": "contaminated",
            "actor": "experiment",
            "disposition": "ExperimentContaminated",
            "earliest_affected_task_position": 1,
            "reason": "fabricated post-run contamination",
        }
    )


def test_structural_only_validation_is_explicitly_unverified() -> None:
    result, stdout, stderr = invoke(
        "validate-suite",
        "--suite",
        str(SUITE_MANIFEST),
        "--scenario-store",
        str(SCENARIO_STORE),
        "--structural-only",
    )

    assert result == 0
    assert stderr == ""
    assert "core-v1@1.0.0" in stdout
    assert "scenario bundles: 1" in stdout
    assert "Structural only" in stdout
    assert "executable baseline UNVERIFIED" in stdout
    assert "Valid BenchmarkSuite" not in stdout

    result, stdout, stderr = invoke(
        "validate-scenario",
        "--scenario-root",
        str(FLASK_SCENARIO),
        "--structural-only",
    )

    assert result == 0
    assert stderr == ""
    assert "flask-extension-sequence" in stdout
    assert "CodingTasks: 4" in stdout
    assert "Structural only" in stdout
    assert "executable baseline UNVERIFIED" in stdout
    assert "Valid RepositoryScenario" not in stdout


def test_executable_validation_fails_closed_without_required_inputs() -> None:
    result, stdout, stderr = invoke(
        "validate-suite",
        "--suite",
        str(SUITE_MANIFEST),
        "--scenario-store",
        str(SCENARIO_STORE),
    )

    assert result == 2
    assert stdout == ""
    assert "--evaluator-image is required" in stderr

    result, stdout, stderr = invoke(
        "validate-scenario",
        "--scenario-root",
        str(FLASK_SCENARIO),
        "--evaluator-image",
        "swe-chain@sha256:" + "a" * 64,
    )

    assert result == 2
    assert stdout == ""
    assert "--suite is required" in stderr


def test_executable_validation_uses_suite_membership_policies_and_service() -> None:
    validator = RecordingScenarioExecutionValidator()

    result, stdout, stderr = invoke(
        "validate-suite",
        "--suite",
        str(SUITE_MANIFEST),
        "--scenario-store",
        str(SCENARIO_STORE),
        "--evaluator-image",
        PINNED_EVALUATOR_IMAGE,
        scenario_execution_validator=validator,
    )

    assert result == 0
    assert stderr == ""
    assert "Executable BenchmarkSuite validation passed" in stdout
    assert "executable scenario baselines: 1" in stdout
    assert "UNVERIFIED" not in stdout
    assert validator.calls == [("flask-extension-sequence", PINNED_EVALUATOR_IMAGE, True)]

    validator.calls.clear()
    result, stdout, stderr = invoke(
        "validate-scenario",
        "--scenario-root",
        str(FLASK_SCENARIO),
        "--suite",
        str(SUITE_MANIFEST),
        "--evaluator-image",
        PINNED_EVALUATOR_IMAGE,
        scenario_execution_validator=validator,
    )

    assert result == 0
    assert stderr == ""
    assert "Executable RepositoryScenario validation passed" in stdout
    assert "Suite membership/hash: verified" in stdout
    assert "UNVERIFIED" not in stdout
    assert validator.calls == [("flask-extension-sequence", PINNED_EVALUATOR_IMAGE, True)]


def test_executable_scenario_validation_rejects_noncanonical_bundle_before_service(
    tmp_path: Path,
) -> None:
    scenario_root = tmp_path / "store/flask-extension-sequence"
    shutil.copytree(FLASK_SCENARIO, scenario_root)
    specification = scenario_root / "public/coding_tasks/reimplement-config-loaders.md"
    specification.write_text(
        specification.read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    validator = RecordingScenarioExecutionValidator()

    result, stdout, stderr = invoke(
        "validate-scenario",
        "--scenario-root",
        str(scenario_root),
        "--suite",
        str(SUITE_MANIFEST),
        "--evaluator-image",
        PINNED_EVALUATOR_IMAGE,
        scenario_execution_validator=validator,
    )

    assert result == 2
    assert stdout == ""
    assert "content hash mismatch" in stderr
    assert validator.calls == []


def test_executable_validation_does_not_print_success_after_service_failure() -> None:
    def fail_validation(**_: object) -> None:
        raise RepositoryScenarioExecutionValidationError(
            "local evaluator image is unavailable or Docker cannot be inspected"
        )

    result, stdout, stderr = invoke(
        "validate-suite",
        "--suite",
        str(SUITE_MANIFEST),
        "--scenario-store",
        str(SCENARIO_STORE),
        "--evaluator-image",
        PINNED_EVALUATOR_IMAGE,
        scenario_execution_validator=fail_validation,
    )

    assert result == 2
    assert stdout == ""
    assert "local evaluator image is unavailable" in stderr


def test_plan_is_read_only_and_exposes_resolved_clocks_order_and_gate(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "experiment-manifest.json"
    result, stdout, stderr = invoke(
        "plan",
        "--plan",
        str(write_plan(tmp_path / "plan.yaml")),
        "--suite",
        str(SUITE_MANIFEST),
        "--scenario-store",
        str(SCENARIO_STORE),
        "--output-manifest",
        str(destination),
    )

    assert result == 0
    assert stderr == ""
    assert destination.is_file()
    manifest_wire = json.loads(destination.read_text(encoding="utf-8"))
    assert "formal_execution_authorized" not in manifest_wire
    assert "Policy source: suite_canonical" in stdout
    assert "Canonical: yes" in stdout
    assert "Comparative: yes" in stdout
    assert "Suite coverage: full" in stdout
    assert "Formal runtime binding: unbound (not executable)" in stdout
    assert "Resolved BenchmarkRuns: 2" in stdout
    assert "Maximum Attempts per CodingTask: 10" in stdout
    assert "Agent phase deadline: 7200 seconds" in stdout
    assert "Agent close-barrier deadline (independent clock): 120 seconds" in stdout
    assert "1. run:" in stdout
    assert "2. run:" in stdout
    assert "Estimated maximum duration:" in stdout
    assert "PLAN ONLY: no BenchmarkRun was started" in stdout
    assert "Formal benchmark execution requires a fresh explicit authorization" in stdout


def test_score_and_report_load_typed_manifest_and_run_summaries(tmp_path: Path) -> None:
    manifest = experiment_manifest()
    manifest_path = tmp_path / "manifest.json"
    write_experiment_manifest(manifest, manifest_path)
    summary_paths: list[Path] = []
    record_paths: list[Path] = []
    for ordinal in (1, 2):
        run_summary, record_path = produce_committed_completed_run_evidence(
            tmp_path / f"run-{ordinal}",
            run_identity(manifest, ordinal),
        )
        path = tmp_path / f"summary-{ordinal}.json"
        write_benchmark_run_summary(run_summary, path)
        summary_paths.append(path)
        record_paths.append(record_path)

    common_arguments = (
        "--experiment-manifest",
        str(manifest_path),
        "--run-summary",
        str(summary_paths[0]),
        "--run-summary",
        str(summary_paths[1]),
        "--run-record-file",
        str(record_paths[0]),
        "--run-record-file",
        str(record_paths[1]),
    )
    result, stdout, stderr = invoke("score", *common_arguments)
    assert result == 0
    assert stderr == ""
    assert json.loads(stdout)["groups"][0]["outcomes"]["scored_run_count"] == 2

    result, stdout, stderr = invoke(
        "report",
        *common_arguments,
        "--format",
        "markdown",
    )
    assert result == 0
    assert stderr == ""
    assert "effective CodingTask outcomes" in stdout

    wrong_pair_arguments = (
        "--experiment-manifest",
        str(manifest_path),
        "--run-summary",
        str(summary_paths[0]),
        "--run-summary",
        str(summary_paths[1]),
        "--run-record-file",
        str(record_paths[1]),
        "--run-record-file",
        str(record_paths[0]),
    )
    result, stdout, stderr = invoke("score", *wrong_pair_arguments)
    assert result == 2
    assert stdout == ""
    assert "SHA-256" in stderr


@pytest.mark.parametrize(
    "mutator",
    (
        tamper_completed_to_exhausted,
        tamper_regression_evidence,
        tamper_efficiency_evidence,
        tamper_disposition,
    ),
    ids=("outcomes", "regression", "efficiency", "disposition"),
)
def test_score_rejects_internally_consistent_summary_semantic_tampering(
    tmp_path: Path,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    arguments, summary_paths, _ = write_committed_score_inputs(tmp_path)
    original = load_benchmark_run_summary(summary_paths[0])
    wire = json.loads(summary_paths[0].read_text(encoding="utf-8"))
    mutator(wire)
    summary_paths[0].write_text(
        json.dumps(wire, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    tampered = load_benchmark_run_summary(summary_paths[0])
    assert benchmark_run_summary_semantic_sha256(tampered) != (
        benchmark_run_summary_semantic_sha256(original)
    )

    result, stdout, stderr = invoke("score", *arguments)

    assert result == 2
    assert stdout == ""
    assert "semantic SHA-256" in stderr


def test_score_rejects_unknown_synthetic_record_payloads(tmp_path: Path) -> None:
    arguments, summary_paths, record_paths = write_committed_score_inputs(tmp_path)
    synthetic_seal = write_synthetic_run_record_source(
        record_paths[0],
        "untrusted-synthetic-record",
    )
    wire = json.loads(summary_paths[0].read_text(encoding="utf-8"))
    wire["record_source_seal"] = {
        "sha256": synthetic_seal.sha256,
        "byte_count": synthetic_seal.byte_count,
        "record_count": synthetic_seal.record_count,
    }
    summary_paths[0].write_text(
        json.dumps(wire, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    result, stdout, stderr = invoke("score", *arguments)

    assert result == 2
    assert stdout == ""
    assert "unknown payload_type: SyntheticTestRecord" in stderr


def test_score_requires_one_record_source_for_each_summary(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    write_experiment_manifest(experiment_manifest(), manifest_path)

    with pytest.raises(SystemExit):
        main(
            [
                "score",
                "--experiment-manifest",
                str(manifest_path),
                "--run-summary",
                str(tmp_path / "summary.json"),
            ]
        )

    result, stdout, stderr = invoke(
        "score",
        "--experiment-manifest",
        str(manifest_path),
        "--run-summary",
        str(tmp_path / "summary-1.json"),
        "--run-summary",
        str(tmp_path / "summary-2.json"),
        "--run-record-file",
        str(tmp_path / "records-1.jsonl"),
    )
    assert result == 2
    assert stdout == ""
    assert "same number of times" in stderr


def test_run_command_fails_closed_without_execution_composition(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    write_experiment_manifest(experiment_manifest(), manifest_path)

    result, stdout, stderr = invoke(
        "run",
        "--experiment-manifest",
        str(manifest_path),
    )

    assert result == 2
    assert stdout == ""
    assert "did not start any BenchmarkRun" in stderr
    assert "fresh explicit formal benchmark execution authorization" in stderr


def _write_resolved_cli_experiment(
    tmp_path: Path,
) -> tuple[Path, Path, PlannedExperiment]:
    plan_path = write_plan(tmp_path / "plan.yaml")
    planned = plan_experiment(
        plan_manifest_path=plan_path,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )
    manifest_path = tmp_path / "experiment-manifest.json"
    write_experiment_manifest(build_experiment_manifest(planned), manifest_path)
    return plan_path, manifest_path, planned


def _formal_run_arguments(
    *,
    plan_path: Path,
    manifest_path: Path,
    artifact_root: Path,
    authorization_sha256: str,
) -> tuple[str, ...]:
    return (
        "run",
        "--plan",
        str(plan_path),
        "--suite",
        str(SUITE_MANIFEST),
        "--scenario-store",
        str(SCENARIO_STORE),
        "--experiment-manifest",
        str(manifest_path),
        "--artifact-root",
        str(artifact_root),
        "--authorize-exact-manifest-sha256",
        authorization_sha256,
    )


def test_run_rejects_an_inexact_invocation_authorization_before_runtime_loading(
    tmp_path: Path,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    artifact_root = tmp_path / "formal-artifacts"
    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256="0" * 64,
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "authorization does not match the exact experiment manifest" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_resume_rejects_noncanonical_request_before_runtime_loading(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "paused-artifacts"
    artifact_root.mkdir()
    request_path = tmp_path / "resume-request.json"
    request_path.write_bytes(b'{"scope":"resume"}')
    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        "resume",
        "--artifact-root",
        str(artifact_root),
        "--paused-status",
        str(tmp_path / "epoch-1.json"),
        "--resume-authorization-request",
        str(request_path),
        "--plan",
        str(tmp_path / "plan.yaml"),
        "--suite",
        str(tmp_path / "suite.yaml"),
        "--scenario-store",
        str(tmp_path / "scenarios"),
        "--authorize-exact-resume-request-sha256",
        hashlib.sha256(b"old manifest authorization").hexdigest(),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "matching canonical pause epoch" in stderr
    assert "did not start any BenchmarkRun" in stderr
    assert runtime_loads == []


def test_resume_rejects_oversized_canonical_request_before_runtime_loading(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "paused-artifacts"
    status_root = artifact_root / "formal-benchmark-execution" / "status"
    request_root = artifact_root / "formal-benchmark-execution" / "resume-authorization-request"
    status_root.mkdir(parents=True)
    request_root.mkdir(parents=True)
    status_path = status_root / "epoch-1.json"
    request_path = request_root / "epoch-1.json"
    request_path.touch(mode=0o600)
    request_path.chmod(0o600)
    os.truncate(request_path, 1024 * 1024 + 1)
    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        "resume",
        "--artifact-root",
        str(artifact_root),
        "--paused-status",
        str(status_path),
        "--resume-authorization-request",
        str(request_path),
        "--plan",
        str(tmp_path / "plan.yaml"),
        "--suite",
        str(tmp_path / "suite.yaml"),
        "--scenario-store",
        str(tmp_path / "scenarios"),
        "--authorize-exact-resume-request-sha256",
        "0" * 64,
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "bounded" in stderr
    assert runtime_loads == []


def test_formal_manifest_authorization_decodes_the_exact_bytes_that_are_hashed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_a = experiment_manifest()
    manifest_b = replace(
        manifest_a,
        estimated_max_duration_seconds=manifest_a.estimated_max_duration_seconds + 1,
    )
    path_a = tmp_path / "manifest-a.json"
    path_b = tmp_path / "manifest-b.json"
    write_experiment_manifest(manifest_a, path_a)
    write_experiment_manifest(manifest_b, path_b)
    bytes_a = path_a.read_bytes()
    bytes_b = path_b.read_bytes()

    observed_snapshots: list[bytes] = []
    changing_snapshots = iter((bytes_a, bytes_b, bytes_a))

    def read_one_stable_snapshot(path: Path) -> bytes:
        assert path == path_a
        snapshot = next(changing_snapshots)
        observed_snapshots.append(snapshot)
        return snapshot

    monkeypatch.setattr(
        "agent_memory_lab.cli.main._read_stable_experiment_manifest_bytes",
        read_one_stable_snapshot,
    )

    loaded, authorized_sha256 = _load_stable_experiment_manifest(path_a)

    assert loaded == manifest_a
    assert authorized_sha256 == hashlib.sha256(bytes_a).hexdigest()
    assert observed_snapshots == [bytes_a]


def test_run_rejects_an_oversized_manifest_before_opening_or_loading_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    os.truncate(manifest_path, 64 * 1024 * 1024 + 1)
    artifact_root = tmp_path / "oversized-manifest-artifacts"
    runtime_loads: list[str] = []
    original_open = os.open
    original_read_bytes = Path.read_bytes

    def reject_oversized_open(path, flags, mode=0o777, *, dir_fd=None):
        if Path(os.fspath(path)) == manifest_path:
            raise AssertionError("oversized manifest was opened")
        return original_open(path, flags, mode, dir_fd=dir_fd)

    def reject_unbounded_path_read(source: Path) -> bytes:
        if source == manifest_path:
            raise AssertionError("oversized manifest reached Path.read_bytes")
        return original_read_bytes(source)

    monkeypatch.setattr(os, "open", reject_oversized_open)
    monkeypatch.setattr(Path, "read_bytes", reject_unbounded_path_read)

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256="0" * 64,
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "manifest bytes must be non-empty and bounded" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires a POSIX FIFO")
def test_run_rejects_a_fifo_manifest_without_blocking_or_loading_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    manifest_path.unlink()
    os.mkfifo(manifest_path, mode=0o600)
    artifact_root = tmp_path / "fifo-manifest-artifacts"
    runtime_loads: list[str] = []
    original_read_bytes = Path.read_bytes

    def reject_blocking_path_read(source: Path) -> bytes:
        if source == manifest_path:
            raise AssertionError("FIFO manifest reached blocking Path.read_bytes")
        return original_read_bytes(source)

    monkeypatch.setattr(Path, "read_bytes", reject_blocking_path_read)

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256="0" * 64,
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "manifest must be a regular file" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_run_rejects_a_symlinked_manifest_before_loading_runtime(
    tmp_path: Path,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    link = tmp_path / "experiment-manifest-link.json"
    link.symlink_to(manifest_path.name)
    artifact_root = tmp_path / "symlinked-manifest-artifacts"
    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=link,
            artifact_root=artifact_root,
            authorization_sha256=manifest_sha256,
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "manifest must not be a symbolic link" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_run_rejects_manifest_replacement_between_inspection_and_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    replacement = tmp_path / "replacement-manifest.json"
    replacement.write_bytes(manifest_bytes)
    displaced = tmp_path / "displaced-manifest.json"
    artifact_root = tmp_path / "replaced-manifest-artifacts"
    runtime_loads: list[str] = []
    original_open = os.open
    replacement_performed = False
    observed_open_flags: list[int] = []

    def replace_before_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal replacement_performed
        if Path(os.fspath(path)) == manifest_path and not replacement_performed:
            observed_open_flags.append(flags)
            replacement_performed = True
            manifest_path.rename(displaced)
            replacement.rename(manifest_path)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", replace_before_open)

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256=manifest_sha256,
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert replacement_performed is True
    assert observed_open_flags[0] & os.O_NOFOLLOW
    assert observed_open_flags[0] & os.O_NONBLOCK
    assert result == 2
    assert stdout == ""
    assert "manifest identity changed while opening" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_run_rejects_a_manifest_not_reproduced_by_the_frozen_plan_before_runtime_loading(
    tmp_path: Path,
) -> None:
    plan_path, _, _ = _write_resolved_cli_experiment(tmp_path)
    manifest_path = tmp_path / "different-manifest.json"
    write_experiment_manifest(experiment_manifest(), manifest_path)
    artifact_root = tmp_path / "formal-artifacts"
    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "manifest does not exactly match the frozen plan" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_run_rejects_semantically_equal_noncanonical_authorized_manifest_bytes(
    tmp_path: Path,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    canonical = manifest_path.read_bytes()
    noncanonical = json.dumps(
        json.loads(canonical),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    assert noncanonical != canonical
    manifest_path.write_bytes(noncanonical)
    artifact_root = tmp_path / "formal-artifacts"
    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256=hashlib.sha256(noncanonical).hexdigest(),
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "manifest bytes are not canonical" in stderr
    assert "did not start any BenchmarkRun" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_run_with_exact_authorization_rejects_an_unbound_runtime_manifest(
    tmp_path: Path,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    artifact_root = tmp_path / "formal-artifacts"

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        )
    )

    assert result == 2
    assert stdout == ""
    assert "manifest does not bind a formal runtime" in stderr
    assert "did not start any BenchmarkRun" in stderr
    assert not artifact_root.exists()


def test_run_rejects_an_unbound_manifest_before_loading_runtime_or_creating_artifacts(
    tmp_path: Path,
) -> None:
    plan_path, manifest_path, _ = _write_resolved_cli_experiment(tmp_path)
    artifact_root = tmp_path / "formal-artifacts"

    runtime_loads: list[str] = []

    result, stdout, stderr = invoke(
        *_formal_run_arguments(
            plan_path=plan_path,
            manifest_path=manifest_path,
            artifact_root=artifact_root,
            authorization_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        ),
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 2
    assert stdout == ""
    assert "manifest does not bind a formal runtime" in stderr
    assert "did not start any BenchmarkRun" in stderr
    assert runtime_loads == []
    assert not artifact_root.exists()
