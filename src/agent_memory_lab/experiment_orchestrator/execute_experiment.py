"""Post-admission formal composition with an explicit raw-seal batch barrier."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path, PurePosixPath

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
from agent_memory_lab.experiment_orchestrator.experiment_status import (
    build_resume_authorization_request,
    encode_experiment_execution_status,
    read_rooted_experiment_execution_status,
    read_rooted_resume_authorization_request,
    write_experiment_execution_status,
    write_resume_authorization_request,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalExperimentAdmission,
)
from agent_memory_lab.experiment_orchestrator.formal_parallel import (
    execute_parallel_provider_lanes,
    raw_formal_run_terminal,
    recover_raw_formal_run,
    run_records_prove_environment_isolation,
)
from agent_memory_lab.experiment_orchestrator.formal_scheduler import (
    ExperimentSchedulerPhase,
    FormalExperimentScheduler,
)
from agent_memory_lab.experiment_orchestrator.manifest import (
    build_experiment_manifest,
    decode_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.experiment_orchestrator.pause_evidence import (
    require_isolated_neutral_paused_record_graph,
)
from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.metrics.scoring import score_experiment
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.experiment import (
    ExperimentManifest,
    FormalExecutionLane,
)
from agent_memory_lab.models.experiment_execution import (
    ArtifactSourceSeal,
    ClosingRunEvidence,
    ExperimentExecutionCompleted,
    ExperimentPauseBlocked,
    ExperimentPaused,
    FailedAtRunEvidence,
    LaneNotStartedSuffix,
    ResumeAuthorizationRequest,
    RunRecordsCommitment,
    project_failed_at_evidence,
)
from agent_memory_lab.models.metrics import (
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    ExperimentScore,
    RunRecordSourceSeal,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    FailedAt,
    IncidentActor,
    IncidentKind,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.run_records import BenchmarkRunPauseSeam, PositionReached
from agent_memory_lab.run_records.recorder import RunRecorder
from agent_memory_lab.run_records.resume import (
    BenchmarkRunFinalizationRecorder,
    RawRunRecordPrefixError,
    reopen_rooted_raw_run_record_prefix,
    require_restorable_run_abort_prefix,
    verify_rooted_raw_run_record_prefix,
)
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal
from agent_memory_lab.run_records.summary import (
    produce_benchmark_run_summary,
    write_benchmark_run_summary,
)

_PAUSE_EPOCH_FILE_NAME = re.compile(r"epoch-[1-9][0-9]*\.json")
_MAX_EXPERIMENT_MANIFEST_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class _StableFileIdentity:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int
    link_count: int
    size: int
    modified_at_ns: int
    changed_at_ns: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _StableFileIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
            link_count=metadata.st_nlink,
            size=metadata.st_size,
            modified_at_ns=metadata.st_mtime_ns,
            changed_at_ns=metadata.st_ctime_ns,
        )


@dataclass(frozen=True)
class _StableDirectoryIdentity:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int
    link_count: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _StableDirectoryIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
            link_count=metadata.st_nlink,
        )


@dataclass(frozen=True)
class CompletedFormalRun:
    run: RawFormalRunExecution
    summary: BenchmarkRunSummary
    summary_path: Path

    @property
    def recorder(self) -> BenchmarkRunFinalizationRecorder:
        return self.run.recorder

    @property
    def raw_execution(self) -> RawDiagnosticRunResult | None:
        return self.run.raw_execution


@dataclass(frozen=True)
class FormalExperimentExecutionResult:
    manifest: ExperimentManifest
    runs: tuple[CompletedFormalRun, ...]
    score: ExperimentScore
    status: ExperimentExecutionCompleted
    status_path: Path
    scheduler_stop: FormalSchedulerStopEvidence | None = None


@dataclass(frozen=True)
class FormalExperimentPausedExecutionResult:
    """Partial formal progress with no experiment audit, summaries, or score."""

    manifest: ExperimentManifest
    runs: tuple[RawFormalRunExecution, ...]
    status: ExperimentPaused
    status_path: Path
    resume_authorization_request: ResumeAuthorizationRequest
    resume_authorization_request_path: Path


@dataclass(frozen=True)
class FormalExperimentPauseBlockedExecutionResult:
    """Partial formal progress that is scoreless and cannot be resumed."""

    manifest: ExperimentManifest
    runs: tuple[RawFormalRunExecution, ...]
    status: ExperimentPauseBlocked
    status_path: Path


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
            "formal benchmark execution stopped after a safely sealed reached RunAbort; "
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
) -> (
    FormalExperimentExecutionResult
    | FormalExperimentPausedExecutionResult
    | FormalExperimentPauseBlockedExecutionResult
):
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
    manifest_path = artifact_root / "experiment-manifest.json"
    write_experiment_manifest(manifest, manifest_path)
    manifest_bytes = _read_stable_manifest_bytes(
        artifact_root=artifact_root,
        manifest_path=manifest_path,
    )
    lane_protocol = manifest.execution_lane_protocol
    if lane_protocol is None:
        raise FormalRunExecutionError(
            "formal benchmark execution requires a manifest-bound lane protocol"
        )
    scheduler = FormalExperimentScheduler(
        schedule=manifest.schedule,
        lane_protocol=lane_protocol,
    )
    lane_by_run_id = {
        run_id: lane for lane in lane_protocol.lanes for run_id in lane.ordered_run_ids
    }

    if len(lane_protocol.lanes) == 2:
        parallel = execute_parallel_provider_lanes(
            admission=admission,
            artifact_root=artifact_root,
            lane_protocol=lane_protocol,
            execution_environment_factory=execution_environment_factory,
            recorder_clock=recorder_clock,
            monotonic_clock=monotonic_clock,
        )
        parallel_phase = parallel.scheduler.snapshot().phase
        if parallel_phase is ExperimentSchedulerPhase.PAUSED:
            return _seal_paused_experiment(
                manifest=manifest,
                manifest_path=manifest_path,
                manifest_bytes=manifest_bytes,
                artifact_root=artifact_root,
                raw_runs=parallel.runs,
                scheduler=parallel.scheduler,
                closing_runs=parallel.closing_runs,
            )
        if parallel_phase is ExperimentSchedulerPhase.PAUSE_BLOCKED:
            return _seal_pause_blocked_experiment(
                manifest=manifest,
                manifest_path=manifest_path,
                manifest_bytes=manifest_bytes,
                artifact_root=artifact_root,
                raw_runs=parallel.runs,
                scheduler=parallel.scheduler,
                closing_runs=parallel.closing_runs,
            )
        return _complete_experiment(
            manifest=manifest,
            manifest_path=manifest_path,
            manifest_bytes=manifest_bytes,
            artifact_root=artifact_root,
            raw_runs=parallel.runs,
            lane_by_run_id=lane_by_run_id,
            raw_source_seals=dict(parallel.raw_source_seals),
            recorder_clock=recorder_clock,
        )

    raw_runs: list[RawFormalRunExecution] = []
    scheduler_stop: FormalSchedulerStopEvidence | None = None
    for run_index, scheduled_run in enumerate(manifest.schedule.runs):
        lane = lane_by_run_id[scheduled_run.run_id]
        claimed = scheduler.claim_next_run(lane.lane_id)
        if claimed != scheduled_run:
            raise FormalRunExecutionError(
                "formal scheduler did not claim the exact next lane member"
            )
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
            scheduler.seal_excluded_run(
                lane_id=lane.lane_id,
                run_id=scheduled_run.run_id,
            )
        except FormalRunReachedAbort as reached_abort:
            remaining_runs = manifest.schedule.runs[run_index + 1 :]
            raise FormalExperimentReachedAbort(
                run=reached_abort.run,
                remaining_run_ids=tuple(run.run_id for run in remaining_runs),
            ) from None
        except FormalRunIsolationUnproven as isolation_failure:
            run = isolation_failure.run
            raw_runs.append(run)
            raw_outcome = run.raw_execution.raw_benchmark_run_outcome
            if type(raw_outcome) is FailedAt:
                scheduler.seal_terminal_run(
                    lane_id=lane.lane_id,
                    run_id=scheduled_run.run_id,
                    outcome=raw_outcome,
                )
                scheduler.mark_completed_run_non_resumable(scheduled_run.run_id)
                return _seal_pause_blocked_experiment(
                    manifest=manifest,
                    manifest_path=manifest_path,
                    manifest_bytes=manifest_bytes,
                    artifact_root=artifact_root,
                    raw_runs=tuple(raw_runs),
                    scheduler=scheduler,
                )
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
        if run.raw_execution is not None:
            scheduler.seal_terminal_run(
                lane_id=lane.lane_id,
                run_id=scheduled_run.run_id,
                outcome=run.raw_execution.raw_benchmark_run_outcome,
            )
            if scheduler.snapshot().phase is ExperimentSchedulerPhase.PAUSED:
                return _seal_paused_experiment(
                    manifest=manifest,
                    manifest_path=manifest_path,
                    manifest_bytes=manifest_bytes,
                    artifact_root=artifact_root,
                    raw_runs=tuple(raw_runs),
                    scheduler=scheduler,
                )

    # The materialized list above is the barrier: audit-capable code starts only after
    # every scheduled run has either sealed raw outcomes or a safe excluded RunAbort.
    return _complete_experiment(
        manifest=manifest,
        manifest_path=manifest_path,
        manifest_bytes=manifest_bytes,
        artifact_root=artifact_root,
        raw_runs=tuple(raw_runs),
        lane_by_run_id=lane_by_run_id,
        scheduler_stop=scheduler_stop,
        recorder_clock=recorder_clock,
    )


def resume_experiment(
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    paused_status_path: Path,
    resume_authorization_request_path: Path,
    exact_resume_authorization_sha256: str,
    execution_environment_factory: FormalRunEnvironmentFactory,
    pre_artifact_runtime_preflight: Callable[[], None] = _no_pre_artifact_runtime_preflight,
    recorder_clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> (
    FormalExperimentExecutionResult
    | FormalExperimentPausedExecutionResult
    | FormalExperimentPauseBlockedExecutionResult
):
    """Resume only the exact remaining suffix bound by a fresh one-shot authorization."""

    if type(admission) is not FormalExperimentAdmission:
        raise TypeError("admission must be a FormalExperimentAdmission")
    for name, value in (
        ("artifact_root", artifact_root),
        ("paused_status_path", paused_status_path),
        ("resume_authorization_request_path", resume_authorization_request_path),
    ):
        if not isinstance(value, Path):
            raise TypeError(f"{name} must be a Path")
    if not callable(execution_environment_factory):
        raise TypeError("execution_environment_factory must be callable")
    if not callable(pre_artifact_runtime_preflight):
        raise TypeError("pre_artifact_runtime_preflight must be callable")
    if recorder_clock is not None and not callable(recorder_clock):
        raise TypeError("recorder_clock must be callable or None")
    if not callable(monotonic_clock):
        raise TypeError("monotonic_clock must be callable")
    if not _is_sha256(exact_resume_authorization_sha256):
        raise ValueError("exact resume authorization must be a lowercase SHA-256 digest")
    if not artifact_root.is_dir():
        raise ValueError("formal benchmark execution artifact root does not exist")

    manifest_path = artifact_root / "experiment-manifest.json"
    status_relative_path, request_relative_path = _require_resume_artifact_paths(
        artifact_root=artifact_root,
        paused_status_path=paused_status_path,
        resume_authorization_request_path=resume_authorization_request_path,
    )
    manifest_bytes = _read_stable_manifest_bytes(
        artifact_root=artifact_root,
        manifest_path=manifest_path,
    )
    manifest = decode_experiment_manifest(manifest_bytes)
    status_value, status_bytes, status_identity = read_rooted_experiment_execution_status(
        artifact_root,
        status_relative_path,
    )
    if type(status_value) is not ExperimentPaused:
        raise ValueError("formal benchmark execution status is not paused")
    status = status_value
    request, request_bytes, request_identity = read_rooted_resume_authorization_request(
        artifact_root,
        request_relative_path,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    request_sha256 = hashlib.sha256(request_bytes).hexdigest()
    if not hmac.compare_digest(
        exact_resume_authorization_sha256,
        request_sha256,
    ):
        raise ValueError(
            "resume authorization does not match the exact resume request; "
            "did not start any BenchmarkRun"
        )
    consumption_path = _resume_authorization_consumption_path(
        artifact_root,
        request_sha256,
    )
    if _resume_authorization_is_consumed(
        consumption_path,
        artifact_root=artifact_root,
    ):
        raise ValueError("exact resume authorization was already consumed")

    expected_manifest = build_experiment_manifest(
        admission.planned_experiment,
        runtime_declaration=admission.runtime_declaration,
    )
    if manifest != expected_manifest:
        raise ValueError(
            "original manifest bytes drift from the currently admitted formal benchmark "
            "execution"
        )
    lane_protocol = manifest.execution_lane_protocol
    if lane_protocol is None:
        raise ValueError("resume requires a manifest-bound execution lane protocol")
    _validate_manifest_bound_resume(
        manifest=manifest,
        status=status,
        request=request,
    )
    restored_runs, restored_source_seals = _recover_completed_resume_prefix(
        admission=admission,
        artifact_root=artifact_root,
        status=status,
    )
    _verify_paused_resume_prefixes(
        artifact_root=artifact_root,
        status=status,
    )

    pre_artifact_runtime_preflight()
    if not hmac.compare_digest(
        _read_stable_manifest_bytes(
            artifact_root=artifact_root,
            manifest_path=manifest_path,
        ),
        manifest_bytes,
    ):
        raise ValueError(
            "original manifest bytes drifted during resume runtime preflight; "
            "did not start any BenchmarkRun"
        )
    (
        revalidated_status,
        revalidated_status_bytes,
        revalidated_status_identity,
    ) = read_rooted_experiment_execution_status(
        artifact_root,
        status_relative_path,
    )
    if (
        revalidated_status != status
        or revalidated_status_identity != status_identity
        or not hmac.compare_digest(revalidated_status_bytes, status_bytes)
    ):
        raise ValueError(
            "paused status bytes drifted during resume runtime preflight; "
            "did not start any BenchmarkRun"
        )
    (
        revalidated_request,
        revalidated_request_bytes,
        revalidated_request_identity,
    ) = read_rooted_resume_authorization_request(
        artifact_root,
        request_relative_path,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    if (
        revalidated_request != request
        or revalidated_request_identity != request_identity
        or not hmac.compare_digest(revalidated_request_bytes, request_bytes)
    ):
        raise ValueError(
            "resume authorization request bytes drifted during runtime preflight; "
            "did not start any BenchmarkRun"
        )
    restored_runs, restored_source_seals = _recover_completed_resume_prefix(
        admission=admission,
        artifact_root=artifact_root,
        status=status,
    )
    _verify_paused_resume_prefixes(
        artifact_root=artifact_root,
        status=status,
    )
    # Preflight is reversible and starts no BenchmarkRun. Seal the one-shot
    # authorization only after every preflight-sensitive commitment has been
    # revalidated, immediately before any lane may dispatch.
    _consume_resume_authorization(
        consumption_path,
        artifact_root=artifact_root,
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        paused_status_sha256=hashlib.sha256(status_bytes).hexdigest(),
        resume_request_sha256=request_sha256,
    )

    lane_by_run_id = {
        run_id: lane for lane in lane_protocol.lanes for run_id in lane.ordered_run_ids
    }
    if len(lane_protocol.lanes) == 2:
        parallel = execute_parallel_provider_lanes(
            admission=admission,
            artifact_root=artifact_root,
            lane_protocol=lane_protocol,
            execution_environment_factory=execution_environment_factory,
            recorder_clock=recorder_clock,
            monotonic_clock=monotonic_clock,
            restored_runs=restored_runs,
            restored_source_seals=restored_source_seals,
        )
        parallel_phase = parallel.scheduler.snapshot().phase
        if parallel_phase is ExperimentSchedulerPhase.PAUSED:
            return _seal_paused_experiment(
                manifest=manifest,
                manifest_path=manifest_path,
                manifest_bytes=manifest_bytes,
                artifact_root=artifact_root,
                raw_runs=parallel.runs,
                scheduler=parallel.scheduler,
                closing_runs=parallel.closing_runs,
            )
        if parallel_phase is ExperimentSchedulerPhase.PAUSE_BLOCKED:
            return _seal_pause_blocked_experiment(
                manifest=manifest,
                manifest_path=manifest_path,
                manifest_bytes=manifest_bytes,
                artifact_root=artifact_root,
                raw_runs=parallel.runs,
                scheduler=parallel.scheduler,
                closing_runs=parallel.closing_runs,
            )
        return _complete_experiment(
            manifest=manifest,
            manifest_path=manifest_path,
            manifest_bytes=manifest_bytes,
            artifact_root=artifact_root,
            raw_runs=parallel.runs,
            lane_by_run_id=lane_by_run_id,
            raw_source_seals=dict(parallel.raw_source_seals),
            recorder_clock=recorder_clock,
        )

    scheduler = FormalExperimentScheduler(
        schedule=manifest.schedule,
        lane_protocol=lane_protocol,
    )
    _restore_scheduler_prefix(
        scheduler=scheduler,
        lane_by_run_id=lane_by_run_id,
        restored_runs=restored_runs,
    )
    raw_runs = list(restored_runs)
    restored_ids = {run.scheduled_run.run_id for run in restored_runs}
    remaining_schedule = tuple(
        run for run in manifest.schedule.runs if run.run_id not in restored_ids
    )
    scheduler_stop: FormalSchedulerStopEvidence | None = None
    for run_index, scheduled_run in enumerate(remaining_schedule):
        lane = lane_by_run_id[scheduled_run.run_id]
        claimed = scheduler.claim_next_run(lane.lane_id)
        if claimed != scheduled_run:
            raise FormalRunExecutionError(
                "resume scheduler did not claim the exact remaining lane member"
            )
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
            scheduler.seal_excluded_run(
                lane_id=lane.lane_id,
                run_id=scheduled_run.run_id,
            )
        except FormalRunReachedAbort as reached_abort:
            raise FormalExperimentReachedAbort(
                run=reached_abort.run,
                remaining_run_ids=tuple(
                    item.run_id for item in remaining_schedule[run_index + 1 :]
                ),
            ) from None
        except FormalRunIsolationUnproven as isolation_failure:
            run = isolation_failure.run
            raw_runs.append(run)
            raw_outcome = run.raw_execution.raw_benchmark_run_outcome
            if type(raw_outcome) is FailedAt:
                scheduler.seal_terminal_run(
                    lane_id=lane.lane_id,
                    run_id=scheduled_run.run_id,
                    outcome=raw_outcome,
                )
                scheduler.mark_completed_run_non_resumable(scheduled_run.run_id)
                return _seal_pause_blocked_experiment(
                    manifest=manifest,
                    manifest_path=manifest_path,
                    manifest_bytes=manifest_bytes,
                    artifact_root=artifact_root,
                    raw_runs=tuple(raw_runs),
                    scheduler=scheduler,
                )
            suffix = remaining_schedule[run_index + 1 :]
            contaminated_runs = tuple(
                _materialize_contaminated_run(
                    admission=admission,
                    scheduled_run_id=remaining.run_id,
                    contamination_source_run_id=scheduled_run.run_id,
                    artifact_root=artifact_root,
                    recorder_clock=recorder_clock,
                )
                for remaining in suffix
            )
            raw_runs.extend(contaminated_runs)
            scheduler_stop = FormalSchedulerStopEvidence(
                after_run_id=scheduled_run.run_id,
                contaminated_run_ids=tuple(run.run_id for run in suffix),
            )
            break
        raw_runs.append(run)
        if run.raw_execution is not None:
            scheduler.seal_terminal_run(
                lane_id=lane.lane_id,
                run_id=scheduled_run.run_id,
                outcome=run.raw_execution.raw_benchmark_run_outcome,
            )
            if scheduler.snapshot().phase is ExperimentSchedulerPhase.PAUSED:
                return _seal_paused_experiment(
                    manifest=manifest,
                    manifest_path=manifest_path,
                    manifest_bytes=manifest_bytes,
                    artifact_root=artifact_root,
                    raw_runs=tuple(raw_runs),
                    scheduler=scheduler,
                )

    return _complete_experiment(
        manifest=manifest,
        manifest_path=manifest_path,
        manifest_bytes=manifest_bytes,
        artifact_root=artifact_root,
        raw_runs=tuple(raw_runs),
        lane_by_run_id=lane_by_run_id,
        raw_source_seals=dict(restored_source_seals),
        scheduler_stop=scheduler_stop,
        recorder_clock=recorder_clock,
    )


def _require_resume_artifact_paths(
    *,
    artifact_root: Path,
    paused_status_path: Path,
    resume_authorization_request_path: Path,
) -> tuple[PurePosixPath, PurePosixPath]:
    root = Path(os.path.abspath(os.fspath(artifact_root)))
    status_path = Path(os.path.abspath(os.fspath(paused_status_path)))
    request_path = Path(os.path.abspath(os.fspath(resume_authorization_request_path)))
    status_parent = root / "formal-benchmark-execution" / "status"
    request_parent = root / "formal-benchmark-execution" / "resume-authorization-request"
    if (
        status_path.parent != status_parent
        or request_path.parent != request_parent
        or _PAUSE_EPOCH_FILE_NAME.fullmatch(status_path.name) is None
        or request_path.name != status_path.name
    ):
        raise ValueError("resume artifacts must be the matching canonical pause epoch")
    return (
        PurePosixPath(
            "formal-benchmark-execution",
            "status",
            status_path.name,
        ),
        PurePosixPath(
            "formal-benchmark-execution",
            "resume-authorization-request",
            request_path.name,
        ),
    )


def _read_stable_manifest_bytes(
    *,
    artifact_root: Path,
    manifest_path: Path,
) -> bytes:
    """Read the exact manifest through its pinned artifact-root directory entry."""

    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise ValueError("resume manifest verification requires safe open flags")
    root = artifact_root.resolve(strict=True)
    if manifest_path.parent.resolve(strict=True) != root or manifest_path.name != (
        "experiment-manifest.json"
    ):
        raise ValueError("resume manifest must use the canonical artifact-root path")
    root_descriptor: int | None = None
    descriptor: int | None = None
    try:
        root_descriptor = os.open(root, os.O_RDONLY | directory | no_follow)
        root_identity = os.fstat(root_descriptor)
        if (
            not stat.S_ISDIR(root_identity.st_mode)
            or root_identity.st_uid != os.geteuid()
            or stat.S_IMODE(root_identity.st_mode) & 0o022
        ):
            raise ValueError("formal benchmark execution artifact root must be owner-controlled")
        before = _StableFileIdentity.from_metadata(
            os.stat(
                manifest_path.name,
                dir_fd=root_descriptor,
                follow_symlinks=False,
            )
        )
        _validate_manifest_file_identity(before)
        descriptor = os.open(
            manifest_path.name,
            os.O_RDONLY | no_follow | getattr(os, "O_CLOEXEC", 0),
            dir_fd=root_descriptor,
        )
        if _StableFileIdentity.from_metadata(os.fstat(descriptor)) != before:
            raise ValueError("experiment manifest identity changed while opening")
        encoded = _read_exact_descriptor_bytes(descriptor, before.size)
        after_descriptor = _StableFileIdentity.from_metadata(os.fstat(descriptor))
        after_path = _StableFileIdentity.from_metadata(
            os.stat(
                manifest_path.name,
                dir_fd=root_descriptor,
                follow_symlinks=False,
            )
        )
        if after_descriptor != before or after_path != before:
            raise ValueError("experiment manifest identity changed during read")
        return encoded
    except ValueError:
        raise
    except OSError as error:
        raise ValueError(
            "experiment manifest could not be read as a stable canonical-root file"
        ) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if root_descriptor is not None:
            os.close(root_descriptor)


def _validate_manifest_file_identity(identity: _StableFileIdentity) -> None:
    if identity.file_type != stat.S_IFREG:
        raise ValueError("experiment manifest must be a regular file")
    if identity.owner != os.geteuid():
        raise ValueError("experiment manifest must be owned by the current user")
    if identity.link_count != 1:
        raise ValueError("experiment manifest must not have hard-link aliases")
    if identity.mode & 0o022:
        raise ValueError("experiment manifest must not be group- or other-writable")
    if not 0 < identity.size <= _MAX_EXPERIMENT_MANIFEST_BYTES:
        raise ValueError("experiment manifest bytes must be non-empty and bounded")


def _read_exact_descriptor_bytes(descriptor: int, expected_size: int) -> bytes:
    chunks: list[bytes] = []
    observed = 0
    while observed <= expected_size:
        chunk = os.read(descriptor, min(64 * 1024, expected_size + 1 - observed))
        if not chunk:
            encoded = b"".join(chunks)
            if len(encoded) != expected_size:
                raise ValueError("stable file byte count changed during read")
            return encoded
        chunks.append(chunk)
        observed += len(chunk)
    raise ValueError("stable file exceeded its inspected byte count")


def _validate_manifest_bound_resume(
    *,
    manifest: ExperimentManifest,
    status: ExperimentPaused,
    request: ResumeAuthorizationRequest,
) -> None:
    protocol = manifest.execution_lane_protocol
    if protocol is None:
        raise ValueError("resume requires a manifest-bound lane protocol")
    scheduled_by_id = {run.run_id: run for run in manifest.schedule.runs}
    lane_by_id = {lane.lane_id: lane for lane in protocol.lanes}
    lane_by_run_id = {run_id: lane for lane in protocol.lanes for run_id in lane.ordered_run_ids}
    completed_ids = set(status.completed_run_ids)
    if set(completed_ids) - set(scheduled_by_id):
        raise ValueError("completed run ids drift from the original manifest")
    expected_global_order = tuple(
        run.run_id for run in manifest.schedule.runs if run.run_id in completed_ids
    )
    if status.completed_run_ids != expected_global_order:
        raise ValueError("completed run ids drift from manifest order")
    for commitment in status.completed_run_records:
        scheduled = scheduled_by_id[commitment.run_id]
        lane = lane_by_run_id[commitment.run_id]
        if (
            commitment.lane_id != lane.lane_id
            or commitment.manifest_ordinal != scheduled.planned_ordinal
        ):
            raise ValueError("completed run identity drift from the original manifest")

    request_by_lane = {suffix.lane_id: suffix for suffix in request.remaining_by_lane}
    paused_by_lane = {item.lane_id: item for item in status.paused_runs}
    if set(request_by_lane) != set(lane_by_id):
        raise ValueError("remaining lane suffixes drift from the original manifest")
    for lane_id, lane in lane_by_id.items():
        completed_lane_ids = tuple(
            run_id for run_id in lane.ordered_run_ids if run_id in completed_ids
        )
        if lane.ordered_run_ids[: len(completed_lane_ids)] != completed_lane_ids:
            raise ValueError("completed run ids are not a lane-local manifest prefix")
        remaining = lane.ordered_run_ids[len(completed_lane_ids) :]
        suffix = request_by_lane[lane_id]
        paused = paused_by_lane.get(lane_id)
        if paused is None:
            expected_paused_id = None
            expected_not_started = remaining
        else:
            if (
                paused.run_id not in scheduled_by_id
                or paused.manifest_ordinal != scheduled_by_id[paused.run_id].planned_ordinal
                or not remaining
                or remaining[0] != paused.run_id
            ):
                raise ValueError("paused run identity drift from the lane manifest prefix")
            expected_paused_id = paused.run_id
            expected_not_started = remaining[1:]
        if (
            suffix.paused_run_id != expected_paused_id
            or suffix.not_started_run_ids != expected_not_started
        ):
            raise ValueError("remaining lane suffixes drift from the original manifest")

    represented = (
        completed_ids
        | {item.run_id for item in status.paused_runs}
        | {run_id for suffix in request.remaining_by_lane for run_id in suffix.not_started_run_ids}
    )
    if represented != set(scheduled_by_id):
        raise ValueError("resume run partition drifts from the original manifest")


def _recover_completed_resume_prefix(
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    status: ExperimentPaused,
) -> tuple[tuple[RawFormalRunExecution, ...], tuple[tuple[str, RunRecordSourceSeal], ...],]:
    root = artifact_root.resolve(strict=True)
    failed_by_id = {item.run_id: item.outcome for item in status.failed_at_runs}
    recovered_runs: list[RawFormalRunExecution] = []
    source_seals: list[tuple[str, RunRecordSourceSeal]] = []
    for commitment in status.completed_run_records:
        try:
            recovered = recover_raw_formal_run(
                admission=admission,
                artifact_root=root,
                run_id=commitment.run_id,
                expected_source_seal=commitment.source_seal,
                records_relative_path=Path(*commitment.records_relative_path.parts),
            )
        except (OSError, ValueError) as error:
            raise ValueError(f"completed run records drift for {commitment.run_id}") from error
        terminal = recovered.terminal
        expected_failure = failed_by_id.get(commitment.run_id)
        if (
            expected_failure is not None
            and (
                type(terminal) is not FailedAt
                or project_failed_at_evidence(terminal) != expected_failure
            )
        ):
            raise ValueError("FailedAt evidence drift from completed run records")
        if type(terminal) is RunAbort:
            _require_restored_run_abort_allows_resume(
                run=recovered.run,
                abort=terminal,
            )
        elif not run_records_prove_environment_isolation(recovered.run.recorder.envelopes):
            raise ValueError(
                f"completed run records do not prove environment isolation for "
                f"{commitment.run_id}"
            )
        recovered_runs.append(recovered.run)
        source_seals.append((commitment.run_id, commitment.source_seal))
    return tuple(recovered_runs), tuple(source_seals)


def _require_restored_run_abort_allows_resume(
    *,
    run: RawFormalRunExecution,
    abort: RunAbort,
) -> None:
    """Re-establish the live RunAbort continuation proof from durable records."""

    records = run.recorder.envelopes
    reached_positions = tuple(
        envelope.payload.task_position
        for envelope in records
        if type(envelope.payload) is PositionReached
    )
    if abort.reached_task_position is not None or reached_positions:
        raise ValueError(
            f"restored RunAbort cannot authorize continuation after PositionReached for "
            f"{run.scheduled_run.run_id}"
        )
    first_position = run.scenario.coding_tasks[0].position
    if (
        abort.phase is not RunPhase.WORKSPACE_PREPARE
        or abort.target_task_position != first_position
        or abort.partial_state
        not in {RunPartialState.NOT_STARTED, RunPartialState.WORKSPACE_PREPARED}
    ):
        raise ValueError(
            f"restored RunAbort is not a protocol-allowed unreached-position continuation "
            f"for {run.scheduled_run.run_id}"
        )
    cleanup = run.emergency_cleanup
    if (
        cleanup is None
        or not cleanup.resource_cleanup_safe
        or not cleanup.batch_continuation_safe
    ):
        raise ValueError(
            f"restored RunAbort lacks emergency cleanup continuation proof for "
            f"{run.scheduled_run.run_id}"
        )
    try:
        require_restorable_run_abort_prefix(records, abort)
    except RawRunRecordPrefixError as error:
        raise ValueError(
            f"restored RunAbort disposition and incident cannot authorize lane continuation "
            f"for {run.scheduled_run.run_id}"
        ) from error


def _verify_paused_resume_prefixes(
    *,
    artifact_root: Path,
    status: ExperimentPaused,
) -> None:
    root = artifact_root.resolve(strict=True)
    closing_by_id = {item.run_id: item for item in status.closing_runs}
    for paused in status.paused_runs:
        try:
            closing = closing_by_id.get(paused.run_id)
            if closing is None:
                raise ValueError("paused run is missing its closing records prefix")
            verified = verify_rooted_raw_run_record_prefix(
                root,
                Path(*paused.records_relative_path.parts),
                paused.records,
            )
            require_isolated_neutral_paused_record_graph(
                verified.envelopes,
                expected_run_id=paused.run_id,
                expected_seam=BenchmarkRunPauseSeam(paused.sealed_at_seam.value),
                expected_closing_prefix=closing.records_prefix,
            )
        except (OSError, ValueError) as error:
            raise ValueError(f"paused run records drift for {paused.run_id}") from error


def _restore_scheduler_prefix(
    *,
    scheduler: FormalExperimentScheduler,
    lane_by_run_id: dict[str, FormalExecutionLane],
    restored_runs: tuple[RawFormalRunExecution, ...],
) -> None:
    for run in restored_runs:
        run_id = run.scheduled_run.run_id
        lane_id = lane_by_run_id[run_id].lane_id
        terminal = raw_formal_run_terminal(run)
        if type(terminal) is RunAbort:
            scheduler.restore_excluded_run(lane_id=lane_id, run_id=run_id)
        else:
            scheduler.restore_terminal_run(
                lane_id=lane_id,
                run_id=run_id,
                outcome=terminal,
            )


def _resume_authorization_consumption_path(
    artifact_root: Path,
    request_sha256: str,
) -> Path:
    return (
        artifact_root
        / "formal-benchmark-execution"
        / "resume-authorization-consumed"
        / f"{request_sha256}.json"
    )


def _consume_resume_authorization(
    path: Path,
    *,
    artifact_root: Path,
    manifest_sha256: str,
    paused_status_sha256: str,
    resume_request_sha256: str,
) -> None:
    payload = json.dumps(
        {
            "authorization_consumed": True,
            "authorization_scope": "formal_benchmark_execution_resume",
            "original_manifest_sha256": manifest_sha256,
            "paused_status_sha256": paused_status_sha256,
            "resume_request_sha256": resume_request_sha256,
            "schema_version": (
                "agent-memory-lab.formal-benchmark-execution-" "resume-authorization-consumption/v1"
            ),
        },
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise ValueError("resume authorization consumption requires safe open flags")
    root = artifact_root.resolve(strict=True)
    expected_parent = root / "formal-benchmark-execution" / "resume-authorization-consumed"
    if path.parent.resolve(strict=False) != expected_parent or path.name != (
        f"{resume_request_sha256}.json"
    ):
        raise ValueError("resume authorization consumption path is not canonical")
    root_descriptor: int | None = None
    workflow_descriptor: int | None = None
    parent_descriptor: int | None = None
    descriptor: int | None = None
    try:
        root_descriptor = os.open(root, os.O_RDONLY | directory | no_follow)
        _validate_controlled_directory(
            os.fstat(root_descriptor),
            label="formal benchmark artifact root",
        )
        workflow_descriptor = os.open(
            "formal-benchmark-execution",
            os.O_RDONLY | directory | no_follow,
            dir_fd=root_descriptor,
        )
        _validate_controlled_directory(
            os.fstat(workflow_descriptor),
            label="formal benchmark execution directory",
        )
        try:
            os.mkdir(
                "resume-authorization-consumed",
                mode=0o700,
                dir_fd=workflow_descriptor,
            )
        except FileExistsError:
            pass
        parent_descriptor = os.open(
            "resume-authorization-consumed",
            os.O_RDONLY | directory | no_follow,
            dir_fd=workflow_descriptor,
        )
        parent_before = _StableDirectoryIdentity.from_metadata(os.fstat(parent_descriptor))
        _validate_private_consumption_directory(parent_before)
        parent_path_identity = _StableDirectoryIdentity.from_metadata(
            os.stat(
                "resume-authorization-consumed",
                dir_fd=workflow_descriptor,
                follow_symlinks=False,
            )
        )
        if parent_path_identity != parent_before:
            raise ValueError("resume authorization consumption directory identity is unstable")
        # A retry may observe a directory whose earlier creator failed before
        # fsyncing the workflow parent.  Persist that link before publishing the
        # one-shot marker inside it.
        os.fsync(workflow_descriptor)
        descriptor = os.open(
            path.name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | no_follow | getattr(os, "O_CLOEXEC", 0),
            0o600,
            dir_fd=parent_descriptor,
        )
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset:])
            if written <= 0:
                raise OSError("resume authorization consumption write made no progress")
            offset += written
        os.fsync(descriptor)
        os.lseek(descriptor, 0, os.SEEK_SET)
        if not hmac.compare_digest(
            _read_exact_descriptor_bytes(descriptor, len(payload)),
            payload,
        ):
            raise ValueError("resume authorization consumption bytes changed while sealing")
        identity = _StableFileIdentity.from_metadata(os.fstat(descriptor))
        path_identity = _StableFileIdentity.from_metadata(
            os.stat(path.name, dir_fd=parent_descriptor, follow_symlinks=False)
        )
        if identity != path_identity or (
            identity.file_type != stat.S_IFREG
            or identity.mode != 0o600
            or identity.owner != os.geteuid()
            or identity.link_count != 1
            or identity.size != len(payload)
        ):
            raise ValueError("resume authorization consumption identity is unsafe")
        os.fsync(parent_descriptor)
        parent_after = _StableDirectoryIdentity.from_metadata(os.fstat(parent_descriptor))
        parent_after_path = _StableDirectoryIdentity.from_metadata(
            os.stat(
                "resume-authorization-consumed",
                dir_fd=workflow_descriptor,
                follow_symlinks=False,
            )
        )
        permitted_parent_after = {
            parent_before,
            replace(
                parent_before,
                link_count=parent_before.link_count + 1,
            ),
        }
        if parent_after not in permitted_parent_after or parent_after_path != parent_after:
            raise ValueError(
                "resume authorization consumption directory identity changed while sealing"
            )
    except FileExistsError as error:
        raise ValueError("exact resume authorization was already consumed") from error
    except ValueError:
        raise
    except OSError as error:
        raise ValueError("resume authorization consumption could not be sealed") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent_descriptor is not None:
            os.close(parent_descriptor)
        if workflow_descriptor is not None:
            os.close(workflow_descriptor)
        if root_descriptor is not None:
            os.close(root_descriptor)


def _resume_authorization_is_consumed(
    path: Path,
    *,
    artifact_root: Path,
) -> bool:
    """Inspect a consumption marker without following any artifact-tree symlink."""

    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise ValueError("resume authorization consumption requires safe open flags")
    root = artifact_root.resolve(strict=True)
    expected_parent = root / "formal-benchmark-execution" / "resume-authorization-consumed"
    if path.parent.resolve(strict=False) != expected_parent:
        raise ValueError("resume authorization consumption path is not canonical")
    root_descriptor: int | None = None
    workflow_descriptor: int | None = None
    parent_descriptor: int | None = None
    try:
        root_descriptor = os.open(root, os.O_RDONLY | directory | no_follow)
        _validate_controlled_directory(
            os.fstat(root_descriptor),
            label="formal benchmark artifact root",
        )
        workflow_descriptor = os.open(
            "formal-benchmark-execution",
            os.O_RDONLY | directory | no_follow,
            dir_fd=root_descriptor,
        )
        _validate_controlled_directory(
            os.fstat(workflow_descriptor),
            label="formal benchmark execution directory",
        )
        try:
            parent_descriptor = os.open(
                "resume-authorization-consumed",
                os.O_RDONLY | directory | no_follow,
                dir_fd=workflow_descriptor,
            )
        except FileNotFoundError:
            return False
        parent_identity = _StableDirectoryIdentity.from_metadata(os.fstat(parent_descriptor))
        _validate_private_consumption_directory(parent_identity)
        parent_path_identity = _StableDirectoryIdentity.from_metadata(
            os.stat(
                "resume-authorization-consumed",
                dir_fd=workflow_descriptor,
                follow_symlinks=False,
            )
        )
        if parent_path_identity != parent_identity:
            raise ValueError("resume authorization consumption directory identity is unstable")
        try:
            os.stat(path.name, dir_fd=parent_descriptor, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return True
    except ValueError:
        raise
    except OSError as error:
        raise ValueError(
            "resume authorization consumption could not be inspected safely"
        ) from error
    finally:
        if parent_descriptor is not None:
            os.close(parent_descriptor)
        if workflow_descriptor is not None:
            os.close(workflow_descriptor)
        if root_descriptor is not None:
            os.close(root_descriptor)


def _validate_controlled_directory(metadata: os.stat_result, *, label: str) -> None:
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) & 0o022
        or metadata.st_nlink < 2
    ):
        raise ValueError(f"{label} must be an owner-controlled directory")


def _validate_private_consumption_directory(
    identity: _StableDirectoryIdentity,
) -> None:
    if (
        identity.file_type != stat.S_IFDIR
        or identity.owner != os.geteuid()
        or identity.mode != 0o700
        or identity.link_count < 2
    ):
        raise ValueError("resume authorization consumption directory must be private mode 0700")


def _is_sha256(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _complete_experiment(
    *,
    manifest: ExperimentManifest,
    manifest_path: Path,
    manifest_bytes: bytes,
    artifact_root: Path,
    raw_runs: tuple[RawFormalRunExecution, ...],
    lane_by_run_id: dict[str, FormalExecutionLane],
    recorder_clock: Callable[[], datetime] | None,
    raw_source_seals: dict[str, RunRecordSourceSeal] | None = None,
    scheduler_stop: FormalSchedulerStopEvidence | None = None,
) -> FormalExperimentExecutionResult:
    _require_manifest_bytes_unchanged(
        artifact_root=artifact_root,
        manifest_path=manifest_path,
        expected=manifest_bytes,
    )
    source_seals = raw_source_seals or {}
    completed: list[CompletedFormalRun] = []
    for raw_run in raw_runs:
        run_id = raw_run.scheduled_run.run_id
        source_seal = source_seals.get(run_id)
        if source_seal is None:
            completed.append(_reduce_run(manifest, raw_run))
            continue
        records_relative_path = Path("runs", run_id, "records", "records.jsonl")
        with reopen_rooted_raw_run_record_prefix(
            artifact_root,
            records_relative_path,
            source_seal,
            clock=recorder_clock,
        ) as finalizer:
            completed.append(
                _reduce_run(
                    manifest,
                    replace(raw_run, recorder=finalizer),
                )
            )
    completed_runs = tuple(completed)
    summaries = tuple(run.summary for run in completed_runs)
    score = score_experiment(manifest, summaries)
    completed_status = ExperimentExecutionCompleted(
        manifest_source=_artifact_source_bytes(manifest_bytes),
        completed_run_ids=tuple(run.scheduled_run.run_id for run in raw_runs),
        completed_run_records=tuple(
            RunRecordsCommitment(
                run_id=run.run.scheduled_run.run_id,
                lane_id=lane_by_run_id[run.run.scheduled_run.run_id].lane_id,
                manifest_ordinal=run.run.scheduled_run.planned_ordinal,
                source_seal=run.summary.record_source_seal,
                records_relative_path=PurePosixPath(
                    "runs",
                    run.run.scheduled_run.run_id,
                    "records",
                    "records.jsonl",
                ),
            )
            for run in completed_runs
        ),
    )
    completed_status_path = _ensure_formal_control_directory(
        artifact_root,
        "status",
    ) / "completed.json"
    write_experiment_execution_status(completed_status, completed_status_path)
    return FormalExperimentExecutionResult(
        manifest=manifest,
        runs=completed_runs,
        score=score,
        status=completed_status,
        status_path=completed_status_path,
        scheduler_stop=scheduler_stop,
    )


def _seal_paused_experiment(
    *,
    manifest: ExperimentManifest,
    manifest_path: Path,
    manifest_bytes: bytes,
    artifact_root: Path,
    raw_runs: tuple[RawFormalRunExecution, ...],
    scheduler: FormalExperimentScheduler,
    closing_runs: tuple[ClosingRunEvidence, ...] = (),
) -> FormalExperimentPausedExecutionResult:
    snapshot = scheduler.snapshot()
    if snapshot.phase is not ExperimentSchedulerPhase.PAUSED:
        raise FormalRunExecutionError("pause status requires every active lane to reach a seam")
    if snapshot.pause_trigger_run_id is None or snapshot.pause_trigger_outcome is None:
        raise FormalRunExecutionError("pause status is missing its FailedAt trigger")
    _require_manifest_bytes_unchanged(
        artifact_root=artifact_root,
        manifest_path=manifest_path,
        expected=manifest_bytes,
    )
    manifest_source = _artifact_source_bytes(manifest_bytes)
    run_by_id = {run.scheduled_run.run_id: run for run in raw_runs}
    lane_by_run_id = {
        run_id: lane
        for lane in manifest.execution_lane_protocol.lanes
        for run_id in lane.ordered_run_ids
    }
    scheduled_by_id = {run.run_id: run for run in manifest.schedule.runs}
    commitments = tuple(
        RunRecordsCommitment(
            run_id=run_id,
            lane_id=lane_by_run_id[run_id].lane_id,
            manifest_ordinal=scheduled_by_id[run_id].planned_ordinal,
            source_seal=build_run_record_source_seal(run_by_id[run_id].recorder.envelopes),
            records_relative_path=PurePosixPath(
                "runs",
                run_id,
                "records",
                "records.jsonl",
            ),
        )
        for run_id in snapshot.completed_run_ids
    )
    failures = tuple(
        FailedAtRunEvidence(
            run_id=run_id,
            lane_id=lane_by_run_id[run_id].lane_id,
            manifest_ordinal=scheduled_by_id[run_id].planned_ordinal,
            outcome=project_failed_at_evidence(outcome),
        )
        for run_id, outcome in snapshot.failed_at_runs
    )
    status = ExperimentPaused(
        manifest_source=manifest_source,
        trigger_run_id=snapshot.pause_trigger_run_id,
        trigger_outcome=project_failed_at_evidence(snapshot.pause_trigger_outcome),
        failed_at_runs=failures,
        completed_run_ids=snapshot.completed_run_ids,
        completed_run_records=commitments,
        closing_runs=closing_runs,
        paused_runs=snapshot.paused_runs,
        not_started_by_lane=tuple(
            LaneNotStartedSuffix(lane_id=lane_id, run_ids=run_ids)
            for lane_id, run_ids in sorted(snapshot.not_started_by_lane)
        ),
    )
    pause_epoch = _next_pause_epoch(artifact_root)
    status_bytes = encode_experiment_execution_status(status)
    status_path = artifact_root / "formal-benchmark-execution" / "status" / (
        f"epoch-{pause_epoch}.json"
    )
    resume_request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    resume_request_path = (
        artifact_root
        / "formal-benchmark-execution"
        / "resume-authorization-request"
        / f"epoch-{pause_epoch}.json"
    )
    resume_request_path = _ensure_formal_control_directory(
        artifact_root,
        "resume-authorization-request",
    ) / resume_request_path.name
    # The request is staged first and the status is the public commit marker.
    # A crash or exclusive-create conflict can therefore leave at most an
    # unreferenced request, never a resumable status without its exact request.
    write_resume_authorization_request(resume_request, resume_request_path)
    status_path = _ensure_formal_control_directory(
        artifact_root,
        "status",
    ) / status_path.name
    write_experiment_execution_status(status, status_path)
    return FormalExperimentPausedExecutionResult(
        manifest=manifest,
        runs=raw_runs,
        status=status,
        status_path=status_path,
        resume_authorization_request=resume_request,
        resume_authorization_request_path=resume_request_path,
    )


def _seal_pause_blocked_experiment(
    *,
    manifest: ExperimentManifest,
    manifest_path: Path,
    manifest_bytes: bytes,
    artifact_root: Path,
    raw_runs: tuple[RawFormalRunExecution, ...],
    scheduler: FormalExperimentScheduler,
    closing_runs: tuple[ClosingRunEvidence, ...] = (),
) -> FormalExperimentPauseBlockedExecutionResult:
    snapshot = scheduler.snapshot()
    if snapshot.phase is not ExperimentSchedulerPhase.PAUSE_BLOCKED:
        raise FormalRunExecutionError(
            "pause-blocked status requires every active lane to reach a sealed seam"
        )
    if snapshot.pause_trigger_run_id is None or snapshot.pause_trigger_outcome is None:
        raise FormalRunExecutionError("pause-blocked status is missing its FailedAt trigger")
    _require_manifest_bytes_unchanged(
        artifact_root=artifact_root,
        manifest_path=manifest_path,
        expected=manifest_bytes,
    )
    run_by_id = {run.scheduled_run.run_id: run for run in raw_runs}
    protocol = manifest.execution_lane_protocol
    if protocol is None:
        raise FormalRunExecutionError("pause-blocked status requires a lane protocol")
    lane_by_run_id = {run_id: lane for lane in protocol.lanes for run_id in lane.ordered_run_ids}
    scheduled_by_id = {run.run_id: run for run in manifest.schedule.runs}
    commitments = tuple(
        RunRecordsCommitment(
            run_id=run_id,
            lane_id=lane_by_run_id[run_id].lane_id,
            manifest_ordinal=scheduled_by_id[run_id].planned_ordinal,
            source_seal=build_run_record_source_seal(run_by_id[run_id].recorder.envelopes),
            records_relative_path=PurePosixPath(
                "runs",
                run_id,
                "records",
                "records.jsonl",
            ),
        )
        for run_id in snapshot.completed_run_ids
    )
    failures = tuple(
        FailedAtRunEvidence(
            run_id=run_id,
            lane_id=lane_by_run_id[run_id].lane_id,
            manifest_ordinal=scheduled_by_id[run_id].planned_ordinal,
            outcome=project_failed_at_evidence(outcome),
        )
        for run_id, outcome in snapshot.failed_at_runs
    )
    status = ExperimentPauseBlocked(
        manifest_source=_artifact_source_bytes(manifest_bytes),
        trigger_run_id=snapshot.pause_trigger_run_id,
        trigger_outcome=project_failed_at_evidence(snapshot.pause_trigger_outcome),
        failed_at_runs=failures,
        completed_run_ids=snapshot.completed_run_ids,
        completed_run_records=commitments,
        closing_runs=closing_runs,
        paused_runs=snapshot.paused_runs,
        blocked_runs=snapshot.blocked_runs,
        non_resumable_completed_run_ids=snapshot.non_resumable_completed_run_ids,
        not_started_by_lane=tuple(
            LaneNotStartedSuffix(lane_id=lane_id, run_ids=run_ids)
            for lane_id, run_ids in sorted(snapshot.not_started_by_lane)
        ),
        timed_out_runs=snapshot.timed_out_runs,
        worker_exited_unsealed_runs=snapshot.worker_exited_unsealed_runs,
    )
    pause_epoch = _next_pause_epoch(artifact_root)
    status_path = _ensure_formal_control_directory(
        artifact_root,
        "status",
    ) / f"epoch-{pause_epoch}.json"
    write_experiment_execution_status(status, status_path)
    return FormalExperimentPauseBlockedExecutionResult(
        manifest=manifest,
        runs=raw_runs,
        status=status,
        status_path=status_path,
    )


def _next_pause_epoch(artifact_root: Path) -> int:
    status_root = artifact_root / "formal-benchmark-execution" / "status"
    request_root = (
        artifact_root
        / "formal-benchmark-execution"
        / "resume-authorization-request"
    )
    epoch = 1
    while os.path.lexists(status_root / f"epoch-{epoch}.json") or os.path.lexists(
        request_root / f"epoch-{epoch}.json"
    ):
        epoch += 1
    return epoch


def _ensure_formal_control_directory(artifact_root: Path, leaf_name: str) -> Path:
    """Create one control-artifact directory through a pinned no-follow root."""

    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if leaf_name not in {"status", "resume-authorization-request"}:
        raise ValueError("formal control directory leaf is not allowlisted")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory is None:
        raise ValueError("formal control directory creation requires safe open flags")
    flags = os.O_RDONLY | directory | no_follow | getattr(os, "O_CLOEXEC", 0)
    root = Path(os.path.abspath(os.fspath(artifact_root)))
    opened: list[tuple[int, _StableDirectoryIdentity, str | None]] = []
    try:
        root_metadata = root.lstat()
        root_before = _StableDirectoryIdentity.from_metadata(root_metadata)
        _validate_controlled_directory(
            root_metadata,
            label="formal benchmark artifact root",
        )
        root_descriptor = os.open(root, flags)
        if _StableDirectoryIdentity.from_metadata(os.fstat(root_descriptor)) != root_before:
            os.close(root_descriptor)
            raise ValueError("formal benchmark artifact root identity changed while opening")
        opened.append((root_descriptor, root_before, None))
        for name in ("formal-benchmark-execution", leaf_name):
            parent_descriptor = opened[-1][0]
            created = False
            try:
                os.mkdir(name, mode=0o700, dir_fd=parent_descriptor)
            except FileExistsError:
                pass
            else:
                created = True
            if created:
                parent_identity = _StableDirectoryIdentity.from_metadata(
                    os.fstat(parent_descriptor)
                )
                parent_entry_name = opened[-1][2]
                opened[-1] = (
                    parent_descriptor,
                    parent_identity,
                    parent_entry_name,
                )
            before = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
            _validate_controlled_directory(
                before,
                label="formal benchmark control artifact ancestor",
            )
            identity = _StableDirectoryIdentity.from_metadata(before)
            descriptor = os.open(name, flags, dir_fd=parent_descriptor)
            try:
                if _StableDirectoryIdentity.from_metadata(os.fstat(descriptor)) != identity:
                    raise ValueError(
                        "formal benchmark control artifact ancestor identity changed"
                    )
                # Persist the parent->child link even when a retry or concurrent
                # creator won mkdir, before any deeper creation or publication.
                os.fsync(parent_descriptor)
            except BaseException:
                os.close(descriptor)
                raise
            opened.append((descriptor, identity, name))

        if _StableDirectoryIdentity.from_metadata(root.lstat()) != opened[0][1]:
            raise ValueError("formal benchmark artifact root binding changed")
        for index, (descriptor, identity, name) in enumerate(opened):
            if _StableDirectoryIdentity.from_metadata(os.fstat(descriptor)) != identity:
                raise ValueError("formal benchmark control artifact ancestor identity changed")
            if index == 0:
                continue
            assert name is not None
            path_identity = _StableDirectoryIdentity.from_metadata(
                os.stat(
                    name,
                    dir_fd=opened[index - 1][0],
                    follow_symlinks=False,
                )
            )
            if path_identity != identity:
                raise ValueError("formal benchmark control artifact ancestor binding changed")
        return root / "formal-benchmark-execution" / leaf_name
    except ValueError:
        raise
    except OSError as error:
        raise ValueError(
            "formal benchmark control artifact ancestor could not be created safely"
        ) from error
    finally:
        for descriptor, _, _ in reversed(opened):
            os.close(descriptor)


def _artifact_source_bytes(encoded: bytes) -> ArtifactSourceSeal:
    if type(encoded) is not bytes or not encoded:
        raise ValueError("artifact source must be non-empty exact bytes")
    return ArtifactSourceSeal(
        sha256=hashlib.sha256(encoded).hexdigest(),
        byte_count=len(encoded),
    )


def _require_manifest_bytes_unchanged(
    *,
    artifact_root: Path,
    manifest_path: Path,
    expected: bytes,
) -> None:
    if type(expected) is not bytes or not expected:
        raise TypeError("expected manifest source must be non-empty exact bytes")
    current = _read_stable_manifest_bytes(
        artifact_root=artifact_root,
        manifest_path=manifest_path,
    )
    if not hmac.compare_digest(current, expected):
        raise ValueError(
            "original manifest bytes drifted during formal benchmark execution; "
            "no status or score was generated"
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
