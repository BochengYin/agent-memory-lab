"""Safe learning-v1 projection from private evaluator output to run evidence.

The adapter is the only seam in the learning workflow that accepts
``EvaluationExecutionResult``.  It validates that private result against the exact
phase request, binds the request to the candidate evidence, and returns a record
whose type has no field capable of retaining private evaluator details.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import PurePosixPath

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    CandidateDiagnosticEvidence,
    DiagnosticEvaluationEvidence,
)
from agent_memory_lab.feedback.structured_diagnostic_feedback import (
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
    EvaluationExecutionResult,
    EvaluationInvocationPlan,
    EvaluationInvocationScalar,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluatorSemanticDescriptor,
    TaskCorrectnessVerdict,
    derive_evaluation_partition_verdicts,
    validate_evaluation_result_for_request,
)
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
)
from agent_memory_lab.models.learning_protocol import (
    LearningFeedbackPolicy,
    ResolvedLearningPolicies,
)
from agent_memory_lab.models.learning_validation import require_lowercase_sha256
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import ResolvedPolicies


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()


def _guard_semantic_payload(
    guard: AuthoritativeGuardDescriptor,
) -> dict[str, object]:
    validate_stable_identifier("authoritative guard_id", guard.guard_id)
    require_lowercase_sha256(
        "authoritative guard content_sha256",
        guard.content_sha256,
    )
    for name, value, expected_type in (
        ("visibility", guard.visibility, GuardVisibility),
        ("role", guard.role, GuardRole),
        ("flaky_policy", guard.flaky_policy, FlakyPolicy),
        ("expected_phase", guard.expected_phase, ExpectedEvaluationPhase),
    ):
        if type(value) is not expected_type:
            raise ValueError(f"authoritative guard {name} has an invalid type")
    if (
        type(guard.source_path) is not PurePosixPath
        or guard.source_path.is_absolute()
        or ".." in guard.source_path.parts
    ):
        raise ValueError("authoritative guard source_path must be safe and relative")
    if (
        type(guard.evaluator_mount_path) is not PurePosixPath
        or not guard.evaluator_mount_path.is_absolute()
        or ".." in guard.evaluator_mount_path.parts
    ):
        raise ValueError("authoritative guard evaluator_mount_path must be safe and absolute")
    if type(guard.selector) is not str or not guard.selector:
        raise ValueError("authoritative guard selector must be a non-empty string")
    positions = guard.active_task_positions
    if positions is not None and (
        type(positions) is not tuple
        or any(type(position) is not int or position <= 0 for position in positions)
    ):
        raise ValueError(
            "authoritative guard active_task_positions must contain positive integers"
        )
    repository_test = guard.repository_test
    repository_test_payload: dict[str, object] | None
    if repository_test is None:
        repository_test_payload = None
    else:
        if type(repository_test) is not RepositoryTestPlan:
            raise ValueError(
                "authoritative guard repository_test must be a RepositoryTestPlan or None"
            )
        if type(repository_test.runner) is not RepositoryTestRunner:
            raise ValueError("repository-test runner has an invalid type")
        repository_test_payload = {
            "runner": repository_test.runner.value,
            "fail_to_pass": list(repository_test.fail_to_pass),
            "pass_to_pass": list(repository_test.pass_to_pass),
            "test_file_paths": [
                str(path) for path in repository_test.test_file_paths
            ],
        }
    return {
        "guard_id": guard.guard_id,
        "visibility": guard.visibility.value,
        "source_path": str(guard.source_path),
        "content_sha256": guard.content_sha256,
        "evaluator_mount_path": str(guard.evaluator_mount_path),
        "selector": guard.selector,
        "role": guard.role.value,
        "flaky_policy": guard.flaky_policy.value,
        "expected_phase": guard.expected_phase.value,
        "active_task_positions": (
            None if positions is None else list(positions)
        ),
        "repository_test": repository_test_payload,
    }


def compile_evaluation_semantic_commitment(
    request: EvaluationPhaseRequest,
) -> EvaluationSemanticCommitment:
    """Compile request-owned evaluator semantics without private result data."""

    if type(request) is not EvaluationPhaseRequest:
        raise TypeError("request must be exact EvaluationPhaseRequest")
    descriptor = request.evaluator_semantic_descriptor
    if type(descriptor) is not EvaluatorSemanticDescriptor:
        raise ValueError(
            "learning evaluation request requires an evaluator semantic descriptor"
        )
    plan = request.invocation_plan
    if type(plan) is not EvaluationInvocationPlan:
        raise ValueError("learning evaluation request requires an exact invocation plan")
    guards = request.authoritative_guards
    if type(guards) is not tuple or any(
        type(guard) is not AuthoritativeGuardDescriptor for guard in guards
    ):
        raise ValueError(
            "authoritative guards must contain exact AuthoritativeGuardDescriptor values"
        )
    guard_assets: list[dict[str, object]] = []
    guard_ids: list[str] = []
    for guard in guards:
        guard_ids.append(guard.guard_id)
        guard_assets.append(_guard_semantic_payload(guard))
    if len(guard_ids) != len(set(guard_ids)):
        raise ValueError("authoritative guard ids must be unique")
    guard_assets.sort(key=lambda value: str(value["guard_id"]))
    invocation_plan_payload = {
        "schema_version": "agent-memory-lab.learning-invocation-plan/v1",
        "invocations": [
            {
                "invocation_id": invocation.invocation_id,
                "guard_id": invocation.guard_id,
                "visibility": invocation.visibility.value,
                "order": invocation.order,
                "expected_phase": invocation.expected_phase.value,
                "partition": (
                    None
                    if invocation.partition is None
                    else invocation.partition.value
                ),
            }
            for invocation in plan.invocations
        ],
        "required_partitions": sorted(
            partition.value for partition in plan.required_partitions
        ),
    }
    guard_assets_payload = {
        "schema_version": "agent-memory-lab.learning-authoritative-guard-semantics/v1",
        "guards": guard_assets,
    }
    if type(request.phase) is not EvaluationPhase:
        raise ValueError("learning evaluation request requires an exact phase")
    if (
        type(request.candidate_python_path) is not PurePosixPath
        or request.candidate_python_path.is_absolute()
        or ".." in request.candidate_python_path.parts
    ):
        raise ValueError(
            "learning evaluation candidate_python_path must be safe and relative"
        )
    repository_source = request.repository_source
    if repository_source is not None and type(repository_source) is not TaskRepositorySource:
        raise ValueError(
            "learning evaluation repository_source must be exact TaskRepositorySource or None"
        )
    policies = request.policies
    if type(policies) is not ResolvedPolicies:
        raise ValueError("learning evaluation request requires exact resolved policies")
    repository_source_payload = (
        None
        if repository_source is None
        else {
            "bundle_path": str(repository_source.bundle_path),
            "content_sha256": repository_source.content_sha256,
            "revision": repository_source.revision,
            "upstream_revision": repository_source.upstream_revision,
        }
    )
    request_context_payload = {
        "schema_version": "agent-memory-lab.learning-evaluation-request-context/v1",
        "phase": request.phase.value,
        "candidate_python_path": str(request.candidate_python_path),
        "repository_source": repository_source_payload,
        "resolved_policy": {
            "policy_resolution_id": request.policy_resolution_id,
            "attempt_policy": {
                "max_attempts_per_coding_task": (
                    policies.attempt_policy.max_attempts_per_coding_task
                ),
                "agent_phase_timeout_seconds": (
                    policies.attempt_policy.agent_phase_timeout_seconds
                ),
            },
            "phase_deadline_policy": {
                name: getattr(policies.phase_deadline_policy, name)
                for name in (
                    "agent_phase_close_timeout_seconds",
                    "memory_setup_timeout_seconds",
                    "evaluation_invocation_timeout_seconds",
                    "evaluation_phase_timeout_seconds",
                    "evaluation_overhead_margin_seconds",
                    "finalization_timeout_seconds",
                    "memory_cleanup_timeout_seconds",
                    "environment_close_timeout_seconds",
                )
            },
            "feedback_policy": policies.feedback_policy.value,
            "suite_attempt_policy": {
                "max_attempts_per_coding_task": (
                    policies.suite_attempt_policy.max_attempts_per_coding_task
                ),
                "agent_phase_timeout_seconds": (
                    policies.suite_attempt_policy.agent_phase_timeout_seconds
                ),
            },
            "suite_phase_deadline_policy": {
                name: getattr(policies.suite_phase_deadline_policy, name)
                for name in (
                    "agent_phase_close_timeout_seconds",
                    "memory_setup_timeout_seconds",
                    "evaluation_invocation_timeout_seconds",
                    "evaluation_phase_timeout_seconds",
                    "evaluation_overhead_margin_seconds",
                    "finalization_timeout_seconds",
                    "memory_cleanup_timeout_seconds",
                    "environment_close_timeout_seconds",
                )
            },
            "source": policies.source.value,
            "canonical": policies.canonical,
            "comparative": policies.comparative,
        },
    }
    return EvaluationSemanticCommitment(
        evaluator_id=descriptor.evaluator_id,
        evaluator_runtime_sha256=descriptor.evaluator_runtime_sha256,
        evaluator_configuration_sha256=(
            descriptor.evaluator_configuration_sha256
        ),
        invocation_plan_sha256=_canonical_sha256(invocation_plan_payload),
        authoritative_guard_assets_sha256=_canonical_sha256(
            guard_assets_payload
        ),
        evaluation_request_context_sha256=_canonical_sha256(
            request_context_payload
        ),
    )


class LearningEvaluatorProjectionAdapter:
    """Validate one evaluation and publish only fixed-vocabulary learning evidence."""

    def __init__(
        self,
        *,
        clock_domain_id: str,
        monotonic_clock: Callable[[], float] = time.monotonic,
        projector: StructuredDiagnosticFeedbackProjector | None = None,
        include_scalar_diagnostics: bool = False,
    ) -> None:
        validate_stable_identifier("clock_domain_id", clock_domain_id)
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        resolved_projector = projector or StructuredDiagnosticFeedbackProjector()
        if type(resolved_projector) is not StructuredDiagnosticFeedbackProjector:
            raise TypeError(
                "projector must be the exact StructuredDiagnosticFeedbackProjector"
            )
        if type(include_scalar_diagnostics) is not bool:
            raise TypeError("include_scalar_diagnostics must be a bool")
        self._include_scalar_diagnostics = include_scalar_diagnostics
        self._clock_domain_id = clock_domain_id
        self._monotonic_clock = monotonic_clock
        self._projector = resolved_projector

    def project(
        self,
        *,
        candidate: CandidateDiagnosticEvidence,
        request: EvaluationPhaseRequest,
        result: EvaluationExecutionResult,
        learning_policies: ResolvedLearningPolicies,
        expected_semantic_commitment: EvaluationSemanticCommitment,
        evaluation_timing: MeasuredTiming,
        feedback_projection_evidence_id: str,
    ) -> DiagnosticEvaluationEvidence:
        """Project one exact Attempt evaluation without retaining private details."""

        compiled_semantic_commitment = self._validate_identity(
            candidate=candidate,
            request=request,
            result=result,
            learning_policies=learning_policies,
            expected_semantic_commitment=expected_semantic_commitment,
            evaluation_timing=evaluation_timing,
            feedback_projection_evidence_id=feedback_projection_evidence_id,
        )
        verdicts = self._partition_verdicts(result)
        infrastructure_failure = (
            result.private_result.correctness
            is TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
        )

        if infrastructure_failure:
            target_passed = False
            regression_passed = False
            feedback_payload = None
            projection_timing: MeasuredTiming | NotRunTiming = NotRunTiming(
                evidence_id=feedback_projection_evidence_id,
                reason_code=NotRunReasonCode.INFRASTRUCTURE_FAILURE,
            )
        else:
            target_passed = (
                verdicts[0].status is EvaluationPartitionStatus.PASS
            )
            regression_passed = (
                verdicts[1].status is EvaluationPartitionStatus.PASS
            )
            task_passed = target_passed and regression_passed
            if task_passed != (
                result.private_result.correctness is TaskCorrectnessVerdict.PASS
            ):
                raise ValueError(
                    "evaluation correctness does not match target/regression verdicts"
                )
            if task_passed:
                feedback_payload = None
                projection_timing = NotRunTiming(
                    evidence_id=feedback_projection_evidence_id,
                    reason_code=NotRunReasonCode.TASK_PASSED,
                )
            else:
                projection_started = self._monotonic_clock()
                if (
                    evaluation_timing.clock_domain_id == self._clock_domain_id
                    and projection_started < evaluation_timing.ended_monotonic
                ):
                    raise ValueError(
                        "feedback projection cannot precede evaluation completion"
                    )
                feedback_payload = self._projector.project(
                    source_attempt_id=candidate.attempt_id,
                    private_result=result.private_result,
                )
                projection_ended = self._monotonic_clock()
                projection_timing = MeasuredTiming(
                    evidence_id=feedback_projection_evidence_id,
                    clock_domain_id=self._clock_domain_id,
                    started_monotonic=projection_started,
                    ended_monotonic=projection_ended,
                    duration_seconds=projection_ended - projection_started,
                )

        return DiagnosticEvaluationEvidence(
            evaluation_id=result.phase_evidence_id,
            source_attempt_id=candidate.attempt_id,
            task_position=candidate.task_position,
            evaluator_snapshot_tree_sha256=(
                candidate.evaluator_snapshot_tree_sha256
            ),
            target_passed=target_passed,
            regression_passed=regression_passed,
            infrastructure_failure=infrastructure_failure,
            semantic_commitment=compiled_semantic_commitment,
            timing=evaluation_timing,
            feedback_payload=feedback_payload,
            feedback_projection_timing=projection_timing,
            scalar_diagnostics=(
                tuple(
                    EvaluationInvocationScalar(
                        ordinal=index + 1,
                        partition=observation.partition,
                        execution_state=observation.execution_state,
                        process_exit_code=(
                            result.private_result.details[index].process_exit_code
                            if index < len(result.private_result.details) else None
                        ),
                    )
                    for index, observation in enumerate(result.snapshot.observations)
                ) if self._include_scalar_diagnostics else ()
            ),
        )

    @staticmethod
    def _validate_identity(
        *,
        candidate: CandidateDiagnosticEvidence,
        request: EvaluationPhaseRequest,
        result: EvaluationExecutionResult,
        learning_policies: ResolvedLearningPolicies,
        expected_semantic_commitment: EvaluationSemanticCommitment,
        evaluation_timing: MeasuredTiming,
        feedback_projection_evidence_id: str,
    ) -> EvaluationSemanticCommitment:
        if type(candidate) is not CandidateDiagnosticEvidence:
            raise TypeError("candidate must be exact CandidateDiagnosticEvidence")
        if type(request) is not EvaluationPhaseRequest:
            raise TypeError("request must be exact EvaluationPhaseRequest")
        if type(result) is not EvaluationExecutionResult:
            raise TypeError("result must be exact EvaluationExecutionResult")
        if type(learning_policies) is not ResolvedLearningPolicies:
            raise TypeError(
                "learning_policies must be exact ResolvedLearningPolicies"
            )
        if type(expected_semantic_commitment) is not EvaluationSemanticCommitment:
            raise TypeError(
                "expected_semantic_commitment must be exact "
                "EvaluationSemanticCommitment"
            )
        if type(evaluation_timing) is not MeasuredTiming:
            raise TypeError("evaluation_timing must be exact MeasuredTiming")
        validate_stable_identifier("phase_evidence_id", result.phase_evidence_id)
        validate_stable_identifier(
            "feedback_projection_evidence_id",
            feedback_projection_evidence_id,
        )
        if feedback_projection_evidence_id == result.phase_evidence_id:
            raise ValueError(
                "feedback projection and evaluation evidence ids must be distinct"
            )
        if request.phase is not EvaluationPhase.ATTEMPT:
            raise ValueError("learning diagnostic projection requires an Attempt request")
        policy = learning_policies.learning_policy
        if (
            policy.feedback_policy
            is not LearningFeedbackPolicy.STRUCTURED_TARGET_AND_REGRESSION
            or learning_policies.phase_deadline_policy
            != request.phase_deadline_policy
            or candidate.attempt_number
            > policy.max_diagnostic_attempts_per_coding_task
            or candidate.reasoning_effort is not policy.diagnostic.effort
            or candidate.absolute_timeout_seconds
            != policy.diagnostic.absolute_timeout_seconds
            or candidate.no_progress_timeout_seconds
            != policy.diagnostic.no_progress_timeout_seconds
        ):
            raise ValueError(
                "evaluation request is not bound to the resolved learning policy"
            )
        if (
            request.snapshot_id != candidate.candidate_evidence_id
            or request.task_position != candidate.task_position
            or request.attempt_number != candidate.attempt_number
        ):
            raise ValueError("evaluation request identity does not match candidate evidence")
        if candidate.semantic_commitment != expected_semantic_commitment:
            raise ValueError(
                "candidate evaluator semantics do not match the authoritative binding"
            )
        compiled_semantic_commitment = compile_evaluation_semantic_commitment(
            request
        )
        if (
            candidate.semantic_commitment != compiled_semantic_commitment
            or expected_semantic_commitment != compiled_semantic_commitment
            or result.semantic_commitment != compiled_semantic_commitment
        ):
            raise ValueError(
                "candidate, expected, and result commitments must match compiled "
                "evaluator semantics"
            )
        if evaluation_timing.evidence_id != result.phase_evidence_id:
            raise ValueError("evaluation timing does not identify the phase evidence")
        validate_evaluation_result_for_request(result, request)
        return compiled_semantic_commitment

    @staticmethod
    def _partition_verdicts(
        result: EvaluationExecutionResult,
    ) -> tuple[EvaluationPartitionVerdict, EvaluationPartitionVerdict]:
        verdicts = derive_evaluation_partition_verdicts(
            result.private_result.snapshot.observations
        )
        if tuple(verdict.partition for verdict in verdicts) != (
            EvaluationPartition.TARGET,
            EvaluationPartition.REGRESSION,
        ):
            raise ValueError(
                "learning evaluation requires exact target and regression partitions"
            )
        if (
            result.private_result.correctness
            is not TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
            and any(
                verdict.status is EvaluationPartitionStatus.INFRASTRUCTURE_FAILURE
                for verdict in verdicts
            )
        ):
            raise ValueError(
                "scored learning evaluation cannot contain infrastructure verdicts"
            )
        return verdicts[0], verdicts[1]


def evaluation_scalar_diagnostics_payload(
    evaluation: DiagnosticEvaluationEvidence,
) -> dict[str, object] | None:
    """Allowlisted telemetry, after the private result/request identity check."""
    if type(evaluation) is not DiagnosticEvaluationEvidence:
        raise TypeError("evaluation must be exact DiagnosticEvaluationEvidence")
    evaluation.__post_init__()
    if not evaluation.scalar_diagnostics:
        return None
    return {
        "schema": "agent-memory-lab.evaluation-invocation-scalars/v1",
        "scope": "evaluator_invocation_container_process_only",
        "verdicts_changed": False,
        "failure_attribution_inferred": False,
        "invocations": [item.as_dict() for item in evaluation.scalar_diagnostics],
    }
