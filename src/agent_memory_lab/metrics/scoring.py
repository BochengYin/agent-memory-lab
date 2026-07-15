"""Validate sealed run summaries against a manifest and aggregate typed scores."""

from __future__ import annotations

from collections import defaultdict

from agent_memory_lab.metrics.efficiency import aggregate_efficiency_metrics
from agent_memory_lab.metrics.outcomes import aggregate_outcome_metrics
from agent_memory_lab.metrics.regression_aggregates import aggregate_regression_metrics
from agent_memory_lab.models.experiment import ExperimentManifest, ScheduledBenchmarkRun
from agent_memory_lab.models.metrics import (
    BenchmarkGroupScore,
    BenchmarkRunSummary,
    ExperimentScore,
    ScoreGroupIdentity,
)
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition
from agent_memory_lab.run_records.summary import (
    RunSummaryWireError,
    validate_benchmark_run_summary_integrity,
)


class ExperimentScoreInputError(ValueError):
    """The sealed summaries do not exactly match the pinned experiment manifest."""


def score_experiment(
    manifest: ExperimentManifest,
    summaries: tuple[BenchmarkRunSummary, ...],
) -> ExperimentScore:
    if type(manifest) is not ExperimentManifest:
        raise TypeError("manifest must be an ExperimentManifest")
    if type(summaries) is not tuple or any(
        type(summary) is not BenchmarkRunSummary for summary in summaries
    ):
        raise TypeError("summaries must be a tuple of BenchmarkRunSummary values")

    expected_by_id = {run.run_id: run for run in manifest.schedule.runs}
    summary_by_id: dict[str, BenchmarkRunSummary] = {}
    for summary in summaries:
        try:
            validate_benchmark_run_summary_integrity(summary)
        except RunSummaryWireError as error:
            raise ExperimentScoreInputError(
                f"run {summary.identity.run_id} summary integrity failed: {error}"
            ) from error
        run_id = summary.identity.run_id
        if run_id in summary_by_id:
            raise ExperimentScoreInputError(f"duplicate run summary: {run_id}")
        summary_by_id[run_id] = summary

    missing = tuple(run_id for run_id in expected_by_id if run_id not in summary_by_id)
    unexpected = tuple(run_id for run_id in summary_by_id if run_id not in expected_by_id)
    if missing or unexpected:
        raise ExperimentScoreInputError(
            f"run summaries must exactly cover the schedule; missing={missing}, "
            f"unexpected={unexpected}"
        )

    variants = {variant.variant_id: variant for variant in manifest.plan.variants}
    pins = {pin.scenario_id: pin for pin in manifest.scenario_content_pins}
    for run_id, scheduled in expected_by_id.items():
        _validate_summary_identity(
            manifest,
            scheduled,
            summary_by_id[run_id],
            mechanism_id=variants[scheduled.variant_id].mechanism_id,
            scenario_content_sha256=pins[scheduled.scenario_id].content_sha256,
            scenario_task_count=pins[scheduled.scenario_id].coding_task_count,
            maximum_attempts=(
                manifest.resolved_policies.attempt_policy.max_attempts_per_coding_task
            ),
        )

    grouped_runs: dict[tuple[str, str, str], list[BenchmarkRunSummary]] = defaultdict(list)
    group_order: list[tuple[str, str, str]] = []
    for scheduled in manifest.schedule.runs:
        key = (
            scheduled.scenario_id,
            scheduled.coding_agent_id,
            scheduled.variant_id,
        )
        if key not in grouped_runs:
            group_order.append(key)
        grouped_runs[key].append(summary_by_id[scheduled.run_id])

    groups: list[BenchmarkGroupScore] = []
    for scenario_id, coding_agent_id, variant_id in group_order:
        runs = tuple(grouped_runs[(scenario_id, coding_agent_id, variant_id)])
        pin = pins[scenario_id]
        variant = variants[variant_id]
        groups.append(
            BenchmarkGroupScore(
                identity=ScoreGroupIdentity(
                    suite_id=manifest.plan.suite_id,
                    suite_version=manifest.plan.suite_version,
                    scenario_id=scenario_id,
                    coding_agent_id=coding_agent_id,
                    variant_id=variant_id,
                    mechanism_id=variant.mechanism_id,
                    variant_role=variant.role,
                    code_state_policy=pin.code_state_policy,
                    scenario_task_count=pin.coding_task_count,
                ),
                run_ids=tuple(run.identity.run_id for run in runs),
                outcomes=aggregate_outcome_metrics(
                    runs,
                    task_count=pin.coding_task_count,
                ),
                regressions=aggregate_regression_metrics(runs),
                efficiency=aggregate_efficiency_metrics(runs),
            )
        )

    return ExperimentScore(
        schema_version=1,
        plan_id=manifest.plan.plan_id,
        policy_source=manifest.resolved_policies.source,
        canonical=manifest.resolved_policies.canonical,
        comparative=manifest.schedule.comparative,
        suite_is_subset=manifest.suite_is_subset,
        scheduled_run_count=len(manifest.schedule.runs),
        groups=tuple(groups),
    )


