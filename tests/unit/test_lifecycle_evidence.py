from dataclasses import replace
from math import inf, nan

import pytest

from agent_memory_lab.execution.lifecycle_deadline import LifecycleDeadlineTracker
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


def resolved_policies() -> ResolvedPolicies:
    deadlines = PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=2,
        memory_setup_timeout_seconds=3,
        evaluation_invocation_timeout_seconds=4,
        evaluation_phase_timeout_seconds=10,
        evaluation_overhead_margin_seconds=2,
        finalization_timeout_seconds=5,
        memory_cleanup_timeout_seconds=6,
        environment_close_timeout_seconds=7,
    )
    attempts = AttemptPolicy(max_attempts_per_coding_task=2, agent_phase_timeout_seconds=8)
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


def test_lifecycle_evidence_validates_its_resolved_policy_value() -> None:
    evidence = LifecyclePhaseEvidence(
        evidence_id="setup-evidence-1",
        phase_instance_id="task-1:memory-setup",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        resolved_timeout_seconds=3,
        started_monotonic=10.0,
        deadline_monotonic=13.0,
        ended_monotonic=12.0,
        actual_duration_seconds=2.0,
        termination_reason=LifecycleTerminationReason.COMPLETED,
        attribution=None,
    )

    evidence.validate_against(resolved_policies())

    assert evidence.actual_duration_seconds == 2.0
    assert evidence.attribution is None


@pytest.mark.parametrize(
    ("policy_field", "resolved_seconds"),
    [
        (DeadlinePolicyField.MEMORY_SETUP, 3),
        (DeadlinePolicyField.EVALUATION_INVOCATION, 4),
        (DeadlinePolicyField.EVALUATION_PHASE, 10),
        (DeadlinePolicyField.FINALIZATION, 5),
        (DeadlinePolicyField.MEMORY_CLEANUP, 6),
        (DeadlinePolicyField.ENVIRONMENT_CLOSE, 7),
    ],
)
def test_every_lifecycle_policy_field_resolves_from_the_run_policy(
    policy_field: DeadlinePolicyField, resolved_seconds: int
) -> None:
    assert policy_field.resolve(resolved_policies()) == resolved_seconds


def test_lifecycle_evidence_rejects_a_value_from_the_wrong_policy_field() -> None:
    evidence = completed_setup_evidence(resolved_timeout_seconds=4, deadline_monotonic=14.0)

    with pytest.raises(ValueError, match="memory_setup_timeout_seconds"):
        evidence.validate_against(resolved_policies())


