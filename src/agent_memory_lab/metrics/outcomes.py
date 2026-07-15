"""Aggregate effective CodingTask outcomes under the scored ITT protocol."""

from __future__ import annotations

from collections import Counter

from agent_memory_lab.models.metrics import (
    BenchmarkRunSummary,
    DispositionCounts,
    MetricRate,
    OutcomeMetrics,
    PositionOutcomeMetrics,
    RawOutcomeDiagnostics,
    RawPositionOutcomeCounts,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunOutcome,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    Exhausted,
    FailedAt,
    FailedBetweenPositions,
    MechanismFailed,
    NotReached,
    ProtocolFailed,
)


def aggregate_outcome_metrics(
    runs: tuple[BenchmarkRunSummary, ...],
    *,
    task_count: int,
) -> OutcomeMetrics:
    if (
        type(runs) is not tuple
        or not runs
        or any(type(run) is not BenchmarkRunSummary for run in runs)
    ):
        raise ValueError("runs must be a non-empty tuple of BenchmarkRunSummary values")
    if isinstance(task_count, bool) or not isinstance(task_count, int) or task_count <= 0:
        raise ValueError("task_count must be a positive integer")

    disposition_counter = Counter(run.disposition for run in runs)
    scored_runs = tuple(run for run in runs if run.disposition is BenchmarkRunDisposition.SCORED)
    for run in scored_runs:
        if (
            run.raw_coding_task_results is None
            or run.raw_benchmark_run_outcome is None
            or run.effective_coding_task_results is None
            or run.effective_benchmark_run_outcome is None
        ):
            raise ValueError("every Scored run must provide raw and effective outcomes")
        raw_positions = tuple(result.task_position for result in run.raw_coding_task_results)
        positions = tuple(result.task_position for result in run.effective_coding_task_results)
        expected_positions = tuple(range(1, task_count + 1))
        if raw_positions != expected_positions or positions != expected_positions:
            raise ValueError(
                "every Scored run must provide raw/effective results for all task positions"
            )

    by_position = tuple(
        _position_metrics(scored_runs, task_position) for task_position in range(1, task_count + 1)
    )
    completed_prefix_lengths = tuple(_completed_prefix_length(run) for run in scored_runs)
    completed_run_count = sum(
        isinstance(run.effective_benchmark_run_outcome, EffectiveCompletedBenchmarkRun)
        for run in scored_runs
    )
    return OutcomeMetrics(
        scheduled_run_count=len(runs),
        scored_run_count=len(scored_runs),
        disposition_counts=DispositionCounts(
            scored=disposition_counter[BenchmarkRunDisposition.SCORED],
            infrastructure_invalid=disposition_counter[
                BenchmarkRunDisposition.INFRASTRUCTURE_INVALID
            ],
            benchmark_invalid=disposition_counter[BenchmarkRunDisposition.BENCHMARK_INVALID],
            experiment_contaminated=disposition_counter[
                BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
            ],
        ),
        scenario_completion_rate=MetricRate(completed_run_count, len(scored_runs)),
        completed_prefix_lengths=completed_prefix_lengths,
        by_position=by_position,
        raw_diagnostics=_raw_outcome_diagnostics(scored_runs, task_count),
    )


def _raw_outcome_diagnostics(
    scored_runs: tuple[BenchmarkRunSummary, ...],
    task_count: int,
) -> RawOutcomeDiagnostics:
    raw_run_outcomes = tuple(_raw_run_outcome(run) for run in scored_runs)
    completed_prefix_lengths = tuple(_raw_completed_prefix_length(run) for run in scored_runs)
    by_position = []
    for task_position in range(1, task_count + 1):
        results = tuple(_raw_results(run)[task_position - 1] for run in scored_runs)
        by_position.append(
            RawPositionOutcomeCounts(
                task_position=task_position,
                completed_count=sum(isinstance(result.outcome, Completed) for result in results),
                exhausted_count=sum(isinstance(result.outcome, Exhausted) for result in results),
                mechanism_failed_count=sum(
                    isinstance(result.outcome, MechanismFailed) for result in results
                ),
                protocol_failed_count=sum(
                    isinstance(result.outcome, ProtocolFailed) for result in results
                ),
                not_reached_count=sum(isinstance(result.outcome, NotReached) for result in results),
            )
        )
    return RawOutcomeDiagnostics(
        completed_benchmark_run_count=sum(
            isinstance(outcome, CompletedBenchmarkRun) for outcome in raw_run_outcomes
        ),
        failed_at_count=sum(isinstance(outcome, FailedAt) for outcome in raw_run_outcomes),
        failed_between_positions_count=sum(
            isinstance(outcome, FailedBetweenPositions) for outcome in raw_run_outcomes
        ),
        completed_prefix_lengths=completed_prefix_lengths,
        by_position=tuple(by_position),
    )


def _position_metrics(
    scored_runs: tuple[BenchmarkRunSummary, ...],
    task_position: int,
) -> PositionOutcomeMetrics:
    results = tuple(_effective_results(run)[task_position - 1] for run in scored_runs)
    completed = tuple(result for result in results if isinstance(result.outcome, Completed))
    reached_count = sum(run.position_markers.reached(task_position) for run in scored_runs)
    first_attempt_pass_count = sum(
        isinstance(result.outcome, Completed) and result.first_green_attempt == 1
        for result in results
    )
    attempts_to_green = tuple(
        result.first_green_attempt for result in completed if result.first_green_attempt is not None
    )
    return PositionOutcomeMetrics(
        task_position=task_position,
        pass_rate=MetricRate(len(completed), len(scored_runs)),
        reach_rate=MetricRate(reached_count, len(scored_runs)),
        conditional_pass_rate_among_reached=MetricRate(
            sum(
                isinstance(result.outcome, Completed)
                and run.position_markers.reached(task_position)
                for run, result in zip(scored_runs, results, strict=True)
            ),
            reached_count,
        ),
        first_attempt_pass_rate=MetricRate(
            first_attempt_pass_count,
            len(scored_runs),
        ),
        completed_count=len(completed),
        exhausted_count=sum(isinstance(result.outcome, Exhausted) for result in results),
        mechanism_failed_count=sum(
            isinstance(result.outcome, MechanismFailed) for result in results
        ),
        protocol_failed_count=sum(isinstance(result.outcome, ProtocolFailed) for result in results),
        not_reached_count=sum(isinstance(result.outcome, NotReached) for result in results),
        attempts_to_green=attempts_to_green,
    )


def _completed_prefix_length(run: BenchmarkRunSummary) -> int:
    length = 0
    for result in _effective_results(run):
        if not isinstance(result.outcome, Completed):
            break
        length += 1
    return length


def _raw_completed_prefix_length(run: BenchmarkRunSummary) -> int:
    length = 0
    for result in _raw_results(run):
        if not isinstance(result.outcome, Completed):
            break
        length += 1
    return length


def _raw_results(run: BenchmarkRunSummary) -> tuple[CodingTaskResult, ...]:
    results = run.raw_coding_task_results
    if results is None:
        raise ValueError("Scored run is missing raw CodingTask outcomes")
    return results


def _raw_run_outcome(run: BenchmarkRunSummary) -> BenchmarkRunOutcome:
    outcome = run.raw_benchmark_run_outcome
    if outcome is None:
        raise ValueError("Scored run is missing raw BenchmarkRun outcome")
    return outcome


def _effective_results(run: BenchmarkRunSummary) -> tuple[EffectiveCodingTaskResult, ...]:
    results = run.effective_coding_task_results
    if results is None:
        raise ValueError("Scored run is missing effective CodingTask outcomes")
    return results
