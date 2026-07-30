"""Provider-lane parallel raw execution above the BenchmarkRun lifecycle seam."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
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
    FormalRunPaused,
    FormalRunReachedAbort,
    RawFormalRunExecution,
    execute_run,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalExperimentAdmission,
)
from agent_memory_lab.experiment_orchestrator.formal_lane_process import (
    ForkedFormalLaneProcessPool,
    FormalLaneProcessHandle,
    _FormalLaneWorkerCreationUncertainError,
    _ReservedFormalLaneWorkerCreationNotAttemptedError,
)
from agent_memory_lab.experiment_orchestrator.formal_scheduler import (
    ExperimentSchedulerPhase,
    FormalExperimentScheduler,
)
from agent_memory_lab.experiment_orchestrator.pause_evidence import (
    NeutralPausedRecordGraphError,
    validate_neutral_paused_record_graph,
)
from agent_memory_lab.models.candidate_evidence import (
    CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS,
)
from agent_memory_lab.models.experiment import FormalExecutionLaneProtocol
from agent_memory_lab.models.experiment_execution import (
    ClosingRunEvidence,
    ExperimentPauseGate,
    InterruptedRecordsState,
    NonResumablePausedRunEvidence,
    PauseBlockReason,
    PauseDrainTimedOutRunEvidence,
    PausedRunEvidence,
    PauseLifecycleSeam,
    WorkerExitedUnsealedRunEvidence,
    WorkerStopDisposition,
)
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    BenchmarkRunOutcome,
    CodingTaskResult,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    NotReached,
    RunAbort,
)
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.resume import (
    VerifiedRawRunRecordPrefix,
    archive_rooted_run_tree,
    read_rooted_bounded_run_record_bytes,
    seal_rooted_raw_run_record_prefix,
    verify_rooted_raw_run_record_prefix,
)
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal

# Formal pause-drain protocol ceiling for one interrupted records.jsonl source.
# Candidate evidence is stored separately, so 64 MiB is deliberately generous while
# preventing a corrupt or adversarial prefix from causing unbounded hashing/decoding.
FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class ParallelRawExperimentExecution:
    runs: tuple[RawFormalRunExecution, ...]
    raw_source_seals: tuple[tuple[str, RunRecordSourceSeal], ...]
    scheduler: FormalExperimentScheduler
    closing_runs: tuple[ClosingRunEvidence, ...]


@dataclass(frozen=True)
class RecoveredRawFormalRun:
    run: RawFormalRunExecution
    source_seal: RunRecordSourceSeal
    terminal: BenchmarkRunOutcome | RunAbort | BenchmarkRunPauseEvidence


@dataclass(frozen=True)
class _ReadyLaneObservation:
    handle: FormalLaneProcessHandle
    worker_exit_code: int
    recovered: RecoveredRawFormalRun | None
    recovery_error: OSError | ValueError | FormalRunExecutionError | None


class _FormalRunChildWorker:
    def __init__(
        self,
        *,
        admission: FormalExperimentAdmission,
        artifact_root: Path,
        execution_environment_factory: FormalRunEnvironmentFactory,
        recorder_clock: Callable[[], datetime] | None,
        monotonic_clock: Callable[[], float],
    ) -> None:
        self._admission = admission
        self._artifact_root = artifact_root
        self._execution_environment_factory = execution_environment_factory
        self._recorder_clock = recorder_clock
        self._monotonic_clock = monotonic_clock

    def __call__(self, run_id: str, pause_signal: ExperimentPauseGate) -> None:
        try:
            run = execute_run(
                admission=self._admission,
                run_id=run_id,
                artifact_root=self._artifact_root,
                execution_environment_factory=self._execution_environment_factory,
                recorder_clock=self._recorder_clock,
                monotonic_clock=self._monotonic_clock,
                pause_signal=pause_signal,
            )
            if _run_has_failed_at(run):
                # Records are durable before execute_run returns. Publish the
                # experiment-wide stop gate before this child can exit so dispatch
                # cannot race ahead of parent-side record recovery.
                pause_signal.set()
        except FormalRunIsolationUnproven as failure:
            if _run_has_failed_at(failure.run):
                pause_signal.set()
            return
        except (
            FormalRunAborted,
            FormalRunPaused,
            FormalRunReachedAbort,
        ):
            # Durable records are the only semantic child-to-parent result channel.
            return


def execute_parallel_provider_lanes(
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    lane_protocol: FormalExecutionLaneProtocol,
    execution_environment_factory: FormalRunEnvironmentFactory,
    recorder_clock: Callable[[], datetime] | None,
    monotonic_clock: Callable[[], float],
    restored_runs: tuple[RawFormalRunExecution, ...] = (),
    restored_source_seals: tuple[tuple[str, RunRecordSourceSeal], ...] = (),
) -> ParallelRawExperimentExecution:
    """Execute two manifest lanes in isolated child processes until complete or paused."""

    if type(admission) is not FormalExperimentAdmission:
        raise TypeError("admission must be a FormalExperimentAdmission")
    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if type(lane_protocol) is not FormalExecutionLaneProtocol or len(lane_protocol.lanes) != 2:
        raise ValueError(
            "parallel formal benchmark execution requires exactly two manifest lanes"
        )
    scheduler = FormalExperimentScheduler(
        schedule=admission.planned_experiment.schedule,
        lane_protocol=lane_protocol,
    )
    restored_by_id = _restore_scheduler_history(
        scheduler=scheduler,
        admission=admission,
        lane_protocol=lane_protocol,
        restored_runs=restored_runs,
        restored_source_seals=restored_source_seals,
    )
    pause_drain_timeout = _pause_drain_timeout_seconds(admission)
    close_timeout = pause_drain_timeout
    pool = ForkedFormalLaneProcessPool(
        worker=_FormalRunChildWorker(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=execution_environment_factory,
            recorder_clock=recorder_clock,
            monotonic_clock=monotonic_clock,
        ),
        max_concurrent_runs=lane_protocol.max_concurrent_benchmark_runs,
        close_timeout_seconds=close_timeout,
    )
    active: dict[str, FormalLaneProcessHandle] = {}
    recovered_by_id: dict[str, RawFormalRunExecution] = dict(restored_by_id)
    source_seal_by_id: dict[str, RunRecordSourceSeal] = dict(restored_source_seals)
    closing_run_ids: set[str] = set()
    closing_evidence_by_id: dict[str, ClosingRunEvidence] = {}
    pending_paused_by_lane: dict[str, RecoveredRawFormalRun] = {}
    pause_dominant_non_resumable_run_ids: list[str] = []
    deferred_reaped_worker_exits: list[_ReadyLaneObservation] = []
    pending_unsealed_worker_exits: list[_ReadyLaneObservation] = []
    deferred_launch_error: Exception | None = None
    scheduled_by_id = {run.run_id: run for run in admission.planned_experiment.schedule.runs}
    pause_drain_deadline: float | None = None
    graceful_close = True
    try:
        deferred_launch_error = _launch_available_lanes(
            pool,
            scheduler,
            lane_protocol,
            active,
            deferred_reaped_worker_exits,
        )
        while active or deferred_reaped_worker_exits:
            if pool.pause_requested and pause_drain_deadline is None:
                pause_drain_deadline = time.monotonic() + pause_drain_timeout
            observations: list[_ReadyLaneObservation]
            if deferred_reaped_worker_exits:
                observations = [
                    _recover_reaped_lane_observation(
                        observation,
                        admission=admission,
                        artifact_root=artifact_root,
                    )
                    for observation in deferred_reaped_worker_exits
                ]
                deferred_reaped_worker_exits.clear()
            else:
                ordered_handles = tuple(
                    active[lane.lane_id]
                    for lane in lane_protocol.lanes
                    if lane.lane_id in active
                )
                wait_timeout = (
                    None
                    if pause_drain_deadline is None
                    else max(0.0, pause_drain_deadline - time.monotonic())
                )
                ready = pool.wait_until_ready(
                    ordered_handles,
                    timeout_seconds=wait_timeout,
                )
                if not ready:
                    now = time.monotonic()
                    if pool.pause_requested and (
                        pause_drain_deadline is None or now < pause_drain_deadline
                    ):
                        if pause_drain_deadline is None:
                            pause_drain_deadline = now + pause_drain_timeout
                        continue
                    graceful_close = False
                    _seal_pause_drain_timeout(
                        pool=pool,
                        active=active,
                        ordered_handles=ordered_handles,
                        admission=admission,
                        artifact_root=artifact_root,
                        scheduler=scheduler,
                        recovered_by_id=recovered_by_id,
                        source_seal_by_id=source_seal_by_id,
                        closing_run_ids=closing_run_ids,
                        closing_evidence_by_id=closing_evidence_by_id,
                        scheduled_by_id=scheduled_by_id,
                        deferred_launch_error=deferred_launch_error,
                    )
                    if scheduler.snapshot().phase in {
                        ExperimentSchedulerPhase.PAUSE_REQUESTED,
                        ExperimentSchedulerPhase.PAUSED,
                        ExperimentSchedulerPhase.PAUSE_BLOCKED,
                    }:
                        for run_id in pause_dominant_non_resumable_run_ids:
                            scheduler.mark_completed_run_non_resumable(run_id)
                        pause_dominant_non_resumable_run_ids.clear()
                        _seal_pending_unsealed_worker_exits(
                            pending=pending_unsealed_worker_exits,
                            artifact_root=artifact_root,
                            scheduler=scheduler,
                            scheduled_by_id=scheduled_by_id,
                        )
                    pause_drain_deadline = None
                    continue
                ready = tuple(
                    sorted(
                        ready,
                        key=lambda handle: scheduled_by_id[handle.run_id].planned_ordinal,
                    )
                )
                observations = []
                for handle in ready:
                    active.pop(handle.lane_id)
                    exit_code = pool.reap(handle)
                    observations.append(
                        _recover_reaped_lane_observation(
                            _ReadyLaneObservation(
                                handle=handle,
                                worker_exit_code=exit_code,
                                recovered=None,
                                recovery_error=None,
                            ),
                            admission=admission,
                            artifact_root=artifact_root,
                        )
                    )

            failed_observations = tuple(
                observation
                for observation in observations
                if observation.recovered is not None
                and type(observation.recovered.terminal) is FailedAt
            )
            pause_already_known = scheduler.snapshot().phase in {
                ExperimentSchedulerPhase.PAUSE_REQUESTED,
                ExperimentSchedulerPhase.PAUSED,
                ExperimentSchedulerPhase.PAUSE_BLOCKED,
            }
            invalid_observations = tuple(
                observation
                for observation in observations
                if observation.recovered is None or observation.worker_exit_code != 0
            )
            if invalid_observations and not (pause_already_known or failed_observations):
                if deferred_launch_error is None and not (pool.pause_requested and active):
                    _raise_ready_observation_error(invalid_observations[0])

            ordered_observations = (
                *failed_observations,
                *(
                    observation
                    for observation in observations
                    if observation not in failed_observations
                ),
            )
            for observation in ordered_observations:
                handle = observation.handle
                recovered = observation.recovered
                if recovered is None:
                    pending_unsealed_worker_exits.append(observation)
                    continue
                terminal = recovered.terminal
                if type(terminal) is BenchmarkRunPauseEvidence:
                    pending_paused_by_lane[handle.lane_id] = recovered
                    continue

                recovered_by_id[handle.run_id] = recovered.run
                source_seal_by_id[handle.run_id] = recovered.source_seal
                if type(terminal) is RunAbort:
                    scheduler.seal_excluded_run(
                        lane_id=handle.lane_id,
                        run_id=handle.run_id,
                    )
                    if not _abort_allows_lane_continuation(recovered.run):
                        if pool.pause_requested:
                            pause_dominant_non_resumable_run_ids.append(handle.run_id)
                        else:
                            raise FormalRunExecutionError(
                                "formal lane reached a RunAbort that prevents continuation"
                            )
                else:
                    scheduler.seal_terminal_run(
                        lane_id=handle.lane_id,
                        run_id=handle.run_id,
                        outcome=terminal,
                    )
                    isolation_proven = _isolation_proven(recovered.run)
                    if type(terminal) is FailedAt and not isolation_proven:
                        scheduler.mark_completed_run_non_resumable(handle.run_id)
                    elif type(terminal) is not FailedAt and not isolation_proven:
                        if pool.pause_requested:
                            pause_dominant_non_resumable_run_ids.append(handle.run_id)
                        else:
                            raise FormalRunExecutionError(
                                "formal lane environment isolation was not proven"
                            )

                if observation.worker_exit_code != 0:
                    pause_dominant_non_resumable_run_ids.append(handle.run_id)

                if handle.run_id in closing_run_ids:
                    closing_evidence_by_id[handle.run_id] = ClosingRunEvidence(
                        run_id=handle.run_id,
                        lane_id=handle.lane_id,
                        manifest_ordinal=scheduled_by_id[handle.run_id].planned_ordinal,
                        requested_seam=PauseLifecycleSeam.BENCHMARK_RUN_TERMINAL,
                        records_prefix=recovered.source_seal,
                    )

                if type(terminal) is FailedAt:
                    for peer in tuple(active.values()):
                        if peer.process.is_alive():
                            closing_run_ids.add(peer.run_id)
                            pool.request_pause(peer)
                    if pause_drain_deadline is None:
                        pause_drain_deadline = time.monotonic() + pause_drain_timeout

            if scheduler.snapshot().phase in {
                ExperimentSchedulerPhase.PAUSE_REQUESTED,
                ExperimentSchedulerPhase.PAUSED,
                ExperimentSchedulerPhase.PAUSE_BLOCKED,
            }:
                for run_id in pause_dominant_non_resumable_run_ids:
                    scheduler.mark_completed_run_non_resumable(run_id)
                pause_dominant_non_resumable_run_ids.clear()
                _seal_pending_unsealed_worker_exits(
                    pending=pending_unsealed_worker_exits,
                    artifact_root=artifact_root,
                    scheduler=scheduler,
                    scheduled_by_id=scheduled_by_id,
                )

            if scheduler.snapshot().phase is ExperimentSchedulerPhase.PAUSE_REQUESTED:
                for lane in lane_protocol.lanes:
                    recovered_pause = pending_paused_by_lane.pop(lane.lane_id, None)
                    if recovered_pause is None:
                        continue
                    closing_evidence_by_id[
                        recovered_pause.run.scheduled_run.run_id
                    ] = _seal_recovered_paused_run(
                        artifact_root=artifact_root,
                        scheduler=scheduler,
                        recovered=recovered_pause,
                        lane_id=lane.lane_id,
                    )

            if scheduler.snapshot().phase is ExperimentSchedulerPhase.RUNNING:
                if pending_unsealed_worker_exits:
                    if active and pool.pause_requested:
                        continue
                    if deferred_launch_error is not None:
                        raise deferred_launch_error
                    _raise_ready_observation_error(pending_unsealed_worker_exits[0])
                if deferred_launch_error is not None:
                    if active:
                        continue
                    raise deferred_launch_error
                deferred_launch_error = _launch_available_lanes(
                    pool,
                    scheduler,
                    lane_protocol,
                    active,
                    deferred_reaped_worker_exits,
                )

        snapshot = scheduler.snapshot()
        if (
            deferred_launch_error is not None
            and snapshot.phase is ExperimentSchedulerPhase.RUNNING
        ):
            raise deferred_launch_error
        if pending_paused_by_lane:
            raise FormalRunExecutionError(
                "neutral peer pause evidence was recovered without a FailedAt trigger"
            )
        if pending_unsealed_worker_exits:
            _raise_ready_observation_error(pending_unsealed_worker_exits[0])
        if snapshot.phase not in {
            ExperimentSchedulerPhase.PAUSED,
            ExperimentSchedulerPhase.PAUSE_BLOCKED,
            ExperimentSchedulerPhase.COMPLETED,
        }:
            raise FormalRunExecutionError("formal lane scheduler stopped in a non-terminal phase")
        ordered_runs = tuple(
            recovered_by_id[run.run_id]
            for run in admission.planned_experiment.schedule.runs
            if run.run_id in recovered_by_id
        )
        ordered_seals = tuple(
            (run.scheduled_run.run_id, source_seal_by_id[run.scheduled_run.run_id])
            for run in ordered_runs
        )
        ordered_closing = tuple(
            closing_evidence_by_id[run.run_id]
            for run in admission.planned_experiment.schedule.runs
            if run.run_id in closing_evidence_by_id
        )
        return ParallelRawExperimentExecution(
            runs=ordered_runs,
            raw_source_seals=ordered_seals,
            scheduler=scheduler,
            closing_runs=ordered_closing,
        )
    finally:
        pool.close(graceful=graceful_close)


def _seal_pending_unsealed_worker_exits(
    *,
    pending: list[_ReadyLaneObservation],
    artifact_root: Path,
    scheduler: FormalExperimentScheduler,
    scheduled_by_id,
) -> None:
    """Archive reaped, unresolved peers only after a recoverable FailedAt wins."""

    while pending:
        observation = pending.pop(0)
        handle = observation.handle
        evidence = _archive_worker_exited_unsealed_run(
            artifact_root=artifact_root,
            run_id=handle.run_id,
            lane_id=handle.lane_id,
            manifest_ordinal=scheduled_by_id[handle.run_id].planned_ordinal,
            worker_exit_code=observation.worker_exit_code,
        )
        scheduler.seal_worker_exited_unsealed_run(evidence)


def _raise_ready_observation_error(observation: _ReadyLaneObservation) -> None:
    if observation.worker_exit_code != 0:
        raise FormalRunExecutionError(
            "formal lane worker exited without sealed evidence: "
            f"{observation.handle.run_id}"
        )
    if observation.recovery_error is None:
        raise FormalRunExecutionError(
            "formal lane worker records could not be resolved: "
            f"{observation.handle.run_id}"
        )
    raise observation.recovery_error


def _seal_pause_drain_timeout(
    *,
    pool: ForkedFormalLaneProcessPool,
    active: dict[str, FormalLaneProcessHandle],
    ordered_handles: tuple[FormalLaneProcessHandle, ...],
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    scheduler: FormalExperimentScheduler,
    recovered_by_id: dict[str, RawFormalRunExecution],
    source_seal_by_id: dict[str, RunRecordSourceSeal],
    closing_run_ids: set[str],
    closing_evidence_by_id: dict[str, ClosingRunEvidence],
    scheduled_by_id,
    deferred_launch_error: Exception | None,
) -> None:
    """Force-stop every remaining writer, then seal a scoreless blocked partition."""

    stopped: list[tuple[FormalLaneProcessHandle, WorkerStopDisposition]] = []
    for handle in ordered_handles:
        disposition = pool.force_stop_and_reap(handle)
        active.pop(handle.lane_id)
        stopped.append((handle, disposition))

    recovered: list[tuple[FormalLaneProcessHandle, RecoveredRawFormalRun]] = []
    timed_out: list[tuple[FormalLaneProcessHandle, WorkerStopDisposition]] = []
    for handle, disposition in stopped:
        try:
            recovered_run = recover_raw_formal_run(
                admission=admission,
                artifact_root=artifact_root,
                run_id=handle.run_id,
                uncommitted_records_max_byte_count=FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES,
            )
        except (OSError, ValueError, FormalRunExecutionError):
            timed_out.append((handle, disposition))
        else:
            recovered.append((handle, recovered_run))

    failed_ids = {
        handle.run_id
        for handle, recovered_run in recovered
        if type(recovered_run.terminal) is FailedAt
    }
    closing_run_ids.update(
        handle.run_id for handle, _ in stopped if handle.run_id not in failed_ids
    )

    non_resumable_completed: list[str] = []
    recovered_pauses: list[tuple[FormalLaneProcessHandle, RecoveredRawFormalRun]] = []
    for handle, recovered_run in recovered:
        terminal = recovered_run.terminal
        if type(terminal) is BenchmarkRunPauseEvidence:
            recovered_pauses.append((handle, recovered_run))
            continue
        recovered_by_id[handle.run_id] = recovered_run.run
        source_seal_by_id[handle.run_id] = recovered_run.source_seal
        if type(terminal) is RunAbort:
            scheduler.seal_excluded_run(
                lane_id=handle.lane_id,
                run_id=handle.run_id,
            )
            if not _abort_allows_lane_continuation(recovered_run.run):
                non_resumable_completed.append(handle.run_id)
        else:
            scheduler.seal_terminal_run(
                lane_id=handle.lane_id,
                run_id=handle.run_id,
                outcome=terminal,
            )
            if not _isolation_proven(recovered_run.run):
                non_resumable_completed.append(handle.run_id)
        if handle.run_id in closing_run_ids:
            closing_evidence_by_id[handle.run_id] = ClosingRunEvidence(
                run_id=handle.run_id,
                lane_id=handle.lane_id,
                manifest_ordinal=scheduled_by_id[handle.run_id].planned_ordinal,
                requested_seam=PauseLifecycleSeam.BENCHMARK_RUN_TERMINAL,
                records_prefix=recovered_run.source_seal,
            )

    if scheduler.snapshot().phase is ExperimentSchedulerPhase.RUNNING:
        if deferred_launch_error is not None:
            raise deferred_launch_error
        raise FormalRunExecutionError(
            "pause drain expired without one recoverable FailedAt trigger"
        )
    for run_id in non_resumable_completed:
        scheduler.mark_completed_run_non_resumable(run_id)
    for handle, recovered_run in recovered_pauses:
        closing_evidence_by_id[handle.run_id] = _seal_recovered_paused_run(
            artifact_root=artifact_root,
            scheduler=scheduler,
            recovered=recovered_run,
            lane_id=handle.lane_id,
        )
    for handle, disposition in timed_out:
        evidence = _archive_pause_drain_timed_out_run(
            artifact_root=artifact_root,
            run_id=handle.run_id,
            lane_id=handle.lane_id,
            manifest_ordinal=scheduled_by_id[handle.run_id].planned_ordinal,
            worker_stop_disposition=disposition,
        )
        scheduler.seal_pause_drain_timed_out_run(evidence)


def _seal_recovered_paused_run(
    *,
    artifact_root: Path,
    scheduler: FormalExperimentScheduler,
    recovered: RecoveredRawFormalRun,
    lane_id: str,
) -> ClosingRunEvidence:
    terminal = recovered.terminal
    if type(terminal) is not BenchmarkRunPauseEvidence:
        raise TypeError("recovered pause must contain BenchmarkRunPauseEvidence")
    closing = _closing_evidence(recovered, lane_id=lane_id)
    try:
        validated = validate_neutral_paused_record_graph(
            recovered.run.recorder.envelopes,
            expected_run_id=recovered.run.scheduled_run.run_id,
            expected_seam=terminal.seam,
            expected_closing_prefix=closing.records_prefix,
        )
    except NeutralPausedRecordGraphError as error:
        raise FormalRunExecutionError(
            "peer lane pause records are not one neutral lifecycle graph"
        ) from error
    if validated.source_seal != recovered.source_seal:
        raise FormalRunExecutionError("peer lane pause source commitment drifted")
    if validated.isolation_proven:
        paused = _archive_paused_run(
            artifact_root=artifact_root,
            recovered=recovered,
            lane_id=lane_id,
        )
        scheduler.seal_paused_run(paused)
    else:
        blocked = _archive_non_resumable_paused_run(
            artifact_root=artifact_root,
            recovered=recovered,
            lane_id=lane_id,
        )
        scheduler.seal_non_resumable_paused_run(blocked)
    return closing


def _recover_reaped_lane_observation(
    observation: _ReadyLaneObservation,
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
) -> _ReadyLaneObservation:
    """Recover durable semantics before classifying any reaped worker as unsealed."""

    if observation.recovered is not None or observation.recovery_error is not None:
        raise ValueError("reaped lane observation recovery was already attempted")
    try:
        recovered = recover_raw_formal_run(
            admission=admission,
            artifact_root=artifact_root,
            run_id=observation.handle.run_id,
            uncommitted_records_max_byte_count=(
                FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES
            ),
        )
    except (OSError, ValueError, FormalRunExecutionError) as error:
        recovered = None
        recovery_error = error
    else:
        recovery_error = None
    return _ReadyLaneObservation(
        handle=observation.handle,
        worker_exit_code=observation.worker_exit_code,
        recovered=recovered,
        recovery_error=recovery_error,
    )


def _launch_available_lanes(
    pool: ForkedFormalLaneProcessPool,
    scheduler: FormalExperimentScheduler,
    lane_protocol: FormalExecutionLaneProtocol,
    active: dict[str, FormalLaneProcessHandle],
    deferred_reaped_worker_exits: list[_ReadyLaneObservation],
) -> Exception | None:
    for lane in lane_protocol.lanes:
        if lane.lane_id in active:
            continue
        scheduled = scheduler.claim_next_run(lane.lane_id)
        if scheduled is None:
            continue
        try:
            handle = pool.start(
                lane_id=lane.lane_id,
                run_id=scheduled.run_id,
            )
        except BaseException as error:
            if not isinstance(error, Exception):
                raise
            if type(error) is _FormalLaneWorkerCreationUncertainError:
                original_error = error.original_error
                worker_exit_code = error.worker_exit_code
                if worker_exit_code is None:
                    worker_exit_code = pool.retry_uncertain_start_cleanup(error.handle)
                deferred_reaped_worker_exits.append(
                    _ReadyLaneObservation(
                        handle=error.handle,
                        worker_exit_code=worker_exit_code,
                        recovered=None,
                        recovery_error=None,
                    )
                )
                return original_error
            if type(error) is not _ReservedFormalLaneWorkerCreationNotAttemptedError:
                # Once BaseProcess.start has been invoked, worker creation may
                # have begun. Keep the scheduler claim authoritative and never
                # classify or mask that run as NotStarted.
                raise
            scheduler.release_unstarted_run(
                lane_id=lane.lane_id,
                run_id=scheduled.run_id,
            )
            original_error = error.original_error
            if active and pool.pause_requested:
                return original_error
            raise original_error
        if handle is None:
            scheduler.release_unstarted_run(
                lane_id=lane.lane_id,
                run_id=scheduled.run_id,
            )
            continue
        active[lane.lane_id] = handle
    return None


def _run_has_failed_at(run: RawFormalRunExecution) -> bool:
    return (
        run.raw_execution is not None
        and type(run.raw_execution.raw_benchmark_run_outcome) is FailedAt
    )


def _pause_drain_timeout_seconds(admission: FormalExperimentAdmission) -> int:
    """Bound one active lane's cooperative stop and evidence finalization."""

    policies = admission.planned_experiment.resolved_policies
    phase = policies.phase_deadline_policy
    attempt = policies.attempt_policy
    return (
        phase.memory_setup_timeout_seconds
        + 2 * phase.evaluation_phase_timeout_seconds
        + attempt.agent_phase_timeout_seconds
        + phase.agent_phase_close_timeout_seconds
        + CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS
        + phase.finalization_timeout_seconds
        + phase.memory_cleanup_timeout_seconds
        + phase.environment_close_timeout_seconds
    )


