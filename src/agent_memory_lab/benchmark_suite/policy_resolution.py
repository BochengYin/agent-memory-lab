"""Resolve suite-owned policies without hiding explicit overrides."""

from agent_memory_lab.models.benchmark import BenchmarkSuite, LearningBenchmarkSuite
from agent_memory_lab.models.learning_protocol import ResolvedLearningPolicies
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
    if type(suite) is not BenchmarkSuite:
        raise TypeError("suite must be a schema-1 BenchmarkSuite")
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


def resolve_learning_suite_policies(
    suite: LearningBenchmarkSuite,
) -> ResolvedLearningPolicies:
    """Resolve the schema-2 suite policy without a run-local override seam."""

    if type(suite) is not LearningBenchmarkSuite:
        raise TypeError("suite must be a LearningBenchmarkSuite")
    return ResolvedLearningPolicies(
        learning_policy=suite.learning_policy,
        phase_deadline_policy=suite.phase_deadline_policy,
        suite_learning_policy=suite.learning_policy,
        suite_phase_deadline_policy=suite.phase_deadline_policy,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )
