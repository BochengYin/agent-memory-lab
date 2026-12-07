"""Concrete, exact learning-v1 closed-loop production cycle composition."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.execution.learning_production_source import (
    remove_learning_transient_tree,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    require_learning_closed_loop_authorization,
    require_learning_closed_loop_static_scope,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_controller import (
    LearningClosedLoopCycleOutcome,
    LearningClosedLoopJournal,
    execute_learning_closed_loop_cycle,
)
from agent_memory_lab.experiment_orchestrator.learning_production_application import (
    LEARNING_SUITE_PATH,
    REPOSITORY_ROOT,
    SCENARIO_STORE_PATH,
    PreparedLearningProduction,
    load_frozen_learning_runtime,
    prepare_learning_production,
    write_learning_production_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
    resolve_learning_production_policies,
)
from agent_memory_lab.experiment_orchestrator.learning_production_probe import (
    LearningRuntimeProbeResult,
    run_learning_runtime_probe,
    write_learning_runtime_cancellation_probe_evidence,
    write_learning_runtime_probe_evidence,
)


def _current_utc_seconds() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def run_learning_closed_loop_production_cycle(
    *,
    authorization_bytes: bytes,
    authorized_authorization_sha256: str,
    journal_root: Path,
    artifact_cycle_root: Path,
    private_cycle_root: Path,
    now_utc: Callable[[], datetime] = _current_utc_seconds,
) -> LearningClosedLoopCycleOutcome:
    """Run one full probe/manifest/dispatch cycle under the standing grant.

    This function never performs credential enrollment/recovery, H2, image
    mutation, or push.  A typed readiness/probe stop returns ``repair_required``;
    recovery, when separately allowed by the same grant, stays an explicit next
    cycle action.
    """

    if not callable(now_utc):
        raise TypeError("now_utc must be callable")
    authorization = require_learning_closed_loop_authorization(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorized_authorization_sha256,
    )
    for name, path in (
        ("journal_root", journal_root),
        ("artifact_cycle_root", artifact_cycle_root),
        ("private_cycle_root", private_cycle_root),
    ):
        if not isinstance(path, Path) or not path.is_absolute() or path.is_symlink():
            raise ValueError(f"{name} must be an absolute non-symlink Path")
    if len({journal_root, artifact_cycle_root, private_cycle_root}) != 3:
        raise ValueError("closed-loop public, journal, and private roots must differ")
    workspace_root = REPOSITORY_ROOT.resolve()
    for name, path in (
        ("journal_root", journal_root),
        ("artifact_cycle_root", artifact_cycle_root),
        ("private_cycle_root", private_cycle_root),
    ):
        resolved = path.resolve(strict=False)
        if resolved != path or not resolved.is_relative_to(workspace_root):
            raise ValueError(f"{name} must remain below the exact repository root")
    if artifact_cycle_root.exists() or private_cycle_root.exists():
        raise ValueError("closed-loop cycle roots must both be new")

    suite_bytes = LEARNING_SUITE_PATH.read_bytes()
    expanded = expand_benchmark_suite(LEARNING_SUITE_PATH, SCENARIO_STORE_PATH)
    runtime = load_frozen_learning_runtime()
    require_learning_closed_loop_static_scope(
        authorization,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
    )
    observed_at = now_utc()
    journal = (
        LearningClosedLoopJournal.open(
            root=journal_root,
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorized_authorization_sha256,
        )
        if journal_root.exists()
        else LearningClosedLoopJournal.initialize(
            root=journal_root,
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorized_authorization_sha256,
            observed_at_utc=observed_at,
        )
    )
    artifact_cycle_root.mkdir(parents=True, exist_ok=False)
    probe_work_root = private_cycle_root / "probe"
    dispatch_transient_root = private_cycle_root / "dispatch"
    policies = resolve_learning_production_policies(expanded)

    def probe() -> LearningRuntimeProbeResult:
        return run_learning_runtime_probe(
            runtime=runtime,
            policies=policies,
            learning_policy=expanded.suite.learning_policy,
            work_root=probe_work_root,
            collected_at_utc=now_utc(),
        )

    def prepare(probe_result: object) -> PreparedLearningProduction:
        if type(probe_result) is not LearningRuntimeProbeResult:
            raise TypeError("probe operation returned an invalid result")
        write_learning_runtime_probe_evidence(
            probe_result,
            output_directory=artifact_cycle_root / "fresh-runtime-evidence",
        )
        write_learning_runtime_cancellation_probe_evidence(
            probe_result,
            output_directory=artifact_cycle_root / "cancellation-evidence",
        )
        created_at = now_utc()
        prepared = prepare_learning_production(
            fresh_runtime_evidence_bytes=probe_result.fresh_runtime_evidence_bytes,
            created_at_utc=created_at,
            now_utc=created_at,
            runtime=runtime,
        )
        repeated = prepare_learning_production(
            fresh_runtime_evidence_bytes=probe_result.fresh_runtime_evidence_bytes,
            created_at_utc=created_at,
            now_utc=created_at,
            runtime=runtime,
        )
        if (
            repeated.manifest_bytes != prepared.manifest_bytes
            or repeated.manifest_sha256 != prepared.manifest_sha256
        ):
            raise ValueError("same-time learning manifest build is not deterministic")
        destination = artifact_cycle_root / "current-manifest/production-manifest.json"
        write_learning_production_manifest(prepared, destination=destination)
        if probe_work_root.exists():
            remove_learning_transient_tree(probe_work_root)
        return prepared

    def dispatch(
        prepared: object,
        exact_manifest_sha256: str,
    ):
        if type(prepared) is not PreparedLearningProduction:
            raise TypeError("dispatch requires an exact PreparedLearningProduction")
        return prepared.dispatch(
            authorized_manifest_sha256=exact_manifest_sha256,
            artifact_root=artifact_cycle_root / "dispatch",
            transient_root=dispatch_transient_root,
            now_utc=now_utc(),
        )

    try:
        return execute_learning_closed_loop_cycle(
            journal=journal,
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorized_authorization_sha256,
            suite_bytes=suite_bytes,
            expanded_suite=expanded,
            runtime=runtime,
            now_utc=now_utc,
            probe_operation=probe,
            prepare_operation=prepare,
            dispatch_operation=dispatch,
        )
    finally:
        if probe_work_root.exists():
            remove_learning_transient_tree(probe_work_root)
        if private_cycle_root.exists() and not any(private_cycle_root.iterdir()):
            private_cycle_root.rmdir()
