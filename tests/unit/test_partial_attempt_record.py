from __future__ import annotations

from dataclasses import replace

import pytest

from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
)
from agent_memory_lab.models.evaluation import GuardAssetDivergence
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.run_records import PartialAttemptRecord


def sealed_phase_evidence(attempt_id: str) -> AgentPhaseEvidence:
    return AgentPhaseEvidence(
        attempt_id=attempt_id,
        grant_id="grant-1",
        evidence_segment_id="segment-1",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL,
        resolved_agent_phase_timeout_seconds=5,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=0,
        agent_deadline_monotonic=5,
        agent_ended_monotonic=1,
        close_started_monotonic=1,
        close_deadline_monotonic=3,
        close_ended_monotonic=2,
    )


def test_agent_phase_evidence_deadlines_must_match_the_resolved_timeouts() -> None:
    evidence = sealed_phase_evidence("attempt-1")

    with pytest.raises(ValueError, match="Agent deadline must match resolved timeout"):
        replace(evidence, agent_deadline_monotonic=6)

    with pytest.raises(ValueError, match="close deadline must match resolved timeout"):
        replace(evidence, close_deadline_monotonic=4)


def test_partial_attempt_preserves_sealed_agent_evidence_without_an_evaluation() -> None:
    attempt_id = "run-1:task-1:attempt-1"
    divergence = GuardAssetDivergence.protected_visible_surface(
        "candidate changed protected visible guard copy",
        actor=IncidentActor.CANDIDATE,
    )

    partial = PartialAttemptRecord(
        task_position=1,
        attempt_number=1,
        attempt_id=attempt_id,
        policy_resolution_id="run-1:policy-resolution",
        input_feedback_source_attempt_id=None,
        phase_evidence=sealed_phase_evidence(attempt_id),
        agent_result=AgentPhaseResult(
            "session-1",
            attempt_id,
            AgentPhaseTerminationReason.COMPLETED,
        ),
        guard_asset_divergence=divergence.evidence,
    )

    assert partial.phase_evidence.evidence_segment_sealed is True
    assert partial.agent_result.agent_session_id == "session-1"
    assert partial.guard_asset_divergence.actor is IncidentActor.CANDIDATE
    assert not hasattr(partial, "evaluation")


def test_partial_attempt_rejects_mismatched_agent_evidence_identity() -> None:
    divergence = GuardAssetDivergence("pristine guard mismatch")

    with pytest.raises(ValueError, match="phase evidence attempt id"):
        PartialAttemptRecord(
            task_position=1,
            attempt_number=1,
            attempt_id="attempt-1",
            policy_resolution_id="run-1:policy-resolution",
            input_feedback_source_attempt_id=None,
            phase_evidence=sealed_phase_evidence("different-attempt"),
            agent_result=AgentPhaseResult(
                "session-1",
                "attempt-1",
                AgentPhaseTerminationReason.COMPLETED,
            ),
            guard_asset_divergence=divergence.evidence,
        )


@pytest.mark.parametrize(
    ("exit_reason", "termination_reason"),
    (
        (AgentPhaseExitReason.DEADLINE, AgentPhaseTerminationReason.COMPLETED),
        (AgentPhaseExitReason.NORMAL, AgentPhaseTerminationReason.TIMEOUT),
    ),
)
def test_partial_attempt_requires_deadline_exit_and_timeout_result_to_agree(
    exit_reason: AgentPhaseExitReason,
    termination_reason: AgentPhaseTerminationReason,
) -> None:
    attempt_id = "run-1:task-1:attempt-1"
    phase_evidence = sealed_phase_evidence(attempt_id)
    if exit_reason is AgentPhaseExitReason.DEADLINE:
        phase_evidence = replace(
            phase_evidence,
            exit_reason=exit_reason,
            agent_ended_monotonic=5,
            close_started_monotonic=5,
            close_deadline_monotonic=7,
            close_ended_monotonic=6,
        )

    with pytest.raises(ValueError, match="deadline exit and timeout termination"):
        PartialAttemptRecord(
            task_position=1,
            attempt_number=1,
            attempt_id=attempt_id,
            policy_resolution_id="run-1:policy-resolution",
            input_feedback_source_attempt_id=None,
            phase_evidence=phase_evidence,
            agent_result=AgentPhaseResult(
                "session-1",
                attempt_id,
                termination_reason,
            ),
            guard_asset_divergence=GuardAssetDivergence("pristine guard mismatch").evidence,
        )
