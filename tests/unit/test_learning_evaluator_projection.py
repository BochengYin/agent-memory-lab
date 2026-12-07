from __future__ import annotations

from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    CandidateDiagnosticEvidence,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import (
    LearningEvaluatorProjectionAdapter,
    compile_evaluation_semantic_commitment,
)
from agent_memory_lab.feedback.structured_diagnostic_feedback import (
    StructuredDiagnosticFeedbackLeakGuard,
    StructuredDiagnosticFeedbackProjector,
)
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryTestPlan,
    RepositoryTestRunner,
    TaskRepositorySource,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationInvocation,
    EvaluationInvocationPlan,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    EvaluatorSemanticDescriptor,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_evidence import (
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
)
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartition,
    EvaluationPartitionStatus,
    EvaluationPartitionVerdict,
    StructuredDiagnosticFeedback,
)
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LearningPhaseEffort,
    ResolvedLearningPolicies,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


def _timing(
    evidence_id: str,
    started: float,
    ended: float,
) -> MeasuredTiming:
    return MeasuredTiming(
        evidence_id=evidence_id,
        clock_domain_id="test-monotonic",
        started_monotonic=started,
        ended_monotonic=ended,
        duration_seconds=ended - started,
    )


def _semantic_commitment() -> EvaluationSemanticCommitment:
    return compile_evaluation_semantic_commitment(
        _request_for_identity(
            snapshot_id="candidate:run-1:task-1:attempt-1",
            task_position=1,
            attempt_number=1,
        )
    )


def _candidate() -> CandidateDiagnosticEvidence:
    return CandidateDiagnosticEvidence(
        attempt_id="run-1:task-1:attempt-1",
        task_position=1,
        attempt_number=1,
        agent_session_id="session-1",
        provider_session_generation=1,
        memory_state_at_session_start_sha256=None,
        candidate_evidence_id="candidate:run-1:task-1:attempt-1",
        delta_base_tree_sha256="0" * 64,
        evaluator_snapshot_tree_sha256="1" * 64,
        candidate_snapshot_frozen=True,
        agent_write_grant_revoked=True,
        semantic_commitment=_semantic_commitment(),
        timing=_timing("agent:run-1:task-1:attempt-1", 0.0, 1.0),
        reasoning_effort=LearningPhaseEffort.MEDIUM,
        absolute_timeout_seconds=1800,
        no_progress_timeout_seconds=600,
    )


def _resolved_policies() -> ResolvedPolicies:
    attempts = AttemptPolicy(
        max_attempts_per_coding_task=3,
        agent_phase_timeout_seconds=1800,
    )
    deadlines = PhaseDeadlinePolicy(120, 900, 1800, 3780, 180, 180, 180, 120)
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


def _resolved_learning_policies() -> ResolvedLearningPolicies:
    deadlines = _resolved_policies().phase_deadline_policy
    return ResolvedLearningPolicies(
        learning_policy=CANONICAL_LEARNING_V1_POLICY,
        phase_deadline_policy=deadlines,
        suite_learning_policy=CANONICAL_LEARNING_V1_POLICY,
        suite_phase_deadline_policy=deadlines,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )


