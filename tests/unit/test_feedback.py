import pytest

from agent_memory_lab.feedback.sanitized_failure_feedback import (
    FeedbackLeakGuard,
    FeedbackLeakViolation,
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.feedback.structured_diagnostic_feedback import (
    StructuredDiagnosticFeedbackProjector,
)
from agent_memory_lab.interfaces.feedback_projector import FeedbackProjectionError
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationPartition,
    EvaluationPartitionStatus,
    EvaluationPartitionVerdict,
    EvaluationPhase,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.learning_feedback import StructuredDiagnosticFeedback


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    (
        ({"source_attempt_id": 1}, "source_attempt_id"),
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


def test_structured_feedback_exposes_only_partition_verdicts_and_fixed_action_hints() -> None:
    private_result = PrivateEvaluationResult(
        snapshot=EvaluationSnapshot(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            observations=(
                Observation(
                    invocation_id="guard:hidden-secret:target",
                    test_id="hidden-secret",
                    visibility=GuardVisibility.HIDDEN,
                    outcome=ObservationOutcome.FAIL,
                    execution_state=ObservationExecutionState.COMPLETED,
                    attribution=EvaluationAttribution.CANDIDATE,
                    partition=EvaluationPartition.TARGET,
                ),
                Observation(
                    invocation_id="guard:hidden-secret:regression",
                    test_id="hidden-secret",
                    visibility=GuardVisibility.HIDDEN,
                    outcome=ObservationOutcome.PASS,
                    execution_state=ObservationExecutionState.COMPLETED,
                    attribution=EvaluationAttribution.CANDIDATE,
                    partition=EvaluationPartition.REGRESSION,
                ),
            ),
        ),
        correctness=TaskCorrectnessVerdict.FAIL,
        details=(
            PrivateTestDetail(
                invocation_id="guard:hidden-secret:target",
                stdout="private assertion value",
                stderr="/private/hidden_tests/test_secret.py",
            ),
        ),
    )

    feedback = StructuredDiagnosticFeedbackProjector().project(
        source_attempt_id="run-1:task-1:attempt-1",
        private_result=private_result,
    )

    assert type(feedback) is StructuredDiagnosticFeedback
    assert feedback.partition_verdicts == (
        EvaluationPartitionVerdict(
            EvaluationPartition.TARGET,
            EvaluationPartitionStatus.FAIL,
        ),
        EvaluationPartitionVerdict(
            EvaluationPartition.REGRESSION,
            EvaluationPartitionStatus.PASS,
        ),
    )
    assert feedback.action_hints == (
        "Revisit the requested behavior and its edge cases.",
    )
    assert feedback.rendered_text == (
        "Evaluation failed. Target checks did not pass. "
        "Revisit the requested behavior and its edge cases. "
        "Regression checks passed."
    )
    for forbidden in (
        "hidden-secret",
        "private assertion value",
        "test_secret.py",
        "hidden_tests",
    ):
        assert forbidden not in repr(feedback)
        assert forbidden not in feedback.rendered_text


def test_structured_feedback_rejects_infrastructure_results() -> None:
    private_result = PrivateEvaluationResult(
        snapshot=EvaluationSnapshot(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            observations=(
                Observation(
                    invocation_id="guard:hidden-secret:target",
                    test_id="hidden-secret",
                    visibility=GuardVisibility.HIDDEN,
                    outcome=ObservationOutcome.NOT_RUN,
                    execution_state=ObservationExecutionState.NOT_RUN,
                    attribution=EvaluationAttribution.INFRASTRUCTURE,
                    partition=EvaluationPartition.TARGET,
                ),
                Observation(
                    invocation_id="guard:hidden-secret:regression",
                    test_id="hidden-secret",
                    visibility=GuardVisibility.HIDDEN,
                    outcome=ObservationOutcome.NOT_RUN,
                    execution_state=ObservationExecutionState.NOT_RUN,
                    attribution=EvaluationAttribution.INFRASTRUCTURE,
                    partition=EvaluationPartition.REGRESSION,
                ),
            ),
        ),
        correctness=TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE,
        details=(),
    )

    with pytest.raises(FeedbackProjectionError, match="infrastructure"):
        StructuredDiagnosticFeedbackProjector().project(
            source_attempt_id="run-1:task-1:attempt-1",
            private_result=private_result,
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
