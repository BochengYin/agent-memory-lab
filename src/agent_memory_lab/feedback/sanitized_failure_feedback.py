"""Safe-by-construction feedback containing no private test identities or output."""

from agent_memory_lab.interfaces.feedback_projector import (
    FeedbackProjectionError,
    FeedbackProjector,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    PrivateEvaluationResult,
    TaskCorrectnessVerdict,
    TestOutcome,
)
from agent_memory_lab.models.feedback import FeedbackPolicy, PublicFeedback


class FeedbackLeakViolation(FeedbackProjectionError):
    pass


class FeedbackLeakGuard:
    """Verify the safe projection against private evidence before publication."""

    def validate(
        self,
        *,
        private_result: PrivateEvaluationResult,
        feedback: PublicFeedback,
        rendered_text: str,
    ) -> None:
        if type(feedback) is not PublicFeedback:
            raise FeedbackLeakViolation(
                "feedback projection must return the exact sealed PublicFeedback type"
            )
        if feedback.task_position != private_result.snapshot.task_position:
            raise FeedbackLeakViolation("feedback task position does not match evaluation")
        expected_passed = private_result.correctness is TaskCorrectnessVerdict.PASS
        if feedback.task_passed is not expected_passed:
            raise FeedbackLeakViolation("feedback correctness does not match evaluation")
        if feedback.visible_failure_count != _visible_failure_count(private_result):
            raise FeedbackLeakViolation("feedback visible failure count is not sanitized")
        if rendered_text != feedback.rendered_text:
            raise FeedbackLeakViolation(
                "feedback rendered text is not the canonical sanitized projection"
            )


class SanitizedFailureFeedbackProjector(FeedbackProjector):
    policy = FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK

    def __init__(self, leak_guard: FeedbackLeakGuard | None = None) -> None:
        self._leak_guard = leak_guard or FeedbackLeakGuard()

    def project(
        self,
        *,
        source_attempt_id: str,
        private_result: PrivateEvaluationResult,
    ) -> PublicFeedback:
        if private_result.correctness is TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE:
            raise FeedbackProjectionError(
                "infrastructure-invalid evaluation cannot produce PublicFeedback"
            )
        feedback = PublicFeedback(
            source_attempt_id=source_attempt_id,
            task_position=private_result.snapshot.task_position,
            task_passed=private_result.correctness is TaskCorrectnessVerdict.PASS,
            visible_failure_count=_visible_failure_count(private_result),
        )
        self._leak_guard.validate(
            private_result=private_result,
            feedback=feedback,
            rendered_text=feedback.rendered_text,
        )
        return feedback


def _visible_failure_count(private_result: PrivateEvaluationResult) -> int:
    return sum(
        observation.visibility is GuardVisibility.VISIBLE
        and observation.attribution is EvaluationAttribution.CANDIDATE
        and observation.outcome not in {TestOutcome.PASS, TestOutcome.NOT_RUN}
        for observation in private_result.snapshot.observations
    )
