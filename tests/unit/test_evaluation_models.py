from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryTestPlan,
    RepositoryTestRunner,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationInvocation,
    EvaluationInvocationPlan,
    EvaluationPartition,
    EvaluationPartitionStatus,
    EvaluationPartitionVerdict,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    GuardAssetDivergence,
    GuardAssetDivergenceOrigin,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
    derive_evaluation_partition_verdicts,
    validate_evaluation_result_for_request,
)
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


def test_invocation_plan_always_places_visible_guards_before_hidden_guards() -> None:
    hidden_first = guard("hidden-first", GuardVisibility.HIDDEN)
    visible_first = guard("visible-first", GuardVisibility.VISIBLE)
    hidden_second = guard("hidden-second", GuardVisibility.HIDDEN)
    visible_second = guard("visible-second", GuardVisibility.VISIBLE)

    plan = EvaluationInvocationPlan.sequential(
        (hidden_first, visible_first, hidden_second, visible_second)
    )

    assert [invocation.guard_id for invocation in plan.invocations] == [
        "visible-first",
        "visible-second",
        "hidden-first",
        "hidden-second",
    ]


def test_learning_invocation_plan_splits_target_and_regression_without_changing_legacy() -> None:
    hidden = replace(
        guard("hidden-guard", GuardVisibility.HIDDEN),
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_feature.py::test_target",),
            pass_to_pass=("tests/test_feature.py::test_regression",),
        ),
    )

    learning = EvaluationInvocationPlan.learning_target_regression((hidden,))
    legacy = EvaluationInvocationPlan.sequential((hidden,))

    assert [invocation.invocation_id for invocation in learning.invocations] == [
        "guard:hidden-guard:target",
        "guard:hidden-guard:regression",
    ]
    assert [invocation.partition for invocation in learning.invocations] == [
        EvaluationPartition.TARGET,
        EvaluationPartition.REGRESSION,
    ]
    assert [invocation.invocation_id for invocation in legacy.invocations] == [
        "guard:hidden-guard"
    ]
    assert legacy.invocations[0].partition is None


def test_learning_invocation_plan_revalidates_both_repository_selector_sets() -> None:
    repository_test = RepositoryTestPlan(
        runner=RepositoryTestRunner.SWEBENCH_PYTEST,
        fail_to_pass=("tests/test_feature.py::test_target",),
        pass_to_pass=("tests/test_feature.py::test_regression",),
    )
    hidden = replace(
        guard("hidden-guard", GuardVisibility.HIDDEN),
        repository_test=repository_test,
    )
    object.__setattr__(repository_test, "fail_to_pass", ())

    with pytest.raises(ValueError, match="fail_to_pass and pass_to_pass"):
        EvaluationInvocationPlan.learning_target_regression((hidden,))


def test_invocation_plan_rejects_visible_guard_after_hidden_guard() -> None:
    with pytest.raises(ValueError, match="visible invocations must precede hidden"):
        EvaluationInvocationPlan(
            invocations=(
                EvaluationInvocation(
                    invocation_id="guard:hidden",
                    guard_id="hidden",
                    visibility=GuardVisibility.HIDDEN,
                    order=1,
                ),
                EvaluationInvocation(
                    invocation_id="guard:visible",
                    guard_id="visible",
                    visibility=GuardVisibility.VISIBLE,
                    order=2,
                ),
            ),
            required_partitions=frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}),
        )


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