def test_lifecycle_evidence_rejects_the_wrong_policy_source() -> None:
    evidence = replace(
        completed_setup_evidence(),
        policy_source=PolicySource.EXPLICIT_OVERRIDE,
    )

    with pytest.raises(ValueError, match="policy source"):
        evidence.validate_against(resolved_policies())


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"actual_duration_seconds": 1.0}, "actual_duration_seconds"),
        ({"ended_monotonic": 9.0, "actual_duration_seconds": -1.0}, "ended before"),
        ({"deadline_monotonic": 14.0}, "resolved deadline"),
        (
            {
                "termination_reason": LifecycleTerminationReason.COMPLETED,
                "attribution": IncidentActor.MECHANISM,
            },
            "cannot have failure attribution",
        ),
        (
            {
                "termination_reason": LifecycleTerminationReason.ERROR,
                "attribution": None,
            },
            "requires typed attribution",
        ),
        (
            {
                "ended_monotonic": 14.0,
                "actual_duration_seconds": 4.0,
                "termination_reason": LifecycleTerminationReason.ERROR,
                "attribution": IncidentActor.INFRASTRUCTURE,
            },
            "non-deadline lifecycle phase cannot exceed",
        ),
        (
            {
                "termination_reason": LifecycleTerminationReason.DEADLINE,
                "attribution": IncidentActor.MECHANISM,
            },
            "cannot precede",
        ),
        (
            {"ended_monotonic": 14.0, "actual_duration_seconds": 4.0},
            "cannot exceed",
        ),
        ({"task_position": 0}, "task_position"),
        ({"resolved_timeout_seconds": 0, "deadline_monotonic": 10.0}, "positive integer"),
    ],
)
def test_lifecycle_evidence_rejects_inconsistent_intervals(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(completed_setup_evidence(), **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"evidence_id": 1}, "evidence_id"),
        ({"phase_instance_id": ""}, "phase_instance_id"),
        ({"policy_resolution_id": None}, "policy_resolution_id"),
        ({"task_position": True}, "task_position"),
        ({"task_position": "1"}, "task_position"),
        ({"policy_field": "memory_setup_timeout_seconds"}, "policy_field"),
        ({"policy_source": "suite_canonical"}, "policy_source"),
        (
            {"termination_reason": "completed", "attribution": IncidentActor.MECHANISM},
            "termination_reason",
        ),
        (
            {
                "termination_reason": LifecycleTerminationReason.ERROR,
                "attribution": "infrastructure",
            },
            "attribution",
        ),
        ({"started_monotonic": nan}, "finite"),
        ({"deadline_monotonic": inf}, "finite"),
        ({"ended_monotonic": nan}, "finite"),
        ({"actual_duration_seconds": inf}, "finite"),
    ],
)
def test_lifecycle_evidence_rejects_invalid_typed_values(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises((TypeError, ValueError), match=message):
        replace(completed_setup_evidence(), **changes)


def test_evaluation_invocation_deadline_is_clamped_by_its_parent_phase() -> None:
    evidence = LifecyclePhaseEvidence(
        evidence_id="invocation-evidence-1",
        phase_instance_id="snapshot-1:guard-visible",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
        resolved_timeout_seconds=4,
        started_monotonic=10.0,
        deadline_monotonic=12.5,
        ended_monotonic=12.5,
        actual_duration_seconds=2.5,
        termination_reason=LifecycleTerminationReason.DEADLINE,
        attribution=IncidentActor.CANDIDATE,
        parent_phase_instance_id="snapshot-1:evaluation",
        parent_deadline_monotonic=12.5,
    )

    evidence.validate_against(resolved_policies())

    assert evidence.deadline_monotonic == 12.5


def test_only_evaluation_invocation_accepts_a_parent_deadline() -> None:
    with pytest.raises(ValueError, match="only evaluation invocation"):
        replace(
            completed_setup_evidence(),
            parent_phase_instance_id="parent",
            parent_deadline_monotonic=12.0,
        )


def test_invocation_evidence_rejects_an_expired_parent_deadline() -> None:
    with pytest.raises(ValueError, match="parent phase deadline must follow phase start"):
        LifecyclePhaseEvidence(
            evidence_id="invocation-evidence-1",
            phase_instance_id="snapshot-1:guard-visible",
            task_position=1,
            policy_resolution_id="run-1:policy-resolution",
            policy_source=PolicySource.SUITE_CANONICAL,
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            resolved_timeout_seconds=4,
            started_monotonic=10.0,
            deadline_monotonic=10.0,
            ended_monotonic=10.0,
            actual_duration_seconds=0.0,
            termination_reason=LifecycleTerminationReason.DEADLINE,
            attribution=IncidentActor.INFRASTRUCTURE,
            parent_phase_instance_id="snapshot-1:evaluation",
            parent_deadline_monotonic=10.0,
        )

    with pytest.raises(ValueError, match="requires its parent"):
        LifecyclePhaseEvidence(
            evidence_id="invocation-evidence-1",
            phase_instance_id="snapshot-1:guard-visible",
            task_position=1,
            policy_resolution_id="run-1:policy-resolution",
            policy_source=PolicySource.SUITE_CANONICAL,
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            resolved_timeout_seconds=4,
            started_monotonic=10.0,
            deadline_monotonic=14.0,
            ended_monotonic=11.0,
            actual_duration_seconds=1.0,
            termination_reason=LifecycleTerminationReason.COMPLETED,
            attribution=None,
        )


def test_evaluation_invocation_cannot_be_its_own_parent_phase() -> None:
    with pytest.raises(ValueError, match="cannot be its own parent"):
        LifecyclePhaseEvidence(
            evidence_id="invocation-evidence-1",
            phase_instance_id="snapshot-1:guard-visible",
            task_position=1,
            policy_resolution_id="run-1:policy-resolution",
            policy_source=PolicySource.SUITE_CANONICAL,
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            resolved_timeout_seconds=4,
            started_monotonic=10.0,
            deadline_monotonic=12.0,
            ended_monotonic=11.0,
            actual_duration_seconds=1.0,
            termination_reason=LifecycleTerminationReason.COMPLETED,
            attribution=None,
            parent_phase_instance_id="snapshot-1:guard-visible",
            parent_deadline_monotonic=12.0,
        )


def test_tracker_derives_and_clamps_deadline_then_seals_once() -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="invocation-evidence-1",
        phase_instance_id="snapshot-1:guard-visible",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
        policies=resolved_policies(),
        monotonic_clock=clock,
        parent_phase_instance_id="snapshot-1:evaluation",
        parent_deadline_monotonic=12.5,
    )

    clock.value = 11.0
    assert tracker.remaining_seconds() == 1.5
    clock.value = 12.5
    evidence = tracker.seal(
        LifecycleTerminationReason.DEADLINE,
        IncidentActor.CANDIDATE,
    )

    assert evidence.resolved_timeout_seconds == 4
    assert evidence.deadline_monotonic == 12.5
    assert evidence.actual_duration_seconds == 2.5
    with pytest.raises(RuntimeError, match="already sealed"):
        tracker.seal(LifecycleTerminationReason.DEADLINE, IncidentActor.CANDIDATE)


