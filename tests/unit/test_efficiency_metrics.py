from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from agent_memory_lab.metrics.efficiency import (
    aggregate_efficiency_metrics,
    derive_run_efficiency_evidence,
)
from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
)
from agent_memory_lab.models.execution import AgentPhaseUsageEvidence
from agent_memory_lab.models.metrics import (
    AgentPhaseEfficiencyEvidence,
    RunEfficiencyEvidence,
    RunRegressionEvidence,
)
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition
from tests.unit.test_regression_aggregate_metrics import run_summary


def test_efficiency_metrics_preserve_scored_totals_and_cost_coverage() -> None:
    first = replace(
        run_summary(1, RunRegressionEvidence.empty()),
        efficiency_evidence=RunEfficiencyEvidence(
            agent_model_turn_count=3,
            agent_tool_action_count=7,
            total_token_usage=1200,
            end_to_end_latency_seconds=90.5,
            total_cost_usd=Decimal("1.25"),
        ),
    )
    second = replace(
        run_summary(2, RunRegressionEvidence.empty()),
        efficiency_evidence=RunEfficiencyEvidence(
            agent_model_turn_count=4,
            agent_tool_action_count=9,
            total_token_usage=1800,
            end_to_end_latency_seconds=109.5,
            total_cost_usd=None,
        ),
    )
    excluded = replace(
        run_summary(
            3,
            RunRegressionEvidence.empty(),
            disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
        ),
        efficiency_evidence=RunEfficiencyEvidence(
            agent_model_turn_count=99,
            agent_tool_action_count=99,
            total_token_usage=99999,
            end_to_end_latency_seconds=999.0,
            total_cost_usd=Decimal("999"),
        ),
    )

    metrics = aggregate_efficiency_metrics((first, second, excluded))

    assert metrics.scored_run_count == 2
    assert metrics.agent_model_turn_count_total == 7
    assert metrics.agent_tool_action_count_total == 16
    assert metrics.total_token_usage == 3000
    assert metrics.end_to_end_latency_seconds == 200.0
    assert metrics.model_turn_observation_rate.fraction == (2, 2)
    assert metrics.tool_action_observation_rate.fraction == (2, 2)
    assert metrics.token_usage_observation_rate.fraction == (2, 2)
    assert metrics.latency_observation_rate.fraction == (2, 2)
    assert metrics.total_cost_usd is None
    assert metrics.cost_observation_rate.fraction == (1, 2)

    unobserved = aggregate_efficiency_metrics((second,))
    assert unobserved.total_cost_usd is None
    assert unobserved.cost_observation_rate.fraction == (0, 1)


def test_efficiency_totals_fail_closed_when_one_scored_run_is_unobserved() -> None:
    observed = replace(
        run_summary(1, RunRegressionEvidence.empty()),
        efficiency_evidence=RunEfficiencyEvidence(3, 7, 1200, 90.5, None),
    )
    partially_unobserved = replace(
        run_summary(2, RunRegressionEvidence.empty()),
        efficiency_evidence=RunEfficiencyEvidence(None, None, None, None, None),
    )

    metrics = aggregate_efficiency_metrics((observed, partially_unobserved))

    assert metrics.agent_model_turn_count_total is None
    assert metrics.agent_tool_action_count_total is None
    assert metrics.total_token_usage is None
    assert metrics.end_to_end_latency_seconds is None
    assert metrics.model_turn_observation_rate.fraction == (1, 2)
    assert metrics.tool_action_observation_rate.fraction == (1, 2)
    assert metrics.token_usage_observation_rate.fraction == (1, 2)
    assert metrics.latency_observation_rate.fraction == (1, 2)


def test_efficiency_preserves_an_authoritatively_observed_zero() -> None:
    zero = replace(
        run_summary(1, RunRegressionEvidence.empty()),
        efficiency_evidence=RunEfficiencyEvidence(
            0,
            0,
            0,
            0.0,
            Decimal("0"),
        ),
    )

    metrics = aggregate_efficiency_metrics((zero,))

    assert metrics.agent_model_turn_count_total == 0
    assert metrics.agent_tool_action_count_total == 0
    assert metrics.total_token_usage == 0
    assert metrics.end_to_end_latency_seconds == 0
    assert metrics.total_cost_usd == Decimal("0")
    assert metrics.model_turn_observation_rate.fraction == (1, 1)
    assert metrics.cost_observation_rate.fraction == (1, 1)


def test_efficiency_does_not_invent_zero_when_no_runs_are_scored() -> None:
    excluded = replace(
        run_summary(
            1,
            RunRegressionEvidence.empty(),
            disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
        ),
        efficiency_evidence=RunEfficiencyEvidence(9, 9, 9, 9.0, Decimal("9")),
    )

    metrics = aggregate_efficiency_metrics((excluded,))

    assert metrics.scored_run_count == 0
    assert metrics.agent_model_turn_count_total is None
    assert metrics.agent_tool_action_count_total is None
    assert metrics.total_token_usage is None
    assert metrics.end_to_end_latency_seconds is None
    assert metrics.total_cost_usd is None
    assert metrics.model_turn_observation_rate.fraction == (0, 0)


def test_run_efficiency_requires_complete_observation_across_all_attempts() -> None:
    evidence = derive_run_efficiency_evidence(
        (
            AgentPhaseEfficiencyEvidence("record-1", "attempt-1", 2, 3, 100),
            AgentPhaseEfficiencyEvidence("record-2", "attempt-2", None, 4, None),
        )
    )

    assert evidence.agent_model_turn_count is None
    assert evidence.agent_tool_action_count == 7
    assert evidence.total_token_usage is None
    assert evidence.end_to_end_latency_seconds is None
    assert evidence.total_cost_usd is None


def test_phase_fallback_values_are_explicitly_unobserved() -> None:
    timeout = AgentPhaseResult(
        "session-1",
        "attempt-1",
        AgentPhaseTerminationReason.TIMEOUT,
    )
    placeholder_usage = AgentPhaseUsageEvidence()

    assert timeout.model_turn_count == 0
    assert timeout.model_turn_count_observed is False
    assert timeout.tool_action_count_observed is False
    assert placeholder_usage.total_tokens == 0
    assert placeholder_usage.usage_observed is False

    with pytest.raises(ValueError, match="unobserved model_turn_count"):
        AgentPhaseResult(
            "session-1",
            "attempt-1",
            AgentPhaseTerminationReason.COMPLETED,
            model_turn_count=1,
        )
    with pytest.raises(ValueError, match="unobserved Agent usage"):
        AgentPhaseUsageEvidence(input_tokens=1, total_tokens=1)
