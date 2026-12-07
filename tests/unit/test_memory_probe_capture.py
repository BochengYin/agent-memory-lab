from dataclasses import FrozenInstanceError, replace

import pytest

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    DiagnosticEvaluationEvidence,
    LearningCaptureReadOnlyWorkspaceLease,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_capture import ProbeSuccessCaptureRequest
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import build_success_capture_prompt
from agent_memory_lab.models.learning_evidence import (
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
)
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartition,
    EvaluationPartitionStatus,
    EvaluationPartitionVerdict,
    StructuredDiagnosticFeedback,
)
from agent_memory_lab.models.learning_protocol import (
    LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
    LearningPhaseEffort,
    LearningPhasePolicy,
)


def _evaluation(*, target=True, regression=True, infrastructure=False):
    passed = target and regression and not infrastructure
    feedback = None
    if not passed and not infrastructure:
        feedback = StructuredDiagnosticFeedback(
            source_attempt_id="source-attempt-2", task_position=1,
            partition_verdicts=(
                EvaluationPartitionVerdict(
                    EvaluationPartition.TARGET,
                    EvaluationPartitionStatus.PASS if target else EvaluationPartitionStatus.FAIL,
                ),
                EvaluationPartitionVerdict(
                    EvaluationPartition.REGRESSION,
                    EvaluationPartitionStatus.PASS if regression else EvaluationPartitionStatus.FAIL,
                ),
            ),
        )
    timing = MeasuredTiming("evaluation-timing", "fake-monotonic", 1.0, 2.0, 1.0)
    return DiagnosticEvaluationEvidence(
        evaluation_id="evaluation-2", source_attempt_id="source-attempt-2", task_position=1,
        evaluator_snapshot_tree_sha256="a" * 64, target_passed=target,
        regression_passed=regression, infrastructure_failure=infrastructure,
        semantic_commitment=EvaluationSemanticCommitment("evaluator", *("b" * 64,) * 5),
        timing=timing, feedback_payload=feedback,
        feedback_projection_timing=(
            NotRunTiming(
                "projection-not-run", NotRunReasonCode.INFRASTRUCTURE_FAILURE
                if infrastructure else NotRunReasonCode.TASK_PASSED,
            ) if feedback is None else timing
        ),
    )


def _request():
    capture_id = "capture-2"
    return ProbeSuccessCaptureRequest(
        capture_id=capture_id, evaluation=_evaluation(),
        phase_policy=LearningPhasePolicy(LearningPhaseEffort.LOW, 90, None),
        read_only_workspace_lease=LearningCaptureReadOnlyWorkspaceLease(
            policy_id=LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
            lease_id=f"capture-read-only-lease:{capture_id}",
            enforcement_evidence_id=f"capture-read-only-enforcement:{capture_id}",
            capture_id=capture_id, task_position=1, agent_session_id="source-session",
            candidate_tree_sha256="a" * 64, candidate_write_grant_revoked=True,
            candidate_workspace_read_only=True,
        ),
        input_text=build_success_capture_prompt(
            output_path="/workspace/memory-probe/capture.json",
            source_outcome="success_after_failure",
        ),
    )


def test_success_capture_binds_exact_evaluated_snapshot_and_source_attempt():
    request = _request()
    assert request.source_attempt_id == "source-attempt-2"
    assert request.source_feedback_id == "validated-success:evaluation-2"
    assert request.task_position == 1
    assert request.evaluation.feedback_payload is None
    assert request.evaluation.evaluator_snapshot_tree_sha256 not in request.input_text
    assert request.evaluation.semantic_commitment.evaluator_runtime_sha256 not in request.input_text
    with pytest.raises(FrozenInstanceError):
        request.input_text = "changed"


@pytest.mark.parametrize(
    "kwargs", [
        {"target": False}, {"regression": False},
        {"target": False, "regression": False, "infrastructure": True},
    ],
)
def test_capture_rejects_failure_and_infrastructure_evidence(kwargs):
    with pytest.raises(ValueError, match="passing target and regression"):
        replace(_request(), evaluation=_evaluation(**kwargs))


@pytest.mark.parametrize(
    "change", [{"candidate_tree_sha256": "c" * 64}, {"task_position": 2}]
)
def test_capture_rejects_a_lease_for_another_task_or_candidate(change):
    request = _request()
    with pytest.raises(ValueError, match="evaluated candidate"):
        replace(request, read_only_workspace_lease=replace(request.read_only_workspace_lease, **change))


def test_capture_rejects_different_capture_identity_and_untyped_contracts():
    request = _request()
    with pytest.raises(ValueError, match="evaluated candidate"):
        replace(request, capture_id="other-capture")
    with pytest.raises(TypeError, match="read-only workspace lease"):
        replace(request, read_only_workspace_lease=None)
    with pytest.raises(TypeError, match="phase_policy"):
        replace(request, phase_policy={"effort": "low"})
    with pytest.raises(ValueError, match="passing target and regression"):
        replace(request, evaluation={"passed": True})


@pytest.mark.parametrize("prompt", ["", "  ", None, "字" * 5334])
def test_capture_prompt_is_required_and_bounded_in_bytes(prompt):
    with pytest.raises(ValueError):
        replace(_request(), input_text=prompt)
