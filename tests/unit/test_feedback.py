import pytest

from agent_memory_lab.feedback.sanitized_failure_feedback import (
    FeedbackLeakGuard,
    FeedbackLeakViolation,
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationPhase,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.evaluation import TestExecutionState as ObservationExecutionState
from agent_memory_lab.models.evaluation import TestObservation as Observation
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
from agent_memory_lab.models.feedback import PublicFeedback


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    (
        ({"task_position": 1.0}, "task_position"),
        ({"task_position": True}, "task_position"),
        ({"task_passed": 0}, "task_passed"),
        ({"visible_failure_count": 1.0}, "visible_failure_count"),
        ({"visible_failure_count": True}, "visible_failure_count"),
    ),
)
def test_public_feedback_requires_exact_primitive_types(
    overrides: dict[str, object],
    expected_error: str,
) -> None:
    values: dict[str, object] = {
        "source_attempt_id": "run-1:task-1:attempt-1",
        "task_position": 1,
        "task_passed": False,
        "visible_failure_count": 0,
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=expected_error):
        PublicFeedback(**values)  # type: ignore[arg-type]


def test_sanitized_feedback_exposes_only_typed_visible_failure_counts() -> None:
    private_result = PrivateEvaluationResult(
        snapshot=EvaluationSnapshot(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            observations=(
                Observation(
                    invocation_id="guard:public-api",
                    test_id="public-api",
                    visibility=GuardVisibility.VISIBLE,
                    outcome=ObservationOutcome.FAIL,
                    execution_state=ObservationExecutionState.COMPLETED,
                    attribution=EvaluationAttribution.CANDIDATE,
                ),
                Observation(
                    invocation_id="guard:hidden-secret",
                    test_id="hidden-secret",
                    visibility=GuardVisibility.HIDDEN,
                    outcome=ObservationOutcome.FAIL,
                    execution_state=ObservationExecutionState.COMPLETED,
                    attribution=EvaluationAttribution.CANDIDATE,
                ),
            ),
        ),
        correctness=TaskCorrectnessVerdict.FAIL,
        details=(
            PrivateTestDetail(
                invocation_id="guard:hidden-secret",
                stdout="private assertion value",
                stderr="/private/hidden_tests/test_secret.py",
            ),
        ),
    )

    feedback = SanitizedFailureFeedbackProjector().project(
        source_attempt_id="run-1:task-1:attempt-1",
        private_result=private_result,
    )

    assert feedback.source_attempt_id == "run-1:task-1:attempt-1"
    assert feedback.task_position == 1
    assert feedback.task_passed is False
    assert feedback.visible_failure_count == 1
    assert feedback.rendered_text == "Evaluation failed; 1 visible guard did not pass."
    assert "hidden-secret" not in repr(feedback)
    assert "private assertion value" not in repr(feedback)
    assert "test_secret.py" not in repr(feedback)

    FeedbackLeakGuard().validate(
        private_result=private_result,
        feedback=feedback,
        rendered_text=feedback.rendered_text,
    )
    with pytest.raises(FeedbackLeakViolation, match="visible failure count"):
        FeedbackLeakGuard().validate(
            private_result=private_result,
            feedback=PublicFeedback(
                source_attempt_id=feedback.source_attempt_id,
                task_position=1,
                task_passed=False,
                visible_failure_count=0,
            ),
            rendered_text=feedback.rendered_text,
        )


def test_feedback_leak_guard_rejects_public_feedback_subclasses() -> None:
    private_result = PrivateEvaluationResult(
        snapshot=EvaluationSnapshot(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            observations=(
                Observation(
                    invocation_id="guard:public-api",
                    test_id="public-api",
                    visibility=GuardVisibility.VISIBLE,
                    outcome=ObservationOutcome.FAIL,
                    execution_state=ObservationExecutionState.COMPLETED,
                    attribution=EvaluationAttribution.CANDIDATE,
                ),
            ),
        ),
        correctness=TaskCorrectnessVerdict.FAIL,
        details=(),
    )

    class LeakyPublicFeedback(PublicFeedback):
        @property
        def rendered_text(self) -> str:
            return "Hidden guard hidden-api failed at /private/hidden_tests/test_secret.py."

    feedback = LeakyPublicFeedback(
        source_attempt_id="run-1:task-1:attempt-1",
        task_position=1,
        task_passed=False,
        visible_failure_count=1,
    )

    with pytest.raises(FeedbackLeakViolation, match="exact sealed PublicFeedback"):
        FeedbackLeakGuard().validate(
            private_result=private_result,
            feedback=feedback,
            rendered_text=feedback.rendered_text,
        )


def test_feedback_leak_guard_rejects_noncanonical_rendered_text() -> None:
    private_result = PrivateEvaluationResult(
        snapshot=EvaluationSnapshot(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            observations=(
                Observation(
                    invocation_id="guard:public-api",
                    test_id="public-api",
                    visibility=GuardVisibility.VISIBLE,
                    outcome=ObservationOutcome.FAIL,
                    execution_state=ObservationExecutionState.COMPLETED,
                    attribution=EvaluationAttribution.CANDIDATE,
                ),
            ),
        ),
        correctness=TaskCorrectnessVerdict.FAIL,
        details=(),
    )
    feedback = PublicFeedback(
        source_attempt_id="run-1:task-1:attempt-1",
        task_position=1,
        task_passed=False,
        visible_failure_count=1,
    )

    with pytest.raises(FeedbackLeakViolation, match="rendered text"):
        FeedbackLeakGuard().validate(
            private_result=private_result,
            feedback=feedback,
            rendered_text="Hidden guard hidden-api failed.",
        )
