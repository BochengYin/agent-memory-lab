"""Aggregate source-separated regression evidence without treating gaps as safety."""

from __future__ import annotations

from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.metrics import (
    BenchmarkRunSummary,
    MetricRate,
    RegressionComparisonEvidence,
    RegressionComparisonKind,
    RegressionEpisodeEvidence,
    RegressionEpisodeOutcome,
    RegressionMetrics,
    SourceSeparatedRates,
)
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition


def aggregate_regression_metrics(
    runs: tuple[BenchmarkRunSummary, ...],
) -> RegressionMetrics:
    if (
        type(runs) is not tuple
        or not runs
        or any(type(run) is not BenchmarkRunSummary for run in runs)
    ):
        raise ValueError("runs must be a non-empty tuple of BenchmarkRunSummary values")
    scored_runs = tuple(run for run in runs if run.disposition is BenchmarkRunDisposition.SCORED)
    setup_comparisons_by_run = tuple(
        tuple(
            comparison
            for comparison in run.regression_evidence.comparisons
            if comparison.kind is RegressionComparisonKind.SETUP
        )
        for run in scored_runs
    )
    attempt_comparisons = tuple(
        comparison
        for run in scored_runs
        for comparison in run.regression_evidence.comparisons
        if comparison.kind is RegressionComparisonKind.ATTEMPT
    )
    episodes = tuple(episode for run in scored_runs for episode in run.regression_evidence.episodes)
    visible_episodes = _source_episodes(episodes, GuardVisibility.VISIBLE)
    hidden_episodes = _source_episodes(episodes, GuardVisibility.HIDDEN)
    return RegressionMetrics(
        scored_run_count=len(scored_runs),
        setup_regression_run_rate=SourceSeparatedRates(
            visible=MetricRate(
                _runs_with_setup_regression(
                    setup_comparisons_by_run,
                    GuardVisibility.VISIBLE,
                ),
                len(scored_runs),
            ),
            hidden=MetricRate(
                _runs_with_setup_regression(
                    setup_comparisons_by_run,
                    GuardVisibility.HIDDEN,
                ),
                len(scored_runs),
            ),
            any_source=MetricRate(
                sum(
                    any(comparison.introduced_partitions for comparison in comparisons)
                    for comparisons in setup_comparisons_by_run
                ),
                len(scored_runs),
            ),
        ),
        regression_introducing_attempt_rate=SourceSeparatedRates(
            visible=_source_attempt_rate(
                attempt_comparisons,
                GuardVisibility.VISIBLE,
            ),
            hidden=_source_attempt_rate(
                attempt_comparisons,
                GuardVisibility.HIDDEN,
            ),
            any_source=_any_source_attempt_rate(attempt_comparisons),
        ),
        regression_free_run_rate=MetricRate(
            sum(run.regression_evidence.regression_free for run in scored_runs),
            len(scored_runs),
        ),
        regression_coverage_incomplete_run_rate=MetricRate(
            sum(run.regression_evidence.coverage_incomplete for run in scored_runs),
            len(scored_runs),
        ),
        persistent_visible_count=sum(
            run.regression_evidence.persistent_visible_count for run in scored_runs
        ),
        persistent_hidden_count=sum(
            run.regression_evidence.persistent_hidden_count for run in scored_runs
        ),
        visible_recovery_rate=_recovery_rate(visible_episodes),
        hidden_recovery_rate=_recovery_rate(hidden_episodes),
        visible_recovery_unknown_count=_recovery_unknown_count(visible_episodes),
        hidden_recovery_unknown_count=_recovery_unknown_count(hidden_episodes),
        visible_attempts_to_recovery=_attempts_to_recovery(visible_episodes),
        hidden_attempts_to_recovery=_attempts_to_recovery(hidden_episodes),
    )


def _runs_with_setup_regression(
    comparisons_by_run: tuple[tuple[RegressionComparisonEvidence, ...], ...],
    visibility: GuardVisibility,
) -> int:
    return sum(
        any(visibility in comparison.introduced_partitions for comparison in comparisons)
        for comparisons in comparisons_by_run
    )


def _source_attempt_rate(
    comparisons: tuple[RegressionComparisonEvidence, ...],
    visibility: GuardVisibility,
) -> MetricRate:
    comparable = tuple(
        comparison for comparison in comparisons if visibility in comparison.comparable_partitions
    )
    return MetricRate(
        sum(visibility in comparison.introduced_partitions for comparison in comparable),
        len(comparable),
    )


def _any_source_attempt_rate(
    comparisons: tuple[RegressionComparisonEvidence, ...],
) -> MetricRate:
    known = tuple(
        comparison
        for comparison in comparisons
        if comparison.introduced_partitions or comparison.fully_comparable
    )
    return MetricRate(
        sum(bool(comparison.introduced_partitions) for comparison in known),
        len(known),
    )


def _source_episodes(
    episodes: tuple[RegressionEpisodeEvidence, ...],
    visibility: GuardVisibility,
) -> tuple[RegressionEpisodeEvidence, ...]:
    return tuple(episode for episode in episodes if episode.visibility is visibility)


def _recovery_rate(
    episodes: tuple[RegressionEpisodeEvidence, ...],
) -> MetricRate:
    return MetricRate(
        sum(episode.outcome is RegressionEpisodeOutcome.RECOVERED for episode in episodes),
        len(episodes),
    )


def _attempts_to_recovery(
    episodes: tuple[RegressionEpisodeEvidence, ...],
) -> tuple[int, ...]:
    return tuple(
        episode.recovery_attempts
        for episode in episodes
        if episode.outcome is RegressionEpisodeOutcome.RECOVERED
        and episode.recovery_attempts is not None
    )


def _recovery_unknown_count(
    episodes: tuple[RegressionEpisodeEvidence, ...],
) -> int:
    return sum(episode.outcome is RegressionEpisodeOutcome.RECOVERY_UNKNOWN for episode in episodes)
