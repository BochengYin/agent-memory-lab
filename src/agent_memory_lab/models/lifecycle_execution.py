"""Concrete result bundles that transfer lifecycle evidence across execution seams."""

from __future__ import annotations

from dataclasses import dataclass

from agent_memory_lab.models.evaluation import EvaluationExecutionResult
from agent_memory_lab.models.lifecycle import DeadlinePolicyField, LifecyclePhaseEvidence
from agent_memory_lab.models.run_records import EnvironmentCloseEvidence


@dataclass(frozen=True)
class EvaluationPhaseExecution:
    """A sealed evaluation result and the intervals that produced it."""

    result: EvaluationExecutionResult
    phase_evidence: LifecyclePhaseEvidence
    invocation_evidence: tuple[LifecyclePhaseEvidence, ...]

    def __post_init__(self) -> None:
        if self.result.phase_evidence_id != self.phase_evidence.evidence_id:
            raise ValueError("evaluation result does not reference its phase evidence")
        if self.phase_evidence.policy_field is not DeadlinePolicyField.EVALUATION_PHASE:
            raise ValueError("evaluation parent evidence must use the phase deadline policy")
        if self.result.invocation_evidence_ids != tuple(
            evidence.evidence_id for evidence in self.invocation_evidence
        ):
            raise ValueError("evaluation result does not reference its invocation evidence")
        for evidence in self.invocation_evidence:
            if evidence.policy_field is not DeadlinePolicyField.EVALUATION_INVOCATION:
                raise ValueError(
                    "evaluation child evidence must use the invocation deadline policy"
                )
            if (
                evidence.task_position != self.phase_evidence.task_position
                or evidence.policy_resolution_id != self.phase_evidence.policy_resolution_id
                or evidence.policy_source is not self.phase_evidence.policy_source
                or evidence.parent_phase_instance_id != self.phase_evidence.phase_instance_id
                or evidence.parent_deadline_monotonic != self.phase_evidence.deadline_monotonic
            ):
                raise ValueError("evaluation invocation evidence does not match its parent")


@dataclass(frozen=True)
class EnvironmentCloseResult:
    """A close verdict paired with the interval owned by the environment."""

    close_evidence: EnvironmentCloseEvidence
    phase_evidence: LifecyclePhaseEvidence

    def __post_init__(self) -> None:
        if self.close_evidence.phase_evidence_id != self.phase_evidence.evidence_id:
            raise ValueError("environment close result does not reference its phase evidence")
        if self.phase_evidence.policy_field is not DeadlinePolicyField.ENVIRONMENT_CLOSE:
            raise ValueError("environment close evidence must use the close deadline policy")
        if self.close_evidence.task_position != self.phase_evidence.task_position:
            raise ValueError("environment close result position does not match its phase evidence")
