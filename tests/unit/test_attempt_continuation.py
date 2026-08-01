from dataclasses import fields

import pytest

from agent_memory_lab.experiment_orchestrator.attempt_continuation import (
    AttemptCandidateState,
    AttemptContinuationController,
    EvaluateFresh,
    FreshEvaluationReason,
    PriorEvaluationState,
    ReusePriorEvaluation,
    StopForConsecutiveUnchanged,
)
from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment


def semantic_commitment(*, configuration: str = "b") -> EvaluationSemanticCommitment:
    return EvaluationSemanticCommitment(
        evaluator_id="private-evaluator",
        evaluator_runtime_sha256="a" * 64,
        evaluator_configuration_sha256=configuration * 64,
        invocation_plan_sha256="c" * 64,
        authoritative_guard_assets_sha256="d" * 64,
        evaluation_request_context_sha256="e" * 64,
    )


def candidate(
    attempt_number: int,
    *,
    tree: str = "e",
    delta_base: str = "0",
    semantics: EvaluationSemanticCommitment | None = None,
) -> AttemptCandidateState:
    return AttemptCandidateState(
        coding_task_id="task-1",
        task_position=1,
        attempt_number=attempt_number,
        attempt_id=f"attempt-{attempt_number}",
        delta_base_tree_sha256=delta_base * 64,
        evaluator_snapshot_tree_sha256=tree * 64,
        semantic_commitment=semantics or semantic_commitment(),
    )


def prior_evaluation(
    attempt_number: int = 1,
    *,
    tree: str = "e",
    semantics: EvaluationSemanticCommitment | None = None,
    completed: bool = True,
    scorable: bool = True,
    infrastructure_failure: bool = False,
) -> PriorEvaluationState:
    return PriorEvaluationState(
        coding_task_id="task-1",
        task_position=1,
        attempt_number=attempt_number,
        attempt_id=f"attempt-{attempt_number}",
        evaluator_snapshot_tree_sha256=tree * 64,
        semantic_commitment=semantics or semantic_commitment(),
        evaluation_evidence_id=f"evaluation-phase:attempt-{attempt_number}",
        evaluation_completed=completed,
        evaluation_scorable=scorable,
        infrastructure_failure=infrastructure_failure,
    )


def test_first_attempt_requires_fresh_evaluation() -> None:
    decision = AttemptContinuationController().decide(current=candidate(1))

    assert decision == EvaluateFresh(
        current_attempt_id="attempt-1",
        reason=FreshEvaluationReason.FIRST_ATTEMPT,
        consecutive_unchanged_candidates=0,
    )


def test_candidate_decision_input_has_no_patch_artifact_or_byte_surface() -> None:
    assert {field.name for field in fields(AttemptCandidateState)} == {
        "coding_task_id",
        "task_position",
        "attempt_number",
        "attempt_id",
        "delta_base_tree_sha256",
        "evaluator_snapshot_tree_sha256",
        "semantic_commitment",
    }


def test_unchanged_second_attempt_reuses_complete_scorable_evaluation() -> None:
    decision = AttemptContinuationController().decide(
        current=candidate(2, tree="e", delta_base="e"),
        previous=prior_evaluation(),
    )

    assert isinstance(decision, ReusePriorEvaluation)
    assert decision.consecutive_unchanged_candidates == 1
    assert decision.reuse_evidence.current_attempt_id == "attempt-2"
    assert decision.reuse_evidence.source_attempt_id == "attempt-1"
    assert decision.reuse_evidence.source_evaluation_evidence_id == (
        "evaluation-phase:attempt-1"
    )
    assert decision.reuse_evidence.evaluator_not_invoked is True
    assert decision.reuse_evidence.timing.source_evidence_id == (
        "evaluation-phase:attempt-1"
    )


def test_changed_candidate_resets_the_unchanged_streak() -> None:
    decision = AttemptContinuationController().decide(
        current=candidate(2, tree="f", delta_base="e"),
        previous=prior_evaluation(),
        previous_consecutive_unchanged=1,
    )

    assert decision == EvaluateFresh(
        current_attempt_id="attempt-2",
        reason=FreshEvaluationReason.CANDIDATE_CHANGED,
        consecutive_unchanged_candidates=0,
    )


def test_semantic_change_requires_fresh_evaluation() -> None:
    decision = AttemptContinuationController().decide(
        current=candidate(
            2,
            tree="e",
            delta_base="e",
            semantics=semantic_commitment(configuration="f"),
        ),
        previous=prior_evaluation(),
        previous_consecutive_unchanged=1,
    )

    assert decision == EvaluateFresh(
        current_attempt_id="attempt-2",
        reason=FreshEvaluationReason.SEMANTIC_COMMITMENT_CHANGED,
        consecutive_unchanged_candidates=0,
    )


@pytest.mark.parametrize(
    "previous",
    (
        prior_evaluation(completed=False),
        prior_evaluation(scorable=False),
        prior_evaluation(infrastructure_failure=True),
    ),
)
def test_ineligible_source_requires_fresh_evaluation(previous: PriorEvaluationState) -> None:
    decision = AttemptContinuationController().decide(
        current=candidate(2, tree="e", delta_base="e"),
        previous=previous,
        previous_consecutive_unchanged=1,
    )

    assert decision == EvaluateFresh(
        current_attempt_id="attempt-2",
        reason=FreshEvaluationReason.SOURCE_EVALUATION_INELIGIBLE,
        consecutive_unchanged_candidates=0,
    )


def test_lineage_drift_is_rejected_instead_of_falling_back_to_evaluation() -> None:
    with pytest.raises(ValueError, match="lineage"):
        AttemptContinuationController().decide(
            current=candidate(2, tree="e", delta_base="f"),
            previous=prior_evaluation(),
        )


def test_second_consecutive_unchanged_candidate_stops_with_reuse_evidence() -> None:
    decision = AttemptContinuationController().decide(
        current=candidate(3, tree="e", delta_base="e"),
        previous=prior_evaluation(attempt_number=2),
        previous_consecutive_unchanged=1,
    )

    assert isinstance(decision, StopForConsecutiveUnchanged)
    assert decision.consecutive_unchanged_candidates == 2
    assert decision.cutoff == 2
    assert decision.reuse_evidence.current_attempt_id == "attempt-3"
    assert decision.reuse_evidence.source_attempt_id == "attempt-2"
    assert decision.reuse_evidence.evaluator_not_invoked is True