def _validate_summary_identity(
    manifest: ExperimentManifest,
    scheduled: ScheduledBenchmarkRun,
    summary: BenchmarkRunSummary,
    *,
    mechanism_id: str,
    scenario_content_sha256: str,
    scenario_task_count: int,
    maximum_attempts: int,
) -> None:
    identity = summary.identity
    expected = {
        "run_id": scheduled.run_id,
        "plan_id": manifest.plan.plan_id,
        "suite_id": manifest.plan.suite_id,
        "suite_version": manifest.plan.suite_version,
        "suite_content_sha256": manifest.plan.suite_content_sha256,
        "scenario_id": scheduled.scenario_id,
        "scenario_content_sha256": scenario_content_sha256,
        "coding_agent_id": scheduled.coding_agent_id,
        "variant_id": scheduled.variant_id,
        "mechanism_id": mechanism_id,
        "block_id": scheduled.block_id,
        "repetition": scheduled.repetition,
        "planned_ordinal": scheduled.planned_ordinal,
        "scenario_task_count": scenario_task_count,
    }
    for name, expected_value in expected.items():
        actual = getattr(identity, name)
        if actual != expected_value:
            raise ExperimentScoreInputError(
                f"run {scheduled.run_id} identity field {name} does not match the manifest: "
                f"expected {expected_value!r}, got {actual!r}"
            )

    if any(position > scenario_task_count for position in _marker_positions(summary)):
        raise ExperimentScoreInputError(
            f"run {scheduled.run_id} position markers exceed the pinned task count"
        )
    if summary.disposition is BenchmarkRunDisposition.SCORED:
        if summary.raw_coding_task_results is None or summary.effective_coding_task_results is None:
            raise ExperimentScoreInputError(
                f"Scored run {scheduled.run_id} must retain complete outcomes"
            )
        expected_positions = tuple(range(1, scenario_task_count + 1))
        raw_positions = tuple(result.task_position for result in summary.raw_coding_task_results)
        effective_positions = tuple(
            result.task_position for result in summary.effective_coding_task_results
        )
        if raw_positions != expected_positions or effective_positions != expected_positions:
            raise ExperimentScoreInputError(
                f"Scored run {scheduled.run_id} must cover every pinned task position"
            )
    for comparison in summary.regression_evidence.comparisons:
        if comparison.task_position > scenario_task_count:
            raise ExperimentScoreInputError(
                f"run {scheduled.run_id} regression evidence exceeds the pinned task count"
            )
        if comparison.attempt_number is not None and comparison.attempt_number > maximum_attempts:
            raise ExperimentScoreInputError(
                f"run {scheduled.run_id} regression evidence exceeds AttemptPolicy"
            )


def _marker_positions(summary: BenchmarkRunSummary) -> tuple[int, ...]:
    return (
        *summary.position_markers.reached_positions,
        *summary.position_markers.sealed_positions,
    )
