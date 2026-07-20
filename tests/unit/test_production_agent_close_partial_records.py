from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionError,
)
from agent_memory_lab.implementations.execution.production_docker import (
    _ProductionGatewayAgentPhaseLease,
    _ProductionGatewayCodingTaskEnvironment,
    _project_agent_phase_close_partial_record,
)
from agent_memory_lab.model_gateway import (
    AgentPhaseClockEvidence,
    AgentPhaseCloseDeadlineExceeded,
    AgentPhaseCloseOperationFailed,
    AgentPhaseClosePartialEvidence,
    GatewayAttemptBinding,
    GatewayRevocationStartedEvidence,
)
from agent_memory_lab.models.execution import (
    AgentPhaseExitReason,
    AttemptGrantState,
)
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import PolicySource
from agent_memory_lab.models.run_records import (
    AgentPhaseCloseFailureKind,
    AgentPhaseClosePartialRecord,
)


def _partial_close(*, ended: float) -> AgentPhaseClosePartialEvidence:
    binding = GatewayAttemptBinding(
        coding_task_id="task-1",
        gateway_identity_id="gateway-1",
        attempt_id="attempt-1",
        grant_id="grant-1",
    )
    return AgentPhaseClosePartialEvidence(
        agent_phase=AgentPhaseClockEvidence(
            binding=binding,
            resolved_timeout_seconds=5,
            started_monotonic=0.0,
            deadline_monotonic=5.0,
            ended_monotonic=1.0,
            deadline_reached=False,
        ),
        resolved_close_timeout_seconds=2,
        close_started_monotonic=1.0,
        close_deadline_monotonic=3.0,
        close_ended_monotonic=ended,
        grant_state=AttemptGrantState.REVOKING,
        operations=("grant_revoke_started",),
        failed_operation="agent_processes_stopped",
        gateway_revocation_started=GatewayRevocationStartedEvidence(
            binding=binding,
            model_grant_state=AttemptGrantState.REVOKING,
            oauth_grant_state=AttemptGrantState.REVOKING,
            model_new_requests_rejected=True,
            oauth_new_requests_rejected=True,
            surfaces_transitioned_atomically=True,
            model_active_request_count_at_revoke=1,
            oauth_active_request_count_at_revoke=0,
            model_cancellation_initiated_request_count=1,
            oauth_cancellation_initiated_request_count=0,
        ),
    )


def test_deadline_failure_projects_the_exact_safe_prefix_without_terminal_claims() -> None:
    partial = _partial_close(ended=3.0)
    error = AgentPhaseCloseDeadlineExceeded(
        attempt_id="attempt-1",
        grant_id="grant-1",
        grant_state=AttemptGrantState.REVOKING,
        close_started_monotonic=1.0,
        close_deadline_monotonic=3.0,
        partial_evidence=partial,
    )

    record = _project_agent_phase_close_partial_record(
        error,
        task_position=2,
        policy_resolution_id="policy-1",
    )

    assert type(record) is AgentPhaseClosePartialRecord
    assert record.failure_kind is AgentPhaseCloseFailureKind.DEADLINE_EXCEEDED
    assert record.partial_evidence is partial
    assert record.completed_safe_prefix == ("grant_revoke_started",)
    assert record.failed_operation == "agent_processes_stopped"
    assert record.grant_state is AttemptGrantState.REVOKING
    assert record.evidence_segment_sealed is False
    assert record.grant_revoked is False
    assert record.raw_provider_data_persisted is False


def test_operation_failure_projects_the_exact_safe_prefix_without_terminal_claims() -> None:
    partial = _partial_close(ended=2.0)
    error = AgentPhaseCloseOperationFailed(
        "agent_processes_stopped",
        partial_evidence=partial,
    )

    record = _project_agent_phase_close_partial_record(
        error,
        task_position=1,
        policy_resolution_id="policy-1",
    )

    assert type(record) is AgentPhaseClosePartialRecord
    assert record.failure_kind is AgentPhaseCloseFailureKind.OPERATION_FAILED
    assert record.partial_evidence is partial
    assert record.attempt_id == "attempt-1"
    assert record.grant_id == "grant-1"
    assert record.evidence_segment_sealed is False
    assert record.grant_revoked is False


