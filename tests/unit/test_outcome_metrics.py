from __future__ import annotations

from agent_memory_lab.metrics.outcomes import aggregate_outcome_metrics
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.metrics import (
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    RunPositionMarkers,
    RunRegressionEvidence,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    EffectiveFailedAt,
    Exhausted,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from tests.helpers.run_record_sources import synthetic_run_record_source_seal


def summary(
    run_id: str,
    *,
    disposition: BenchmarkRunDisposition,
    reached: tuple[int, ...],
    raw_results: tuple[CodingTaskResult, ...] | None,
    effective_results: tuple[EffectiveCodingTaskResult, ...] | None,
    raw_run_outcome: object | None,
    effective_run_outcome: object | None,
    audit_status: MemoryAuditStatus | None = None,
    run_abort: RunAbort | None = None,
) -> BenchmarkRunSummary:
    if audit_status is None:
        if disposition is BenchmarkRunDisposition.SCORED:
            audit_status = MemoryAuditStatus.CLEAN
        elif disposition is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED:
            audit_status = MemoryAuditStatus.CONTAMINATED
        else:
            audit_status = MemoryAuditStatus.RECORD_INVALID
    has_audit_failure = audit_status is not MemoryAuditStatus.CLEAN
    audit_actor = {
        BenchmarkRunDisposition.INFRASTRUCTURE_INVALID: IncidentActor.INFRASTRUCTURE,
        BenchmarkRunDisposition.BENCHMARK_INVALID: IncidentActor.BENCHMARK,
        BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED: IncidentActor.MECHANISM,
    }.get(disposition)
    if disposition is BenchmarkRunDisposition.SCORED and has_audit_failure:
        audit_actor = IncidentActor.MECHANISM
    return BenchmarkRunSummary(
        identity=BenchmarkRunIdentity(
            run_id=run_id,
            plan_id="plan-1",
            suite_id="core-v1",
            suite_version="1.0.0",
            suite_content_sha256="a" * 64,
            scenario_id="scenario-1",
            scenario_content_sha256="b" * 64,
            coding_agent_id="codex",
            variant_id="memory-a",
            mechanism_id="mechanism-a",
            block_id=f"block-{run_id}",
            repetition=1,
            planned_ordinal=int(run_id.removeprefix("run-")),
            scenario_task_count=2,
        ),
        record_source_seal=synthetic_run_record_source_seal(f"source-{run_id}"),
        disposition=disposition,
        audit_verdict=MemoryAuditVerdict(
            benchmark_run_id=run_id,
            status=audit_status,
            actor=(audit_actor if has_audit_failure else None),
            disposition=disposition,
            earliest_affected_task_position=(
                1
                if audit_status
                in {
                    MemoryAuditStatus.PROTOCOL_VIOLATION,
                    MemoryAuditStatus.CONTAMINATED,
                }
                else None
            ),
            reason=("synthetic audit finding" if has_audit_failure else None),
        ),
        position_markers=RunPositionMarkers(reached, reached),
        raw_coding_task_results=raw_results,
        raw_benchmark_run_outcome=raw_run_outcome,  # type: ignore[arg-type]
        effective_coding_task_results=effective_results,
        effective_benchmark_run_outcome=effective_run_outcome,  # type: ignore[arg-type]
        regression_evidence=RunRegressionEvidence.empty(),
        run_abort=run_abort,
    )


def test_outcome_metrics_use_scored_itt_and_marker_only_reach() -> None:
    completed = summary(
        "run-1",
        disposition=BenchmarkRunDisposition.SCORED,
        reached=(1, 2),
        raw_results=(
            CodingTaskResult(1, 1, Completed()),
            CodingTaskResult(2, 2, Completed()),
        ),
        effective_results=(
            EffectiveCodingTaskResult(1, 1, Completed()),
            EffectiveCodingTaskResult(2, 2, Completed()),
        ),
        raw_run_outcome=CompletedBenchmarkRun(),
        effective_run_outcome=EffectiveCompletedBenchmarkRun(),
    )
    green_then_mechanism_failed = summary(
        "run-2",
        disposition=BenchmarkRunDisposition.SCORED,
        reached=(1,),
        raw_results=(
            CodingTaskResult(
                1,
                1,
                MechanismFailed(MechanismFailurePhase.FINALIZATION),
                "failure-2",
            ),
            CodingTaskResult(2, None, NotReached()),
        ),
        effective_results=(
            EffectiveCodingTaskResult(
                1,
                1,
                MechanismFailed(MechanismFailurePhase.FINALIZATION),
            ),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        raw_run_outcome=FailedAt(
            1,
            MechanismFailed(MechanismFailurePhase.FINALIZATION),
        ),
        effective_run_outcome=EffectiveFailedAt(
            1,
            MechanismFailed(MechanismFailurePhase.FINALIZATION),
        ),
    )
    failed_between_positions = summary(
        "run-3",
        disposition=BenchmarkRunDisposition.SCORED,
        reached=(1,),
        raw_results=(
            CodingTaskResult(1, 1, Completed()),
            CodingTaskResult(2, None, NotReached()),
        ),
        effective_results=(
            EffectiveCodingTaskResult(
                1,
                1,
                ProtocolFailed(IncidentActor.MECHANISM, "stale contribution"),
            ),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        raw_run_outcome=FailedBetweenPositions(1, 2, "incident-3"),
        effective_run_outcome=EffectiveFailedAt(
            1,
            ProtocolFailed(IncidentActor.MECHANISM, "stale contribution"),
        ),
        audit_status=MemoryAuditStatus.PROTOCOL_VIOLATION,
    )
    excluded = (
        summary(
            "run-4",
            disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            reached=(1, 2),
            raw_results=None,
            effective_results=None,
            raw_run_outcome=None,
            effective_run_outcome=None,
            run_abort=RunAbort(
                RunPhase.AGENT,
                2,
                2,
                RunPartialState.AGENT_PARTIAL,
                True,
            ),
        ),
        summary(
            "run-5",
            disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
            reached=(),
            raw_results=None,
            effective_results=None,
            raw_run_outcome=None,
            effective_run_outcome=None,
            run_abort=RunAbort(
                RunPhase.PRE_RUN,
                None,
                None,
                RunPartialState.NOT_STARTED,
                True,
            ),
        ),
        summary(
            "run-6",
            disposition=BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
            reached=(1,),
            raw_results=(
                CodingTaskResult(1, None, Exhausted(10), "failure-6"),
                CodingTaskResult(2, None, NotReached()),
            ),
            effective_results=(
                EffectiveCodingTaskResult(1, None, Exhausted(10)),
                EffectiveCodingTaskResult(2, None, NotReached()),
            ),
            raw_run_outcome=FailedAt(1, Exhausted(10)),
            effective_run_outcome=EffectiveFailedAt(1, Exhausted(10)),
        ),
    )

    metrics = aggregate_outcome_metrics(
        (completed, green_then_mechanism_failed, failed_between_positions, *excluded),
        task_count=2,
    )

    assert metrics.scheduled_run_count == 6
    assert metrics.scored_run_count == 3
    assert metrics.disposition_counts.infrastructure_invalid == 1
    assert metrics.disposition_counts.benchmark_invalid == 1
    assert metrics.disposition_counts.experiment_contaminated == 1
    assert metrics.scenario_completion_rate.fraction == (1, 3)
    assert metrics.raw_diagnostics.completed_benchmark_run_count == 1
    assert metrics.raw_diagnostics.failed_at_count == 1
    assert metrics.raw_diagnostics.failed_between_positions_count == 1
    assert metrics.raw_diagnostics.completed_prefix_lengths == (2, 0, 1)

    raw_first, raw_second = metrics.raw_diagnostics.by_position
    assert raw_first.completed_count == 2
    assert raw_first.mechanism_failed_count == 1
    assert raw_first.protocol_failed_count == 0
    assert raw_second.completed_count == 1
    assert raw_second.not_reached_count == 2

    first, second = metrics.by_position
    assert first.pass_rate.fraction == (1, 3)
    assert first.reach_rate.fraction == (3, 3)
    assert first.conditional_pass_rate_among_reached.fraction == (1, 3)
    assert first.first_attempt_pass_rate.fraction == (1, 3)
    assert first.completed_count == 1
    assert first.mechanism_failed_count == 1
    assert first.protocol_failed_count == 1
    assert first.attempts_to_green == (1,)

    assert second.pass_rate.fraction == (1, 3)
    assert second.reach_rate.fraction == (1, 3)
    assert second.conditional_pass_rate_among_reached.fraction == (1, 1)
    assert second.first_attempt_pass_rate.fraction == (0, 3)
    assert second.completed_count == 1
    assert second.not_reached_count == 2
    assert second.attempts_to_green == (2,)