def _restore_scheduler_history(
    *,
    scheduler: FormalExperimentScheduler,
    admission: FormalExperimentAdmission,
    lane_protocol: FormalExecutionLaneProtocol,
    restored_runs: tuple[RawFormalRunExecution, ...],
    restored_source_seals: tuple[tuple[str, RunRecordSourceSeal], ...],
) -> dict[str, RawFormalRunExecution]:
    if type(restored_runs) is not tuple or any(
        type(run) is not RawFormalRunExecution for run in restored_runs
    ):
        raise TypeError("restored_runs must contain RawFormalRunExecution values")
    if type(restored_source_seals) is not tuple or any(
        type(item) is not tuple
        or len(item) != 2
        or type(item[0]) is not str
        or type(item[1]) is not RunRecordSourceSeal
        for item in restored_source_seals
    ):
        raise TypeError("restored_source_seals must contain exact run seal pairs")
    restored_by_id = {run.scheduled_run.run_id: run for run in restored_runs}
    seals_by_id = dict(restored_source_seals)
    if (
        len(restored_by_id) != len(restored_runs)
        or len(seals_by_id) != len(restored_source_seals)
        or set(restored_by_id) != set(seals_by_id)
    ):
        raise ValueError("restored run ids and source seals must exactly match")
    scheduled_by_id = {run.run_id: run for run in admission.planned_experiment.schedule.runs}
    if not set(restored_by_id) <= set(scheduled_by_id):
        raise ValueError("restored run is not present in the admitted schedule")
    lane_by_run_id = {
        run_id: lane for lane in lane_protocol.lanes for run_id in lane.ordered_run_ids
    }
    for scheduled in admission.planned_experiment.schedule.runs:
        restored = restored_by_id.get(scheduled.run_id)
        if restored is None:
            continue
        if restored.scheduled_run != scheduled:
            raise ValueError("restored run identity drifted from the admitted schedule")
        if (
            build_run_record_source_seal(restored.recorder.envelopes)
            != seals_by_id[scheduled.run_id]
        ):
            raise ValueError("restored run records drifted from their source seal")
        terminal = raw_formal_run_terminal(restored)
        lane_id = lane_by_run_id[scheduled.run_id].lane_id
        if type(terminal) is RunAbort:
            scheduler.restore_excluded_run(lane_id=lane_id, run_id=scheduled.run_id)
        else:
            scheduler.restore_terminal_run(
                lane_id=lane_id,
                run_id=scheduled.run_id,
                outcome=terminal,
            )
    return restored_by_id


