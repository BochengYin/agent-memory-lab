"""Pure continuation decisions for sealed diagnostic Attempt candidates."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.learning_evidence import (
    EvaluationReuseEvidence,
    EvaluationSemanticCommitment,
    ReusedTiming,
)
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class AttemptCandidateState:
    """Hash-only current candidate state; no patch artifact or bytes enter this API."""

    coding_task_id: str
    task_position: int
    attempt_number: int
    attempt_id: str
    delta_base_tree_sha256: str
    evaluator_snapshot_tree_sha256: str
    semantic_commitment: EvaluationSemanticCommitment

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier("attempt_id", self.attempt_id)
        require_positive_integer("task_position", self.task_position)
        require_positive_integer("attempt_number", self.attempt_number)
        require_lowercase_sha256("delta_base_tree_sha256", self.delta_base_tree_sha256)
        require_lowercase_sha256(
            "evaluator_snapshot_tree_sha256",
            self.evaluator_snapshot_tree_sha256,
        )
        if type(self.semantic_commitment) is not EvaluationSemanticCommitment:
            raise ValueError("semantic_commitment must be an EvaluationSemanticCommitment")


@dataclass(frozen=True)
class PriorEvaluationState:
    """Public eligibility and commitment state for the immediately preceding Attempt."""

    coding_task_id: str
    task_position: int
    attempt_number: int
    attempt_id: str
    evaluator_snapshot_tree_sha256: str
    semantic_commitment: EvaluationSemanticCommitment
    evaluation_evidence_id: str
    evaluation_completed: bool
    evaluation_scorable: bool
    infrastructure_failure: bool

    def __post_init__(self) -> None:
        for name in ("coding_task_id", "attempt_id", "evaluation_evidence_id"):
            validate_stable_identifier(name, getattr(self, name))
        require_positive_integer("task_position", self.task_position)
        require_positive_integer("attempt_number", self.attempt_number)
        require_lowercase_sha256(
            "evaluator_snapshot_tree_sha256",
            self.evaluator_snapshot_tree_sha256,
        )
        if type(self.semantic_commitment) is not EvaluationSemanticCommitment:
            raise ValueError("semantic_commitment must be an EvaluationSemanticCommitment")
        for name in (
            "evaluation_completed",
            "evaluation_scorable",
            "infrastructure_failure",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")


class FreshEvaluationReason(str, Enum):
    FIRST_ATTEMPT = "first_attempt"
    CANDIDATE_CHANGED = "candidate_changed"
    SEMANTIC_COMMITMENT_CHANGED = "semantic_commitment_changed"
    SOURCE_EVALUATION_INELIGIBLE = "source_evaluation_ineligible"


@dataclass(frozen=True)
class EvaluateFresh:
    current_attempt_id: str
    reason: FreshEvaluationReason
    consecutive_unchanged_candidates: int

    def __post_init__(self) -> None:
        validate_stable_identifier("current_attempt_id", self.current_attempt_id)
        if type(self.reason) is not FreshEvaluationReason:
            raise ValueError("reason must be a FreshEvaluationReason")
        if self.consecutive_unchanged_candidates != 0:
            raise ValueError("fresh evaluation must reset the unchanged-candidate streak")


@dataclass(frozen=True)
class ReusePriorEvaluation:
    reuse_evidence: EvaluationReuseEvidence
    consecutive_unchanged_candidates: int

    def __post_init__(self) -> None:
        if type(self.reuse_evidence) is not EvaluationReuseEvidence:
            raise ValueError("reuse_evidence must be EvaluationReuseEvidence")
        require_positive_integer(
            "consecutive_unchanged_candidates",
            self.consecutive_unchanged_candidates,
        )


@dataclass(frozen=True)
class StopForConsecutiveUnchanged:
    reuse_evidence: EvaluationReuseEvidence
    consecutive_unchanged_candidates: int
    cutoff: int

    def __post_init__(self) -> None:
        if type(self.reuse_evidence) is not EvaluationReuseEvidence:
            raise ValueError("reuse_evidence must be EvaluationReuseEvidence")
        require_positive_integer(
            "consecutive_unchanged_candidates",
            self.consecutive_unchanged_candidates,
        )
        require_positive_integer("cutoff", self.cutoff)
        if self.consecutive_unchanged_candidates != self.cutoff:
            raise ValueError("stop evidence must identify the streak that reached the cutoff")


@dataclass(frozen=True)
class AttemptContinuationController:
    consecutive_unchanged_cutoff: int = 2

    def __post_init__(self) -> None:
        require_positive_integer(
            "consecutive_unchanged_cutoff",
            self.consecutive_unchanged_cutoff,
        )

    def decide(
        self,
        *,
        current: AttemptCandidateState,
        previous: PriorEvaluationState | None = None,
        previous_consecutive_unchanged: int = 0,
    ) -> EvaluateFresh | ReusePriorEvaluation | StopForConsecutiveUnchanged:
        if type(current) is not AttemptCandidateState:
            raise ValueError("current must be an AttemptCandidateState")
        if current.attempt_number == 1:
            if previous is not None or previous_consecutive_unchanged != 0:
                raise ValueError("the first Attempt cannot have prior continuation state")
            return EvaluateFresh(
                current_attempt_id=current.attempt_id,
                reason=FreshEvaluationReason.FIRST_ATTEMPT,
                consecutive_unchanged_candidates=0,
            )
        if type(previous) is not PriorEvaluationState:
            raise ValueError("a later Attempt requires PriorEvaluationState")
        if (
            current.coding_task_id != previous.coding_task_id
            or current.task_position != previous.task_position
            or current.attempt_number != previous.attempt_number + 1
            or current.attempt_id == previous.attempt_id
        ):
            raise ValueError("current and previous Attempt identities are not consecutive")
        if (
            isinstance(previous_consecutive_unchanged, bool)
            or not isinstance(previous_consecutive_unchanged, int)
            or previous_consecutive_unchanged < 0
            or previous_consecutive_unchanged >= self.consecutive_unchanged_cutoff
        ):
            raise ValueError("previous unchanged-candidate streak is invalid")
        if current.delta_base_tree_sha256 != previous.evaluator_snapshot_tree_sha256:
            raise ValueError("current candidate lineage does not start at the previous tree")
        if current.evaluator_snapshot_tree_sha256 != previous.evaluator_snapshot_tree_sha256:
            return EvaluateFresh(
                current_attempt_id=current.attempt_id,
                reason=FreshEvaluationReason.CANDIDATE_CHANGED,
                consecutive_unchanged_candidates=0,
            )
        if current.semantic_commitment != previous.semantic_commitment:
            return EvaluateFresh(
                current_attempt_id=current.attempt_id,
                reason=FreshEvaluationReason.SEMANTIC_COMMITMENT_CHANGED,
                consecutive_unchanged_candidates=0,
            )
        if not (
            previous.evaluation_completed
            and previous.evaluation_scorable
            and not previous.infrastructure_failure
        ):
            return EvaluateFresh(
                current_attempt_id=current.attempt_id,
                reason=FreshEvaluationReason.SOURCE_EVALUATION_INELIGIBLE,
                consecutive_unchanged_candidates=0,
            )

        consecutive_unchanged = previous_consecutive_unchanged + 1
        reuse_evidence = EvaluationReuseEvidence(
            evidence_id=f"evaluation-reuse:{current.attempt_id}",
            coding_task_id=current.coding_task_id,
            task_position=current.task_position,
            current_attempt_number=current.attempt_number,
            current_attempt_id=current.attempt_id,
            current_candidate_tree_sha256=current.evaluator_snapshot_tree_sha256,
            source_attempt_number=previous.attempt_number,
            source_attempt_id=previous.attempt_id,
            source_candidate_tree_sha256=previous.evaluator_snapshot_tree_sha256,
            source_evaluation_evidence_id=previous.evaluation_evidence_id,
            current_semantic_commitment=current.semantic_commitment,
            source_semantic_commitment=previous.semantic_commitment,
            timing=ReusedTiming(
                evidence_id=f"evaluation-reuse-timing:{current.attempt_id}",
                source_evidence_id=previous.evaluation_evidence_id,
            ),
            source_evaluation_completed=previous.evaluation_completed,
            source_evaluation_scorable=previous.evaluation_scorable,
            source_infrastructure_failure=previous.infrastructure_failure,
            evaluator_not_invoked=True,
        )
        if consecutive_unchanged >= self.consecutive_unchanged_cutoff:
            return StopForConsecutiveUnchanged(
                reuse_evidence=reuse_evidence,
                consecutive_unchanged_candidates=consecutive_unchanged,
                cutoff=self.consecutive_unchanged_cutoff,
            )
        return ReusePriorEvaluation(
            reuse_evidence=reuse_evidence,
            consecutive_unchanged_candidates=consecutive_unchanged,
        )
