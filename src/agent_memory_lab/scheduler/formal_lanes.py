"""Deterministic provider-isolated lanes for formal BenchmarkRun execution."""

from __future__ import annotations

from agent_memory_lab.models.experiment import (
    ExperimentSchedule,
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
    FormalRuntimeDeclaration,
)


def build_formal_execution_lane_protocol(
    schedule: ExperimentSchedule,
    runtime_declaration: FormalRuntimeDeclaration,
) -> FormalExecutionLaneProtocol:
    """Bind schedule FIFO order to the runtime-declared CodingAgent providers."""

    if type(schedule) is not ExperimentSchedule:
        raise TypeError("schedule must be an ExperimentSchedule")
    if type(runtime_declaration) is not FormalRuntimeDeclaration:
        raise TypeError("runtime_declaration must be a FormalRuntimeDeclaration")

    provider_by_agent_id = {
        agent.coding_agent_id: agent.provider_id for agent in runtime_declaration.coding_agents
    }
    scheduled_agent_ids = tuple(dict.fromkeys(run.coding_agent_id for run in schedule.runs))
    if set(scheduled_agent_ids) != set(provider_by_agent_id):
        raise ValueError(
            "runtime CodingAgents must exactly cover the ExperimentSchedule before lane dispatch"
        )
    providers = tuple(provider_by_agent_id[agent_id] for agent_id in scheduled_agent_ids)
    if len(providers) != len(set(providers)):
        raise ValueError(
            "provider identities must be unique across formal CodingAgents so each provider has "
            "one strict-serial lane"
        )
    if len(scheduled_agent_ids) > 2:
        raise ValueError("formal benchmark execution supports at most two provider lanes")

    lanes = tuple(
        FormalExecutionLane(
            lane_id=f"lane:{provider_by_agent_id[agent_id]}:{agent_id}",
            lane_ordinal=lane_ordinal,
            coding_agent_id=agent_id,
            provider_id=provider_by_agent_id[agent_id],
            ordered_run_ids=tuple(
                run.run_id for run in schedule.runs if run.coding_agent_id == agent_id
            ),
        )
        for lane_ordinal, agent_id in enumerate(scheduled_agent_ids, start=1)
    )
    return FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
        max_concurrent_benchmark_runs=len(lanes),
        max_concurrent_per_lane=1,
        strict_serial_per_provider=True,
        lanes=lanes,
    )