def raw_formal_run_terminal(
    run: RawFormalRunExecution,
) -> BenchmarkRunOutcome | RunAbort:
    terminals = tuple(
        envelope.payload
        for envelope in run.recorder.envelopes
        if type(envelope.payload)
        in {CompletedBenchmarkRun, FailedAt, FailedBetweenPositions, RunAbort}
    )
    if len(terminals) != 1:
        raise FormalRunExecutionError("restored formal run must contain exactly one raw terminal")
    return terminals[0]


def recover_raw_formal_run(
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    run_id: str,
    expected_source_seal: RunRecordSourceSeal | None = None,
    records_relative_path: Path | None = None,
    uncommitted_records_max_byte_count: int | None = None,
) -> RecoveredRawFormalRun:
    validate_stable_identifier("run_id", run_id)
    scheduled = next(
        run for run in admission.planned_experiment.schedule.runs if run.run_id == run_id
    )
    scenario = next(
        scenario
        for scenario in admission.planned_experiment.expanded_suite.repository_scenarios
        if scenario.scenario_id == scheduled.scenario_id
    )
    runtime = next(
        runtime
        for runtime in admission.agents
        if runtime.coding_agent_id == scheduled.coding_agent_id
    )
    variant = next(
        variant
        for variant in admission.planned_experiment.plan.variants
        if variant.variant_id == scheduled.variant_id
    )
    run_root = artifact_root / "runs" / run_id
    default_records_relative_path = Path("runs", run_id, "records", "records.jsonl")
    if expected_source_seal is None:
        if records_relative_path is not None:
            raise ValueError("records_relative_path requires an expected source seal")
        verified = seal_rooted_raw_run_record_prefix(
            artifact_root,
            default_records_relative_path,
            max_byte_count=uncommitted_records_max_byte_count,
        )
    else:
        if uncommitted_records_max_byte_count is not None:
            raise ValueError(
                "uncommitted_records_max_byte_count cannot constrain a committed source"
            )
        verified = verify_rooted_raw_run_record_prefix(
            artifact_root,
            records_relative_path or default_records_relative_path,
            expected_source_seal,
        )
    terminal_payloads = tuple(
        envelope.payload
        for envelope in verified.envelopes
        if type(envelope.payload)
        in {
            CompletedBenchmarkRun,
            FailedAt,
            FailedBetweenPositions,
            RunAbort,
            BenchmarkRunPauseEvidence,
        }
    )
    if len(terminal_payloads) != 1:
        raise FormalRunExecutionError(
            "formal lane child did not seal exactly one raw terminal or pause source"
        )
    terminal = terminal_payloads[0]
    raw_execution = (
        None
        if type(terminal) in {RunAbort, BenchmarkRunPauseEvidence}
        else _raw_execution_from_records(verified, scenario)
    )
    emergency = tuple(
        envelope.payload
        for envelope in verified.envelopes
        if type(envelope.payload) is EmergencyEnvironmentCleanupEvidence
    )
    if len(emergency) > 1:
        raise FormalRunExecutionError("formal run has ambiguous emergency cleanup evidence")
    pause_evidence = terminal if type(terminal) is BenchmarkRunPauseEvidence else None
    return RecoveredRawFormalRun(
        run=RawFormalRunExecution(
            scheduled_run=scheduled,
            scenario=scenario,
            runtime=runtime,
            mechanism_id=variant.mechanism_id,
            run_root=run_root,
            recorder=verified,  # type: ignore[arg-type]
            raw_execution=raw_execution,
            emergency_cleanup=emergency[0] if emergency else None,
            pause_evidence=pause_evidence,
        ),
        source_seal=verified.source_seal,
        terminal=terminal,
    )


