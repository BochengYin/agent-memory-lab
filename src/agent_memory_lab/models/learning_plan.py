"""Manifest-bound run and position plans for evaluation-driven learning."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class LearningPositionPlan:
    task_position: int
    coding_task_id: str
    evaluation_semantic_commitment: EvaluationSemanticCommitment

    def __post_init__(self) -> None:
        require_positive_integer("task_position", self.task_position)
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        if type(self.evaluation_semantic_commitment) is not EvaluationSemanticCommitment:
            raise ValueError(
                "evaluation_semantic_commitment must be an EvaluationSemanticCommitment"
            )


@dataclass(frozen=True)
class LearningRunPlan:
    """One exact BenchmarkRun, including method and every expected CodingTask."""

    run_id: str
    planned_ordinal: int
    scenario_id: str
    scenario_content_sha256: str
    coding_agent_id: str
    variant_id: str
    mechanism_id: str
    repetition: int
    positions: tuple[LearningPositionPlan, ...]

    def __post_init__(self) -> None:
        for name in (
            "run_id",
            "scenario_id",
            "coding_agent_id",
            "variant_id",
            "mechanism_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        require_positive_integer("planned_ordinal", self.planned_ordinal)
        require_positive_integer("repetition", self.repetition)
        require_lowercase_sha256("scenario_content_sha256", self.scenario_content_sha256)
        if type(self.positions) is not tuple or not self.positions or any(
            type(position) is not LearningPositionPlan for position in self.positions
        ):
            raise ValueError("positions must contain LearningPositionPlan values")
        if self.task_positions != tuple(range(1, len(self.positions) + 1)):
            raise ValueError("learning positions must be consecutive from 1")
        if len(self.coding_task_ids) != len(set(self.coding_task_ids)):
            raise ValueError("coding_task_ids must be unique within a run")

    @property
    def task_positions(self) -> tuple[int, ...]:
        return tuple(position.task_position for position in self.positions)

    @property
    def coding_task_ids(self) -> tuple[str, ...]:
        return tuple(position.coding_task_id for position in self.positions)

    def position(self, task_position: int) -> LearningPositionPlan:
        require_positive_integer("task_position", task_position)
        if task_position > len(self.positions):
            raise ValueError("task_position is not present in the learning run plan")
        return self.positions[task_position - 1]


def learning_run_plan_sha256(plan: LearningRunPlan) -> str:
    if type(plan) is not LearningRunPlan:
        raise TypeError("plan must be a LearningRunPlan")
    encoded = json.dumps(
        learning_run_plan_payload(plan),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def learning_run_plan_payload(plan: LearningRunPlan) -> dict[str, object]:
    if type(plan) is not LearningRunPlan:
        raise TypeError("plan must be a LearningRunPlan")
    return {
        "run_id": plan.run_id,
        "planned_ordinal": plan.planned_ordinal,
        "scenario_id": plan.scenario_id,
        "scenario_content_sha256": plan.scenario_content_sha256,
        "coding_agent_id": plan.coding_agent_id,
        "variant_id": plan.variant_id,
        "mechanism_id": plan.mechanism_id,
        "repetition": plan.repetition,
        "positions": [
            {
                "task_position": position.task_position,
                "coding_task_id": position.coding_task_id,
                "evaluation_semantic_commitment": {
                    "evaluator_id": commitment.evaluator_id,
                    "evaluator_runtime_sha256": commitment.evaluator_runtime_sha256,
                    "evaluator_configuration_sha256": (
                        commitment.evaluator_configuration_sha256
                    ),
                    "invocation_plan_sha256": commitment.invocation_plan_sha256,
                    "authoritative_guard_assets_sha256": (
                        commitment.authoritative_guard_assets_sha256
                    ),
                    "evaluation_request_context_sha256": (
                        commitment.evaluation_request_context_sha256
                    ),
                },
            }
            for position in plan.positions
            for commitment in (position.evaluation_semantic_commitment,)
        ],
    }