@pytest.mark.parametrize(
    ("failure_kind", "ended"),
    (
        (AgentPhaseCloseFailureKind.DEADLINE_EXCEEDED, 3.0),
        (AgentPhaseCloseFailureKind.OPERATION_FAILED, 2.0),
    ),
)
def test_production_close_failure_carries_the_formal_partial_record(
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: AgentPhaseCloseFailureKind,
    ended: float,
) -> None:
    partial = _partial_close(ended=ended)
    error: AgentPhaseCloseDeadlineExceeded | AgentPhaseCloseOperationFailed
    if failure_kind is AgentPhaseCloseFailureKind.DEADLINE_EXCEEDED:
        error = AgentPhaseCloseDeadlineExceeded(
            attempt_id="attempt-1",
            grant_id="grant-1",
            grant_state=AttemptGrantState.REVOKING,
            close_started_monotonic=1.0,
            close_deadline_monotonic=3.0,
            partial_evidence=partial,
        )
    else:
        error = AgentPhaseCloseOperationFailed(
            "agent_processes_stopped",
            partial_evidence=partial,
        )

    class FailingGatewayRuntime:
        def close_attempt(self, **_kwargs):
            raise error

    phase_evidence = LifecyclePhaseEvidence(
        evidence_id="environment-close-evidence",
        phase_instance_id="environment-close",
        task_position=1,
        policy_resolution_id="policy-1",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
        resolved_timeout_seconds=2,
        started_monotonic=10.0,
        deadline_monotonic=12.0,
        ended_monotonic=11.0,
        actual_duration_seconds=1.0,
        termination_reason=LifecycleTerminationReason.ERROR,
        attribution=IncidentActor.INFRASTRUCTURE,
    )
    environment = object.__new__(_ProductionGatewayCodingTaskEnvironment)
    environment._gateway_runtime = FailingGatewayRuntime()
    environment._task_position = 1
    environment._policy_resolution_id = "policy-1"
    environment._state = None
    environment._force_close_after_barrier_failure = lambda: SimpleNamespace(
        close_evidence=SimpleNamespace(evidence_integrity=True),
        phase_evidence=phase_evidence,
    )
    transport = object.__new__(_ProductionGatewayAgentPhaseLease)
    transport._activation = SimpleNamespace(grant=SimpleNamespace(grant_id="grant-1"))
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "begin_revoking",
        lambda _self: None,
    )

    with pytest.raises(DockerExecutionError) as raised:
        environment._close_agent_phase(
            transport,
            exit_reason=AgentPhaseExitReason.NORMAL,
            agent_ended_monotonic=1.0,
            close_timeout_seconds=2.0,
        )

    record = raised.value.agent_phase_close_partial_record
    assert type(record) is AgentPhaseClosePartialRecord
    assert record.failure_kind is failure_kind
    assert record.partial_evidence is partial
    assert record.grant_state is AttemptGrantState.REVOKING
    assert record.evidence_segment_sealed is False
    assert record.grant_revoked is False


def test_production_environment_hands_off_agent_exit_before_revocation_advances_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[object, ...]] = []
    now = [101.0]

    class HandoffGatewayRuntime:
        def close_attempt(
            self,
            *,
            agent_ended_monotonic: float,
            **_arguments: object,
        ) -> None:
            events.append(("runtime-close", now[0], agent_ended_monotonic))
            binding = GatewayAttemptBinding(
                coding_task_id="task-1",
                gateway_identity_id="gateway-1",
                attempt_id="attempt-1",
                grant_id="grant-1",
            )
            partial = AgentPhaseClosePartialEvidence(
                agent_phase=AgentPhaseClockEvidence(
                    binding=binding,
                    resolved_timeout_seconds=7200,
                    started_monotonic=100.0,
                    deadline_monotonic=7300.0,
                    ended_monotonic=agent_ended_monotonic,
                    deadline_reached=False,
                ),
                resolved_close_timeout_seconds=7,
                close_started_monotonic=agent_ended_monotonic,
                close_deadline_monotonic=agent_ended_monotonic + 7,
                close_ended_monotonic=now[0],
                grant_state=AttemptGrantState.REVOKING,
                operations=(),
                failed_operation="grant_revoke_started",
            )
            raise AgentPhaseCloseDeadlineExceeded(
                attempt_id=binding.attempt_id,
                grant_id=binding.grant_id,
                grant_state=AttemptGrantState.REVOKING,
                close_started_monotonic=partial.close_started_monotonic,
                close_deadline_monotonic=partial.close_deadline_monotonic,
                partial_evidence=partial,
            )

    phase_evidence = LifecyclePhaseEvidence(
        evidence_id="environment-close-evidence",
        phase_instance_id="environment-close",
        task_position=1,
        policy_resolution_id="policy-1",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
        resolved_timeout_seconds=2,
        started_monotonic=200.0,
        deadline_monotonic=202.0,
        ended_monotonic=201.0,
        actual_duration_seconds=1.0,
        termination_reason=LifecycleTerminationReason.ERROR,
        attribution=IncidentActor.INFRASTRUCTURE,
    )
    environment = object.__new__(_ProductionGatewayCodingTaskEnvironment)
    environment._gateway_runtime = HandoffGatewayRuntime()
    environment._task_position = 1
    environment._policy_resolution_id = "policy-1"
    environment._state = None
    environment._force_close_after_barrier_failure = lambda: SimpleNamespace(
        close_evidence=SimpleNamespace(evidence_integrity=True),
        phase_evidence=phase_evidence,
    )
    transport = object.__new__(_ProductionGatewayAgentPhaseLease)
    transport._activation = SimpleNamespace(grant=SimpleNamespace(grant_id="grant-1"))

    def begin_revoking(_self: _ProductionGatewayAgentPhaseLease) -> None:
        events.append(("transport-revoking", now[0]))
        now[0] = 200.0

    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "begin_revoking",
        begin_revoking,
    )

    with pytest.raises(DockerExecutionError) as raised:
        environment._close_agent_phase(
            transport,
            exit_reason=AgentPhaseExitReason.NORMAL,
            agent_ended_monotonic=101.0,
            close_timeout_seconds=7.0,
        )

    assert events == [
        ("transport-revoking", 101.0),
        ("runtime-close", 200.0, 101.0),
    ]
    record = raised.value.agent_phase_close_partial_record
    assert record is not None
    assert record.partial_evidence.agent_phase.ended_monotonic == 101.0
    assert record.partial_evidence.close_started_monotonic == 101.0
    assert record.partial_evidence.close_deadline_monotonic == 108.0
    assert record.partial_evidence.grant_state is AttemptGrantState.REVOKING
    assert record.completed_safe_prefix == ()