def _raw_execution_from_records(
    verified: VerifiedRawRunRecordPrefix,
    scenario,
) -> RawDiagnosticRunResult:
    recorded_results = {
        envelope.payload.task_position: envelope.payload
        for envelope in verified.envelopes
        if type(envelope.payload) is CodingTaskResult
    }
    raw_results = tuple(
        recorded_results.get(task.position, CodingTaskResult(task.position, None, NotReached()))
        for task in scenario.coding_tasks
    )
    outcomes = tuple(
        envelope.payload
        for envelope in verified.envelopes
        if type(envelope.payload) in {CompletedBenchmarkRun, FailedAt, FailedBetweenPositions}
    )
    ledgers = tuple(
        envelope.payload
        for envelope in verified.envelopes
        if type(envelope.payload) is ScenarioRegressionLedger
    )
    if len(outcomes) != 1 or len(ledgers) != 1:
        raise FormalRunExecutionError("raw run records are missing outcome or regression ledger")
    return RawDiagnosticRunResult(
        materialized_tasks=(),
        raw_coding_task_results=raw_results,
        raw_benchmark_run_outcome=outcomes[0],
        scenario_regression_ledger=ledgers[0],
    )


def _archive_paused_run(
    *,
    artifact_root: Path,
    recovered: RecoveredRawFormalRun,
    lane_id: str,
) -> PausedRunEvidence:
    run_id = recovered.run.scheduled_run.run_id
    archived_root = archive_rooted_run_tree(
        artifact_root,
        run_id=run_id,
        archive_namespace="paused-runs",
    )
    relative_records = PurePosixPath(
        *archived_root.parts,
        "records",
        "records.jsonl",
    )
    verify_rooted_raw_run_record_prefix(
        artifact_root,
        Path(*relative_records.parts),
        recovered.source_seal,
    )
    pause = recovered.terminal
    assert type(pause) is BenchmarkRunPauseEvidence
    return PausedRunEvidence(
        run_id=run_id,
        lane_id=lane_id,
        manifest_ordinal=recovered.run.scheduled_run.planned_ordinal,
        sealed_at_seam=PauseLifecycleSeam(pause.seam.value),
        records=recovered.source_seal,
        records_relative_path=relative_records,
    )


