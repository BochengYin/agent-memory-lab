from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import PolicyResolutionRecord, RunRecordEnvelope


class IntegerSubclass(int):
    pass


class AttemptPolicySubclass(AttemptPolicy):
    pass


class PhaseDeadlinePolicySubclass(PhaseDeadlinePolicy):
    pass


def _deadlines() -> PhaseDeadlinePolicy:
    return PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=2,
        memory_setup_timeout_seconds=2,
        evaluation_invocation_timeout_seconds=2,
        evaluation_phase_timeout_seconds=6,
        evaluation_overhead_margin_seconds=1,
        finalization_timeout_seconds=2,
        memory_cleanup_timeout_seconds=2,
        environment_close_timeout_seconds=2,
    )


def _resolved_policies() -> ResolvedPolicies:
    attempts = AttemptPolicy(max_attempts_per_coding_task=2, agent_phase_timeout_seconds=5)
    deadlines = _deadlines()
    return ResolvedPolicies(
        attempt_policy=attempts,
        phase_deadline_policy=deadlines,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=attempts,
        suite_phase_deadline_policy=deadlines,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )


@pytest.mark.parametrize(
    "build",
    (
        lambda: AttemptPolicy(max_attempts_per_coding_task=IntegerSubclass(2)),
        lambda: AttemptPolicy(agent_phase_timeout_seconds=IntegerSubclass(5)),
        lambda: replace(
            _deadlines(),
            agent_phase_close_timeout_seconds=IntegerSubclass(2),
        ),
        lambda: _deadlines().validate_sequential_evaluation(IntegerSubclass(2)),
    ),
)
def test_policy_limits_require_exact_positive_integers(build) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        build()


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("attempt_policy", AttemptPolicySubclass()),
        (
            "phase_deadline_policy",
            PhaseDeadlinePolicySubclass(2, 2, 2, 6, 1, 2, 2, 2),
        ),
        ("feedback_policy", "sanitized_failure_feedback"),
        ("suite_attempt_policy", AttemptPolicySubclass()),
        (
            "suite_phase_deadline_policy",
            PhaseDeadlinePolicySubclass(2, 2, 2, 6, 1, 2, 2, 2),
        ),
        ("source", "suite_canonical"),
        ("canonical", 1),
        ("comparative", 1),
    ),
)
def test_resolved_policies_require_exact_policy_enum_and_bool_types(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        replace(_resolved_policies(), **{field_name: invalid_value})


def test_invalid_resolved_policy_cannot_cross_the_run_record_envelope() -> None:
    attempts = AttemptPolicy(max_attempts_per_coding_task=2, agent_phase_timeout_seconds=5)
    deadlines = _deadlines()

    with pytest.raises(ValueError, match="feedback_policy"):
        RunRecordEnvelope(
            schema_version=1,
            record_id="record-1",
            sequence_number=1,
            recorded_at_utc=datetime(2026, 7, 16, tzinfo=UTC),
            task_position=None,
            payload=PolicyResolutionRecord(
                policy_resolution_id="policy-1",
                policies=ResolvedPolicies(
                    attempt_policy=attempts,
                    phase_deadline_policy=deadlines,
                    feedback_policy="sanitized_failure_feedback",  # type: ignore[arg-type]
                    suite_attempt_policy=attempts,
                    suite_phase_deadline_policy=deadlines,
                    source=PolicySource.SUITE_CANONICAL,
                    canonical=True,
                    comparative=True,
                ),
            ),
        )