def test_tracker_remaining_time_never_becomes_negative() -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="setup-evidence-1",
        phase_instance_id="task-1:memory-setup",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        policies=resolved_policies(),
        monotonic_clock=clock,
    )

    clock.value = 20.0

    assert tracker.remaining_seconds() == 0.0


@pytest.mark.parametrize(
    ("deadline_offset", "expected_termination"),
    [
        (-1.0, LifecycleTerminationReason.ERROR),
        (0.0, LifecycleTerminationReason.DEADLINE),
        (1.0, LifecycleTerminationReason.DEADLINE),
    ],
)
def test_tracker_seals_failure_from_the_same_clock_read_used_for_the_interval(
    deadline_offset: float,
    expected_termination: LifecycleTerminationReason,
) -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="close-evidence-1",
        phase_instance_id="task-1:environment-close",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
        policies=resolved_policies(),
        monotonic_clock=clock,
    )

    ended_monotonic = tracker.deadline_monotonic + deadline_offset
    clock.value = ended_monotonic
    evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)

    assert evidence.ended_monotonic == ended_monotonic
    assert evidence.termination_reason is expected_termination
    assert evidence.attribution is IncidentActor.INFRASTRUCTURE


@pytest.mark.parametrize(
    ("deadline_offset", "expected_termination", "expected_attribution"),
    [
        (-1.0, LifecycleTerminationReason.COMPLETED, None),
        (0.0, LifecycleTerminationReason.DEADLINE, IncidentActor.INFRASTRUCTURE),
        (1.0, LifecycleTerminationReason.DEADLINE, IncidentActor.INFRASTRUCTURE),
    ],
)
def test_tracker_seals_completion_or_deadline_from_one_clock_read(
    deadline_offset: float,
    expected_termination: LifecycleTerminationReason,
    expected_attribution: IncidentActor | None,
) -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="evaluation-evidence-1",
        phase_instance_id="task-1:evaluation",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.EVALUATION_PHASE,
        policies=resolved_policies(),
        monotonic_clock=clock,
    )

    ended_monotonic = tracker.deadline_monotonic + deadline_offset
    clock.value = ended_monotonic
    evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)

    assert evidence.ended_monotonic == ended_monotonic
    assert evidence.termination_reason is expected_termination
    assert evidence.attribution is expected_attribution


def test_tracker_commits_a_reserved_completion_from_the_same_clock_read() -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="setup-evidence-1",
        phase_instance_id="task-1:memory-setup",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        policies=resolved_policies(),
        monotonic_clock=clock,
    )
    clock.value = tracker.deadline_monotonic - 0.25

    resolution = tracker.resolve_completed_or_deadline(IncidentActor.MECHANISM)
    clock.value = tracker.deadline_monotonic
    evidence = tracker.seal_resolved_completion()

    assert resolution is LifecycleTerminationReason.COMPLETED
    assert evidence.termination_reason is LifecycleTerminationReason.COMPLETED
    assert evidence.ended_monotonic == tracker.deadline_monotonic - 0.25


