from __future__ import annotations

from agent_memory_lab.metrics.regression_aggregates import aggregate_regression_metrics
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.metrics import (
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    RegressionComparisonEvidence,
    RegressionComparisonKind,
    RegressionEpisodeEvidence,
    RegressionEpisodeOutcome,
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
    IncidentActor,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from tests.helpers.run_record_sources import synthetic_run_record_source_seal

PARTITIONS = frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN})


def comparison(
    kind: RegressionComparisonKind,
    *,
    comparable: frozenset[GuardVisibility] = PARTITIONS,
    introduced: frozenset[GuardVisibility] = frozenset(),
    attempt_number: int | None = None,
) -> RegressionComparisonEvidence:
    return RegressionComparisonEvidence(
        kind=kind,
        task_position=1,
        attempt_number=attempt_number,
        required_partitions=PARTITIONS,
        comparable_partitions=comparable,
        introduced_partitions=introduced,
    )


def episode(
    episode_id: str,
    visibility: GuardVisibility,
    outcome: RegressionEpisodeOutcome,
    recovery_attempts: int | None = None,
) -> RegressionEpisodeEvidence:
    return RegressionEpisodeEvidence(
        episode_id=episode_id,
        visibility=visibility,
        outcome=outcome,
        recovery_attempts=recovery_attempts,
    )


def run_summary(
    ordinal: int,
    regression_evidence: RunRegressionEvidence,
    *,
    disposition: BenchmarkRunDisposition = BenchmarkRunDisposition.SCORED,
) -> BenchmarkRunSummary:
    run_id = f"run-{ordinal}"
    excluded = disposition is not BenchmarkRunDisposition.SCORED
    excluded_actor = {
        BenchmarkRunDisposition.INFRASTRUCTURE_INVALID: IncidentActor.INFRASTRUCTURE,
        BenchmarkRunDisposition.BENCHMARK_INVALID: IncidentActor.BENCHMARK,
        BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED: IncidentActor.EXPERIMENT,
    }.get(disposition)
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
            block_id=f"block-{ordinal}",
            repetition=ordinal,
            planned_ordinal=ordinal,
            scenario_task_count=1,
        ),
        record_source_seal=synthetic_run_record_source_seal(f"source-{run_id}"),
        disposition=disposition,
        audit_verdict=MemoryAuditVerdict(
            benchmark_run_id=run_id,
            status=(
                MemoryAuditStatus.CONTAMINATED
                if disposition is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
                else MemoryAuditStatus.RECORD_INVALID if excluded else MemoryAuditStatus.CLEAN
            ),
            actor=excluded_actor if excluded else None,
            disposition=disposition,
            earliest_affected_task_position=(
                1 if disposition is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED else None
            ),
            reason="synthetic excluded run" if excluded else None,
        ),
        position_markers=(
            RunPositionMarkers((), ()) if excluded else RunPositionMarkers((1,), (1,))
        ),
        raw_coding_task_results=(None if excluded else (CodingTaskResult(1, 1, Completed()),)),
        raw_benchmark_run_outcome=None if excluded else CompletedBenchmarkRun(),
        effective_coding_task_results=(
            None if excluded else (EffectiveCodingTaskResult(1, 1, Completed()),)
        ),
        effective_benchmark_run_outcome=(None if excluded else EffectiveCompletedBenchmarkRun()),
        regression_evidence=regression_evidence,
        run_abort=(
            RunAbort(
                RunPhase.PRE_RUN,
                None,
                None,
                RunPartialState.NOT_STARTED,
                True,
            )
            if excluded
            else None
        ),
    )