def _request_for_identity(
    *,
    snapshot_id: str,
    task_position: int,
    attempt_number: int,
) -> EvaluationPhaseRequest:
    guard = AuthoritativeGuardDescriptor(
        guard_id="private-behavior-guard",
        visibility=GuardVisibility.HIDDEN,
        source_path=PurePosixPath("private/hidden_tests/test_private_behavior.py"),
        content_sha256="e" * 64,
        evaluator_mount_path=PurePosixPath(
            "/authoritative/hidden/test_private_behavior.py"
        ),
        selector="test_private_behavior.py::test_private_behavior",
        role=GuardRole.BOTH,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ATTEMPT,
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_private_behavior.py::test_target",),
            pass_to_pass=("tests/test_private_behavior.py::test_regression",),
            test_file_paths=(PurePosixPath("tests/test_private_behavior.py"),),
        ),
    )
    invocation_plan = EvaluationInvocationPlan(
        invocations=(
            EvaluationInvocation(
                invocation_id="guard:private-behavior-guard:target",
                guard_id=guard.guard_id,
                visibility=guard.visibility,
                order=1,
                expected_phase=ExpectedEvaluationPhase.ATTEMPT,
                partition=EvaluationPartition.TARGET,
            ),
            EvaluationInvocation(
                invocation_id="guard:private-behavior-guard:regression",
                guard_id=guard.guard_id,
                visibility=guard.visibility,
                order=2,
                expected_phase=ExpectedEvaluationPhase.ATTEMPT,
                partition=EvaluationPartition.REGRESSION,
            ),
        ),
        required_partitions=frozenset({GuardVisibility.HIDDEN}),
    )
    return EvaluationPhaseRequest(
        snapshot_id=snapshot_id,
        phase=EvaluationPhase.ATTEMPT,
        task_position=task_position,
        attempt_number=attempt_number,
        candidate_snapshot=Path("candidate-snapshot"),
        scenario_bundle_root=Path("scenario-bundle"),
        authoritative_guards=(guard,),
        invocation_plan=invocation_plan,
        policy_resolution_id="learning-policy-1",
        policies=_resolved_policies(),
        evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(
            evaluator_id="learning-evaluator",
            evaluator_runtime_sha256="a" * 64,
            evaluator_configuration_sha256="b" * 64,
        ),
        repository_source=TaskRepositorySource(
            bundle_path=PurePosixPath("private/repository_bundles/example.tar"),
            content_sha256="9" * 64,
            revision="8" * 40,
            upstream_revision="7" * 40,
        ),
    )


def _request(candidate: CandidateDiagnosticEvidence) -> EvaluationPhaseRequest:
    return _request_for_identity(
        snapshot_id=candidate.candidate_evidence_id,
        task_position=candidate.task_position,
        attempt_number=candidate.attempt_number,
    )


def _request_with_guard_semantic_drift(
    request: EvaluationPhaseRequest,
    drift: str,
) -> EvaluationPhaseRequest:
    guard = request.authoritative_guards[0]
    repository_test = guard.repository_test
    assert repository_test is not None
    if drift == "selector":
        guard = replace(guard, selector="test_private_behavior.py::test_changed")
    elif drift == "visibility":
        guard = replace(guard, visibility=GuardVisibility.VISIBLE)
    elif drift == "role":
        guard = replace(guard, role=GuardRole.TARGET)
    elif drift == "expected_phase":
        guard = replace(
            guard,
            expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
        )
    elif drift == "flaky_policy":
        guard = replace(guard, flaky_policy=FlakyPolicy.EXCLUDED)
    elif drift == "source_path":
        guard = replace(
            guard,
            source_path=PurePosixPath("private/hidden_tests/test_changed.py"),
        )
    elif drift == "evaluator_mount_path":
        guard = replace(
            guard,
            evaluator_mount_path=PurePosixPath(
                "/authoritative/hidden/test_changed.py"
            ),
        )
    elif drift == "active_task_positions":
        guard = replace(guard, active_task_positions=(1,))
    elif drift == "repository_runner":
        guard = replace(
            guard,
            repository_test=replace(
                repository_test,
                runner=RepositoryTestRunner.SWEBENCH_DJANGO,
            ),
        )
    elif drift == "fail_to_pass":
        guard = replace(
            guard,
            repository_test=replace(
                repository_test,
                fail_to_pass=("tests/test_private_behavior.py::test_changed_target",),
            ),
        )
    elif drift == "pass_to_pass":
        guard = replace(
            guard,
            repository_test=replace(
                repository_test,
                pass_to_pass=(
                    "tests/test_private_behavior.py::test_changed_regression",
                ),
            ),
        )
    elif drift == "test_file_paths":
        guard = replace(
            guard,
            repository_test=replace(
                repository_test,
                test_file_paths=(PurePosixPath("tests/test_changed_behavior.py"),),
            ),
        )
    else:  # pragma: no cover - closed test mutation set
        raise AssertionError(f"unknown semantic drift: {drift}")
    return replace(request, authoritative_guards=(guard,))


