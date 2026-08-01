"""Fixed-vocabulary target/regression feedback with no private-detail surface."""

from agent_memory_lab.interfaces.feedback_projector import FeedbackProjectionError
from agent_memory_lab.models.evaluation import (
    PrivateEvaluationResult,
    TaskCorrectnessVerdict,
    derive_evaluation_partition_verdicts,
)
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartition,
    EvaluationPartitionStatus,
    StructuredDiagnosticFeedback,
)
from agent_memory_lab.models.learning_protocol import LearningFeedbackPolicy


class StructuredDiagnosticFeedbackLeakViolation(FeedbackProjectionError):
    """The structured projection did not match its safe observation-derived form."""


class StructuredDiagnosticFeedbackLeakGuard:
    def validate(
        self,
        *,
        private_result: PrivateEvaluationResult,
        feedback: StructuredDiagnosticFeedback,
        rendered_text: str,
    ) -> None:
        if type(feedback) is not StructuredDiagnosticFeedback:
            raise StructuredDiagnosticFeedbackLeakViolation(
                "feedback projection must return exact StructuredDiagnosticFeedback"
            )
        if feedback.task_position != private_result.snapshot.task_position:
            raise StructuredDiagnosticFeedbackLeakViolation(
                "feedback task position does not match evaluation"
            )
        expected_verdicts = derive_evaluation_partition_verdicts(
            private_result.snapshot.observations
        )
        if feedback.partition_verdicts != expected_verdicts:
            raise StructuredDiagnosticFeedbackLeakViolation(
                "feedback partition verdicts do not match evaluation observations"
            )
        expected_passed = private_result.correctness is TaskCorrectnessVerdict.PASS
        if feedback.task_passed is not expected_passed:
            raise StructuredDiagnosticFeedbackLeakViolation(
                "feedback correctness does not match evaluation"
            )
        if rendered_text != feedback.rendered_text:
            raise StructuredDiagnosticFeedbackLeakViolation(
                "feedback rendered text is not the canonical fixed projection"
            )


class StructuredDiagnosticFeedbackProjector:
    """Learning-v1-only projector, separate from the legacy feedback interface."""

    policy = LearningFeedbackPolicy.STRUCTURED_TARGET_AND_REGRESSION

    def __init__(
        self,
        leak_guard: StructuredDiagnosticFeedbackLeakGuard | None = None,
    ) -> None:
        self._leak_guard = leak_guard or StructuredDiagnosticFeedbackLeakGuard()

    def project(
        self,
        *,
        source_attempt_id: str,
        private_result: PrivateEvaluationResult,
    ) -> StructuredDiagnosticFeedback:
        if private_result.correctness is TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE:
            raise FeedbackProjectionError(
                "infrastructure-invalid evaluation cannot produce structured feedback"
            )
        verdicts = derive_evaluation_partition_verdicts(
            private_result.snapshot.observations
        )
        if tuple(verdict.partition for verdict in verdicts) != (
            EvaluationPartition.TARGET,
            EvaluationPartition.REGRESSION,
        ):
            raise FeedbackProjectionError(
                "structured feedback requires target and regression observations"
            )
        if any(
            verdict.status is EvaluationPartitionStatus.INFRASTRUCTURE_FAILURE
            for verdict in verdicts
        ):
            raise FeedbackProjectionError(
                "infrastructure observation cannot produce structured feedback"
            )
        try:
            feedback = StructuredDiagnosticFeedback(
                source_attempt_id=source_attempt_id,
                task_position=private_result.snapshot.task_position,
                partition_verdicts=verdicts,
            )
            self._leak_guard.validate(
                private_result=private_result,
                feedback=feedback,
                rendered_text=feedback.rendered_text,
            )
        except ValueError as error:
            raise FeedbackProjectionError(str(error)) from error
        return feedback
