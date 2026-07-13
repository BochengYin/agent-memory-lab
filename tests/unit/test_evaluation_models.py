from pathlib import PurePosixPath

import pytest

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationInvocation,
    EvaluationInvocationPlan,
    EvaluationPhase,
)
from agent_memory_lab.models.evaluation import TestExecutionState as ObservationExecutionState
from agent_memory_lab.models.evaluation import TestObservation as Observation
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome


def guard(guard_id: str, visibility: GuardVisibility) -> AuthoritativeGuardDescriptor:
    return AuthoritativeGuardDescriptor(
        guard_id=guard_id,
        visibility=visibility,
        source_path=PurePosixPath(
            "public/visible_guards/test_guard.py"
            if visibility is GuardVisibility.VISIBLE
            else "private/hidden_tests/test_guard.py"
        ),
        content_sha256="a" * 64,
        evaluator_mount_path=PurePosixPath(
            "/authoritative/visible/test_guard.py"
            if visibility is GuardVisibility.VISIBLE
            else "/authoritative/hidden/test_guard.py"
        ),
        selector="test_guard.py::test_guard",
        role=GuardRole.BOTH,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )


def test_invocation_plan_keeps_stable_order_and_visibility_partitions() -> None:
    visible = guard("visible-guard", GuardVisibility.VISIBLE)
    hidden = guard("hidden-guard", GuardVisibility.HIDDEN)

    plan = EvaluationInvocationPlan.sequential((visible, hidden))

    assert plan.required_invocation_count == 2
    assert [invocation.invocation_id for invocation in plan.invocations] == [
        "guard:visible-guard",
        "guard:hidden-guard",
    ]
    assert plan.required_partitions == frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN})


def test_observation_rejects_timeout_without_typed_execution_and_attribution() -> None:
    with pytest.raises(ValueError, match="TIMEOUT requires"):
        Observation(
            invocation_id="guard:hidden-guard",
            test_id="hidden-guard",
            visibility=GuardVisibility.HIDDEN,
            outcome=ObservationOutcome.TIMEOUT,
            execution_state=ObservationExecutionState.COMPLETED,
            attribution=EvaluationAttribution.CANDIDATE,
        )

    with pytest.raises(ValueError, match="NOT_RUN requires infrastructure"):
        Observation(
            invocation_id="guard:hidden-guard",
            test_id="hidden-guard",
            visibility=GuardVisibility.HIDDEN,
            outcome=ObservationOutcome.NOT_RUN,
            execution_state=ObservationExecutionState.NOT_RUN,
            attribution=EvaluationAttribution.CANDIDATE,
        )


def test_invocation_plan_rejects_duplicate_guard_identity() -> None:
    invocation = EvaluationInvocation(
        invocation_id="guard:visible-guard",
        guard_id="visible-guard",
        visibility=GuardVisibility.VISIBLE,
        order=1,
    )

    with pytest.raises(ValueError, match="invocation ids and guard ids must be unique"):
        EvaluationInvocationPlan(
            invocations=(invocation, invocation),
            required_partitions=frozenset({GuardVisibility.VISIBLE}),
        )


def test_attempt_evaluation_request_requires_an_attempt_number() -> None:
    from agent_memory_lab.models.evaluation import EvaluationPhaseRequest
    from agent_memory_lab.models.policies import PhaseDeadlinePolicy

    deadlines = PhaseDeadlinePolicy(2, 2, 1, 3, 1, 2, 2, 2)
    with pytest.raises(ValueError, match="attempt_number"):
        EvaluationPhaseRequest(
            snapshot_id="snapshot-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=None,
            candidate_snapshot=PurePosixPath("candidate"),
            scenario_bundle_root=PurePosixPath("scenario"),
            authoritative_guards=(),
            invocation_plan=EvaluationInvocationPlan((), frozenset()),
            phase_deadline_policy=deadlines,
        )