def _archive_non_resumable_paused_run(
    *,
    artifact_root: Path,
    recovered: RecoveredRawFormalRun,
    lane_id: str,
) -> NonResumablePausedRunEvidence:
    run_id = recovered.run.scheduled_run.run_id
    archived_root = archive_rooted_run_tree(
        artifact_root,
        run_id=run_id,
        archive_namespace="blocked-runs",
    )
    relative_records = PurePosixPath(
        *archived_root.parts,
        "records",
        "records.jsonl",
    )
    verify_rooted_raw_run_record_prefix(
        artifact_root,
        Path(*relative_records.parts),
        recovered.source_seal,
    )
    pause = recovered.terminal
    assert type(pause) is BenchmarkRunPauseEvidence
    return NonResumablePausedRunEvidence(
        run_id=run_id,
        lane_id=lane_id,
        manifest_ordinal=recovered.run.scheduled_run.planned_ordinal,
        sealed_at_seam=PauseLifecycleSeam(pause.seam.value),
        records=recovered.source_seal,
        records_relative_path=relative_records,
        reason=PauseBlockReason.PEER_PAUSE_ISOLATION_UNPROVEN,
    )


def _archive_pause_drain_timed_out_run(
    *,
    artifact_root: Path,
    run_id: str,
    lane_id: str,
    manifest_ordinal: int,
    worker_stop_disposition: WorkerStopDisposition,
) -> PauseDrainTimedOutRunEvidence:
    """Archive an unsealed force-stopped prefix without inventing a pause seam."""

    archived_root = archive_rooted_run_tree(
        artifact_root,
        run_id=run_id,
        archive_namespace="blocked-runs",
        allow_missing_source=True,
    )
    relative_records = PurePosixPath(
        *archived_root.parts,
        "records",
        "records.jsonl",
    )
    (
        records_state,
        records_sha256,
        records_byte_count,
        canonical_record_count,
    ) = _observe_interrupted_records(artifact_root, relative_records)
    return PauseDrainTimedOutRunEvidence(
        run_id=run_id,
        lane_id=lane_id,
        manifest_ordinal=manifest_ordinal,
        records_state=records_state,
        records_relative_path=relative_records,
        records_sha256=records_sha256,
        records_byte_count=records_byte_count,
        canonical_record_count=canonical_record_count,
        worker_stop_disposition=worker_stop_disposition,
    )


