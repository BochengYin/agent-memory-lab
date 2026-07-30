from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from threading import Barrier

import pytest

from agent_memory_lab.experiment_orchestrator.formal_parallel import (
    _launch_available_lanes,
)
from agent_memory_lab.experiment_orchestrator.formal_scheduler import (
    ExperimentSchedulerPhase,
    FormalExperimentScheduler,
)
from agent_memory_lab.models.experiment import (
    ComparisonBlock,
    ExperimentSchedule,
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
    ScheduledBenchmarkRun,
)
from agent_memory_lab.models.experiment_execution import (
    ArtifactSourceSeal,
    ExperimentPauseBlocked,
    FailedAtEvidence,
    FailedAtRunEvidence,
    InterruptedRecordsState,
    LaneNotStartedSuffix,
    NonResumablePausedRunEvidence,
    PauseBlockReason,
    PauseDrainTimedOutRunEvidence,
    PausedRunEvidence,
    PauseLifecycleSeam,
    RunRecordsCommitment,
    WorkerExitedUnsealedRunEvidence,
    WorkerStopDisposition,
)
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import CompletedBenchmarkRun, Exhausted, FailedAt


def _run(*, run_id: str, agent_id: str, ordinal: int) -> ScheduledBenchmarkRun:
    return ScheduledBenchmarkRun(
        run_id=run_id,
        block_id=f"block:{agent_id}:scenario:rep-{ordinal}",
        coding_agent_id=agent_id,
        scenario_id="scenario",
        repetition=ordinal,
        variant_id="variant",
        planned_ordinal=ordinal,
    )


def _single_lane_schedule() -> tuple[ExperimentSchedule, FormalExecutionLaneProtocol]:
    first = _run(run_id="run:first", agent_id="claude", ordinal=1)
    second = _run(run_id="run:second", agent_id="claude", ordinal=2)
    schedule = ExperimentSchedule(
        plan_id="formal-plan",
        randomization_seed=7,
        comparative=False,
        blocks=(
            ComparisonBlock(
                block_id=first.block_id,
                coding_agent_id=first.coding_agent_id,
                scenario_id=first.scenario_id,
                repetition=first.repetition,
                planned_block_ordinal=1,
                runs=(first,),
            ),
            ComparisonBlock(
                block_id=second.block_id,
                coding_agent_id=second.coding_agent_id,
                scenario_id=second.scenario_id,
                repetition=second.repetition,
                planned_block_ordinal=2,
                runs=(second,),
            ),
        ),
    )
    protocol = FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
        max_concurrent_benchmark_runs=1,
        max_concurrent_per_lane=1,
        strict_serial_per_provider=True,
        lanes=(
            FormalExecutionLane(
                lane_id="lane:anthropic:claude",
                lane_ordinal=1,
                coding_agent_id="claude",
                provider_id="anthropic",
                ordered_run_ids=(first.run_id, second.run_id),
            ),
        ),
    )
    return schedule, protocol


def _two_lane_schedule() -> tuple[ExperimentSchedule, FormalExecutionLaneProtocol]:
    runs = (
        _run(run_id="run:claude:1", agent_id="claude", ordinal=1),
        _run(run_id="run:codex:1", agent_id="codex", ordinal=2),
        _run(run_id="run:claude:2", agent_id="claude", ordinal=3),
        _run(run_id="run:codex:2", agent_id="codex", ordinal=4),
    )
    schedule = ExperimentSchedule(
        plan_id="formal-plan",
        randomization_seed=7,
        comparative=False,
        blocks=tuple(
            ComparisonBlock(
                block_id=run.block_id,
                coding_agent_id=run.coding_agent_id,
                scenario_id=run.scenario_id,
                repetition=run.repetition,
                planned_block_ordinal=block_ordinal,
                runs=(run,),
            )
            for block_ordinal, run in enumerate(runs, start=1)
        ),
    )
    protocol = FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
        max_concurrent_benchmark_runs=2,
        max_concurrent_per_lane=1,
        strict_serial_per_provider=True,
        lanes=(
            FormalExecutionLane(
                lane_id="lane:anthropic:claude",
                lane_ordinal=1,
                coding_agent_id="claude",
                provider_id="anthropic",
                ordered_run_ids=("run:claude:1", "run:claude:2"),
            ),
            FormalExecutionLane(
                lane_id="lane:openai:codex",
                lane_ordinal=2,
                coding_agent_id="codex",
                provider_id="openai",
                ordered_run_ids=("run:codex:1", "run:codex:2"),
            ),
        ),
    )
    return schedule, protocol