def test_regression_metrics_keep_sources_separate_and_incomplete_is_not_free() -> None:
    visible_regression = run_summary(
        1,
        RunRegressionEvidence(
            comparisons=(
                comparison(RegressionComparisonKind.SETUP),
                comparison(
                    RegressionComparisonKind.ATTEMPT,
                    introduced=frozenset({GuardVisibility.VISIBLE}),
                    attempt_number=1,
                ),
                comparison(
                    RegressionComparisonKind.ATTEMPT,
                    attempt_number=2,
                ),
            ),
            coverage_incomplete_guard_ids=(),
            persistent_visible_count=1,
            persistent_hidden_count=0,
            episodes=(
                episode(
                    "visible-recovered",
                    GuardVisibility.VISIBLE,
                    RegressionEpisodeOutcome.RECOVERED,
                    2,
                ),
                episode(
                    "hidden-recovered",
                    GuardVisibility.HIDDEN,
                    RegressionEpisodeOutcome.RECOVERED,
                    1,
                ),
                episode(
                    "visible-persistent-one",
                    GuardVisibility.VISIBLE,
                    RegressionEpisodeOutcome.PERSISTENT,
                ),
            ),
        ),
    )
    setup_regression_and_missing_hidden = run_summary(
        2,
        RunRegressionEvidence(
            comparisons=(
                comparison(
                    RegressionComparisonKind.SETUP,
                    introduced=frozenset({GuardVisibility.HIDDEN}),
                ),
                comparison(
                    RegressionComparisonKind.ATTEMPT,
                    comparable=frozenset({GuardVisibility.VISIBLE}),
                    attempt_number=1,
                ),
            ),
            coverage_incomplete_guard_ids=("hidden-guard",),
            persistent_visible_count=1,
            persistent_hidden_count=1,
            episodes=(
                episode(
                    "visible-persistent",
                    GuardVisibility.VISIBLE,
                    RegressionEpisodeOutcome.PERSISTENT,
                ),
                episode(
                    "hidden-unknown",
                    GuardVisibility.HIDDEN,
                    RegressionEpisodeOutcome.RECOVERY_UNKNOWN,
                ),
            ),
        ),
    )
    known_visible_regression_with_missing_hidden = run_summary(
        3,
        RunRegressionEvidence(
            comparisons=(
                comparison(RegressionComparisonKind.SETUP),
                comparison(
                    RegressionComparisonKind.ATTEMPT,
                    comparable=frozenset({GuardVisibility.VISIBLE}),
                    introduced=frozenset({GuardVisibility.VISIBLE}),
                    attempt_number=1,
                ),
            ),
            coverage_incomplete_guard_ids=("hidden-guard",),
            persistent_visible_count=0,
            persistent_hidden_count=2,
            episodes=(
                episode(
                    "hidden-reset",
                    GuardVisibility.HIDDEN,
                    RegressionEpisodeOutcome.RESET_BOUNDARY,
                ),
                episode(
                    "hidden-persistent-one",
                    GuardVisibility.HIDDEN,
                    RegressionEpisodeOutcome.PERSISTENT,
                ),
                episode(
                    "hidden-persistent-two",
                    GuardVisibility.HIDDEN,
                    RegressionEpisodeOutcome.PERSISTENT,
                ),
            ),
        ),
    )
    regression_free = run_summary(
        4,
        RunRegressionEvidence(
            comparisons=(
                comparison(RegressionComparisonKind.SETUP),
                comparison(
                    RegressionComparisonKind.ATTEMPT,
                    attempt_number=1,
                ),
            ),
            coverage_incomplete_guard_ids=(),
            persistent_visible_count=0,
            persistent_hidden_count=0,
            episodes=(
                episode(
                    "visible-retired",
                    GuardVisibility.VISIBLE,
                    RegressionEpisodeOutcome.GUARD_RETIRED,
                ),
            ),
        ),
    )
    excluded = run_summary(
        5,
        RunRegressionEvidence(
            comparisons=(
                comparison(
                    RegressionComparisonKind.ATTEMPT,
                    introduced=PARTITIONS,
                    attempt_number=1,
                ),
            ),
            coverage_incomplete_guard_ids=(),
            persistent_visible_count=9,
            persistent_hidden_count=9,
            episodes=(
                episode(
                    "excluded-visible-recovered",
                    GuardVisibility.VISIBLE,
                    RegressionEpisodeOutcome.RECOVERED,
                    9,
                ),
            ),
        ),
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
    )

    metrics = aggregate_regression_metrics(
        (
            visible_regression,
            setup_regression_and_missing_hidden,
            known_visible_regression_with_missing_hidden,
            regression_free,
            excluded,
        )
    )

    assert metrics.setup_regression_run_rate.visible.fraction == (0, 4)
    assert metrics.setup_regression_run_rate.hidden.fraction == (1, 4)
    assert metrics.setup_regression_run_rate.any_source.fraction == (1, 4)
    assert metrics.regression_introducing_attempt_rate.visible.fraction == (2, 5)
    assert metrics.regression_introducing_attempt_rate.hidden.fraction == (0, 3)
    assert metrics.regression_introducing_attempt_rate.any_source.fraction == (2, 4)
    assert metrics.regression_coverage_incomplete_run_rate.fraction == (2, 4)
    assert metrics.regression_free_run_rate.fraction == (1, 4)
    assert metrics.persistent_visible_count == 2
    assert metrics.persistent_hidden_count == 3
    assert metrics.visible_recovery_rate.fraction == (1, 4)
    assert metrics.hidden_recovery_rate.fraction == (1, 5)
    assert metrics.visible_recovery_unknown_count == 0
    assert metrics.hidden_recovery_unknown_count == 1
    assert metrics.visible_attempts_to_recovery == (2,)
    assert metrics.hidden_attempts_to_recovery == (1,)
