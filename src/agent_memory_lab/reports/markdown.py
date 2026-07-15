"""Human-readable report that keeps denominators and evidence gaps visible."""

from __future__ import annotations

from decimal import Decimal

from agent_memory_lab.models.metrics import ExperimentScore, MetricRate


def render_markdown_report(score: ExperimentScore) -> str:
    if type(score) is not ExperimentScore:
        raise TypeError("score must be an ExperimentScore")
    lines = [
        f"# Agent Memory Lab score: {score.plan_id}",
        "",
        "Primary ITT metrics below use effective CodingTask outcomes. Raw outcomes are "
        "shown only as diagnostics; dispositions remain separate.",
        "",
        (
            f"Policy source: {score.policy_source.value}; "
            f"Canonical: {_yes_no(score.canonical)}; "
            f"Comparative: {_yes_no(score.comparative)}"
        ),
        f"Suite coverage: {'subset' if score.suite_is_subset else 'full'}",
    ]
    for group in score.groups:
        identity = group.identity
        outcomes = group.outcomes
        regressions = group.regressions
        efficiency = group.efficiency
        lines.extend(
            [
                "",
                (
                    f"## {identity.scenario_id} / {identity.coding_agent_id} / "
                    f"{identity.variant_id} ({identity.mechanism_id})"
                ),
                "",
                (
                    f"Variant role: {identity.variant_role.value}; "
                    f"Code-state policy: {identity.code_state_policy.value}"
                ),
                (
                    f"Scored ITT: {outcomes.scored_run_count} / "
                    f"{outcomes.scheduled_run_count} scheduled"
                ),
                (
                    "EffectiveScenarioCompletionRate: "
                    f"{_fraction(outcomes.scenario_completion_rate)}"
                ),
                (
                    "EffectiveOrderedCodingTaskProgress (completed prefix lengths): "
                    f"{_integer_values(outcomes.completed_prefix_lengths)}"
                ),
                (
                    "Dispositions: "
                    f"Scored={outcomes.disposition_counts.scored}; "
                    f"InfrastructureInvalid="
                    f"{outcomes.disposition_counts.infrastructure_invalid}; "
                    f"BenchmarkInvalid={outcomes.disposition_counts.benchmark_invalid}; "
                    f"ExperimentContaminated="
                    f"{outcomes.disposition_counts.experiment_contaminated}"
                ),
                "",
                "### Raw outcome diagnostics (Scored runs only)",
                "",
                (
                    "Raw BenchmarkRun outcomes: "
                    f"Completed={outcomes.raw_diagnostics.completed_benchmark_run_count}; "
                    f"FailedAt={outcomes.raw_diagnostics.failed_at_count}; "
                    "FailedBetweenPositions="
                    f"{outcomes.raw_diagnostics.failed_between_positions_count}"
                ),
                (
                    "Raw ordered completed prefix lengths: "
                    f"{_integer_values(outcomes.raw_diagnostics.completed_prefix_lengths)}"
                ),
            ]
        )
        for position in outcomes.by_position:
            raw_position = outcomes.raw_diagnostics.by_position[position.task_position - 1]
            attempts = ", ".join(str(value) for value in position.attempts_to_green)
            lines.extend(
                [
                    "",
                    f"### CodingTask position {position.task_position}",
                    "",
                    (
                        f"EffectivePassRate {_fraction(position.pass_rate)}; "
                        "EffectiveFirstAttemptPassRate "
                        f"{_fraction(position.first_attempt_pass_rate)}"
                    ),
                    (
                        f"ReachRate (PositionReached markers) {_fraction(position.reach_rate)}; "
                        "EffectiveConditionalPassRateAmongReached "
                        f"{_fraction(position.conditional_pass_rate_among_reached)}"
                    ),
                    (
                        "Effective outcomes: "
                        f"Completed={position.completed_count}; "
                        f"Exhausted={position.exhausted_count}; "
                        f"MechanismFailed={position.mechanism_failed_count}; "
                        f"ProtocolFailed={position.protocol_failed_count}; "
                        f"NotReached={position.not_reached_count}"
                    ),
                    f"Effective AttemptsToGreen (Completed only): {attempts or 'none'}",
                    (
                        "Raw outcomes: "
                        f"Completed={raw_position.completed_count}; "
                        f"Exhausted={raw_position.exhausted_count}; "
                        f"MechanismFailed={raw_position.mechanism_failed_count}; "
                        f"ProtocolFailed={raw_position.protocol_failed_count}; "
                        f"NotReached={raw_position.not_reached_count}"
                    ),
                ]
            )
        lines.extend(
            [
                "",
                "### Regression evidence",
                "",
                (
                    "Regression coverage incomplete runs: "
                    f"{_fraction(regressions.regression_coverage_incomplete_run_rate)}"
                ),
                (
                    "Regression-free runs (complete coverage only): "
                    f"{_fraction(regressions.regression_free_run_rate)}"
                ),
                (
                    "Setup regression runs visible/hidden/any: "
                    f"{_fraction(regressions.setup_regression_run_rate.visible)} / "
                    f"{_fraction(regressions.setup_regression_run_rate.hidden)} / "
                    f"{_fraction(regressions.setup_regression_run_rate.any_source)}"
                ),
                (
                    "Regression-introducing Attempts visible/hidden/any: "
                    f"{_fraction(regressions.regression_introducing_attempt_rate.visible)} / "
                    f"{_fraction(regressions.regression_introducing_attempt_rate.hidden)} / "
                    f"{_fraction(regressions.regression_introducing_attempt_rate.any_source)}"
                ),
                (
                    "Persistent regression episodes visible/hidden: "
                    f"{regressions.persistent_visible_count} / "
                    f"{regressions.persistent_hidden_count}"
                ),
                (
                    "Regression recovery rate visible/hidden: "
                    f"{_fraction(regressions.visible_recovery_rate)} / "
                    f"{_fraction(regressions.hidden_recovery_rate)}"
                ),
                (
                    "Recovery-unknown episodes visible/hidden: "
                    f"{regressions.visible_recovery_unknown_count} / "
                    f"{regressions.hidden_recovery_unknown_count}"
                ),
                (
                    "AttemptsToRecovery visible: "
                    f"{_integer_values(regressions.visible_attempts_to_recovery)}"
                ),
                (
                    "AttemptsToRecovery hidden: "
                    f"{_integer_values(regressions.hidden_attempts_to_recovery)}"
                ),
                "",
                "### Efficiency",
                "",
                _observed_total_line(
                    "Agent model turns",
                    efficiency.agent_model_turn_count_total,
                    efficiency.model_turn_observation_rate,
                ),
                _observed_total_line(
                    "Agent tool actions",
                    efficiency.agent_tool_action_count_total,
                    efficiency.tool_action_observation_rate,
                ),
                _observed_total_line(
                    "Total token usage",
                    efficiency.total_token_usage,
                    efficiency.token_usage_observation_rate,
                ),
                _latency_line(
                    efficiency.end_to_end_latency_seconds,
                    efficiency.latency_observation_rate,
                ),
                _monetary_cost_line(efficiency.total_cost_usd, efficiency.cost_observation_rate),
            ]
        )
    return "\n".join(lines) + "\n"


def _fraction(rate: MetricRate) -> str:
    return f"{rate.numerator}/{rate.denominator}"


def _integer_values(values: tuple[int, ...]) -> str:
    return ", ".join(str(value) for value in values) or "none"


def _observed_total_line(
    label: str,
    total: int | None,
    coverage: MetricRate,
) -> str:
    if total is None:
        return f"{label}: unavailable (coverage {_fraction(coverage)})"
    return f"{label}: {total} (coverage {_fraction(coverage)})"


def _monetary_cost_line(
    cost: Decimal | None,
    coverage: MetricRate,
) -> str:
    if cost is None:
        return f"Observed monetary cost: unavailable (coverage {_fraction(coverage)})"
    return f"Observed monetary cost: ${cost} (coverage {_fraction(coverage)})"


def _latency_line(latency: float | None, coverage: MetricRate) -> str:
    if latency is None:
        return f"End-to-end latency: unavailable (coverage {_fraction(coverage)})"
    return f"End-to-end latency: {latency:g} seconds (coverage {_fraction(coverage)})"


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"