def _pause_evidence(
    run: ScheduledBenchmarkRun,
    lane_id: str,
) -> PausedRunEvidence:
    return PausedRunEvidence(
        run_id=run.run_id,
        lane_id=lane_id,
        manifest_ordinal=run.planned_ordinal,
        sealed_at_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
        records=RunRecordSourceSeal("a" * 64, 120, 12),
        records_relative_path=PurePosixPath(
            f"paused-runs/{run.run_id}/epoch-1/records/records.jsonl"
        ),
    )


def _blocked_pause_evidence(
    run: ScheduledBenchmarkRun,
    lane_id: str,
) -> NonResumablePausedRunEvidence:
    return NonResumablePausedRunEvidence(
        run_id=run.run_id,
        lane_id=lane_id,
        manifest_ordinal=run.planned_ordinal,
        sealed_at_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
        records=RunRecordSourceSeal("b" * 64, 121, 13),
        records_relative_path=PurePosixPath(
            f"blocked-runs/{run.run_id}/epoch-1/records/records.jsonl"
        ),
        reason=PauseBlockReason.PEER_PAUSE_ISOLATION_UNPROVEN,
    )


def test_failed_at_atomically_blocks_the_next_run_in_a_serial_lane() -> None:
    schedule, protocol = _single_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    lane_id = protocol.lanes[0].lane_id

    first = scheduler.claim_next_run(lane_id)
    assert first is not None
    scheduler.seal_terminal_run(
        lane_id=lane_id,
        run_id=first.run_id,
        outcome=FailedAt(task_position=1, outcome=Exhausted(max_attempts=5)),
    )

    assert scheduler.claim_next_run(lane_id) is None
    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSED
    assert snapshot.pause_trigger_run_id == first.run_id
    assert snapshot.completed_run_ids == (first.run_id,)
    assert snapshot.not_started_by_lane == ((lane_id, ("run:second",)),)


def test_two_provider_lanes_claim_at_most_one_run_each() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)

    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)

    assert claude is not None and claude.run_id == "run:claude:1"
    assert codex is not None and codex.run_id == "run:codex:1"
    assert scheduler.claim_next_run(claude_lane) is None
    assert scheduler.claim_next_run(codex_lane) is None
    assert scheduler.snapshot().active_by_lane == (
        (claude_lane, "run:claude:1"),
        (codex_lane, "run:codex:1"),
    )

    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=CompletedBenchmarkRun(),
    )

    next_claude = scheduler.claim_next_run(claude_lane)
    assert next_claude is not None and next_claude.run_id == "run:claude:2"


def test_failed_lane_blocks_all_dispatch_until_peer_seals_a_neutral_pause() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None

    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(task_position=1, outcome=Exhausted(max_attempts=5)),
    )

    requested = scheduler.snapshot()
    assert requested.phase is ExperimentSchedulerPhase.PAUSE_REQUESTED
    assert requested.closing_run_ids == (codex.run_id,)
    assert scheduler.pause_requested_for(codex_lane) is True
    assert scheduler.claim_next_run(claude_lane) is None
    assert scheduler.claim_next_run(codex_lane) is None

    pause_evidence = _pause_evidence(codex, codex_lane)
    scheduler.seal_paused_run(pause_evidence)

    paused = scheduler.snapshot()
    assert paused.phase is ExperimentSchedulerPhase.PAUSED
    assert paused.completed_run_ids == (claude.run_id,)
    assert paused.paused_runs == (pause_evidence,)
    assert paused.not_started_by_lane == (
        (claude_lane, ("run:claude:2",)),
        (codex_lane, ("run:codex:2",)),
    )
    assert pause_evidence.run_abort_recorded is False
    assert pause_evidence.failure_disposition_recorded is False


def test_failed_at_before_peer_claim_leaves_the_entire_peer_lane_not_started() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    assert claude is not None

    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSED
    assert snapshot.completed_run_ids == (claude.run_id,)
    assert snapshot.active_by_lane == ()
    assert snapshot.not_started_by_lane == (
        (claude_lane, ("run:claude:2",)),
        (codex_lane, ("run:codex:1", "run:codex:2")),
    )
    assert scheduler.claim_next_run(codex_lane) is None


