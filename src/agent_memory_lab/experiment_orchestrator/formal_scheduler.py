"""Experiment-level dispatch and pause coordination for formal execution lanes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from threading import Lock

from agent_memory_lab.models.experiment import (
    ExperimentSchedule,
    FormalExecutionLaneProtocol,
    ScheduledBenchmarkRun,
)
from agent_memory_lab.models.experiment_execution import (
    NonResumablePausedRunEvidence,
    PauseDrainTimedOutRunEvidence,
    PausedRunEvidence,
    WorkerExitedUnsealedRunEvidence,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunOutcome,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
)


class ExperimentSchedulerPhase(str, Enum):
    RUNNING = "RUNNING"
    PAUSE_REQUESTED = "PAUSE_REQUESTED"
    PAUSED = "PAUSED"
    PAUSE_BLOCKED = "PAUSE_BLOCKED"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class _ExcludedRunTerminal:
    """A protocol terminal RunAbort that is neither a raw outcome nor a pause."""


@dataclass(frozen=True)
class FormalSchedulerSnapshot:
    """One internally consistent view of experiment dispatch state."""

    phase: ExperimentSchedulerPhase
    active_by_lane: tuple[tuple[str, str], ...]
    completed_run_ids: tuple[str, ...]
    pause_trigger_run_id: str | None
    pause_trigger_outcome: FailedAt | None
    failed_at_runs: tuple[tuple[str, FailedAt], ...]
    closing_run_ids: tuple[str, ...]
    paused_runs: tuple[PausedRunEvidence, ...]
    blocked_runs: tuple[NonResumablePausedRunEvidence, ...]
    timed_out_runs: tuple[PauseDrainTimedOutRunEvidence, ...]
    worker_exited_unsealed_runs: tuple[WorkerExitedUnsealedRunEvidence, ...]
    non_resumable_completed_run_ids: tuple[str, ...]
    not_started_by_lane: tuple[tuple[str, tuple[str, ...]], ...]


class FormalExperimentScheduler:
    """Own the seam above BenchmarkRun outcomes without reducing those outcomes.

    The coordinator is deliberately ignorant of Attempt and CodingTask state. Lane
    workers may only claim the next manifest-bound run, seal its terminal outcome, or
    acknowledge that an already-active run stopped at a neutral pause seam.
    """

    def __init__(
        self,
        *,
        schedule: ExperimentSchedule,
        lane_protocol: FormalExecutionLaneProtocol,
    ) -> None:
        if type(schedule) is not ExperimentSchedule:
            raise TypeError("schedule must be an ExperimentSchedule")
        if type(lane_protocol) is not FormalExecutionLaneProtocol:
            raise TypeError("lane_protocol must be a FormalExecutionLaneProtocol")
        scheduled_by_id = {run.run_id: run for run in schedule.runs}
        lane_run_ids = tuple(
            run_id for lane in lane_protocol.lanes for run_id in lane.ordered_run_ids
        )
        if len(lane_run_ids) != len(set(lane_run_ids)) or set(lane_run_ids) != set(scheduled_by_id):
            raise ValueError("execution lanes must exactly and uniquely cover the schedule")
        if any(
            scheduled_by_id[run_id].coding_agent_id != lane.coding_agent_id
            for lane in lane_protocol.lanes
            for run_id in lane.ordered_run_ids
        ):
            raise ValueError("execution lane run identity must match its CodingAgent")

        self._schedule = schedule
        self._protocol = lane_protocol
        self._scheduled_by_id = scheduled_by_id
        self._lane_by_id = {lane.lane_id: lane for lane in lane_protocol.lanes}
        self._phase = ExperimentSchedulerPhase.RUNNING
        self._active_by_lane: dict[str, str] = {}
        self._terminal_outcomes: dict[str, BenchmarkRunOutcome | _ExcludedRunTerminal] = {}
        self._pause_epoch_failures: dict[str, FailedAt] = {}
        self._paused_by_lane: dict[str, PausedRunEvidence] = {}
        self._blocked_by_lane: dict[str, NonResumablePausedRunEvidence] = {}
        self._timed_out_by_lane: dict[str, PauseDrainTimedOutRunEvidence] = {}
        self._worker_exited_unsealed_by_lane: dict[
            str,
            WorkerExitedUnsealedRunEvidence,
        ] = {}
        self._non_resumable_completed_run_ids: set[str] = set()
        self._dispatch_has_started = False
        self._lock = Lock()

    def claim_next_run(self, lane_id: str) -> ScheduledBenchmarkRun | None:
        """Atomically claim the lane's FIFO head, or decline without advancing it."""

        with self._lock:
            lane = self._lane(lane_id)
            if self._phase is not ExperimentSchedulerPhase.RUNNING:
                return None
            if lane_id in self._active_by_lane:
                return None
            if len(self._active_by_lane) >= self._protocol.max_concurrent_benchmark_runs:
                return None
            run_id = next(
                (
                    candidate
                    for candidate in lane.ordered_run_ids
                    if candidate not in self._terminal_outcomes
                    and candidate
                    not in {evidence.run_id for evidence in self._paused_by_lane.values()}
                    and candidate
                    not in {evidence.run_id for evidence in self._blocked_by_lane.values()}
                    and candidate
                    not in {evidence.run_id for evidence in self._timed_out_by_lane.values()}
                    and candidate
                    not in {
                        evidence.run_id
                        for evidence in self._worker_exited_unsealed_by_lane.values()
                    }
                ),
                None,
            )
            if run_id is None:
                self._refresh_terminal_phase()
                return None
            self._active_by_lane[lane_id] = run_id
            self._dispatch_has_started = True
            return self._scheduled_by_id[run_id]

    def restore_terminal_run(
        self,
        *,
        lane_id: str,
        run_id: str,
        outcome: BenchmarkRunOutcome,
    ) -> None:
        """Restore an authorized historical lane prefix without replaying pause policy.

        Resume authorization is the explicit experiment-level decision to proceed
        beyond an earlier ``FailedAt``. Restoring that immutable outcome therefore
        advances only the lane cursor; only a newly executed ``FailedAt`` requests
        another pause.
        """

        if type(outcome) not in (CompletedBenchmarkRun, FailedAt, FailedBetweenPositions):
            raise TypeError("outcome must be a canonical BenchmarkRunOutcome")
        with self._lock:
            self._restore_run(lane_id, run_id, outcome)

    def restore_excluded_run(self, *, lane_id: str, run_id: str) -> None:
        """Restore one historical protocol-terminal RunAbort lane member."""

        with self._lock:
            self._restore_run(lane_id, run_id, _ExcludedRunTerminal())

    def seal_terminal_run(
        self,
        *,
        lane_id: str,
        run_id: str,
        outcome: BenchmarkRunOutcome,
    ) -> None:
        """Seal one active run and atomically request pause for ``FailedAt``."""

        if type(outcome) not in (CompletedBenchmarkRun, FailedAt, FailedBetweenPositions):
            raise TypeError("outcome must be a canonical BenchmarkRunOutcome")
        with self._lock:
            self._require_active_run(lane_id, run_id)
            del self._active_by_lane[lane_id]
            self._terminal_outcomes[run_id] = outcome
            if type(outcome) is FailedAt:
                self._pause_epoch_failures[run_id] = outcome
                self._phase = ExperimentSchedulerPhase.PAUSE_REQUESTED
            self._refresh_terminal_phase()

    def seal_excluded_run(self, *, lane_id: str, run_id: str) -> None:
        """Advance a lane after an already-sealed, protocol terminal RunAbort."""

        with self._lock:
            self._require_active_run(lane_id, run_id)
            del self._active_by_lane[lane_id]
            self._terminal_outcomes[run_id] = _ExcludedRunTerminal()
            self._refresh_terminal_phase()

    def release_unstarted_run(self, *, lane_id: str, run_id: str) -> None:
        """Roll back a claim when the process start seam did not commit."""

        with self._lock:
            self._require_active_run(lane_id, run_id)
            del self._active_by_lane[lane_id]
            self._refresh_terminal_phase()

    def seal_paused_run(self, evidence: PausedRunEvidence) -> None:
        """Acknowledge an active peer's neutral, safely sealed pause evidence."""

        if type(evidence) is not PausedRunEvidence:
            raise TypeError("evidence must be PausedRunEvidence")
        with self._lock:
            if self._phase is not ExperimentSchedulerPhase.PAUSE_REQUESTED:
                raise ValueError("a run can pause only after an experiment pause request")
            self._require_active_run(evidence.lane_id, evidence.run_id)
            scheduled = self._scheduled_by_id[evidence.run_id]
            if evidence.manifest_ordinal != scheduled.planned_ordinal:
                raise ValueError("paused run evidence must match its manifest ordinal")
            del self._active_by_lane[evidence.lane_id]
            self._paused_by_lane[evidence.lane_id] = evidence
            self._refresh_terminal_phase()

    def seal_non_resumable_paused_run(
        self,
        evidence: NonResumablePausedRunEvidence,
    ) -> None:
        """Seal a neutral peer prefix whose isolation cannot authorize resume."""

        if type(evidence) is not NonResumablePausedRunEvidence:
            raise TypeError("evidence must be NonResumablePausedRunEvidence")
        with self._lock:
            if self._phase is not ExperimentSchedulerPhase.PAUSE_REQUESTED:
                raise ValueError("a blocked run requires an experiment pause request")
            self._require_active_run(evidence.lane_id, evidence.run_id)
            scheduled = self._scheduled_by_id[evidence.run_id]
            if evidence.manifest_ordinal != scheduled.planned_ordinal:
                raise ValueError("blocked run evidence must match its manifest ordinal")
            del self._active_by_lane[evidence.lane_id]
            self._blocked_by_lane[evidence.lane_id] = evidence
            self._refresh_terminal_phase()

    def seal_pause_drain_timed_out_run(
        self,
        evidence: PauseDrainTimedOutRunEvidence,
    ) -> None:
        """Seal one force-stopped active run without claiming a lifecycle terminal."""

        if type(evidence) is not PauseDrainTimedOutRunEvidence:
            raise TypeError("evidence must be PauseDrainTimedOutRunEvidence")
        with self._lock:
            if self._phase is not ExperimentSchedulerPhase.PAUSE_REQUESTED:
                raise ValueError("a timed-out run requires an experiment pause request")
            self._require_active_run(evidence.lane_id, evidence.run_id)
            scheduled = self._scheduled_by_id[evidence.run_id]
            if evidence.manifest_ordinal != scheduled.planned_ordinal:
                raise ValueError("timed-out run evidence must match its manifest ordinal")
            del self._active_by_lane[evidence.lane_id]
            self._timed_out_by_lane[evidence.lane_id] = evidence
            self._refresh_terminal_phase()

    def seal_worker_exited_unsealed_run(
        self,
        evidence: WorkerExitedUnsealedRunEvidence,
    ) -> None:
        """Seal one reaped worker that did not produce an accepted lifecycle terminal."""

        if type(evidence) is not WorkerExitedUnsealedRunEvidence:
            raise TypeError("evidence must be WorkerExitedUnsealedRunEvidence")
        with self._lock:
            if self._phase is not ExperimentSchedulerPhase.PAUSE_REQUESTED:
                raise ValueError("an unsealed worker requires an experiment pause request")
            self._require_active_run(evidence.lane_id, evidence.run_id)
            scheduled = self._scheduled_by_id[evidence.run_id]
            if evidence.manifest_ordinal != scheduled.planned_ordinal:
                raise ValueError("unsealed worker evidence must match its manifest ordinal")
            del self._active_by_lane[evidence.lane_id]
            self._worker_exited_unsealed_by_lane[evidence.lane_id] = evidence
            self._refresh_terminal_phase()

    def mark_completed_run_non_resumable(self, run_id: str) -> None:
        """Mark a completed terminal whose evidence cannot authorize pause resume."""

        with self._lock:
            if run_id not in self._terminal_outcomes:
                raise ValueError("only a completed run can block pause resume")
            if self._phase not in {
                ExperimentSchedulerPhase.PAUSE_REQUESTED,
                ExperimentSchedulerPhase.PAUSED,
                ExperimentSchedulerPhase.PAUSE_BLOCKED,
            }:
                raise ValueError("completed run can block only a current pause epoch")
            self._non_resumable_completed_run_ids.add(run_id)
            if not self._active_by_lane:
                self._phase = ExperimentSchedulerPhase.PAUSE_BLOCKED

    def pause_requested_for(self, lane_id: str) -> bool:
        """Return whether an active lane must stop at its next safe lifecycle seam."""

        with self._lock:
            self._lane(lane_id)
            return (
                self._phase is ExperimentSchedulerPhase.PAUSE_REQUESTED
                and lane_id in self._active_by_lane
            )

    def snapshot(self) -> FormalSchedulerSnapshot:
        with self._lock:
            return self._snapshot()

    def _snapshot(self) -> FormalSchedulerSnapshot:
        failed_runs = tuple(
            sorted(
                (
                    (self._scheduled_by_id[run_id].planned_ordinal, run_id, outcome)
                    for run_id, outcome in self._pause_epoch_failures.items()
                ),
                key=lambda item: item[0],
            )
        )
        trigger_run_id = failed_runs[0][1] if failed_runs else None
        trigger_outcome = failed_runs[0][2] if failed_runs else None
        active_by_lane = tuple(
            (lane.lane_id, self._active_by_lane[lane.lane_id])
            for lane in self._protocol.lanes
            if lane.lane_id in self._active_by_lane
        )
        completed_run_ids = tuple(
            run.run_id for run in self._schedule.runs if run.run_id in self._terminal_outcomes
        )
        paused_ids = {evidence.run_id for evidence in self._paused_by_lane.values()}
        blocked_ids = {evidence.run_id for evidence in self._blocked_by_lane.values()}
        timed_out_ids = {evidence.run_id for evidence in self._timed_out_by_lane.values()}
        worker_unsealed_ids = {
            evidence.run_id
            for evidence in self._worker_exited_unsealed_by_lane.values()
        }
        not_started_by_lane = tuple(
            (
                lane.lane_id,
                tuple(
                    run_id
                    for run_id in lane.ordered_run_ids
                    if run_id not in self._terminal_outcomes
                    and run_id not in paused_ids
                    and run_id not in blocked_ids
                    and run_id not in timed_out_ids
                    and run_id not in worker_unsealed_ids
                    and run_id not in self._active_by_lane.values()
                ),
            )
            for lane in self._protocol.lanes
        )
        return FormalSchedulerSnapshot(
            phase=self._phase,
            active_by_lane=active_by_lane,
            completed_run_ids=completed_run_ids,
            pause_trigger_run_id=trigger_run_id,
            pause_trigger_outcome=trigger_outcome,
            failed_at_runs=tuple((run_id, outcome) for _, run_id, outcome in failed_runs),
            closing_run_ids=(
                tuple(run_id for _, run_id in active_by_lane)
                if self._phase is ExperimentSchedulerPhase.PAUSE_REQUESTED
                else ()
            ),
            paused_runs=tuple(
                self._paused_by_lane[lane.lane_id]
                for lane in self._protocol.lanes
                if lane.lane_id in self._paused_by_lane
            ),
            blocked_runs=tuple(
                self._blocked_by_lane[lane.lane_id]
                for lane in self._protocol.lanes
                if lane.lane_id in self._blocked_by_lane
            ),
            timed_out_runs=tuple(
                self._timed_out_by_lane[lane.lane_id]
                for lane in self._protocol.lanes
                if lane.lane_id in self._timed_out_by_lane
            ),
            worker_exited_unsealed_runs=tuple(
                self._worker_exited_unsealed_by_lane[lane.lane_id]
                for lane in self._protocol.lanes
                if lane.lane_id in self._worker_exited_unsealed_by_lane
            ),
            non_resumable_completed_run_ids=tuple(
                run.run_id
                for run in self._schedule.runs
                if run.run_id in self._non_resumable_completed_run_ids
            ),
            not_started_by_lane=not_started_by_lane,
        )

    def _refresh_terminal_phase(self) -> None:
        if self._phase is ExperimentSchedulerPhase.PAUSE_REQUESTED:
            if not self._active_by_lane:
                self._phase = (
                    ExperimentSchedulerPhase.PAUSE_BLOCKED
                    if self._blocked_by_lane
                    or self._timed_out_by_lane
                    or self._worker_exited_unsealed_by_lane
                    or self._non_resumable_completed_run_ids
                    else ExperimentSchedulerPhase.PAUSED
                )
            return
        if len(self._terminal_outcomes) == len(self._scheduled_by_id):
            self._phase = ExperimentSchedulerPhase.COMPLETED

    def _restore_run(
        self,
        lane_id: str,
        run_id: str,
        terminal: BenchmarkRunOutcome | _ExcludedRunTerminal,
    ) -> None:
        lane = self._lane(lane_id)
        if self._dispatch_has_started or self._active_by_lane:
            raise ValueError("historical runs can be restored only before dispatch")
        if self._phase is not ExperimentSchedulerPhase.RUNNING:
            raise ValueError("historical runs require a running scheduler")
        expected = next(
            (
                candidate
                for candidate in lane.ordered_run_ids
                if candidate not in self._terminal_outcomes
            ),
            None,
        )
        if expected != run_id:
            raise ValueError("historical run must be the exact next lane member")
        self._terminal_outcomes[run_id] = terminal
        self._refresh_terminal_phase()

    def _lane(self, lane_id: str):
        if type(lane_id) is not str or not lane_id:
            raise ValueError("lane_id must be a non-empty string")
        try:
            return self._lane_by_id[lane_id]
        except KeyError as error:
            raise ValueError(f"unknown formal benchmark execution lane: {lane_id}") from error

    def _require_active_run(self, lane_id: str, run_id: str) -> None:
        self._lane(lane_id)
        if type(run_id) is not str or not run_id:
            raise ValueError("run_id must be a non-empty string")
        if self._active_by_lane.get(lane_id) != run_id:
            raise ValueError("run is not the lane's active manifest member")
