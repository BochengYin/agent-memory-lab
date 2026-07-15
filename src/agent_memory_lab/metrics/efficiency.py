"""Aggregate typed efficiency totals without inventing missing monetary cost."""

from __future__ import annotations

from decimal import Decimal

from agent_memory_lab.models.metrics import (
    AgentPhaseEfficiencyEvidence,
    BenchmarkRunSummary,
    EfficiencyMetrics,
    MetricRate,
    RunEfficiencyEvidence,
)
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition


def derive_run_efficiency_evidence(
    agent_phases: tuple[AgentPhaseEfficiencyEvidence, ...],
) -> RunEfficiencyEvidence:
    if type(agent_phases) is not tuple or any(
        type(evidence) is not AgentPhaseEfficiencyEvidence for evidence in agent_phases
    ):
        raise ValueError("agent_phases must contain typed efficiency evidence")
    return RunEfficiencyEvidence(
        agent_model_turn_count=_complete_sum(
            tuple(evidence.model_turn_count for evidence in agent_phases)
        ),
        agent_tool_action_count=_complete_sum(
            tuple(evidence.tool_action_count for evidence in agent_phases)
        ),
        total_token_usage=_complete_sum(
            tuple(evidence.total_token_usage for evidence in agent_phases)
        ),
        end_to_end_latency_seconds=None,
        total_cost_usd=None,
    )


def aggregate_efficiency_metrics(
    runs: tuple[BenchmarkRunSummary, ...],
) -> EfficiencyMetrics:
    if (
        type(runs) is not tuple
        or not runs
        or any(type(run) is not BenchmarkRunSummary for run in runs)
    ):
        raise ValueError("runs must be a non-empty tuple of BenchmarkRunSummary values")
    scored = tuple(run for run in runs if run.disposition is BenchmarkRunDisposition.SCORED)
    observed_costs = tuple(
        run.efficiency_evidence.total_cost_usd
        for run in scored
        if run.efficiency_evidence.total_cost_usd is not None
    )
    observed_latencies = tuple(
        run.efficiency_evidence.end_to_end_latency_seconds
        for run in scored
        if run.efficiency_evidence.end_to_end_latency_seconds is not None
    )
    observed_model_turns = tuple(
        run.efficiency_evidence.agent_model_turn_count
        for run in scored
        if run.efficiency_evidence.agent_model_turn_count is not None
    )
    observed_tool_actions = tuple(
        run.efficiency_evidence.agent_tool_action_count
        for run in scored
        if run.efficiency_evidence.agent_tool_action_count is not None
    )
    observed_tokens = tuple(
        run.efficiency_evidence.total_token_usage
        for run in scored
        if run.efficiency_evidence.total_token_usage is not None
    )
    return EfficiencyMetrics(
        scored_run_count=len(scored),
        agent_model_turn_count_total=(
            sum(observed_model_turns)
            if scored and len(observed_model_turns) == len(scored)
            else None
        ),
        model_turn_observation_rate=MetricRate(
            len(observed_model_turns),
            len(scored),
        ),
        agent_tool_action_count_total=(
            sum(observed_tool_actions)
            if scored and len(observed_tool_actions) == len(scored)
            else None
        ),
        tool_action_observation_rate=MetricRate(
            len(observed_tool_actions),
            len(scored),
        ),
        total_token_usage=(
            sum(observed_tokens) if scored and len(observed_tokens) == len(scored) else None
        ),
        token_usage_observation_rate=MetricRate(
            len(observed_tokens),
            len(scored),
        ),
        end_to_end_latency_seconds=(
            sum(observed_latencies) if scored and len(observed_latencies) == len(scored) else None
        ),
        latency_observation_rate=MetricRate(
            len(observed_latencies),
            len(scored),
        ),
        total_cost_usd=(
            sum(observed_costs, start=Decimal("0"))
            if scored and len(observed_costs) == len(scored)
            else None
        ),
        cost_observation_rate=MetricRate(len(observed_costs), len(scored)),
    )


def _complete_sum(values: tuple[int | None, ...]) -> int | None:
    if not values or any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)