def test_unproven_peer_pause_enters_non_resumable_scheduler_terminal() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None
    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )

    blocked = _blocked_pause_evidence(codex, codex_lane)
    scheduler.seal_non_resumable_paused_run(blocked)

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSE_BLOCKED
    assert snapshot.blocked_runs == (blocked,)
    assert snapshot.paused_runs == ()
    assert snapshot.not_started_by_lane == (
        (claude_lane, ("run:claude:2",)),
        (codex_lane, ("run:codex:2",)),
    )
    assert scheduler.claim_next_run(claude_lane) is None
    assert scheduler.claim_next_run(codex_lane) is None


def test_unproven_completed_failed_at_marks_pause_non_resumable() -> None:
    schedule, protocol = _single_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    lane_id = protocol.lanes[0].lane_id
    first = scheduler.claim_next_run(lane_id)
    assert first is not None
    scheduler.seal_terminal_run(
        lane_id=lane_id,
        run_id=first.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )

    scheduler.mark_completed_run_non_resumable(first.run_id)

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSE_BLOCKED
    assert snapshot.non_resumable_completed_run_ids == (first.run_id,)
    assert scheduler.claim_next_run(lane_id) is None


@pytest.mark.parametrize(
    ("block_trigger", "expected_phase"),
    (
        pytest.param(False, ExperimentSchedulerPhase.PAUSED, id="resumable"),
        pytest.param(True, ExperimentSchedulerPhase.PAUSE_BLOCKED, id="blocked"),
    ),
)
def test_releasing_unstarted_peer_after_pause_preserves_not_started_partition(
    block_trigger: bool,
    expected_phase: ExperimentSchedulerPhase,
) -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None
    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )
    if block_trigger:
        scheduler.mark_completed_run_non_resumable(claude.run_id)

    scheduler.release_unstarted_run(lane_id=codex_lane, run_id=codex.run_id)

    snapshot = scheduler.snapshot()
    assert snapshot.phase is expected_phase
    assert snapshot.active_by_lane == ()
    assert snapshot.completed_run_ids == (claude.run_id,)
    assert snapshot.not_started_by_lane == (
        (claude_lane, ("run:claude:2",)),
        (codex_lane, ("run:codex:1", "run:codex:2")),
    )


def test_pause_blocked_requires_closing_evidence_for_every_partial_run() -> None:
    schedule, protocol = _two_lane_schedule()
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude, codex = schedule.runs[:2]
    failure = FailedAt(1, Exhausted(5))
    completed = RunRecordsCommitment(
        run_id=claude.run_id,
        lane_id=claude_lane,
        manifest_ordinal=claude.planned_ordinal,
        source_seal=RunRecordSourceSeal("c" * 64, 100, 10),
        records_relative_path=PurePosixPath(
            "runs", claude.run_id, "records", "records.jsonl"
        ),
    )
    failure_evidence = FailedAtEvidence(1, Exhausted(5))

    with pytest.raises(ValueError, match="closing evidence"):
        ExperimentPauseBlocked(
            manifest_source=ArtifactSourceSeal("d" * 64, 200),
            trigger_run_id=claude.run_id,
            trigger_outcome=failure_evidence,
            failed_at_runs=(
                FailedAtRunEvidence(
                    run_id=claude.run_id,
                    lane_id=claude_lane,
                    manifest_ordinal=claude.planned_ordinal,
                    outcome=failure_evidence,
                ),
            ),
            completed_run_ids=(claude.run_id,),
            completed_run_records=(completed,),
            closing_runs=(),
            paused_runs=(_pause_evidence(codex, codex_lane),),
            blocked_runs=(),
            non_resumable_completed_run_ids=(claude.run_id,),
            not_started_by_lane=(
                LaneNotStartedSuffix(claude_lane, ("run:claude:2",)),
                LaneNotStartedSuffix(codex_lane, ("run:codex:2",)),
            ),
        )


def test_pause_drain_timeout_is_blocked_and_not_not_started() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None

    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )
    timed_out = PauseDrainTimedOutRunEvidence(
        run_id=codex.run_id,
        lane_id=codex_lane,
        manifest_ordinal=codex.planned_ordinal,
        records_state=InterruptedRecordsState.MISSING,
        records_relative_path=PurePosixPath(
            "blocked-runs", codex.run_id, "epoch-1", "records", "records.jsonl"
        ),
        records_sha256=None,
        records_byte_count=None,
        canonical_record_count=None,
        worker_stop_disposition=WorkerStopDisposition.KILLED,
    )
    scheduler.seal_pause_drain_timed_out_run(timed_out)

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSE_BLOCKED
    assert snapshot.timed_out_runs == (timed_out,)
    assert snapshot.active_by_lane == ()
    assert snapshot.not_started_by_lane == (
        (claude_lane, ("run:claude:2",)),
        (codex_lane, ("run:codex:2",)),
    )


