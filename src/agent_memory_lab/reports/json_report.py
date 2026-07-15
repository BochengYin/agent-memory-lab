"""Explicit JSON wire renderer for an ExperimentScore."""

from __future__ import annotations

import json
from typing import Any

from agent_memory_lab.models.metrics import (
    BenchmarkGroupScore,
    DispositionCounts,
    EfficiencyMetrics,
    ExperimentScore,
    MetricRate,
    OutcomeMetrics,
    PositionOutcomeMetrics,
    RawOutcomeDiagnostics,
    RawPositionOutcomeCounts,
    RegressionMetrics,
    SourceSeparatedRates,
)


def render_json_report(score: ExperimentScore) -> str:
    if type(score) is not ExperimentScore:
        raise TypeError("score must be an ExperimentScore")
    return (
        json.dumps(
            _score_json(score),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )


def _score_json(score: ExperimentScore) -> dict[str, Any]:
    return {
        "schema_version": score.schema_version,
        "plan_id": score.plan_id,
        "policy_source": score.policy_source.value,
        "canonical": score.canonical,
        "comparative": score.comparative,
        "suite_is_subset": score.suite_is_subset,
        "scheduled_run_count": score.scheduled_run_count,
        "groups": [_group_json(group) for group in score.groups],
    }


def _group_json(group: BenchmarkGroupScore) -> dict[str, Any]:
    identity = group.identity
    return {
        "identity": {
            "suite_id": identity.suite_id,
            "suite_version": identity.suite_version,
            "scenario_id": identity.scenario_id,
            "coding_agent_id": identity.coding_agent_id,
            "variant_id": identity.variant_id,
            "mechanism_id": identity.mechanism_id,
            "variant_role": identity.variant_role.value,
            "code_state_policy": identity.code_state_policy.value,
            "scenario_task_count": identity.scenario_task_count,
        },
        "run_ids": list(group.run_ids),
        "outcomes": _outcomes_json(group.outcomes),
        "regressions": _regressions_json(group.regressions),
        "efficiency": _efficiency_json(group.efficiency),
    }


def _rate_json(rate: MetricRate) -> dict[str, Any]:
    return {
        "numerator": rate.numerator,
        "denominator": rate.denominator,
        "fraction": list(rate.fraction),
        "value": rate.value,
    }


def _dispositions_json(counts: DispositionCounts) -> dict[str, int]:
    return {
        "scored": counts.scored,
        "infrastructure_invalid": counts.infrastructure_invalid,
        "benchmark_invalid": counts.benchmark_invalid,
        "experiment_contaminated": counts.experiment_contaminated,
    }


def _position_json(position: PositionOutcomeMetrics) -> dict[str, Any]:
    return {
        "task_position": position.task_position,
        "pass_rate": _rate_json(position.pass_rate),
        "reach_rate": _rate_json(position.reach_rate),
        "conditional_pass_rate_among_reached": _rate_json(
            position.conditional_pass_rate_among_reached
        ),
        "first_attempt_pass_rate": _rate_json(position.first_attempt_pass_rate),
        "outcome_counts": {
            "completed": position.completed_count,
            "exhausted": position.exhausted_count,
            "mechanism_failed": position.mechanism_failed_count,
            "protocol_failed": position.protocol_failed_count,
            "not_reached": position.not_reached_count,
        },
        "attempts_to_green": list(position.attempts_to_green),
    }


def _outcomes_json(metrics: OutcomeMetrics) -> dict[str, Any]:
    return {
        "primary_basis": "effective",
        "scheduled_run_count": metrics.scheduled_run_count,
        "scored_run_count": metrics.scored_run_count,
        "disposition_counts": _dispositions_json(metrics.disposition_counts),
        "scenario_completion_rate": _rate_json(metrics.scenario_completion_rate),
        "completed_prefix_lengths": list(metrics.completed_prefix_lengths),
        "by_position": [_position_json(position) for position in metrics.by_position],
        "raw_diagnostics": _raw_diagnostics_json(metrics.raw_diagnostics),
    }


def _raw_diagnostics_json(diagnostics: RawOutcomeDiagnostics) -> dict[str, Any]:
    return {
        "benchmark_run_outcome_counts": {
            "completed": diagnostics.completed_benchmark_run_count,
            "failed_at": diagnostics.failed_at_count,
            "failed_between_positions": diagnostics.failed_between_positions_count,
        },
        "completed_prefix_lengths": list(diagnostics.completed_prefix_lengths),
        "by_position": [_raw_position_json(position) for position in diagnostics.by_position],
    }


def _raw_position_json(position: RawPositionOutcomeCounts) -> dict[str, Any]:
    return {
        "task_position": position.task_position,
        "outcome_counts": {
            "completed": position.completed_count,
            "exhausted": position.exhausted_count,
            "mechanism_failed": position.mechanism_failed_count,
            "protocol_failed": position.protocol_failed_count,
            "not_reached": position.not_reached_count,
        },
    }


def _source_rates_json(rates: SourceSeparatedRates) -> dict[str, Any]:
    return {
        "visible": _rate_json(rates.visible),
        "hidden": _rate_json(rates.hidden),
        "any_source": _rate_json(rates.any_source),
    }


def _regressions_json(metrics: RegressionMetrics) -> dict[str, Any]:
    return {
        "scored_run_count": metrics.scored_run_count,
        "setup_regression_run_rate": _source_rates_json(metrics.setup_regression_run_rate),
        "regression_introducing_attempt_rate": _source_rates_json(
            metrics.regression_introducing_attempt_rate
        ),
        "regression_free_run_rate": _rate_json(metrics.regression_free_run_rate),
        "coverage_incomplete_run_rate": _rate_json(metrics.regression_coverage_incomplete_run_rate),
        "persistent_visible_count": metrics.persistent_visible_count,
        "persistent_hidden_count": metrics.persistent_hidden_count,
        "visible_recovery_rate": _rate_json(metrics.visible_recovery_rate),
        "hidden_recovery_rate": _rate_json(metrics.hidden_recovery_rate),
        "visible_recovery_unknown_count": (metrics.visible_recovery_unknown_count),
        "hidden_recovery_unknown_count": (metrics.hidden_recovery_unknown_count),
        "visible_attempts_to_recovery": list(metrics.visible_attempts_to_recovery),
        "hidden_attempts_to_recovery": list(metrics.hidden_attempts_to_recovery),
    }


def _efficiency_json(metrics: EfficiencyMetrics) -> dict[str, Any]:
    return {
        "scored_run_count": metrics.scored_run_count,
        "agent_model_turn_count_total": metrics.agent_model_turn_count_total,
        "model_turn_observation_rate": _rate_json(metrics.model_turn_observation_rate),
        "agent_tool_action_count_total": metrics.agent_tool_action_count_total,
        "tool_action_observation_rate": _rate_json(metrics.tool_action_observation_rate),
        "total_token_usage": metrics.total_token_usage,
        "token_usage_observation_rate": _rate_json(metrics.token_usage_observation_rate),
        "end_to_end_latency_seconds": metrics.end_to_end_latency_seconds,
        "latency_observation_rate": _rate_json(metrics.latency_observation_rate),
        "total_cost_usd": (None if metrics.total_cost_usd is None else str(metrics.total_cost_usd)),
        "cost_observation_rate": _rate_json(metrics.cost_observation_rate),
    }
