from dataclasses import fields, replace

import pytest

from agent_memory_lab.models.learning_evidence import (
    EvaluationReuseEvidence,
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
    ReusedTiming,
)


def test_timing_variants_make_measured_reused_and_not_run_states_disjoint() -> None:
    measured = MeasuredTiming(
        evidence_id="evaluation-phase:attempt-1",
        clock_domain_id="host-monotonic",
        started_monotonic=10.0,
        ended_monotonic=12.5,
        duration_seconds=2.5,
    )
    reused = ReusedTiming(
        evidence_id="evaluation-reuse:attempt-2",
        source_evidence_id="evaluation-phase:attempt-1",
    )
    not_run = NotRunTiming(
        evidence_id="evaluation-not-run:attempt-3",
        reason_code=NotRunReasonCode.TASK_SOLVED,
    )

    assert measured.duration_seconds == 2.5
    assert {field.name for field in fields(reused)} == {
        "evidence_id",
        "source_evidence_id",
    }
    assert {field.name for field in fields(not_run)} == {
        "evidence_id",
        "reason_code",
    }


@pytest.mark.parametrize(
    "values",
    (
        {"started_monotonic": float("nan")},
        {"ended_monotonic": float("inf")},
        {"ended_monotonic": 9.0},
        {"duration_seconds": -1.0},
        {"duration_seconds": 3.0},
    ),
)
def test_measured_timing_rejects_untrustworthy_intervals(values: dict[str, float]) -> None:
    arguments = {
        "evidence_id": "evaluation-phase:attempt-1",
        "clock_domain_id": "host-monotonic",
        "started_monotonic": 10.0,
        "ended_monotonic": 12.5,
        "duration_seconds": 2.5,
    }
    arguments.update(values)

    with pytest.raises(ValueError):
        MeasuredTiming(**arguments)


def test_non_measured_timing_rejects_self_reference_and_untyped_reason() -> None:
    with pytest.raises(ValueError, match="distinct"):
        ReusedTiming(
            evidence_id="same-evidence",
            source_evidence_id="same-evidence",
        )

    with pytest.raises(ValueError, match="NotRunReasonCode"):
        NotRunTiming(
            evidence_id="evaluation-not-run:attempt-3",
            reason_code="free form provider output is forbidden",
        )


def semantic_commitment(*, configuration: str = "b") -> EvaluationSemanticCommitment:
    return EvaluationSemanticCommitment(
        evaluator_id="private-evaluator",
        evaluator_runtime_sha256="a" * 64,
        evaluator_configuration_sha256=configuration * 64,
        invocation_plan_sha256="c" * 64,
        authoritative_guard_assets_sha256="d" * 64,
        evaluation_request_context_sha256="e" * 64,
    )


def test_evaluation_reuse_evidence_contains_only_commitments_and_typed_identities() -> None:
    reuse = EvaluationReuseEvidence(
        evidence_id="evaluation-reuse:attempt-2",
        coding_task_id="task-1",
        task_position=1,
        current_attempt_number=2,
        current_attempt_id="attempt-2",
        current_candidate_tree_sha256="e" * 64,
        source_attempt_number=1,
        source_attempt_id="attempt-1",
        source_candidate_tree_sha256="e" * 64,
        source_evaluation_evidence_id="evaluation-phase:attempt-1",
        current_semantic_commitment=semantic_commitment(),
        source_semantic_commitment=semantic_commitment(),
        timing=ReusedTiming(
            evidence_id="evaluation-reuse-timing:attempt-2",
            source_evidence_id="evaluation-phase:attempt-1",
        ),
        source_evaluation_completed=True,
        source_evaluation_scorable=True,
        source_infrastructure_failure=False,
        evaluator_not_invoked=True,
    )

    assert reuse.evaluator_not_invoked is True
    assert {field.name for field in fields(reuse.current_semantic_commitment)} == {
        "evaluator_id",
        "evaluator_runtime_sha256",
        "evaluator_configuration_sha256",
        "invocation_plan_sha256",
        "authoritative_guard_assets_sha256",
        "evaluation_request_context_sha256",
    }


def test_semantic_commitment_rejects_non_commitment_data() -> None:
    with pytest.raises(ValueError, match="evaluator_id"):
        replace(semantic_commitment(), evaluator_id="private evaluator output")

    with pytest.raises(ValueError, match="SHA-256"):
        replace(semantic_commitment(), invocation_plan_sha256="not-a-hash")


def test_evaluation_reuse_evidence_rejects_unproven_reuse() -> None:
    valid = EvaluationReuseEvidence(
        evidence_id="evaluation-reuse:attempt-2",
        coding_task_id="task-1",
        task_position=1,
        current_attempt_number=2,
        current_attempt_id="attempt-2",
        current_candidate_tree_sha256="e" * 64,
        source_attempt_number=1,
        source_attempt_id="attempt-1",
        source_candidate_tree_sha256="e" * 64,
        source_evaluation_evidence_id="evaluation-phase:attempt-1",
        current_semantic_commitment=semantic_commitment(),
        source_semantic_commitment=semantic_commitment(),
        timing=ReusedTiming(
            evidence_id="evaluation-reuse-timing:attempt-2",
            source_evidence_id="evaluation-phase:attempt-1",
        ),
        source_evaluation_completed=True,
        source_evaluation_scorable=True,
        source_infrastructure_failure=False,
        evaluator_not_invoked=True,
    )

    invalid_changes = (
        {"current_candidate_tree_sha256": "f" * 64},
        {"current_semantic_commitment": semantic_commitment(configuration="f")},
        {"current_attempt_number": 3},
        {"current_attempt_id": "attempt-1"},
        {"evidence_id": "evaluation-phase:attempt-1"},
        {"evidence_id": "evaluation-reuse-timing:attempt-2"},
        {"source_evaluation_completed": False},
        {"source_evaluation_scorable": False},
        {"source_infrastructure_failure": True},
        {"evaluator_not_invoked": False},
        {
            "timing": ReusedTiming(
                evidence_id="evaluation-reuse-timing:attempt-2",
                source_evidence_id="different-evaluation",
            )
        },
    )

    for changes in invalid_changes:
        with pytest.raises(ValueError):
            replace(valid, **changes)