def test_unsealed_reaped_worker_is_blocked_and_not_not_started() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None

    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )
    unsealed = WorkerExitedUnsealedRunEvidence(
        run_id=codex.run_id,
        lane_id=codex_lane,
        manifest_ordinal=codex.planned_ordinal,
        records_state=InterruptedRecordsState.MISSING,
        records_relative_path=PurePosixPath(
            "blocked-runs", codex.run_id, "epoch-1", "records", "records.jsonl"
        ),
        records_sha256=None,
        records_byte_count=None,
        canonical_record_count=None,
        worker_exit_code=70,
    )
    scheduler.seal_worker_exited_unsealed_run(unsealed)

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSE_BLOCKED
    assert snapshot.worker_exited_unsealed_runs == (unsealed,)
    assert snapshot.active_by_lane == ()
    assert snapshot.not_started_by_lane == (
        (claude_lane, ("run:claude:2",)),
        (codex_lane, ("run:codex:2",)),
    )


def test_simultaneous_failed_at_events_are_all_retained_with_manifest_order_trigger() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None
    barrier = Barrier(2)
    claude_failure = FailedAt(1, Exhausted(5))
    codex_failure = FailedAt(2, Exhausted(5))

    def seal(lane_id: str, run_id: str, outcome: FailedAt) -> None:
        barrier.wait()
        scheduler.seal_terminal_run(lane_id=lane_id, run_id=run_id, outcome=outcome)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claude_seal = pool.submit(seal, claude_lane, claude.run_id, claude_failure)
        codex_seal = pool.submit(seal, codex_lane, codex.run_id, codex_failure)
        claude_seal.result()
        codex_seal.result()

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSED
    assert snapshot.pause_trigger_run_id == claude.run_id
    assert snapshot.pause_trigger_outcome == claude_failure
    assert snapshot.failed_at_runs == (
        (claude.run_id, claude_failure),
        (codex.run_id, codex_failure),
    )
    assert snapshot.completed_run_ids == (claude.run_id, codex.run_id)


def test_peer_that_finished_before_pause_keeps_its_terminal_result_but_starts_no_next_run() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None

    scheduler.seal_terminal_run(
        lane_id=codex_lane,
        run_id=codex.run_id,
        outcome=CompletedBenchmarkRun(),
    )
    scheduler.seal_terminal_run(
        lane_id=claude_lane,
        run_id=claude.run_id,
        outcome=FailedAt(1, Exhausted(5)),
    )

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSED
    assert snapshot.closing_run_ids == ()
    assert snapshot.paused_runs == ()
    assert snapshot.completed_run_ids == (claude.run_id, codex.run_id)
    assert scheduler.claim_next_run(codex_lane) is None


def test_pause_request_and_peer_next_run_claim_are_one_atomic_dispatch_race() -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    claude_lane, codex_lane = (lane.lane_id for lane in protocol.lanes)
    claude = scheduler.claim_next_run(claude_lane)
    codex = scheduler.claim_next_run(codex_lane)
    assert claude is not None and codex is not None
    scheduler.seal_terminal_run(
        lane_id=codex_lane,
        run_id=codex.run_id,
        outcome=CompletedBenchmarkRun(),
    )
    barrier = Barrier(2)

    def request_pause() -> None:
        barrier.wait()
        scheduler.seal_terminal_run(
            lane_id=claude_lane,
            run_id=claude.run_id,
            outcome=FailedAt(1, Exhausted(5)),
        )

    def claim_peer_suffix() -> ScheduledBenchmarkRun | None:
        barrier.wait()
        return scheduler.claim_next_run(codex_lane)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pause_future = pool.submit(request_pause)
        claim_future = pool.submit(claim_peer_suffix)
        pause_future.result()
        peer_claim = claim_future.result()

    if peer_claim is not None:
        assert peer_claim.run_id == "run:codex:2"
        assert scheduler.snapshot().phase is ExperimentSchedulerPhase.PAUSE_REQUESTED
        scheduler.seal_paused_run(_pause_evidence(peer_claim, codex_lane))

    snapshot = scheduler.snapshot()
    assert snapshot.phase is ExperimentSchedulerPhase.PAUSED
    assert scheduler.claim_next_run(claude_lane) is None
    assert scheduler.claim_next_run(codex_lane) is None
    assert snapshot.completed_run_ids == (claude.run_id, codex.run_id)
    assert snapshot.paused_runs == (
        () if peer_claim is None else (_pause_evidence(peer_claim, codex_lane),)
    )