def _request_with_context_semantic_drift(
    request: EvaluationPhaseRequest,
    drift: str,
) -> EvaluationPhaseRequest:
    source = request.repository_source
    assert source is not None
    if drift == "phase":
        return replace(
            request,
            phase=EvaluationPhase.TASK_ENTRY,
            attempt_number=None,
        )
    if drift == "policy_resolution_id":
        return replace(request, policy_resolution_id="learning-policy-2")
    if drift.startswith("deadline_"):
        field_name = drift.removeprefix("deadline_")
        deadlines = request.policies.phase_deadline_policy
        changed_deadlines = replace(
            deadlines,
            **{field_name: getattr(deadlines, field_name) + 1},
        )
        return replace(
            request,
            policies=replace(
                request.policies,
                phase_deadline_policy=changed_deadlines,
                suite_phase_deadline_policy=changed_deadlines,
            ),
        )
    if drift == "candidate_python_path":
        return replace(request, candidate_python_path=PurePosixPath("src"))
    if drift == "repository_bundle_path":
        source = replace(
            source,
            bundle_path=PurePosixPath("private/repository_bundles/changed.tar"),
        )
    elif drift == "repository_content_sha256":
        source = replace(source, content_sha256="f" * 64)
    elif drift == "repository_revision":
        source = replace(source, revision="6" * 40)
    elif drift == "repository_upstream_revision":
        source = replace(source, upstream_revision="5" * 40)
    else:  # pragma: no cover - closed test mutation set
        raise AssertionError(f"unknown request-context drift: {drift}")
    return replace(request, repository_source=source)


def _result(
    request: EvaluationPhaseRequest,
    *,
    target_outcome: ObservationOutcome,
    regression_outcome: ObservationOutcome,
    correctness: TaskCorrectnessVerdict,
    infrastructure_failure_reason: str | None = None,
) -> EvaluationExecutionResult:
    outcomes = (target_outcome, regression_outcome)
    observations = tuple(
        Observation(
            invocation_id=invocation.invocation_id,
            test_id=invocation.guard_id,
            visibility=invocation.visibility,
            outcome=outcome,
            execution_state=(
                ObservationExecutionState.NOT_RUN
                if outcome is ObservationOutcome.NOT_RUN
                else ObservationExecutionState.COMPLETED
            ),
            attribution=(
                EvaluationAttribution.INFRASTRUCTURE
                if outcome is ObservationOutcome.NOT_RUN
                else EvaluationAttribution.CANDIDATE
            ),
            partition=invocation.partition,
        )
        for invocation, outcome in zip(
            request.invocation_plan.invocations,
            outcomes,
            strict=True,
        )
    )
    started_count = 0 if infrastructure_failure_reason is not None else 2
    details = tuple(
        PrivateTestDetail(
            invocation_id=invocation.invocation_id,
            stdout="PRIVATE_ASSERTION_VALUE_7391",
            stderr="/private/hidden_tests/test_private_behavior.py",
        )
        for invocation in request.invocation_plan.invocations[:started_count]
    )
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id=request.snapshot_id,
                phase=request.phase,
                task_position=request.task_position,
                attempt_number=request.attempt_number,
                observations=observations,
            ),
            correctness=correctness,
            details=details,
        ),
        guard_assets_verified=infrastructure_failure_reason is None,
        evaluator_containers_removed=infrastructure_failure_reason is None,
        phase_evidence_id="evaluation:run-1:task-1:attempt-1",
        invocation_evidence_ids=tuple(
            f"invocation-evidence-{number}"
            for number in range(1, started_count + 1)
        ),
        infrastructure_failure_reason=infrastructure_failure_reason,
        semantic_commitment=_semantic_commitment(),
    )


class _CountingLeakGuard(StructuredDiagnosticFeedbackLeakGuard):
    def __init__(self) -> None:
        self.calls = 0

    def validate(self, **kwargs) -> None:
        self.calls += 1
        super().validate(**kwargs)


