import pytest

from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


def phase_deadline_policy() -> PhaseDeadlinePolicy:
    return PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=17,
        memory_setup_timeout_seconds=60,
        evaluation_invocation_timeout_seconds=10,
        evaluation_phase_timeout_seconds=35,
        evaluation_overhead_margin_seconds=5,
        finalization_timeout_seconds=20,
        memory_cleanup_timeout_seconds=30,
        environment_close_timeout_seconds=40,
    )


def test_attempt_policy_uses_suite_canonical_limits() -> None:
    policy = AttemptPolicy()

    assert policy.max_attempts_per_coding_task == 10
    assert policy.agent_phase_timeout_seconds == 7200


def test_attempt_policy_rejects_non_positive_limits() -> None:
    with pytest.raises(ValueError, match="max_attempts_per_coding_task"):
        AttemptPolicy(max_attempts_per_coding_task=0)

    with pytest.raises(ValueError, match="agent_phase_timeout_seconds"):
        AttemptPolicy(agent_phase_timeout_seconds=0)


def test_phase_deadline_policy_keeps_agent_and_close_clocks_independent() -> None:
    attempt_policy = AttemptPolicy(agent_phase_timeout_seconds=7200)
    deadlines = PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=17,
        memory_setup_timeout_seconds=60,
        evaluation_invocation_timeout_seconds=10,
        evaluation_phase_timeout_seconds=35,
        evaluation_overhead_margin_seconds=5,
        finalization_timeout_seconds=20,
        memory_cleanup_timeout_seconds=30,
        environment_close_timeout_seconds=40,
    )

    deadlines.validate_sequential_evaluation(required_invocation_count=3)

    assert attempt_policy.agent_phase_timeout_seconds == 7200
    assert deadlines.agent_phase_close_timeout_seconds == 17


def test_phase_deadline_policy_rejects_an_unbounded_sequential_plan() -> None:
    deadlines = PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=17,
        memory_setup_timeout_seconds=60,
        evaluation_invocation_timeout_seconds=10,
        evaluation_phase_timeout_seconds=34,
        evaluation_overhead_margin_seconds=5,
        finalization_timeout_seconds=20,
        memory_cleanup_timeout_seconds=30,
        environment_close_timeout_seconds=40,
    )

    with pytest.raises(ValueError, match="evaluation_phase_timeout_seconds must be at least 35"):
        deadlines.validate_sequential_evaluation(required_invocation_count=3)


def test_resolved_canonical_policies_must_equal_the_suite_values() -> None:
    suite_attempt_policy = AttemptPolicy()
    suite_deadline_policy = phase_deadline_policy()

    with pytest.raises(ValueError, match="canonical policies must equal suite-owned policies"):
        ResolvedPolicies(
            attempt_policy=AttemptPolicy(agent_phase_timeout_seconds=1),
            phase_deadline_policy=suite_deadline_policy,
            feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
            suite_attempt_policy=suite_attempt_policy,
            suite_phase_deadline_policy=suite_deadline_policy,
            source=PolicySource.SUITE_CANONICAL,
            canonical=True,
            comparative=True,
        )


def test_explicit_policy_override_must_be_noncanonical_and_noncomparative() -> None:
    suite_attempt_policy = AttemptPolicy()
    suite_deadline_policy = phase_deadline_policy()

    with pytest.raises(ValueError, match="explicit policy override"):
        ResolvedPolicies(
            attempt_policy=suite_attempt_policy,
            phase_deadline_policy=suite_deadline_policy,
            feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
            suite_attempt_policy=suite_attempt_policy,
            suite_phase_deadline_policy=suite_deadline_policy,
            source=PolicySource.EXPLICIT_OVERRIDE,
            canonical=True,
            comparative=False,
        )
