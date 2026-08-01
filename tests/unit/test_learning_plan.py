from dataclasses import replace

import pytest

from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_plan import (
    LearningPositionPlan,
    LearningRunPlan,
    learning_run_plan_sha256,
)


def semantics(seed: str = "a") -> EvaluationSemanticCommitment:
    return EvaluationSemanticCommitment(
        evaluator_id="learning-evaluator",
        evaluator_runtime_sha256=seed * 64,
        evaluator_configuration_sha256=seed * 64,
        invocation_plan_sha256=seed * 64,
        authoritative_guard_assets_sha256=seed * 64,
        evaluation_request_context_sha256=seed * 64,
    )


def position(number: int, seed: str = "a") -> LearningPositionPlan:
    return LearningPositionPlan(
        task_position=number,
        coding_task_id=f"task-{number}",
        evaluation_semantic_commitment=semantics(seed),
    )


def run_plan() -> LearningRunPlan:
    return LearningRunPlan(
        run_id="run-1",
        planned_ordinal=1,
        scenario_id="swe-context-django-16",
        scenario_content_sha256="6" * 64,
        coding_agent_id="codex",
        variant_id="ai-wiki",
        mechanism_id="ai-wiki",
        repetition=1,
        positions=(position(1), position(2, "b")),
    )


def test_learning_run_plan_binds_method_and_every_ordered_position() -> None:
    plan = run_plan()

    assert plan.task_positions == (1, 2)
    assert plan.coding_task_ids == ("task-1", "task-2")
    assert len(learning_run_plan_sha256(plan)) == 64
    assert learning_run_plan_sha256(plan) == learning_run_plan_sha256(plan)


def test_learning_run_plan_rejects_a_short_or_reordered_position_vector() -> None:
    plan = run_plan()

    with pytest.raises(ValueError, match="consecutive"):
        replace(plan, positions=(position(2),))


def test_learning_run_plan_hash_changes_with_evaluator_semantics() -> None:
    plan = run_plan()
    drifted = replace(
        plan,
        positions=(position(1, "c"), plan.positions[1]),
    )

    assert learning_run_plan_sha256(plan) != learning_run_plan_sha256(drifted)