def test_failed_evaluation_uses_authoritative_safe_projector_and_measures_it() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )
    leak_guard = _CountingLeakGuard()
    clock_values = iter((21.0, 21.25))
    adapter = LearningEvaluatorProjectionAdapter(
        clock_domain_id="test-monotonic",
        monotonic_clock=lambda: next(clock_values),
        projector=StructuredDiagnosticFeedbackProjector(leak_guard),
    )
    expected_semantic_commitment = replace(candidate.semantic_commitment)

    evidence = adapter.project(
        candidate=candidate,
        request=request,
        result=result,
        learning_policies=_resolved_learning_policies(),
        expected_semantic_commitment=expected_semantic_commitment,
        evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
        feedback_projection_evidence_id="feedback-projection:attempt-1",
    )

    assert evidence.evaluation_id == result.phase_evidence_id
    assert evidence.source_attempt_id == candidate.attempt_id
    assert evidence.evaluator_snapshot_tree_sha256 == candidate.evaluator_snapshot_tree_sha256
    assert evidence.semantic_commitment == expected_semantic_commitment
    assert evidence.semantic_commitment is not expected_semantic_commitment
    assert evidence.semantic_commitment is not candidate.semantic_commitment
    assert evidence.target_passed is False
    assert evidence.regression_passed is True
    assert evidence.infrastructure_failure is False
    assert evidence.feedback_payload == StructuredDiagnosticFeedback(
        source_attempt_id=candidate.attempt_id,
        task_position=1,
        partition_verdicts=(
            EvaluationPartitionVerdict(
                EvaluationPartition.TARGET,
                EvaluationPartitionStatus.FAIL,
            ),
            EvaluationPartitionVerdict(
                EvaluationPartition.REGRESSION,
                EvaluationPartitionStatus.PASS,
            ),
        ),
    )
    assert evidence.feedback_projection_timing == _timing(
        "feedback-projection:attempt-1",
        21.0,
        21.25,
    )
    assert leak_guard.calls == 1
    assert not hasattr(evidence, "private_result")
    for private_value in (
        "PRIVATE_ASSERTION_VALUE_7391",
        "test_private_behavior.py",
        "private-behavior-guard",
    ):
        assert private_value not in repr(evidence)
        assert private_value not in evidence.feedback_payload.rendered_text


def test_passing_evaluation_records_projection_as_not_run_without_calling_clock() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.PASS,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.PASS,
    )
    adapter = LearningEvaluatorProjectionAdapter(
        clock_domain_id="test-monotonic",
        monotonic_clock=lambda: pytest.fail("passing evaluation projected feedback"),
    )

    evidence = adapter.project(
        candidate=candidate,
        request=request,
        result=result,
        learning_policies=_resolved_learning_policies(),
        expected_semantic_commitment=candidate.semantic_commitment,
        evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
        feedback_projection_evidence_id="feedback-projection:attempt-1",
    )

    assert evidence.passed is True
    assert evidence.feedback_payload is None
    assert evidence.feedback_projection_timing == NotRunTiming(
        evidence_id="feedback-projection:attempt-1",
        reason_code=NotRunReasonCode.TASK_PASSED,
    )


def test_infrastructure_result_cannot_be_relabelled_as_diagnostic_failure() -> None:
    candidate = _candidate()
    request = _request(candidate)
    private_reason = "PRIVATE evaluator container token appeared in stderr"
    result = _result(
        request,
        target_outcome=ObservationOutcome.NOT_RUN,
        regression_outcome=ObservationOutcome.NOT_RUN,
        correctness=TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE,
        infrastructure_failure_reason=private_reason,
    )
    adapter = LearningEvaluatorProjectionAdapter(
        clock_domain_id="test-monotonic",
        monotonic_clock=lambda: pytest.fail("infrastructure result projected feedback"),
    )

    evidence = adapter.project(
        candidate=candidate,
        request=request,
        result=result,
        learning_policies=_resolved_learning_policies(),
        expected_semantic_commitment=candidate.semantic_commitment,
        evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
        feedback_projection_evidence_id="feedback-projection:attempt-1",
    )

    assert evidence.infrastructure_failure is True
    assert evidence.target_passed is False
    assert evidence.regression_passed is False
    assert evidence.feedback_payload is None
    assert evidence.feedback_projection_timing == NotRunTiming(
        evidence_id="feedback-projection:attempt-1",
        reason_code=NotRunReasonCode.INFRASTRUCTURE_FAILURE,
    )
    assert private_reason not in repr(evidence)


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    (
        (
            "candidate_snapshot",
            "evaluation request identity does not match candidate evidence",
        ),
        ("result_snapshot", "evaluation result identity does not match its request"),
        ("evaluation_timing", "evaluation timing does not identify the phase evidence"),
    ),
)
def test_adapter_rejects_request_result_candidate_identity_drift(
    mutation: str,
    expected_error: str,
) -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )
    evaluation_timing = _timing(result.phase_evidence_id, 10.0, 20.0)
    if mutation == "candidate_snapshot":
        request = replace(request, snapshot_id="candidate:other-attempt")
    elif mutation == "result_snapshot":
        result = replace(
            result,
            private_result=replace(
                result.private_result,
                snapshot=replace(result.snapshot, snapshot_id="candidate:other-attempt"),
            ),
        )
    else:
        evaluation_timing = replace(
            evaluation_timing,
            evidence_id="evaluation:other-attempt",
        )

    with pytest.raises(ValueError, match=expected_error):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: 21.0,
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=evaluation_timing,
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


