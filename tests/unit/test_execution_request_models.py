from pathlib import Path

import pytest

from agent_memory_lab.models.execution import (
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


def policies() -> ResolvedPolicies:
    attempts = AttemptPolicy(max_attempts_per_coding_task=2, agent_phase_timeout_seconds=5)
    deadlines = PhaseDeadlinePolicy(2, 2, 2, 6, 1, 2, 2, 2)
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


def test_environment_requests_carry_the_resolved_policy_identity() -> None:
    resolved = policies()
    opening = OpenCodingTaskEnvironmentRequest(
        candidate_source=Path("candidate"),
        task_position=1,
        policy_resolution_id="policy-1",
        policies=resolved,
    )
    finalization = OpenFinalizationPhaseRequest(
        coding_task_id="task-1",
        task_position=1,
        policy_resolution_id="policy-1",
        policies=resolved,
    )

    assert opening.policies is resolved
    assert finalization.phase_deadline_policy is resolved.phase_deadline_policy


@pytest.mark.parametrize(
    "build",
    [
        lambda resolved: OpenCodingTaskEnvironmentRequest(
            Path("candidate"), 0, "policy-1", resolved
        ),
        lambda resolved: OpenCodingTaskEnvironmentRequest(Path("candidate"), 1, "", resolved),
        lambda resolved: OpenFinalizationPhaseRequest("task-1", 0, "policy-1", resolved),
        lambda resolved: OpenFinalizationPhaseRequest("task-1", 1, "", resolved),
    ],
)
def test_environment_requests_reject_missing_task_or_policy_identity(build) -> None:
    with pytest.raises(ValueError):
        build(policies())