def test_partition_verdicts_are_derived_only_from_partitioned_observations() -> None:
    observations = (
        Observation(
            invocation_id="guard:task-tests:target",
            test_id="task-tests",
            visibility=GuardVisibility.HIDDEN,
            outcome=ObservationOutcome.FAIL,
            execution_state=ObservationExecutionState.COMPLETED,
            attribution=EvaluationAttribution.CANDIDATE,
            partition=EvaluationPartition.TARGET,
        ),
        Observation(
            invocation_id="guard:task-tests:regression",
            test_id="task-tests",
            visibility=GuardVisibility.HIDDEN,
            outcome=ObservationOutcome.PASS,
            execution_state=ObservationExecutionState.COMPLETED,
            attribution=EvaluationAttribution.CANDIDATE,
            partition=EvaluationPartition.REGRESSION,
        ),
    )

    assert derive_evaluation_partition_verdicts(observations) == (
        EvaluationPartitionVerdict(
            EvaluationPartition.TARGET,
            EvaluationPartitionStatus.FAIL,
        ),
        EvaluationPartitionVerdict(
            EvaluationPartition.REGRESSION,
            EvaluationPartitionStatus.PASS,
        ),
    )

    EvaluationSnapshot(
        snapshot_id="partitioned-snapshot",
        phase=EvaluationPhase.ATTEMPT,
        task_position=1,
        attempt_number=1,
        observations=observations,
    )


def test_partition_verdict_preserves_infrastructure_failure_as_typed_state() -> None:
    observations = (
        Observation(
            invocation_id="guard:task-tests:target",
            test_id="task-tests",
            visibility=GuardVisibility.HIDDEN,
            outcome=ObservationOutcome.NOT_RUN,
            execution_state=ObservationExecutionState.NOT_RUN,
            attribution=EvaluationAttribution.INFRASTRUCTURE,
            partition=EvaluationPartition.TARGET,
        ),
    )

    assert derive_evaluation_partition_verdicts(observations) == (
        EvaluationPartitionVerdict(
            EvaluationPartition.TARGET,
            EvaluationPartitionStatus.INFRASTRUCTURE_FAILURE,
        ),
    )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("visibility", "visible"),
        ("outcome", "PASS"),
        ("execution_state", "completed"),
        ("attribution", "candidate"),
    ),
)
def test_observation_requires_exact_enum_values(
    field_name: str,
    invalid_value: str,
) -> None:
    values: dict[str, object] = {
        "invocation_id": "guard:hidden-guard",
        "test_id": "hidden-guard",
        "visibility": GuardVisibility.HIDDEN,
        "outcome": ObservationOutcome.PASS,
        "execution_state": ObservationExecutionState.COMPLETED,
        "attribution": EvaluationAttribution.CANDIDATE,
    }
    values[field_name] = invalid_value

    with pytest.raises(ValueError, match=field_name):
        Observation(**values)  # type: ignore[arg-type]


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
            policy_resolution_id="policy-1",
            policies=resolved_policies(),
        )


def test_guard_asset_divergence_has_a_typed_pristine_origin_by_default() -> None:
    divergence = GuardAssetDivergence("authoritative hash changed")

    assert divergence.evidence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE
    assert divergence.evidence.actor is IncidentActor.BENCHMARK
    assert divergence.evidence.evidence_integrity is True
    assert divergence.lifecycle_evidence == ()


def test_guard_asset_divergence_preserves_sealed_lifecycle_evidence() -> None:
    evidence = LifecyclePhaseEvidence(
        evidence_id="snapshot-1:phase:evidence",
        phase_instance_id="snapshot-1:evaluation",
        task_position=1,
        policy_resolution_id="policy-1",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=DeadlinePolicyField.EVALUATION_PHASE,
        resolved_timeout_seconds=6,
        started_monotonic=0,
        deadline_monotonic=6,
        ended_monotonic=1,
        actual_duration_seconds=1,
        termination_reason=LifecycleTerminationReason.ERROR,
        attribution=IncidentActor.BENCHMARK,
    )

    divergence = GuardAssetDivergence(
        "authoritative hash changed",
        lifecycle_evidence=(evidence,),
    )

    assert divergence.lifecycle_evidence == (evidence,)


def test_protected_visible_surface_divergence_requires_protocol_attribution() -> None:
    divergence = GuardAssetDivergence.protected_visible_surface(
        "candidate changed the protected visible guard copy",
        actor=IncidentActor.CANDIDATE,
    )

    assert divergence.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE
    assert divergence.evidence.actor is IncidentActor.CANDIDATE

    with pytest.raises(ValueError, match="candidate, mechanism, or unknown"):
        GuardAssetDivergence.protected_visible_surface(
            "bad attribution",
            actor=IncidentActor.INFRASTRUCTURE,
        )