def _archive_worker_exited_unsealed_run(
    *,
    artifact_root: Path,
    run_id: str,
    lane_id: str,
    manifest_ordinal: int,
    worker_exit_code: int,
) -> WorkerExitedUnsealedRunEvidence:
    """Archive bounded partial bytes after a worker exit lacks an accepted terminal."""

    archived_root = archive_rooted_run_tree(
        artifact_root,
        run_id=run_id,
        archive_namespace="blocked-runs",
        allow_missing_source=True,
    )
    relative_records = PurePosixPath(
        *archived_root.parts,
        "records",
        "records.jsonl",
    )
    (
        records_state,
        records_sha256,
        records_byte_count,
        canonical_record_count,
    ) = _observe_interrupted_records(artifact_root, relative_records)
    return WorkerExitedUnsealedRunEvidence(
        run_id=run_id,
        lane_id=lane_id,
        manifest_ordinal=manifest_ordinal,
        records_state=records_state,
        records_relative_path=relative_records,
        records_sha256=records_sha256,
        records_byte_count=records_byte_count,
        canonical_record_count=canonical_record_count,
        worker_exit_code=worker_exit_code,
    )


def _observe_interrupted_records(
    artifact_root: Path,
    relative_path: PurePosixPath,
) -> tuple[InterruptedRecordsState, str | None, int | None, int | None]:
    """Seal stable bytes after every writer is reaped; never rewrite a torn prefix.

    Sources above ``FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES`` are classified as
    unsafe before opening, hashing, or canonical decoding them.
    """

    try:
        encoded = read_rooted_bounded_run_record_bytes(
            artifact_root,
            Path(*relative_path.parts),
            max_byte_count=FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES,
        )
    except (OSError, ValueError):
        return InterruptedRecordsState.UNSAFE_OR_UNSTABLE, None, None, None
    if encoded is None:
        return InterruptedRecordsState.MISSING, None, None, None
    digest = hashlib.sha256(encoded).hexdigest()
    canonical_record_count: int | None = None
    try:
        canonical = seal_rooted_raw_run_record_prefix(
            artifact_root,
            Path(*relative_path.parts),
            max_byte_count=FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES,
        )
    except (OSError, ValueError):
        pass
    else:
        if (
            canonical.source_seal.sha256 == digest
            and canonical.source_seal.byte_count == len(encoded)
        ):
            canonical_record_count = canonical.source_seal.record_count
    return (
        InterruptedRecordsState.SEALED_BYTES,
        digest,
        len(encoded),
        canonical_record_count,
    )


