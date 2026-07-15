from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    GuardAssetDivergenceEvidence,
    GuardAssetDivergenceOrigin,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.run_records import RunRecordEnvelope


class IntegerSubclass(int):
    pass


class StringSubclass(str):
    pass


def _snapshot() -> EvaluationSnapshot:
    return EvaluationSnapshot(
        snapshot_id="snapshot-1",
        phase=EvaluationPhase.PRE_SETUP,
        task_position=1,
        attempt_number=None,
        observations=(),
    )


def _execution_result(
    *,
    infrastructure_failure_reason: str | None = None,
) -> EvaluationExecutionResult:
    correctness = (
        TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
        if infrastructure_failure_reason is not None
        else TaskCorrectnessVerdict.FAIL
    )
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(_snapshot(), correctness, ()),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id="phase-evidence-1",
        invocation_evidence_ids=(),
        infrastructure_failure_reason=infrastructure_failure_reason,
    )


def _envelope(payload: object) -> RunRecordEnvelope:
    return RunRecordEnvelope(
        schema_version=1,
        record_id="record-1",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 16, tzinfo=UTC),
        task_position=1,
        payload=payload,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("snapshot_id", 1),
        ("snapshot_id", StringSubclass("snapshot-1")),
        ("phase", "pre_setup"),
        ("task_position", IntegerSubclass(1)),
    ),
)
def test_evaluation_snapshot_requires_exact_identity_and_position_types(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        replace(_snapshot(), **{field_name: invalid_value})


@pytest.mark.parametrize("attempt_number", (True, 1.0, IntegerSubclass(1)))
def test_attempt_snapshot_requires_an_exact_positive_attempt_number(
    attempt_number: object,
) -> None:
    with pytest.raises(ValueError, match="attempt_number"):
        EvaluationSnapshot(
            snapshot_id="snapshot-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=attempt_number,  # type: ignore[arg-type]
            observations=(),
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("invocation_id", ""),
        ("invocation_id", StringSubclass("guard:visible")),
        ("stdout", StringSubclass("output")),
        ("stdout", 1),
        ("stderr", StringSubclass("error")),
        ("stderr", 1),
    ),
)
def test_private_test_detail_requires_exact_strings(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        PrivateTestDetail(
            invocation_id=(invalid_value if field_name == "invocation_id" else "guard:visible"),
            stdout=invalid_value if field_name == "stdout" else "",
            stderr=invalid_value if field_name == "stderr" else "",
        )


def test_private_test_detail_allows_empty_captured_streams() -> None:
    assert PrivateTestDetail("guard:visible", "", "").stdout == ""


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("guard_assets_verified", 1),
        ("evaluator_containers_removed", 1),
        ("phase_evidence_id", StringSubclass("phase-evidence-1")),
        ("infrastructure_failure_reason", ""),
        ("infrastructure_failure_reason", 1),
        (
            "infrastructure_failure_reason",
            StringSubclass("evaluator unavailable"),
        ),
    ),
)
def test_evaluation_execution_result_requires_exact_safety_evidence_types(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        replace(_execution_result(), **{field_name: invalid_value})


def test_evaluation_execution_result_preserves_infrastructure_reason_semantics() -> None:
    assert _execution_result().infrastructure_failure_reason is None
    assert (
        _execution_result(
            infrastructure_failure_reason="evaluator unavailable"
        ).infrastructure_failure_reason
        == "evaluator unavailable"
    )


def test_invalid_private_evaluation_evidence_cannot_cross_the_run_record_envelope() -> None:
    with pytest.raises(ValueError):
        _envelope(
            replace(
                _execution_result(),
                infrastructure_failure_reason=1,
            )
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("reason", StringSubclass("guard changed")),
        ("origin", "protected_visible_surface"),
        ("actor", "candidate"),
        ("evidence_integrity", 1),
    ),
)
def test_guard_asset_divergence_evidence_requires_exact_authoritative_types(
    field_name: str,
    invalid_value: object,
) -> None:
    values: dict[str, object] = {
        "reason": "guard changed",
        "origin": GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE,
        "actor": IncidentActor.CANDIDATE,
        "evidence_integrity": True,
    }
    values[field_name] = invalid_value

    with pytest.raises(ValueError, match=field_name):
        GuardAssetDivergenceEvidence(**values)  # type: ignore[arg-type]
