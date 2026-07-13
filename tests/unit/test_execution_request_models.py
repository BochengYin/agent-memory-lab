from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.models.execution import (
    HarnessMemoryMountBinding,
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


def test_coding_task_request_carries_frozen_harness_memory_mount_bindings() -> None:
    binding = HarnessMemoryMountBinding(
        host_source=Path("/harness/run-state/memory"),
        workspace_relative_target=PurePosixPath(".agent-memory/state"),
        writable=True,
    )

    request = OpenCodingTaskEnvironmentRequest(
        candidate_source=Path("candidate"),
        task_position=1,
        policy_resolution_id="policy-1",
        policies=policies(),
        memory_mount_bindings=(binding,),
    )

    assert request.memory_mount_bindings == (binding,)


@pytest.mark.parametrize(
    "build",
    [
        lambda: HarnessMemoryMountBinding(  # type: ignore[arg-type]
            host_source="/state",
            workspace_relative_target=PurePosixPath("memory"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(  # type: ignore[arg-type]
            host_source=Path("/state"),
            workspace_relative_target="memory",
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            workspace_relative_target=PurePosixPath("/memory"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            workspace_relative_target=PurePosixPath("."),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            workspace_relative_target=PurePosixPath("memory/../other"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            workspace_relative_target=PurePosixPath("memory,readonly"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(  # type: ignore[arg-type]
            host_source=Path("/state"),
            workspace_relative_target=PurePosixPath("memory"),
            writable=1,
        ),
    ],
)
def test_harness_memory_mount_binding_rejects_ambiguous_values(build) -> None:
    with pytest.raises(ValueError):
        build()


def test_coding_task_request_rejects_non_tuple_and_overlapping_memory_targets() -> None:
    root = HarnessMemoryMountBinding(
        Path("/state/root"),
        PurePosixPath(".agent-memory"),
        True,
    )
    child = HarnessMemoryMountBinding(
        Path("/state/child"),
        PurePosixPath(".agent-memory/child"),
        False,
    )

    with pytest.raises(ValueError, match="must be a tuple"):
        OpenCodingTaskEnvironmentRequest(
            Path("candidate"),
            1,
            "policy-1",
            policies(),
            memory_mount_bindings=[root],  # type: ignore[arg-type]
        )

    with pytest.raises(ValueError, match="must not overlap"):
        OpenCodingTaskEnvironmentRequest(
            Path("candidate"),
            1,
            "policy-1",
            policies(),
            memory_mount_bindings=(root, child),
        )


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