def _closing_evidence(
    recovered: RecoveredRawFormalRun,
    *,
    lane_id: str,
) -> ClosingRunEvidence:
    requests = tuple(
        (index, envelope.payload)
        for index, envelope in enumerate(recovered.run.recorder.envelopes)
        if type(envelope.payload) is BenchmarkRunPauseRequest
    )
    if len(requests) != 1:
        raise FormalRunExecutionError("paused run is missing one durable pause request")
    request_index, request = requests[0]
    prefix = build_run_record_source_seal(recovered.run.recorder.envelopes[: request_index + 1])
    return ClosingRunEvidence(
        run_id=recovered.run.scheduled_run.run_id,
        lane_id=lane_id,
        manifest_ordinal=recovered.run.scheduled_run.planned_ordinal,
        requested_seam=PauseLifecycleSeam(request.seam.value),
        records_prefix=prefix,
    )


def _abort_allows_lane_continuation(run: RawFormalRunExecution) -> bool:
    aborts = tuple(
        envelope.payload
        for envelope in run.recorder.envelopes
        if type(envelope.payload) is RunAbort
    )
    return (
        len(aborts) == 1
        and aborts[0].reached_task_position is None
        and run.emergency_cleanup is not None
        and run.emergency_cleanup.batch_continuation_safe
    )


