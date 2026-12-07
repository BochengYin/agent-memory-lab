"""A success-only request for the isolated diagnostic memory probe.

This is not learning-v1 failure feedback. The successful evaluation is retained
as a typed harness fact; its private test payload is never included in the prompt.
"""

from dataclasses import dataclass

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    DiagnosticEvaluationEvidence,
    LearningCaptureReadOnlyWorkspaceLease,
)
from agent_memory_lab.models.learning_protocol import LearningPhasePolicy


@dataclass(frozen=True)
class ProbeSuccessCaptureRequest:
    capture_id: str
    evaluation: DiagnosticEvaluationEvidence
    phase_policy: LearningPhasePolicy
    read_only_workspace_lease: LearningCaptureReadOnlyWorkspaceLease
    input_text: str

    def __post_init__(self) -> None:
        if type(self.evaluation) is not DiagnosticEvaluationEvidence or not self.evaluation.passed:
            raise ValueError("success capture requires a passing target and regression evaluation")
        if type(self.phase_policy) is not LearningPhasePolicy:
            raise TypeError("phase_policy must be LearningPhasePolicy")
        lease = self.read_only_workspace_lease
        if type(lease) is not LearningCaptureReadOnlyWorkspaceLease:
            raise TypeError("success capture requires a read-only workspace lease")
        if (lease.capture_id != self.capture_id
                or lease.task_position != self.evaluation.task_position
                or lease.candidate_tree_sha256 != self.evaluation.evaluator_snapshot_tree_sha256):
            raise ValueError("success capture lease must bind the evaluated candidate")
        if type(self.input_text) is not str or not self.input_text.strip():
            raise ValueError("success capture requires a bounded prompt")
        if len(self.input_text.encode("utf-8")) > 16000:
            raise ValueError("success capture prompt exceeds budget")

    @property
    def task_position(self) -> int:
        return self.evaluation.task_position

    @property
    def source_attempt_id(self) -> str:
        return self.evaluation.source_attempt_id

    @property
    def source_feedback_id(self) -> str:
        # Internal lifecycle evidence only. Probe artifacts call this a success
        # validation identity and never label it a learning-v1 failed diagnostic.
        return f"validated-success:{self.evaluation.evaluation_id}"