def test_resume_restore_keeps_historical_failed_at_terminal_without_repausing() -> None:
    schedule, protocol = _single_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    lane_id = protocol.lanes[0].lane_id
    scheduler.restore_terminal_run(
        lane_id=lane_id,
        run_id="run:first",
        outcome=FailedAt(1, Exhausted(5)),
    )

    claimed = scheduler.claim_next_run(lane_id)

    assert claimed is not None and claimed.run_id == "run:second"
    assert scheduler.snapshot().phase is ExperimentSchedulerPhase.RUNNING

    second_failure = FailedAt(1, Exhausted(5))
    scheduler.seal_terminal_run(
        lane_id=lane_id,
        run_id=claimed.run_id,
        outcome=second_failure,
    )
    repaused = scheduler.snapshot()
    assert repaused.pause_trigger_run_id == claimed.run_id
    assert repaused.failed_at_runs == ((claimed.run_id, second_failure),)


def test_resume_restore_rejects_non_prefix_or_active_lane_history() -> None:
    schedule, protocol = _single_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    lane_id = protocol.lanes[0].lane_id

    with pytest.raises(ValueError, match="exact next lane member"):
        scheduler.restore_terminal_run(
            lane_id=lane_id,
            run_id="run:second",
            outcome=CompletedBenchmarkRun(),
        )

    first = scheduler.claim_next_run(lane_id)
    assert first is not None
    with pytest.raises(ValueError, match="before dispatch"):
        scheduler.restore_terminal_run(
            lane_id=lane_id,
            run_id=first.run_id,
            outcome=CompletedBenchmarkRun(),
        )


def test_failed_process_start_releases_the_unstarted_lane_claim() -> None:
    schedule, protocol = _single_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    lane_id = protocol.lanes[0].lane_id
    first = scheduler.claim_next_run(lane_id)
    assert first is not None

    scheduler.release_unstarted_run(lane_id=lane_id, run_id=first.run_id)

    assert scheduler.snapshot().active_by_lane == ()
    assert scheduler.claim_next_run(lane_id) == first


def test_uncertain_lane_launch_failure_keeps_scheduler_claim_authoritative() -> None:
    schedule, protocol = _single_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)

    class FailingProcessPool:
        def start(self, *, lane_id: str, run_id: str):
            del lane_id, run_id
            raise OSError("synthetic fork failure")

    active = {}
    with pytest.raises(OSError, match="synthetic fork failure"):
        _launch_available_lanes(
            FailingProcessPool(),  # type: ignore[arg-type]
            scheduler,
            protocol,
            active,
            [],
        )

    assert active == {}
    assert scheduler.snapshot().active_by_lane == (
        (protocol.lanes[0].lane_id, schedule.runs[0].run_id),
    )
    assert scheduler.claim_next_run(protocol.lanes[0].lane_id) is None


@pytest.mark.parametrize("control_error", (KeyboardInterrupt, SystemExit))
def test_lane_launch_never_defers_process_control_exceptions(control_error) -> None:
    schedule, protocol = _two_lane_schedule()
    scheduler = FormalExperimentScheduler(schedule=schedule, lane_protocol=protocol)
    first_lane, second_lane = (lane.lane_id for lane in protocol.lanes)
    first = scheduler.claim_next_run(first_lane)
    assert first is not None
    active = {first_lane: object()}

    class InterruptedProcessPool:
        pause_requested = True

        def start(self, *, lane_id: str, run_id: str):
            del lane_id, run_id
            raise control_error()

    with pytest.raises(control_error):
        _launch_available_lanes(
            InterruptedProcessPool(),  # type: ignore[arg-type]
            scheduler,
            protocol,
            active,  # type: ignore[arg-type]
            [],
        )

    assert scheduler.snapshot().active_by_lane == (
        (first_lane, first.run_id),
        (second_lane, schedule.runs[1].run_id),
    )
    assert scheduler.claim_next_run(second_lane) is None
