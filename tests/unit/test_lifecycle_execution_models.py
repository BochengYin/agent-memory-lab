from dataclasses import replace

import pytest

from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.evaluation import TestExecutionState as ObservationExecutionState
from agent_memory_lab.models.evaluation import TestObservation as Observation
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.policies import PolicySource
from agent_memory_lab.models.run_records import EnvironmentCloseEvidence


def phase_evidence(
    *,
    evidence_id: str,
    phase_instance_id: str,
    field: DeadlinePolicyField,
    timeout: int,
    parent_phase_instance_id: str | None = None,
    parent_deadline_monotonic: float | None = None,
) -> LifecyclePhaseEvidence:
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=phase_instance_id,
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=field,
        resolved_timeout_seconds=timeout,
        started_monotonic=10.0,
        deadline_monotonic=(
            min(10.0 + timeout, parent_deadline_monotonic)
            if parent_deadline_monotonic is not None
            else 10.0 + timeout
        ),
        ended_monotonic=11.0,
        actual_duration_seconds=1.0,
        termination_reason=LifecycleTerminationReason.COMPLETED,
        attribution=None,
        parent_phase_instance_id=parent_phase_instance_id,
        parent_deadline_monotonic=parent_deadline_monotonic,
    )


def evaluation_execution() -> EvaluationPhaseExecution:
    parent = phase_evidence(
        evidence_id="snapshot-1:evaluation:evidence",
        phase_instance_id="snapshot-1:evaluation",
        field=DeadlinePolicyField.EVALUATION_PHASE,
        timeout=10,
    )
    child = phase_evidence(
        evidence_id="snapshot-1:invocation:visible:evidence",
        phase_instance_id="snapshot-1:invocation:visible",
        field=DeadlinePolicyField.EVALUATION_INVOCATION,
        timeout=4,
        parent_phase_instance_id=parent.phase_instance_id,
        parent_deadline_monotonic=parent.deadline_monotonic,
    )
    observation = Observation(
        invocation_id="visible",
        test_id="guard-visible",
        visibility=GuardVisibility.VISIBLE,
        outcome=ObservationOutcome.PASS,
        execution_state=ObservationExecutionState.COMPLETED,
        attribution=EvaluationAttribution.CANDIDATE,
    )
    result = EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id="snapshot-1",
                phase=EvaluationPhase.ATTEMPT,
                task_position=1,
                attempt_number=1,
                observations=(observation,),
            ),
            correctness=TaskCorrectnessVerdict.PASS,
            details=(PrivateTestDetail("visible", "", ""),),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=parent.evidence_id,
        invocation_evidence_ids=(child.evidence_id,),
    )
    return EvaluationPhaseExecution(result, parent, (child,))


def test_evaluation_execution_binds_result_to_parent_and_children() -> None:
    execution = evaluation_execution()

    assert execution.result.phase_evidence_id == execution.phase_evidence.evidence_id
    assert execution.result.invocation_evidence_ids == (
        execution.invocation_evidence[0].evidence_id,
    )


def test_evaluation_execution_rejects_a_child_from_another_parent() -> None:
    execution = evaluation_execution()
    child = replace(
        execution.invocation_evidence[0],
        parent_phase_instance_id="other-evaluation",
    )

    with pytest.raises(ValueError, match="does not match its parent"):
        EvaluationPhaseExecution(execution.result, execution.phase_evidence, (child,))


def test_environment_close_result_binds_domain_and_phase_evidence() -> None:
    phase = phase_evidence(
        evidence_id="task-1:close:evidence",
        phase_instance_id="task-1:close",
        field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
        timeout=7,
    )
    close = EnvironmentCloseEvidence(1, True, True, True, phase.evidence_id)

    result = EnvironmentCloseResult(close, phase)

    assert result.close_evidence.environment_closed is True


def test_environment_close_result_rejects_the_wrong_phase_reference() -> None:
    phase = phase_evidence(
        evidence_id="task-1:close:evidence",
        phase_instance_id="task-1:close",
        field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
        timeout=7,
    )
    close = EnvironmentCloseEvidence(1, True, True, True, "other-evidence")

    with pytest.raises(ValueError, match="does not reference"):
        EnvironmentCloseResult(close, phase)