def test_adapter_rejects_non_stable_phase_evidence_id_before_projection() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )
    result = replace(result, phase_evidence_id="private phase evidence id")

    with pytest.raises(ValueError, match="phase_evidence_id"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail("invalid identity reached projection"),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=_timing("evaluation:replacement", 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


def test_adapter_rejects_candidate_semantics_drift_from_authoritative_binding() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )
    expected_semantic_commitment = replace(
        candidate.semantic_commitment,
        evaluator_runtime_sha256="f" * 64,
    )

    with pytest.raises(ValueError, match="authoritative binding"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail("semantic drift reached projection"),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=expected_semantic_commitment,
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


@pytest.mark.parametrize(
    "drift",
    (
        "guard_content",
        "invocation_plan",
        "evaluator_runtime",
        "evaluator_configuration",
    ),
)
def test_adapter_rejects_request_semantics_drift_despite_synced_caller_commitments(
    drift: str,
) -> None:
    candidate = _candidate()
    request = _request(candidate)
    descriptor = request.evaluator_semantic_descriptor
    assert descriptor is not None
    if drift == "guard_content":
        request = replace(
            request,
            authoritative_guards=(
                replace(request.authoritative_guards[0], content_sha256="f" * 64),
            ),
        )
    elif drift == "invocation_plan":
        first, second = request.invocation_plan.invocations
        request = replace(
            request,
            invocation_plan=replace(
                request.invocation_plan,
                invocations=(
                    replace(first, invocation_id="guard:private-behavior-guard:target-v2"),
                    second,
                ),
            ),
        )
    elif drift == "evaluator_runtime":
        request = replace(
            request,
            evaluator_semantic_descriptor=replace(
                descriptor,
                evaluator_runtime_sha256="f" * 64,
            ),
        )
    else:
        request = replace(
            request,
            evaluator_semantic_descriptor=replace(
                descriptor,
                evaluator_configuration_sha256="f" * 64,
            ),
        )
    result = _result(
        request,
        target_outcome=ObservationOutcome.PASS,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.PASS,
    )
    assert result.semantic_commitment == candidate.semantic_commitment

    with pytest.raises(ValueError, match="compiled evaluator semantics"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail("semantic drift reached projection"),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


@pytest.mark.parametrize(
    "drift",
    (
        "selector",
        "visibility",
        "role",
        "expected_phase",
        "flaky_policy",
        "source_path",
        "evaluator_mount_path",
        "active_task_positions",
        "repository_runner",
        "fail_to_pass",
        "pass_to_pass",
        "test_file_paths",
    ),
)
def test_compiler_binds_complete_safe_guard_execution_semantics(drift: str) -> None:
    candidate = _candidate()
    request = _request(candidate)
    baseline = compile_evaluation_semantic_commitment(request)
    drifted = compile_evaluation_semantic_commitment(
        _request_with_guard_semantic_drift(request, drift)
    )

    assert drifted.authoritative_guard_assets_sha256 != (
        baseline.authoritative_guard_assets_sha256
    )


@pytest.mark.parametrize(
    "drift",
    (
        "phase",
        "policy_resolution_id",
        "deadline_agent_phase_close_timeout_seconds",
        "deadline_memory_setup_timeout_seconds",
        "deadline_evaluation_invocation_timeout_seconds",
        "deadline_evaluation_phase_timeout_seconds",
        "deadline_evaluation_overhead_margin_seconds",
        "deadline_finalization_timeout_seconds",
        "deadline_memory_cleanup_timeout_seconds",
        "deadline_environment_close_timeout_seconds",
        "candidate_python_path",
        "repository_bundle_path",
        "repository_content_sha256",
        "repository_revision",
        "repository_upstream_revision",
    ),
)
def test_compiler_binds_complete_safe_evaluation_request_context(drift: str) -> None:
    request = _request(_candidate())
    baseline = compile_evaluation_semantic_commitment(request)
    drifted = compile_evaluation_semantic_commitment(
        _request_with_context_semantic_drift(request, drift)
    )

    assert drifted.evaluation_request_context_sha256 != (
        baseline.evaluation_request_context_sha256
    )


def test_compiler_distinguishes_absent_repository_source() -> None:
    request = _request(_candidate())
    guard_without_repository_tests = replace(
        request.authoritative_guards[0],
        repository_test=None,
    )
    with_source = replace(
        request,
        authoritative_guards=(guard_without_repository_tests,),
    )
    without_source = replace(with_source, repository_source=None)

    assert compile_evaluation_semantic_commitment(
        with_source
    ).evaluation_request_context_sha256 != compile_evaluation_semantic_commitment(
        without_source
    ).evaluation_request_context_sha256


@pytest.mark.parametrize(
    "drift",
    (
        "policy_resolution_id",
        "candidate_python_path",
        "repository_bundle_path",
        "repository_content_sha256",
        "repository_revision",
        "repository_upstream_revision",
    ),
)
def test_projection_rejects_stale_commitment_after_request_context_drift(
    drift: str,
) -> None:
    candidate = _candidate()
    request = _request_with_context_semantic_drift(_request(candidate), drift)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )

    with pytest.raises(ValueError, match="compiled evaluator semantics"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail(
                "request-context drift reached projection"
            ),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


@pytest.mark.parametrize(
    "drift",
    (
        "selector",
        "role",
        "expected_phase",
        "flaky_policy",
        "source_path",
        "evaluator_mount_path",
        "active_task_positions",
        "repository_runner",
        "fail_to_pass",
        "pass_to_pass",
        "test_file_paths",
    ),
)
def test_projection_rejects_stale_commitment_after_guard_execution_semantics_drift(
    drift: str,
) -> None:
    candidate = _candidate()
    request = _request_with_guard_semantic_drift(_request(candidate), drift)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )
    clock_values = iter((21.0, 21.25))

    with pytest.raises(ValueError, match="compiled evaluator semantics"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: next(clock_values),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


def test_adapter_rejects_result_semantic_commitment_drift() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.PASS,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.PASS,
    )
    assert result.semantic_commitment is not None
    result = replace(
        result,
        semantic_commitment=replace(
            result.semantic_commitment,
            evaluator_configuration_sha256="f" * 64,
        ),
    )

    with pytest.raises(ValueError, match="compiled evaluator semantics"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail("result drift reached projection"),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


def test_adapter_requires_exact_authoritative_semantic_commitment_type() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )

    with pytest.raises(TypeError, match="expected_semantic_commitment"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail("invalid commitment reached projection"),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=_resolved_learning_policies(),
            expected_semantic_commitment=object(),  # type: ignore[arg-type]
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )


def test_adapter_rejects_evaluation_request_not_bound_to_learning_policy() -> None:
    candidate = _candidate()
    request = _request(candidate)
    result = _result(
        request,
        target_outcome=ObservationOutcome.FAIL,
        regression_outcome=ObservationOutcome.PASS,
        correctness=TaskCorrectnessVerdict.FAIL,
    )
    drifted_policy = replace(
        CANONICAL_LEARNING_V1_POLICY,
        diagnostic=replace(
            CANONICAL_LEARNING_V1_POLICY.diagnostic,
            absolute_timeout_seconds=1199,
        ),
    )
    deadlines = request.phase_deadline_policy
    drifted_policies = ResolvedLearningPolicies(
        learning_policy=drifted_policy,
        phase_deadline_policy=deadlines,
        suite_learning_policy=drifted_policy,
        suite_phase_deadline_policy=deadlines,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )

    with pytest.raises(ValueError, match="resolved learning policy"):
        LearningEvaluatorProjectionAdapter(
            clock_domain_id="test-monotonic",
            monotonic_clock=lambda: pytest.fail("policy drift reached projection"),
        ).project(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=drifted_policies,
            expected_semantic_commitment=candidate.semantic_commitment,
            evaluation_timing=_timing(result.phase_evidence_id, 10.0, 20.0),
            feedback_projection_evidence_id="feedback-projection:attempt-1",
        )
