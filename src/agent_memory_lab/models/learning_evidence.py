"""Typed, provider-data-free evidence for diagnostic learning decisions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isclose, isfinite

from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier


def _require_finite_non_negative(name: str, value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite non-negative number")


@dataclass(frozen=True)
class MeasuredTiming:
    """A real interval measured in one explicitly named monotonic clock domain."""

    evidence_id: str
    clock_domain_id: str
    started_monotonic: float
    ended_monotonic: float
    duration_seconds: float

    def __post_init__(self) -> None:
        validate_stable_identifier("evidence_id", self.evidence_id)
        validate_stable_identifier("clock_domain_id", self.clock_domain_id)
        for name in ("started_monotonic", "ended_monotonic", "duration_seconds"):
            _require_finite_non_negative(name, getattr(self, name))
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("measured timing ended before it started")
        if not isclose(
            self.duration_seconds,
            self.ended_monotonic - self.started_monotonic,
        ):
            raise ValueError("duration_seconds must match the measured interval")


@dataclass(frozen=True)
class ReusedTiming:
    """An operation not rerun because exact prior evidence was reused."""

    evidence_id: str
    source_evidence_id: str

    def __post_init__(self) -> None:
        validate_stable_identifier("evidence_id", self.evidence_id)
        validate_stable_identifier("source_evidence_id", self.source_evidence_id)
        if self.evidence_id == self.source_evidence_id:
            raise ValueError("reused and source evidence ids must be distinct")


class NotRunReasonCode(str, Enum):
    TASK_PASSED = "task_passed"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"
    TASK_SOLVED = "task_solved"


@dataclass(frozen=True)
class NotRunTiming:
    """An operation intentionally not run, with no fabricated numeric duration."""

    evidence_id: str
    reason_code: NotRunReasonCode

    def __post_init__(self) -> None:
        validate_stable_identifier("evidence_id", self.evidence_id)
        if type(self.reason_code) is not NotRunReasonCode:
            raise ValueError("reason_code must be a NotRunReasonCode")


TimingEvidence = MeasuredTiming | ReusedTiming | NotRunTiming


@dataclass(frozen=True)
class EvaluationSemanticCommitment:
    """Public hashes and ids that determine evaluator semantics."""

    evaluator_id: str
    evaluator_runtime_sha256: str
    evaluator_configuration_sha256: str
    invocation_plan_sha256: str
    authoritative_guard_assets_sha256: str
    evaluation_request_context_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator_id", self.evaluator_id)
        for name in (
            "evaluator_runtime_sha256",
            "evaluator_configuration_sha256",
            "invocation_plan_sha256",
            "authoritative_guard_assets_sha256",
            "evaluation_request_context_sha256",
        ):
            require_lowercase_sha256(name, getattr(self, name))


@dataclass(frozen=True)
class EvaluationReuseEvidence:
    """Proof that one current Attempt reused one exact prior evaluation."""

    evidence_id: str
    coding_task_id: str
    task_position: int
    current_attempt_number: int
    current_attempt_id: str
    current_candidate_tree_sha256: str
    source_attempt_number: int
    source_attempt_id: str
    source_candidate_tree_sha256: str
    source_evaluation_evidence_id: str
    current_semantic_commitment: EvaluationSemanticCommitment
    source_semantic_commitment: EvaluationSemanticCommitment
    timing: ReusedTiming
    source_evaluation_completed: bool
    source_evaluation_scorable: bool
    source_infrastructure_failure: bool
    evaluator_not_invoked: bool = True

    def __post_init__(self) -> None:
        for name in (
            "evidence_id",
            "coding_task_id",
            "current_attempt_id",
            "source_attempt_id",
            "source_evaluation_evidence_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        for name in ("task_position", "current_attempt_number", "source_attempt_number"):
            require_positive_integer(name, getattr(self, name))
        if self.current_attempt_number != self.source_attempt_number + 1:
            raise ValueError("evaluation reuse requires the immediately preceding Attempt")
        if self.current_attempt_id == self.source_attempt_id:
            raise ValueError("current and source Attempt ids must be distinct")
        for name in (
            "current_candidate_tree_sha256",
            "source_candidate_tree_sha256",
        ):
            require_lowercase_sha256(name, getattr(self, name))
        if self.current_candidate_tree_sha256 != self.source_candidate_tree_sha256:
            raise ValueError("evaluation reuse requires unchanged candidate trees")
        if type(self.current_semantic_commitment) is not EvaluationSemanticCommitment or type(
            self.source_semantic_commitment
        ) is not EvaluationSemanticCommitment:
            raise ValueError("evaluation reuse requires typed semantic commitments")
        if self.current_semantic_commitment != self.source_semantic_commitment:
            raise ValueError("evaluation reuse requires identical semantic commitments")
        if type(self.timing) is not ReusedTiming:
            raise ValueError("evaluation reuse requires ReusedTiming")
        if self.timing.source_evidence_id != self.source_evaluation_evidence_id:
            raise ValueError("reuse timing must reference the source evaluation evidence")
        if len(
            {
                self.evidence_id,
                self.timing.evidence_id,
                self.source_evaluation_evidence_id,
            }
        ) != 3:
            raise ValueError("reuse, timing, and source evidence ids must be distinct")
        for name in (
            "source_evaluation_completed",
            "source_evaluation_scorable",
            "source_infrastructure_failure",
            "evaluator_not_invoked",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if not self.source_evaluation_completed:
            raise ValueError("evaluation reuse requires a completed source evaluation")
        if not self.source_evaluation_scorable:
            raise ValueError("evaluation reuse requires a scorable source evaluation")
        if self.source_infrastructure_failure:
            raise ValueError("evaluation reuse cannot use an infrastructure-failed source")
        if not self.evaluator_not_invoked:
            raise ValueError("evaluation reuse must prove evaluator_not_invoked")
