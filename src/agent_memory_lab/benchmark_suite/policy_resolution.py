"""Resolve suite-owned policies without hiding explicit overrides."""

from agent_memory_lab.models.benchmark import BenchmarkSuite
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


def resolve_suite_policies(
    suite: BenchmarkSuite,
    *,
    attempt_policy_override: AttemptPolicy | None = None,
    phase_deadline_policy_override: PhaseDeadlinePolicy | None = None,
) -> ResolvedPolicies:
    has_override = attempt_policy_override is not None or phase_deadline_policy_override is not None
    return ResolvedPolicies(
        attempt_policy=attempt_policy_override or suite.attempt_policy,
        phase_deadline_policy=phase_deadline_policy_override or suite.phase_deadline_policy,
        feedback_policy=suite.feedback_policy,
        suite_attempt_policy=suite.attempt_policy,
        suite_phase_deadline_policy=suite.phase_deadline_policy,
        source=PolicySource.EXPLICIT_OVERRIDE if has_override else PolicySource.SUITE_CANONICAL,
        canonical=not has_override,
        comparative=not has_override,
    )