def _isolation_proven(run: RawFormalRunExecution) -> bool:
    return run_records_prove_environment_isolation(run.recorder.envelopes)


def run_records_prove_environment_isolation(
    records: tuple[RunRecordEnvelope, ...],
) -> bool:
    """Prove every reached position was sealed with destroyed credentials/resources."""

    if type(records) is not tuple or any(type(item) is not RunRecordEnvelope for item in records):
        raise TypeError("records must contain exact RunRecordEnvelope values")
    reached = tuple(
        envelope.payload.task_position
        for envelope in records
        if type(envelope.payload) is PositionReached
    )
    sealed = tuple(
        envelope.payload.task_position
        for envelope in records
        if type(envelope.payload) is PositionSealed
    )
    close = tuple(
        envelope.payload
        for envelope in records
        if type(envelope.payload) is EnvironmentCloseEvidence
    )
    return (
        bool(reached)
        and sealed == reached
        and tuple(item.task_position for item in close) == reached
        and all(
            item.resource_disposition
            in {
                EnvironmentResourceDisposition.NOT_CREATED,
                EnvironmentResourceDisposition.DESTROYED,
            }
            for item in close
        )
    )


def pause_records_prove_isolation(records: tuple[RunRecordEnvelope, ...]) -> bool:
    """Reconstruct the durable isolation claim for a neutral paused run.

    The child-process exception object is deliberately not an IPC channel.  A parent
    or later resume therefore accepts a paused prefix only when its durable records
    prove both the lifecycle pause and either normal per-position teardown or safe
    emergency cleanup of an as-yet-unreached environment.
    """

    if type(records) is not tuple or any(type(item) is not RunRecordEnvelope for item in records):
        raise TypeError("records must contain exact RunRecordEnvelope values")
    pauses = tuple(
        item.payload for item in records if type(item.payload) is BenchmarkRunPauseEvidence
    )
    emergencies = tuple(
        item.payload
        for item in records
        if type(item.payload) is EmergencyEnvironmentCleanupEvidence
    )
    if len(pauses) != 1 or len(emergencies) > 1 or not pauses[0].isolation_proven:
        return False
    normal_teardown = run_records_prove_environment_isolation(records)
    emergency_teardown = bool(emergencies) and emergencies[0].resource_cleanup_safe
    return normal_teardown or emergency_teardown
