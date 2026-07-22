"""Post-admission formal composition with an explicit raw-seal batch barrier."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    RawDiagnosticRunResult,
)
from agent_memory_lab.experiment_orchestrator.execute_run import (
    FormalRunAborted,
    FormalRunEnvironmentFactory,
    FormalRunExecutionError,
    FormalRunIsolationUnproven,
    FormalRunReachedAbort,
    RawFormalRunExecution,
    execute_run,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalExperimentAdmission,
)
from agent_memory_lab.experiment_orchestrator.manifest import (
    build_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.metrics.scoring import score_experiment
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.experiment import ExperimentManifest
from agent_memory_lab.models.metrics import (
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    ExperimentScore,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    IncidentActor,
    IncidentKind,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.run_records.recorder import RunRecorder
from agent_memory_lab.run_records.summary import (
    produce_benchmark_run_summary,
    write_benchmark_run_summary,
)


@dataclass(frozen=True)
class CompletedFormalRun:
    run: RawFormalRunExecution
    summary: BenchmarkRunSummary
    summary_path: Path

    @property
    def recorder(self) -> RunRecorder:
        return self.run.recorder

    @property
    def raw_execution(self) -> RawDiagnosticRunResult | None:
        return self.run.raw_execution


@dataclass(frozen=True)
class FormalExperimentExecutionResult:
    manifest: ExperimentManifest
    runs: tuple[CompletedFormalRun, ...]
    score: ExperimentScore
    scheduler_stop: FormalSchedulerStopEvidence | None = None


class FormalExperimentReachedAbort(FormalRunExecutionError):
    """A reached run sealed safely, but the authorized schedule stopped before audit."""

    def __init__(
        self,
        *,
        run: RawFormalRunExecution,
        remaining_run_ids: tuple[str, ...],
    ) -> None:
        if type(run) is not RawFormalRunExecution or run.raw_execution is not None:
            raise TypeError("run must be a raw-outcome-less RawFormalRunExecution")
        if type(remaining_run_ids) is not tuple or any(
            type(run_id) is not str or not run_id for run_id in remaining_run_ids
        ):
            raise TypeError("remaining_run_ids must contain non-empty string ids")
        self.run = run
        self.remaining_run_ids = remaining_run_ids
        super().__init__(
            "formal experiment stopped after a safely sealed reached RunAbort; "
            "remaining BenchmarkRuns did not start and no audit, summary, or score was produced"
        )


@dataclass(frozen=True)
class FormalSchedulerStopEvidence:
    """The exact schedule suffix excluded after cross-run isolation became unprovable."""

    after_run_id: str
    contaminated_run_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.after_run_id) is not str or not self.after_run_id:
            raise ValueError("after_run_id must be a non-empty string")
        if type(self.contaminated_run_ids) is not tuple or any(
            type(run_id) is not str or not run_id for run_id in self.contaminated_run_ids
        ):
            raise ValueError("contaminated_run_ids must be non-empty string ids")
        if len(set(self.contaminated_run_ids)) != len(self.contaminated_run_ids):
            raise ValueError("contaminated run ids must be unique")


def _no_pre_artifact_runtime_preflight() -> None:
    """Credential-free runtimes have no host state to check."""


def execute_experiment(
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    execution_environment_factory: FormalRunEnvironmentFactory,
    pre_artifact_runtime_preflight: Callable[[], None] = _no_pre_artifact_runtime_preflight,
    recorder_clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> FormalExperimentExecutionResult:
    """Execute all raw runs, then audit, summarize, and finally score the batch."""

    if type(admission) is not FormalExperimentAdmission:
        raise TypeError("admission must be a FormalExperimentAdmission")
    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if not callable(pre_artifact_runtime_preflight):
        raise TypeError("pre_artifact_runtime_preflight must be callable")
    pre_artifact_runtime_preflight()
    try:
        artifact_root.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise ValueError("artifact_root must not already exist") from error

    manifest = build_experiment_manifest(
        admission.planned_experiment,
        runtime_declaration=admission.runtime_declaration,
    )
    write_experiment_manifest(manifest, artifact_root / "experiment-manifest.json")

    raw_runs: list[RawFormalRunExecution] = []
    scheduler_stop: FormalSchedulerStopEvidence | None = None
    for run_index, scheduled_run in enumerate(manifest.schedule.runs):
        try:
            run = execute_run(
                admission=admission,
                run_id=scheduled_run.run_id,
                artifact_root=artifact_root,
                execution_environment_factory=execution_environment_factory,
                recorder_clock=recorder_clock,
                monotonic_clock=monotonic_clock,
            )
        except FormalRunAborted as aborted:
            if not aborted.continuation_safe:
                raise
            run = aborted.run
        except FormalRunReachedAbort as reached_abort:
            remaining_runs = manifest.schedule.runs[run_index + 1 :]
            raise FormalExperimentReachedAbort(
                run=reached_abort.run,
                remaining_run_ids=tuple(run.run_id for run in remaining_runs),
            ) from None
        except FormalRunIsolationUnproven as isolation_failure:
            run = isolation_failure.run
            raw_runs.append(run)
            remaining_runs = manifest.schedule.runs[run_index + 1 :]
            contaminated_runs = tuple(
                _materialize_contaminated_run(
                    admission=admission,
                    scheduled_run_id=remaining.run_id,
                    contamination_source_run_id=scheduled_run.run_id,
                    artifact_root=artifact_root,
                    recorder_clock=recorder_clock,
                )
                for remaining in remaining_runs
            )
            raw_runs.extend(contaminated_runs)
            scheduler_stop = FormalSchedulerStopEvidence(
                after_run_id=scheduled_run.run_id,
                contaminated_run_ids=tuple(run.run_id for run in remaining_runs),
            )
            break
        raw_runs.append(run)

    # The materialized list above is the barrier: audit-capable code starts only after
    # every scheduled run has either sealed raw outcomes or a safe excluded RunAbort.
    completed_runs = tuple(_reduce_run(manifest, raw_run) for raw_run in raw_runs)
    summaries = tuple(run.summary for run in completed_runs)
    return FormalExperimentExecutionResult(
        manifest=manifest,
        runs=completed_runs,
        score=score_experiment(manifest, summaries),
        scheduler_stop=scheduler_stop,
    )


def _materialize_contaminated_run(
    *,
    admission: FormalExperimentAdmission,
    scheduled_run_id: str,
    contamination_source_run_id: str,
    artifact_root: Path,
    recorder_clock: Callable[[], datetime] | None,
) -> RawFormalRunExecution:
    scheduled_run = next(
        run for run in admission.planned_experiment.schedule.runs if run.run_id == scheduled_run_id
    )
    scenario = next(
        scenario
        for scenario in admission.planned_experiment.expanded_suite.repository_scenarios
        if scenario.scenario_id == scheduled_run.scenario_id
    )
    runtime = next(
        runtime
        for runtime in admission.agents
        if runtime.coding_agent_id == scheduled_run.coding_agent_id
    )
    variant = next(
        variant
        for variant in admission.planned_experiment.plan.variants
        if variant.variant_id == scheduled_run.variant_id
    )
    run_root = artifact_root / "runs" / scheduled_run.run_id
    run_root.mkdir(parents=True, exist_ok=False)
    recorder = RunRecorder(run_root / "records", clock=recorder_clock)
    first_position = scenario.coding_tasks[0].position
    incident = BenchmarkRunIncident(
        incident_id=f"{scheduled_run.run_id}:scheduler-isolation:contamination",
        kind=IncidentKind.CONTAMINATION,
        reason=(
            "scheduler stopped before this run because environment isolation was not "
            f"proven after {contamination_source_run_id}"
        ),
        actor=IncidentActor.EXPERIMENT,
        earliest_affected_task_position=first_position,
        evidence_integrity=True,
    )
    abort = RunAbort(
        phase=RunPhase.WORKSPACE_PREPARE,
        target_task_position=first_position,
        reached_task_position=None,
        partial_state=RunPartialState.NOT_STARTED,
        evidence_integrity=True,
    )
    recorder.record_unreached_abort(incident=incident, abort=abort)
    recorder.record_disposition(BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED)
    return RawFormalRunExecution(
        scheduled_run=scheduled_run,
        scenario=scenario,
        runtime=runtime,
        mechanism_id=variant.mechanism_id,
        run_root=run_root,
        recorder=recorder,
        raw_execution=None,
        emergency_cleanup=None,
    )


def _reduce_run(
    manifest: ExperimentManifest,
    run: RawFormalRunExecution,
) -> CompletedFormalRun:
    raw = run.raw_execution
    if raw is None:
        run.recorder.record_memory_audit(_abort_only_audit_verdict(run))
    else:
        audit = MemoryAudit().audit(
            benchmark_run_id=run.scheduled_run.run_id,
            raw_results=raw.raw_coding_task_results,
            raw_run_outcome=raw.raw_benchmark_run_outcome,
            boundary_evidence=(),
            run_records=run.recorder.envelopes,
            expected_mechanism_id=run.mechanism_id,
        )
        run.recorder.record_disposition(audit.verdict.disposition)
        run.recorder.record_memory_audit(audit.verdict)
    summary = produce_benchmark_run_summary(
        identity=_run_identity(manifest, run),
        recorder=run.recorder,
        scenario=run.scenario,
    )
    summary_path = run.run_root / "summary.json"
    write_benchmark_run_summary(summary, summary_path)
    return CompletedFormalRun(
        run=run,
        summary=summary,
        summary_path=summary_path,
    )


def _abort_only_audit_verdict(run: RawFormalRunExecution) -> MemoryAuditVerdict:
    aborts = tuple(
        envelope.payload
        for envelope in run.recorder.envelopes
        if isinstance(envelope.payload, RunAbort)
    )
    dispositions = tuple(
        envelope.payload
        for envelope in run.recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunDisposition)
    )
    incidents = tuple(
        envelope.payload
        for envelope in run.recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    )
    if len(aborts) != 1 or len(dispositions) != 1 or len(incidents) != 1:
        raise ValueError(
            "aborted formal run requires exactly one RunAbort, disposition, and incident"
        )
    abort = aborts[0]
    disposition = dispositions[0]
    incident = incidents[0]
    expected = {
        BenchmarkRunDisposition.INFRASTRUCTURE_INVALID: (
            MemoryAuditStatus.RECORD_INVALID,
            IncidentActor.INFRASTRUCTURE,
        ),
        BenchmarkRunDisposition.BENCHMARK_INVALID: (
            MemoryAuditStatus.RECORD_INVALID,
            IncidentActor.BENCHMARK,
        ),
        BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED: (
            MemoryAuditStatus.CONTAMINATED,
            IncidentActor.EXPERIMENT,
        ),
    }
    try:
        status, actor = expected[disposition]
    except KeyError as error:
        raise ValueError("aborted formal run requires an excluded disposition") from error
    if incident.actor is not actor or incident.earliest_affected_task_position != (
        abort.reached_task_position or abort.target_task_position
    ):
        raise ValueError("aborted formal run incident contradicts its terminal source")
    return MemoryAuditVerdict(
        benchmark_run_id=run.scheduled_run.run_id,
        status=status,
        actor=actor,
        disposition=disposition,
        earliest_affected_task_position=incident.earliest_affected_task_position,
        reason=incident.reason,
    )


def _run_identity(
    manifest: ExperimentManifest,
    run: RawFormalRunExecution,
) -> BenchmarkRunIdentity:
    scheduled = run.scheduled_run
    suite_content_sha256 = manifest.plan.suite_content_sha256
    if suite_content_sha256 is None:
        raise ValueError("ExperimentManifest requires a pinned suite content hash")
    pin = next(
        pin for pin in manifest.scenario_content_pins if pin.scenario_id == scheduled.scenario_id
    )
    return BenchmarkRunIdentity(
        run_id=scheduled.run_id,
        plan_id=manifest.plan.plan_id,
        suite_id=manifest.plan.suite_id,
        suite_version=manifest.plan.suite_version,
        suite_content_sha256=suite_content_sha256,
        scenario_id=scheduled.scenario_id,
        scenario_content_sha256=pin.content_sha256,
        coding_agent_id=scheduled.coding_agent_id,
        variant_id=scheduled.variant_id,
        mechanism_id=run.mechanism_id,
        block_id=scheduled.block_id,
        repetition=scheduled.repetition,
        planned_ordinal=scheduled.planned_ordinal,
        scenario_task_count=pin.coding_task_count,
    )