def test_tracker_can_abandon_a_reserved_completion_when_durable_sealing_fails() -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="setup-evidence-1",
        phase_instance_id="task-1:memory-setup",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        policies=resolved_policies(),
        monotonic_clock=clock,
    )
    clock.value = tracker.deadline_monotonic - 0.5
    tracker.resolve_completed_or_deadline(IncidentActor.MECHANISM)
    clock.value = tracker.deadline_monotonic - 0.25

    evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)

    assert evidence.termination_reason is LifecycleTerminationReason.ERROR
    assert evidence.attribution is IncidentActor.INFRASTRUCTURE
    assert evidence.ended_monotonic == tracker.deadline_monotonic - 0.25


def test_tracker_rejects_a_non_monotonic_or_non_finite_clock() -> None:
    clock = ManualClock(10.0)
    tracker = LifecycleDeadlineTracker(
        evidence_id="setup-evidence-1",
        phase_instance_id="task-1:memory-setup",
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        policies=resolved_policies(),
        monotonic_clock=clock,
    )

    clock.value = 9.0
    with pytest.raises(RuntimeError, match="moved backwards"):
        tracker.remaining_seconds()

    with pytest.raises(ValueError, match="finite"):
        LifecycleDeadlineTracker(
            evidence_id="setup-evidence-2",
            phase_instance_id="task-1:memory-setup-2",
            task_position=1,
            policy_resolution_id="run-1:policy-resolution",
            policy_field=DeadlinePolicyField.MEMORY_SETUP,
            policies=resolved_policies(),
            monotonic_clock=ManualClock(nan),
        )


def test_tracker_rejects_starting_a_child_after_parent_deadline() -> None:
    with pytest.raises(ValueError, match="parent phase deadline has expired"):
        LifecycleDeadlineTracker(
            evidence_id="invocation-evidence-1",
            phase_instance_id="snapshot-1:guard-visible",
            task_position=1,
            policy_resolution_id="run-1:policy-resolution",
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            policies=resolved_policies(),
            monotonic_clock=ManualClock(10.0),
            parent_phase_instance_id="snapshot-1:evaluation",
            parent_deadline_monotonic=10.0,
        )


def test_execution_environment_error_can_carry_sealed_lifecycle_evidence() -> None:
    evidence = completed_setup_evidence()

    error = ExecutionEnvironmentError(
        "control plane failed",
        evidence_integrity=False,
        lifecycle_evidence=(evidence,),
    )

    assert error.lifecycle_evidence == (evidence,)
    assert error.evidence_integrity is False


def test_execution_environment_error_requires_typed_evidence_integrity() -> None:
    with pytest.raises(ValueError, match="evidence_integrity"):
        ExecutionEnvironmentError(
            "control plane failed",
            evidence_integrity=1,  # type: ignore[arg-type]
        )


def test_execution_environment_error_rejects_untyped_lifecycle_evidence() -> None:
    with pytest.raises(ValueError, match="LifecyclePhaseEvidence"):
        ExecutionEnvironmentError(
            "control plane failed",
            lifecycle_evidence=("not evidence",),  # type: ignore[arg-type]
        )


def completed_setup_evidence(**changes: object) -> LifecyclePhaseEvidence:
    values: dict[str, object] = {
        "evidence_id": "setup-evidence-1",
        "phase_instance_id": "task-1:memory-setup",
        "task_position": 1,
        "policy_resolution_id": "run-1:policy-resolution",
        "policy_source": PolicySource.SUITE_CANONICAL,
        "policy_field": DeadlinePolicyField.MEMORY_SETUP,
        "resolved_timeout_seconds": 3,
        "started_monotonic": 10.0,
        "deadline_monotonic": 13.0,
        "ended_monotonic": 12.0,
        "actual_duration_seconds": 2.0,
        "termination_reason": LifecycleTerminationReason.COMPLETED,
        "attribution": None,
    }
    values.update(changes)
    return LifecyclePhaseEvidence(**values)  # type: ignore[arg-type]


class ManualClock:
    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value