def test_production_transcript_seal_occurs_after_both_quiescence_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    quiescence = {"process": False, "gateway": False}

    class OrderedGatewayRuntime:
        def close_attempt(
            self,
            *,
            stop_agent_processes,
            drain_agent_process_streams,
            observe_agent_process_count,
            before_usage_seal,
            **_arguments,
        ):
            events.append("gateway-revoking")
            stop_agent_processes(5.0)
            events.append("gateway-cancelled")
            assert drain_agent_process_streams(4.0) is True
            events.append("gateway-streams-drained")
            assert observe_agent_process_count(3.0) == 0
            quiescence["process"] = True
            events.append("process-quiescent")
            quiescence["gateway"] = True
            events.append("gateway-quiescent")
            assert before_usage_seal(2.0) is True
            events.append("usage-sealed")
            events.append("grant-revoked")
            return SimpleNamespace(
                close_deadline_monotonic=10.0,
                close_ended_monotonic=2.0,
                agent_phase=SimpleNamespace(deadline_reached=False),
            )

    environment = object.__new__(_ProductionGatewayCodingTaskEnvironment)
    environment._gateway_runtime = OrderedGatewayRuntime()
    environment._state = None
    environment._agent_container_id = "a" * 64
    environment._monotonic_clock = lambda: 3.0
    observed_process_counts = iter((1, 0))

    def observe_process_count(_remaining: float) -> int:
        return next(observed_process_counts)

    environment._observe_agent_process_count = observe_process_count
    environment._stop_agent_processes = lambda _deadline: events.append("processes-stopped")
    environment._register_credential_rotation = lambda **_arguments: SimpleNamespace(recorded=True)
    environment._quiesce_authoritative_tool_mediator = lambda _deadline: events.append(
        "tool-mediator-quiesced"
    )
    environment._quiesce_authoritative_hook_dispatch = lambda _deadline: events.append(
        "hook-dispatch-quiesced"
    )
    environment._run_command = lambda *_arguments, **_keywords: SimpleNamespace(returncode=0)

    transport = object.__new__(_ProductionGatewayAgentPhaseLease)
    transport._activation = SimpleNamespace(
        grant=SimpleNamespace(
            grant_id="grant-1",
            binding=SimpleNamespace(attempt_id="attempt-1"),
        )
    )
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "begin_revoking",
        lambda _self: events.append("transport-revoking"),
    )
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "wait_until_drained",
        lambda _self, _deadline: events.append("agent-streams-drained"),
    )
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "streams_drained",
        property(lambda _self: True),
    )

    def seal_segments(_self) -> None:
        assert quiescence == {"process": True, "gateway": True}
        events.append("transcript-sealed")

    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "seal_segments",
        seal_segments,
    )
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "sealed_streams_drained",
        property(lambda _self: True),
    )
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "mark_revoked",
        lambda _self: events.append("transport-revoked"),
    )
    monkeypatch.setattr(
        _ProductionGatewayAgentPhaseLease,
        "seal_authoritative_evidence",
        lambda _self, **_arguments: events.append("authoritative-evidence-sealed"),
    )

    environment._close_agent_phase(
        transport,
        exit_reason=AgentPhaseExitReason.NORMAL,
        agent_ended_monotonic=1.0,
        close_timeout_seconds=5.0,
    )

    assert events.index("process-quiescent") < events.index("transcript-sealed")
    assert events.index("gateway-quiescent") < events.index("transcript-sealed")
    assert events.index("transcript-sealed") < events.index("usage-sealed")
    assert events.index("transcript-sealed") < events.index("grant-revoked")