def evaluation_contract_fixture() -> tuple[
    EvaluationPhaseRequest,
    EvaluationExecutionResult,
]:
    guards = (
        guard("visible-guard", GuardVisibility.VISIBLE),
        guard("hidden-guard", GuardVisibility.HIDDEN),
    )
    plan = EvaluationInvocationPlan.sequential(guards)
    request = EvaluationPhaseRequest(
        snapshot_id="snapshot-1",
        phase=EvaluationPhase.ATTEMPT,
        task_position=1,
        attempt_number=1,
        candidate_snapshot=Path("candidate"),
        scenario_bundle_root=Path("scenario"),
        authoritative_guards=guards,
        invocation_plan=plan,
        policy_resolution_id="policy-1",
        policies=resolved_policies(),
    )
    observations = tuple(
        Observation(
            invocation.invocation_id,
            invocation.guard_id,
            invocation.visibility,
            ObservationOutcome.PASS,
            ObservationExecutionState.COMPLETED,
            EvaluationAttribution.CANDIDATE,
        )
        for invocation in plan.invocations_for(request.phase)
    )
    result = EvaluationExecutionResult(
        PrivateEvaluationResult(
            EvaluationSnapshot("snapshot-1", EvaluationPhase.ATTEMPT, 1, 1, observations),
            TaskCorrectnessVerdict.PASS,
            tuple(
                PrivateTestDetail(invocation.invocation_id, "", "")
                for invocation in plan.invocations
            ),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id="snapshot-1:phase:evidence",
        invocation_evidence_ids=tuple(
            f"snapshot-1:{invocation.invocation_id}:evidence" for invocation in plan.invocations
        ),
    )
    return request, result


def test_evaluation_result_contract_accepts_the_exact_phase_plan() -> None:
    request, result = evaluation_contract_fixture()

    validate_evaluation_result_for_request(result, request)


@pytest.mark.parametrize(
    "candidate_python_path",
    (
        "src",
        PurePosixPath("/workspace/src"),
        PurePosixPath("src/../outside"),
    ),
)
def test_evaluation_request_rejects_invalid_candidate_python_paths(
    candidate_python_path: object,
) -> None:
    request, _ = evaluation_contract_fixture()

    with pytest.raises(ValueError, match="candidate_python_path"):
        replace(request, candidate_python_path=candidate_python_path)


@pytest.mark.parametrize(
    "field_name",
    ("guard_assets_verified", "evaluator_containers_removed"),
)
def test_evaluation_result_requires_exact_bool_safety_proofs(field_name: str) -> None:
    _, result = evaluation_contract_fixture()

    with pytest.raises(ValueError, match=field_name):
        replace(result, **{field_name: "false"})


def test_evaluation_result_contract_excludes_declared_flaky_guards_from_correctness() -> None:
    request, result = evaluation_contract_fixture()
    request = replace(
        request,
        authoritative_guards=(
            request.authoritative_guards[0],
            replace(request.authoritative_guards[1], flaky_policy=FlakyPolicy.EXCLUDED),
        ),
    )
    result = replace(
        result,
        private_result=replace(
            result.private_result,
            snapshot=replace(
                result.snapshot,
                observations=(
                    result.snapshot.observations[0],
                    replace(
                        result.snapshot.observations[1],
                        outcome=ObservationOutcome.FAIL,
                    ),
                ),
            ),
        ),
    )

    validate_evaluation_result_for_request(result, request)


@pytest.mark.parametrize(
    ("mutate", "expected_error"),
    [
        (
            lambda result: replace(
                result,
                private_result=replace(
                    result.private_result,
                    snapshot=replace(
                        result.snapshot,
                        observations=result.snapshot.observations[:1],
                    ),
                    details=result.private_result.details[:1],
                ),
                invocation_evidence_ids=result.invocation_evidence_ids[:1],
            ),
            "exactly match",
        ),
        (
            lambda result: replace(
                result,
                private_result=replace(
                    result.private_result,
                    snapshot=replace(
                        result.snapshot,
                        observations=(
                            result.snapshot.observations[0],
                            replace(
                                result.snapshot.observations[1],
                                visibility=GuardVisibility.VISIBLE,
                            ),
                        ),
                    ),
                ),
            ),
            "visibility",
        ),
        (
            lambda result: replace(
                result,
                private_result=replace(
                    result.private_result,
                    snapshot=replace(
                        result.snapshot,
                        observations=(
                            result.snapshot.observations[0],
                            replace(
                                result.snapshot.observations[1],
                                test_id=result.snapshot.observations[0].test_id,
                            ),
                        ),
                    ),
                ),
            ),
            "test ids must be unique",
        ),
        (
            lambda result: replace(
                result,
                private_result=replace(
                    result.private_result,
                    snapshot=replace(
                        result.snapshot,
                        observations=(
                            replace(
                                result.snapshot.observations[0],
                                outcome=ObservationOutcome.FAIL,
                            ),
                            result.snapshot.observations[1],
                        ),
                    ),
                ),
            ),
            "correctness verdict",
        ),
        (
            lambda result: replace(result, guard_assets_verified=False),
            "verified guard assets",
        ),
        (
            lambda result: replace(result, evaluator_containers_removed=False),
            "container cleanup",
        ),
    ],
)
def test_evaluation_result_contract_rejects_untrusted_adapter_results(
    mutate,
    expected_error: str,
) -> None:
    request, result = evaluation_contract_fixture()

    with pytest.raises(ValueError, match=expected_error):
        validate_evaluation_result_for_request(mutate(result), request)


def test_evaluation_result_rejects_not_run_without_infrastructure_reason() -> None:
    request, result = evaluation_contract_fixture()
    not_run = replace(
        result.snapshot.observations[1],
        outcome=ObservationOutcome.NOT_RUN,
        execution_state=ObservationExecutionState.NOT_RUN,
        attribution=EvaluationAttribution.INFRASTRUCTURE,
    )
    result = replace(
        result,
        private_result=replace(
            result.private_result,
            snapshot=replace(
                result.snapshot,
                observations=(result.snapshot.observations[0], not_run),
            ),
        ),
    )

    with pytest.raises(ValueError, match="NOT_RUN.*infrastructure failure reason"):
        validate_evaluation_result_for_request(result, request)


def test_evaluation_result_rejects_started_invocation_after_not_run() -> None:
    _, result = evaluation_contract_fixture()
    not_run_observations = tuple(
        replace(
            observation,
            outcome=ObservationOutcome.NOT_RUN,
            execution_state=ObservationExecutionState.NOT_RUN,
            attribution=EvaluationAttribution.INFRASTRUCTURE,
        )
        for observation in result.snapshot.observations
    )

    with pytest.raises(ValueError, match="NOT_RUN invocation must end the started prefix"):
        replace(
            result,
            private_result=replace(
                result.private_result,
                snapshot=replace(
                    result.snapshot,
                    observations=not_run_observations,
                ),
                correctness=TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE,
            ),
            infrastructure_failure_reason="first invocation could not start",
        )


def test_evaluation_result_rejects_completed_observation_attributed_to_infrastructure() -> None:
    request, result = evaluation_contract_fixture()
    result = replace(
        result,
        private_result=replace(
            result.private_result,
            snapshot=replace(
                result.snapshot,
                observations=(
                    replace(
                        result.snapshot.observations[0],
                        attribution=EvaluationAttribution.INFRASTRUCTURE,
                    ),
                    result.snapshot.observations[1],
                ),
            ),
        ),
    )

    with pytest.raises(ValueError, match="completed observations"):
        validate_evaluation_result_for_request(result, request)
