from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.models.execution import (
    HarnessMemoryMountBinding,
    HarnessSourceFileSeal,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.memory import (
    MemoryMountTarget,
    MemoryStatePackageSeal,
    MemoryStatePathPolicy,
)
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


def test_learning_phase_belongs_to_each_agent_request_not_the_shared_environment() -> None:
    opening = OpenCodingTaskEnvironmentRequest(
        candidate_source=Path("candidate"),
        task_position=1,
        policy_resolution_id="policy-1",
        policies=policies(),
    )
    assert not hasattr(opening, "learning_phase")
    assert not hasattr(opening, "candidate_read_only")


@pytest.mark.parametrize(
    "build",
    (
        lambda: OpenCodingTaskEnvironmentRequest(  # type: ignore[arg-type]
            "candidate", 1, "policy-1", policies()
        ),
        lambda: OpenCodingTaskEnvironmentRequest(
            Path("candidate"),
            1,
            "policy-1",
            policies(),
            visible_guard_root=7,  # type: ignore[arg-type]
        ),
        lambda: OpenAgentPhaseRequest(1, AttemptPolicy(), policies().phase_deadline_policy),  # type: ignore[arg-type]
        lambda: OpenAgentPhaseRequest("attempt-1", "policy", policies().phase_deadline_policy),  # type: ignore[arg-type]
        lambda: OpenAgentPhaseRequest("attempt-1", AttemptPolicy(), "deadlines"),  # type: ignore[arg-type]
        lambda: OpenFinalizationPhaseRequest(1, 1, "policy-1", policies()),  # type: ignore[arg-type]
    ),
)
def test_execution_requests_reject_coerced_interface_types(build) -> None:
    with pytest.raises(ValueError):
        build()


def test_externally_supervised_agent_request_requires_learning_phase_and_pause_signal() -> None:
    class PauseSignal:
        def is_set(self) -> bool:
            return False

    request = ExternallySupervisedOpenAgentPhaseRequest(
        attempt_id="attempt-1",
        attempt_policy=policies().attempt_policy,
        phase_deadline_policy=policies().phase_deadline_policy,
        learning_phase=LearningWorkPhase.DIAGNOSTIC,
        pause_signal=PauseSignal(),
    )

    assert request.externally_supervised is True
    assert request.learning_phase is LearningWorkPhase.DIAGNOSTIC
    with pytest.raises(ValueError, match="learning_phase"):
        ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id="attempt-1",
            attempt_policy=policies().attempt_policy,
            phase_deadline_policy=policies().phase_deadline_policy,
            learning_phase=None,  # type: ignore[arg-type]
            pause_signal=PauseSignal(),
        )
    with pytest.raises(ValueError, match="pause_signal"):
        ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id="attempt-1",
            attempt_policy=policies().attempt_policy,
            phase_deadline_policy=policies().phase_deadline_policy,
            learning_phase=LearningWorkPhase.DIAGNOSTIC,
            pause_signal=object(),
        )


def test_coding_task_request_carries_frozen_harness_memory_mount_bindings() -> None:
    binding = HarnessMemoryMountBinding(
        host_source=Path("/harness/run-state/memory"),
        relative_target=PurePosixPath(".agent-memory/state"),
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


def test_readonly_file_binding_carries_an_exact_source_seal() -> None:
    seal = HarnessSourceFileSeal(
        device=11,
        inode=22,
        mode=0o444,
        content_sha256="a" * 64,
    )
    binding = HarnessMemoryMountBinding(
        host_source=Path("/harness/task-surfaces/instructions"),
        relative_target=PurePosixPath("AGENTS.md"),
        writable=False,
        source_file_seal=seal,
    )

    assert binding.source_file_seal is seal
    with pytest.raises(ValueError, match="readonly file binding"):
        HarnessMemoryMountBinding(
            host_source=Path("/harness/task-surfaces/instructions"),
            relative_target=PurePosixPath("AGENTS.md"),
            writable=True,
            source_file_seal=seal,
        )


def test_harness_binding_carries_exact_state_policy_and_package_seals() -> None:
    policy = MemoryStatePathPolicy(
        writable_files=(PurePosixPath("index.md"),),
        writable_directories=(PurePosixPath("_toolkit/metrics"),),
        package_managed_readonly_paths=(PurePosixPath("_toolkit/system.md"),),
    )
    seal = MemoryStatePackageSeal(
        PurePosixPath("_toolkit/system.md"),
        "a" * 64,
    )

    binding = HarnessMemoryMountBinding(
        host_source=Path("/harness/run-state/memory"),
        relative_target=PurePosixPath("ai-wiki"),
        writable=True,
        path_policy=policy,
        package_managed_seals=(seal,),
    )

    assert binding.path_policy == policy
    assert binding.package_managed_seals == (seal,)

    with pytest.raises(ValueError, match="package-managed seals"):
        HarnessMemoryMountBinding(
            host_source=Path("/harness/run-state/memory"),
            relative_target=PurePosixPath("ai-wiki"),
            writable=True,
            path_policy=policy,
            package_managed_seals=(),
        )


@pytest.mark.parametrize(
    "build",
    [
        lambda: HarnessMemoryMountBinding(  # type: ignore[arg-type]
            host_source="/state",
            relative_target=PurePosixPath("memory"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(  # type: ignore[arg-type]
            host_source=Path("/state"),
            relative_target="memory",
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            relative_target=PurePosixPath("/memory"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            relative_target=PurePosixPath("."),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            relative_target=PurePosixPath("memory/../other"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(
            host_source=Path("/state"),
            relative_target=PurePosixPath("memory,readonly"),
            writable=True,
        ),
        lambda: HarnessMemoryMountBinding(  # type: ignore[arg-type]
            host_source=Path("/state"),
            relative_target=PurePosixPath("memory"),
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


def test_memory_mount_bindings_allow_equal_paths_in_distinct_namespaces() -> None:
    workspace = HarnessMemoryMountBinding(
        host_source=Path("/state/workspace"),
        relative_target=PurePosixPath("ai-wiki/system"),
        writable=True,
        mount_target=MemoryMountTarget.WORKSPACE,
    )
    agent_home = HarnessMemoryMountBinding(
        host_source=Path("/state/home"),
        relative_target=PurePosixPath("ai-wiki/system"),
        writable=True,
        mount_target=MemoryMountTarget.AGENT_HOME,
    )

    request = OpenCodingTaskEnvironmentRequest(
        Path("candidate"),
        1,
        "policy-1",
        policies(),
        memory_mount_bindings=(workspace, agent_home),
    )

    assert request.memory_mount_bindings == (workspace, agent_home)
    assert workspace.relative_target == PurePosixPath("ai-wiki/system")


@pytest.mark.parametrize("reserved", (".codex", ".claude/hooks"))
def test_agent_home_mount_bindings_reject_provider_control_namespaces(reserved: str) -> None:
    with pytest.raises(ValueError, match="provider control namespace"):
        HarnessMemoryMountBinding(
            host_source=Path("/state/home"),
            relative_target=PurePosixPath(reserved),
            writable=True,
            mount_target=MemoryMountTarget.AGENT_HOME,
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
