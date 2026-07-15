from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agent_memory_lab.models.outcomes import (
    CodingTaskResult,
    Completed,
    EffectiveCodingTaskResult,
    EffectiveFailedAt,
    Exhausted,
    FailedAt,
    FailedBetweenPositions,
    MechanismFailed,
    TerminalCodingTaskFailureEvent,
)
from agent_memory_lab.models.run_records import RunRecordEnvelope


class IntegerSubclass(int):
    pass


class StringSubclass(str):
    pass


class CompletedSubclass(Completed):
    pass


class ExhaustedSubclass(Exhausted):
    pass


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
    "build",
    (
        lambda: TerminalCodingTaskFailureEvent(
            StringSubclass("event-1"),
            1,
            Exhausted(1),
        ),
        lambda: TerminalCodingTaskFailureEvent(
            "event-1",
            IntegerSubclass(1),
            Exhausted(1),
        ),
        lambda: TerminalCodingTaskFailureEvent(
            "event-1",
            1,
            ExhaustedSubclass(1),
        ),
    ),
)
def test_terminal_failure_event_requires_exact_identity_position_and_failure_types(build) -> None:
    with pytest.raises((TypeError, ValueError)):
        build()


@pytest.mark.parametrize(
    "build",
    (
        lambda: CodingTaskResult(IntegerSubclass(1), 1, Completed()),
        lambda: CodingTaskResult(1, IntegerSubclass(1), Completed()),
        lambda: CodingTaskResult(1, 1, "Completed"),
        lambda: CodingTaskResult(1, 1, CompletedSubclass()),
        lambda: CodingTaskResult(1, None, Exhausted(1), ""),
        lambda: CodingTaskResult(1, None, Exhausted(1), StringSubclass("event-1")),
    ),
)
def test_raw_coding_task_result_rejects_coerced_values_before_envelope_persistence(build) -> None:
    with pytest.raises((TypeError, ValueError)):
        build()


@pytest.mark.parametrize(
    "build",
    (
        lambda: EffectiveCodingTaskResult(IntegerSubclass(1), 1, Completed()),
        lambda: EffectiveCodingTaskResult(1, IntegerSubclass(1), Completed()),
        lambda: EffectiveCodingTaskResult(1, 1, "Completed"),
        lambda: EffectiveCodingTaskResult(1, 1, CompletedSubclass()),
    ),
)
def test_effective_coding_task_result_requires_exact_positions_and_outcome(build) -> None:
    with pytest.raises((TypeError, ValueError)):
        build()


@pytest.mark.parametrize(
    "build",
    (
        lambda: FailedAt(IntegerSubclass(1), Exhausted(1)),
        lambda: FailedAt(1, "Exhausted"),
        lambda: FailedAt(1, ExhaustedSubclass(1)),
        lambda: FailedBetweenPositions(IntegerSubclass(1), 2, "incident-1"),
        lambda: FailedBetweenPositions(1, IntegerSubclass(2), "incident-1"),
        lambda: FailedBetweenPositions(1, 2, StringSubclass("incident-1")),
        lambda: FailedBetweenPositions(1, 2, 1),
    ),
)
def test_raw_run_failures_reject_coerced_positions_outcomes_and_incident_ids(build) -> None:
    with pytest.raises((TypeError, ValueError)):
        build()


@pytest.mark.parametrize(
    "build",
    (
        lambda: EffectiveFailedAt(IntegerSubclass(1), Exhausted(1)),
        lambda: EffectiveFailedAt(1, "Exhausted"),
        lambda: EffectiveFailedAt(1, ExhaustedSubclass(1)),
    ),
)
def test_effective_run_failure_requires_an_exact_terminal_failure(build) -> None:
    with pytest.raises((TypeError, ValueError)):
        build()


def test_invalid_raw_outcome_cannot_cross_the_run_record_envelope() -> None:
    with pytest.raises((TypeError, ValueError)):
        _envelope(CodingTaskResult(1, 1, "Completed"))


def test_terminal_failure_members_keep_their_own_exact_scalar_contracts() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        Exhausted(IntegerSubclass(1))

    with pytest.raises(TypeError, match="MechanismFailurePhase"):
        MechanismFailed("setup")  # type: ignore[arg-type]
