import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

import agent_memory_lab.workspace.manager as workspace_manager_module
from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.execution.host_deadline import HostDeadlineControlError
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunError,
    DiagnosticRunRequest,
    execute_diagnostic_run,
    interrupt_at_host_deadline,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import (
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    CodingTaskEnvironmentOpenError,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
)
from agent_memory_lab.interfaces.transport import AgentPhaseLease, FinalizationPhaseLease
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.model_gateway import (
    AgentPhaseClockEvidence,
    AgentPhaseClosePartialEvidence,
    GatewayAttemptBinding,
    GatewayRevocationStartedEvidence,
)
from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentProcessRequest,
    AgentProcessResult,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    GuardAssetDivergence,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemorySetupStatus,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    RunAbort,
    RunPhase,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.models.run_records import (
    AgentPhaseCloseFailureKind,
    AgentPhaseClosePartialRecord,
    AttemptRecord,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PositionReached,
    PositionSealed,
)
from agent_memory_lab.run_records.recorder import RunRecorder
from agent_memory_lab.workspace import CodingTaskMaterializationError, WorkspaceManager


def lifecycle_evidence_for_request(
    request: (
        EvaluationPhaseRequest | OpenCodingTaskEnvironmentRequest | OpenFinalizationPhaseRequest
    ),
    *,
    evidence_id: str,
    phase_instance_id: str,
    policy_field: DeadlinePolicyField,
    started_monotonic: float,
    ended_monotonic: float,
    termination_reason: LifecycleTerminationReason = LifecycleTerminationReason.COMPLETED,
    attribution: IncidentActor | None = None,
    parent_phase_instance_id: str | None = None,
    parent_deadline_monotonic: float | None = None,
) -> LifecyclePhaseEvidence:
    timeout = policy_field.resolve(request.policies)
    deadline = started_monotonic + timeout
    if parent_deadline_monotonic is not None:
        deadline = min(deadline, parent_deadline_monotonic)
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=phase_instance_id,
        task_position=request.task_position,
        policy_resolution_id=request.policy_resolution_id,
        policy_source=request.policies.source,
        policy_field=policy_field,
        resolved_timeout_seconds=timeout,
        started_monotonic=started_monotonic,
        deadline_monotonic=deadline,
        ended_monotonic=ended_monotonic,
        actual_duration_seconds=ended_monotonic - started_monotonic,
        termination_reason=termination_reason,
        attribution=attribution,
        parent_phase_instance_id=parent_phase_instance_id,
        parent_deadline_monotonic=parent_deadline_monotonic,
    )


def evaluation_execution(
    request: EvaluationPhaseRequest,
    *,
    passed: bool,
) -> EvaluationPhaseExecution:
    invocations = request.invocation_plan.invocations_for(request.phase)
    observations = tuple(
        Observation(
            invocation.invocation_id,
            invocation.guard_id,
            invocation.visibility,
            ObservationOutcome.PASS if passed else ObservationOutcome.FAIL,
            ObservationExecutionState.COMPLETED,
            EvaluationAttribution.CANDIDATE,
        )
        for invocation in invocations
    )
    phase_instance_id = f"{request.snapshot_id}:evaluation-phase"
    phase_evidence = lifecycle_evidence_for_request(
        request,
        evidence_id=f"{phase_instance_id}:evidence",
        phase_instance_id=phase_instance_id,
        policy_field=DeadlinePolicyField.EVALUATION_PHASE,
        started_monotonic=100.0,
        ended_monotonic=100.0 + (len(invocations) + 2) / 10,
    )
    invocation_evidence = tuple(
        lifecycle_evidence_for_request(
            request,
            evidence_id=f"{request.snapshot_id}:invocation-{index}:evidence",
            phase_instance_id=f"{request.snapshot_id}:invocation-{index}",
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            started_monotonic=100.0 + index / 10,
            ended_monotonic=100.0 + index / 10 + 0.05,
            parent_phase_instance_id=phase_evidence.phase_instance_id,
            parent_deadline_monotonic=phase_evidence.deadline_monotonic,
        )
        for index, _ in enumerate(invocations, start=1)
    )
    result = EvaluationExecutionResult(
        PrivateEvaluationResult(
            EvaluationSnapshot(
                request.snapshot_id,
                request.phase,
                request.task_position,
                request.attempt_number,
                observations,
            ),
            TaskCorrectnessVerdict.PASS if passed else TaskCorrectnessVerdict.FAIL,
            tuple(
                PrivateTestDetail(observation.invocation_id, "private", "private")
                for observation in observations
            ),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=phase_evidence.evidence_id,
        invocation_evidence_ids=tuple(evidence.evidence_id for evidence in invocation_evidence),
    )
    return EvaluationPhaseExecution(result, phase_evidence, invocation_evidence)


class FailingEvaluationEnvironment(ExecutionEnvironment):
    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after pre-setup evaluator failure")

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        observations = tuple(
            Observation(
                invocation.invocation_id,
                invocation.guard_id,
                invocation.visibility,
                ObservationOutcome.NOT_RUN,
                ObservationExecutionState.NOT_RUN,
                EvaluationAttribution.INFRASTRUCTURE,
            )
            for invocation in request.invocation_plan.invocations_for(request.phase)
        )
        snapshot = EvaluationSnapshot(
            request.snapshot_id,
            request.phase,
            request.task_position,
            request.attempt_number,
            observations,
        )
        phase_instance_id = f"{request.snapshot_id}:evaluation-phase"
        phase_evidence = lifecycle_evidence_for_request(
            request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.EVALUATION_PHASE,
            started_monotonic=100.0,
            ended_monotonic=100.25,
            termination_reason=LifecycleTerminationReason.ERROR,
            attribution=IncidentActor.INFRASTRUCTURE,
        )
        result = EvaluationExecutionResult(
            PrivateEvaluationResult(snapshot, TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE, ()),
            guard_assets_verified=True,
            evaluator_containers_removed=False,
            phase_evidence_id=phase_evidence.evidence_id,
            invocation_evidence_ids=(),
            infrastructure_failure_reason="synthetic evaluator failure",
        )
        return EvaluationPhaseExecution(result, phase_evidence, ())


class RecorderRejectedEvaluationEnvironment(ExecutionEnvironment):
    def __init__(self, rejected_phase: EvaluationPhase) -> None:
        self.rejected_phase = rejected_phase

    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after rejected evaluation evidence")

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        execution = evaluation_execution(request, passed=True)
        if request.phase is not self.rejected_phase:
            return execution
        return replace(
            execution,
            result=replace(
                execution.result,
                private_result=replace(
                    execution.result.private_result,
                    correctness=TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE,
                ),
                infrastructure_failure_reason="synthetic lifecycle mismatch",
            ),
        )


class DuplicatePhaseIdentityEvaluationEnvironment(ExecutionEnvironment):
    def __init__(self) -> None:
        self.first_phase_instance_id: str | None = None

    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after duplicate phase evidence")

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        execution = evaluation_execution(request, passed=True)
        if self.first_phase_instance_id is None:
            self.first_phase_instance_id = execution.phase_evidence.phase_instance_id
            return execution
        duplicate_parent = replace(
            execution.phase_evidence,
            phase_instance_id=self.first_phase_instance_id,
        )
        duplicate_children = tuple(
            replace(
                evidence,
                parent_phase_instance_id=self.first_phase_instance_id,
            )
            for evidence in execution.invocation_evidence
        )
        return EvaluationPhaseExecution(
            execution.result,
            duplicate_parent,
            duplicate_children,
        )


class ConflictingErrorEvidenceEnvironment(ExecutionEnvironment):
    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after conflicting evidence")

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        first = lifecycle_evidence_for_request(
            request,
            evidence_id="conflicting-evaluation-evidence",
            phase_instance_id="conflicting-evaluation-phase",
            policy_field=DeadlinePolicyField.EVALUATION_PHASE,
            started_monotonic=100.0,
            ended_monotonic=100.25,
            termination_reason=LifecycleTerminationReason.ERROR,
            attribution=IncidentActor.INFRASTRUCTURE,
        )
        conflicting = replace(
            first,
            ended_monotonic=100.5,
            actual_duration_seconds=0.5,
        )
        raise ExecutionEnvironmentError(
            "synthetic evaluator control failure",
            lifecycle_evidence=(first, conflicting),
        )


class RaisingEvaluationEnvironment(ExecutionEnvironment):
    def __init__(self, error: Exception) -> None:
        self.error = error

    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after evaluator failure")

    def run_evaluation_phase(self, request) -> EvaluationExecutionResult:
        raise self.error


class OpenFailingEnvironment(ExecutionEnvironment):
    def __init__(self, failure_mode: str) -> None:
        self.failure_mode = failure_mode

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        if self.failure_mode.startswith("ordinary"):
            raise ExecutionEnvironmentError("synthetic untyped open failure")
        if self.failure_mode == "not-created":
            raise CodingTaskEnvironmentOpenError(
                "synthetic not-created open failure",
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            )

        resource_disposition = {
            "destroyed": EnvironmentResourceDisposition.DESTROYED,
            "destruction-unproven": EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
        }[self.failure_mode]
        destroyed = resource_disposition is EnvironmentResourceDisposition.DESTROYED
        phase_instance_id = f"open-failure:{self.failure_mode}:environment-close"
        phase_evidence = lifecycle_evidence_for_request(
            request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            started_monotonic=300.0,
            ended_monotonic=300.25,
            termination_reason=(
                LifecycleTerminationReason.COMPLETED
                if destroyed
                else LifecycleTerminationReason.ERROR
            ),
            attribution=None if destroyed else IncidentActor.INFRASTRUCTURE,
        )
        close_result = EnvironmentCloseResult(
            EnvironmentCloseEvidence(
                task_position=request.task_position,
                environment_closed=destroyed,
                credential_state_destroyed=destroyed,
                evidence_integrity=destroyed,
                phase_evidence_id=phase_evidence.evidence_id,
                resource_disposition=resource_disposition,
            ),
            phase_evidence,
        )
        raise CodingTaskEnvironmentOpenError(
            f"synthetic {self.failure_mode} open failure",
            resource_disposition=resource_disposition,
            close_result=close_result,
        )

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        return evaluation_execution(request, passed=True)


class SuccessfulTransport(AgentPhaseLease):
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        return AgentProcessResult(0, "ok", "")

    @property
    def evidence(self) -> AgentPhaseEvidence:
        return AgentPhaseEvidence(
            attempt_id="run-close-error:task-1:attempt-1",
            grant_id="close-test-grant",
            evidence_segment_id="close-test-segment",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=True,
            active_request_count_at_seal=0,
            exit_reason=AgentPhaseExitReason.NORMAL,
            resolved_agent_phase_timeout_seconds=5,
            resolved_agent_phase_close_timeout_seconds=2,
            agent_started_monotonic=0,
            agent_deadline_monotonic=5,
            agent_ended_monotonic=1,
            close_started_monotonic=1,
            close_deadline_monotonic=3,
            close_ended_monotonic=2,
        )


class SuccessfulFinalizationLease(FinalizationPhaseLease):
    def __init__(self, request: OpenFinalizationPhaseRequest) -> None:
        self.request = request
        self._evidence: LifecyclePhaseEvidence | None = None
        self.quiesced = False

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        del request
        return AgentProcessResult(0, "ok", "")

    @property
    def evidence(self) -> LifecyclePhaseEvidence:
        if self._evidence is None:
            raise ExecutionEnvironmentError("finalization evidence is not sealed")
        return self._evidence

    def quiesce(self) -> None:
        self.quiesced = True

    def seal(self) -> None:
        phase_instance_id = f"{self.request.coding_task_id}:finalization"
        self._evidence = lifecycle_evidence_for_request(
            self.request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.FINALIZATION,
            started_monotonic=200.0,
            ended_monotonic=200.25,
        )


class CloseFailingTaskEnvironment(CodingTaskEnvironment):
    def __init__(self) -> None:
        self.open_request: OpenCodingTaskEnvironmentRequest | None = None

    def bind_open_request(self, request: OpenCodingTaskEnvironmentRequest) -> None:
        self.open_request = request

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        yield SuccessfulTransport()

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        lease = SuccessfulFinalizationLease(request)
        try:
            yield lease
        finally:
            lease.quiesce()
            lease.seal()

    def close(self) -> EnvironmentCloseResult:
        assert self.open_request is not None
        phase_instance_id = "run-close-error:task-1:environment-close"
        phase_evidence = lifecycle_evidence_for_request(
            self.open_request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            started_monotonic=300.0,
            ended_monotonic=300.25,
            termination_reason=LifecycleTerminationReason.ERROR,
            attribution=IncidentActor.INFRASTRUCTURE,
        )
        raise ExecutionEnvironmentError(
            "synthetic close failure",
            lifecycle_evidence=(phase_evidence,),
        )


class CloseFailingEnvironment(ExecutionEnvironment):
    def __init__(self) -> None:
        self.task_environment = CloseFailingTaskEnvironment()

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        self.task_environment.bind_open_request(request)
        return self.task_environment

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        return evaluation_execution(request, passed=True)


class AgentPhaseValueErrorTaskEnvironment(CodingTaskEnvironment):
    def __init__(self) -> None:
        self.open_request: OpenCodingTaskEnvironmentRequest | None = None

    def bind_open_request(self, request: OpenCodingTaskEnvironmentRequest) -> None:
        self.open_request = request

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        del request
        raise ValueError("synthetic Agent phase activation contract failure")
        yield

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        del request
        raise AssertionError("failed Agent phase activation must skip finalization")
        yield

    def close(self) -> EnvironmentCloseResult:
        assert self.open_request is not None
        phase_instance_id = "agent-phase-value-error:environment-close"
        phase_evidence = lifecycle_evidence_for_request(
            self.open_request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            started_monotonic=300.0,
            ended_monotonic=300.25,
        )
        return EnvironmentCloseResult(
            EnvironmentCloseEvidence(
                task_position=self.open_request.task_position,
                environment_closed=True,
                credential_state_destroyed=True,
                evidence_integrity=True,
                phase_evidence_id=phase_evidence.evidence_id,
                resource_disposition=EnvironmentResourceDisposition.DESTROYED,
            ),
            phase_evidence,
        )


class AgentPhaseValueErrorEnvironment(ExecutionEnvironment):
    def __init__(self) -> None:
        self.task_environment = AgentPhaseValueErrorTaskEnvironment()

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        self.task_environment.bind_open_request(request)
        return self.task_environment

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        return evaluation_execution(request, passed=True)


class UntypedCloseFailingTaskEnvironment(CloseFailingTaskEnvironment):
    def close(self) -> EnvironmentCloseResult:
        raise ExecutionEnvironmentError("synthetic untyped close failure")


class UntypedCloseFailingEnvironment(CloseFailingEnvironment):
    def __init__(self) -> None:
        self.task_environment = UntypedCloseFailingTaskEnvironment()


class PartialAgentCloseTaskEnvironment(CodingTaskEnvironment):
    def __init__(self) -> None:
        self.open_request: OpenCodingTaskEnvironmentRequest | None = None
        self.close_result: EnvironmentCloseResult | None = None

    def bind_open_request(self, request: OpenCodingTaskEnvironmentRequest) -> None:
        self.open_request = request

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        yield SuccessfulTransport()
        assert self.open_request is not None
        binding = GatewayAttemptBinding(
            coding_task_id=self.open_request.coding_task_id or "task-1",
            gateway_identity_id="gateway-1",
            attempt_id=request.attempt_id,
            grant_id=f"{request.attempt_id}:grant",
        )
        partial_record = AgentPhaseClosePartialRecord(
            task_position=self.open_request.task_position,
            policy_resolution_id=self.open_request.policy_resolution_id,
            failure_kind=AgentPhaseCloseFailureKind.OPERATION_FAILED,
            partial_evidence=AgentPhaseClosePartialEvidence(
                agent_phase=AgentPhaseClockEvidence(
                    binding=binding,
                    resolved_timeout_seconds=(request.attempt_policy.agent_phase_timeout_seconds),
                    started_monotonic=0.0,
                    deadline_monotonic=float(request.attempt_policy.agent_phase_timeout_seconds),
                    ended_monotonic=1.0,
                    deadline_reached=False,
                ),
                resolved_close_timeout_seconds=(
                    request.phase_deadline_policy.agent_phase_close_timeout_seconds
                ),
                close_started_monotonic=1.0,
                close_deadline_monotonic=(
                    1.0 + request.phase_deadline_policy.agent_phase_close_timeout_seconds
                ),
                close_ended_monotonic=2.0,
                grant_state=AttemptGrantState.REVOKING,
                operations=("grant_revoke_started",),
                failed_operation="agent_processes_stopped",
                gateway_revocation_started=GatewayRevocationStartedEvidence(
                    binding=binding,
                    model_grant_state=AttemptGrantState.REVOKING,
                    oauth_grant_state=AttemptGrantState.REVOKING,
                    model_new_requests_rejected=True,
                    oauth_new_requests_rejected=True,
                    surfaces_transitioned_atomically=True,
                    model_active_request_count_at_revoke=1,
                    oauth_active_request_count_at_revoke=0,
                    model_cancellation_initiated_request_count=1,
                    oauth_cancellation_initiated_request_count=0,
                ),
            ),
        )
        phase_instance_id = f"{request.attempt_id}:emergency-environment-close"
        phase_evidence = lifecycle_evidence_for_request(
            self.open_request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            started_monotonic=10.0,
            ended_monotonic=11.0,
        )
        self.close_result = EnvironmentCloseResult(
            EnvironmentCloseEvidence(
                task_position=self.open_request.task_position,
                environment_closed=True,
                credential_state_destroyed=True,
                evidence_integrity=True,
                phase_evidence_id=phase_evidence.evidence_id,
            ),
            phase_evidence,
        )
        raise ExecutionEnvironmentError(
            "synthetic partial Agent close failure",
            lifecycle_evidence=(phase_evidence,),
            agent_phase_close_partial_record=partial_record,
        )

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        del request
        raise AssertionError("partial Agent close must skip finalization")
        yield

    def close(self) -> EnvironmentCloseResult:
        assert self.close_result is not None
        return self.close_result


class PartialAgentCloseEnvironment(ExecutionEnvironment):
    def __init__(self) -> None:
        self.task_environment = PartialAgentCloseTaskEnvironment()

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        self.task_environment.bind_open_request(request)
        return self.task_environment

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        return evaluation_execution(request, passed=True)


class NoOpenAfterSetupDeadlineEnvironment(ExecutionEnvironment):
    def open_coding_task_environment(self, request) -> CodingTaskEnvironment:
        raise AssertionError("Agent environment must not open after setup deadline")

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        return evaluation_execution(request, passed=True)


class BlockingMemoryMechanism(NoneMemoryMechanism):
    def build_coding_task_setup(self, context):
        time.sleep(10)
        return super().build_coding_task_setup(context)


def test_reached_position_is_sealed_when_pre_setup_evaluator_fails(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(1, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 1, 3, 1, 2, 2, 2),
    )
    scenario = expansion.repository_scenarios[0]
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="synthetic evaluator failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-incident",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                FailingEvaluationEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert recorder.position_reached(1) is True
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_agent_phase_activation_value_error_is_infrastructure_invalid_and_seals_position(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(
        DiagnosticRunError,
        match="synthetic Agent phase activation contract failure",
    ):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-agent-phase-value-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                AgentPhaseValueErrorEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert recorder.position_reached(1) is True
    aborts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, RunAbort)
    ]
    assert len(aborts) == 1
    assert aborts[0].phase is RunPhase.AGENT
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_setup_deadline_is_scored_mechanism_failure_and_seals_position(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    clock = iter((0.0, 2.0, 2.0, 2.0, 2.0, 2.0)).__next__

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "run-setup-deadline",
            scenario,
            1,
            tmp_path / "work",
            policies,
            ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
            NoneMemoryMechanism(),
            NoOpenAfterSetupDeadlineEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
            monotonic_clock=clock,
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, MechanismFailed)
    assert result.raw_coding_task_result.outcome.phase is MechanismFailurePhase.SETUP
    setup_records = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AppliedMemorySetupRecord)
    ]
    assert len(setup_records) == 1
    assert setup_records[0].setup_status is MemorySetupStatus.PARTIAL_TIMEOUT
    setup_lifecycle = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, LifecyclePhaseEvidence)
        and envelope.payload.policy_field is DeadlinePolicyField.MEMORY_SETUP
    ]
    assert len(setup_lifecycle) == 1
    assert setup_lifecycle[0].termination_reason is LifecycleTerminationReason.DEADLINE
    assert setup_lifecycle[0].attribution is IncidentActor.MECHANISM
    assert not any(
        isinstance(envelope.payload, AgentPhaseResult) for envelope in recorder.envelopes
    )
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-2].payload is BenchmarkRunDisposition.SCORED


def test_setup_journal_control_plane_failure_is_infrastructure_invalid_and_rolls_back(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    run_evidence_path = tmp_path / "work/coding-tasks/position-1/run-evidence"
    run_evidence_path.parent.mkdir(parents=True)
    run_evidence_path.write_text("blocks journal directory creation", encoding="utf-8")

    with pytest.raises(DiagnosticRunError):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-setup-journal-control-failure",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                NoOpenAfterSetupDeadlineEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    setup = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AppliedMemorySetupRecord)
    )
    cleanup = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryCleanupRecord)
    )
    assert setup.setup_status is MemorySetupStatus.PARTIAL_FAILED
    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert not any(
        isinstance(envelope.payload, CodingTaskResult) for envelope in recorder.envelopes
    )
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_setup_context_exit_failure_retains_setup_for_bounded_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    @contextmanager
    def fail_when_setup_context_exits(**kwargs):
        if kwargs["phase_label"] == "memory setup":
            yield
            raise HostDeadlineControlError("synthetic setup context exit failure")
        with interrupt_at_host_deadline(**kwargs):
            yield

    monkeypatch.setattr(
        "agent_memory_lab.experiment_orchestrator.execute_diagnostic_run."
        "interrupt_at_host_deadline",
        fail_when_setup_context_exits,
    )

    with pytest.raises(DiagnosticRunError, match="setup context exit failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-setup-context-exit-failure",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                NoOpenAfterSetupDeadlineEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    setups = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AppliedMemorySetupRecord)
    ]
    cleanups = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryCleanupRecord)
    ]
    assert len(setups) == 1
    assert setups[0].setup_status is MemorySetupStatus.COMPLETE
    assert len(cleanups) == 1
    assert cleanups[0].status is MemoryCleanupStatus.CLEANED
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)


def test_setup_terminal_journal_failure_abandons_reserved_completion_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    original_seal = AppliedMemorySetupJournal.seal
    complete_seal_attempted = False

    def fail_complete_seal_once(self, status, *, phase_evidence_id):
        nonlocal complete_seal_attempted
        if status is MemorySetupStatus.COMPLETE and not complete_seal_attempted:
            complete_seal_attempted = True
            raise OSError("synthetic terminal journal seal failure")
        return original_seal(
            self,
            status,
            phase_evidence_id=phase_evidence_id,
        )

    monkeypatch.setattr(AppliedMemorySetupJournal, "seal", fail_complete_seal_once)

    with pytest.raises(DiagnosticRunError, match="terminal journal seal failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-terminal-journal-seal-failure",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                NoOpenAfterSetupDeadlineEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    setup = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AppliedMemorySetupRecord)
    )
    setup_lifecycle = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, LifecyclePhaseEvidence)
        and envelope.payload.policy_field is DeadlinePolicyField.MEMORY_SETUP
    )
    assert complete_seal_attempted is True
    assert setup.setup_status is MemorySetupStatus.PARTIAL_FAILED
    assert setup_lifecycle.termination_reason is LifecycleTerminationReason.ERROR
    assert setup_lifecycle.attribution is IncidentActor.INFRASTRUCTURE
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)


def test_blocked_setup_is_interrupted_at_its_real_deadline(tmp_path: Path) -> None:
    scenario, policies = diagnostic_inputs()
    policies = replace(
        policies,
        phase_deadline_policy=replace(
            policies.phase_deadline_policy,
            memory_setup_timeout_seconds=1,
        ),
    )
    recorder = RunRecorder(tmp_path / "records")

    started = time.monotonic()
    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "run-blocked-setup",
            scenario,
            1,
            tmp_path / "work",
            policies,
            ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
            BlockingMemoryMechanism(),
            NoOpenAfterSetupDeadlineEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )
    elapsed = time.monotonic() - started

    assert elapsed < 3
    assert isinstance(result.raw_coding_task_result.outcome, MechanismFailed)
    assert result.raw_coding_task_result.outcome.phase is MechanismFailurePhase.SETUP
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)


def test_setup_failure_keeps_scored_outcome_and_records_secondary_cleanup_timeout(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    clock = iter((0.0, 2.0, 2.0, 10.0, 12.0, 12.0)).__next__

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "run-setup-and-cleanup-deadline",
            scenario,
            1,
            tmp_path / "work",
            policies,
            ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
            NoneMemoryMechanism(),
            NoOpenAfterSetupDeadlineEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
            monotonic_clock=clock,
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, MechanismFailed)
    incidents = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    ]
    assert len(incidents) == 1
    assert incidents[0].kind is IncidentKind.INFRASTRUCTURE
    assert incidents[0].reason == "memory cleanup deadline expired"
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)


def test_cleanup_deadline_is_typed_infrastructure_failure_and_seals_position(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    clock = iter((0.0, 0.0, 0.0, 10.0, 12.0, 12.0)).__next__

    with pytest.raises(DiagnosticRunError, match="memory cleanup deadline expired"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-close-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                CloseFailingEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
                monotonic_clock=clock,
            )
        )

    cleanup_records = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryCleanupRecord)
    ]
    assert len(cleanup_records) == 1
    assert cleanup_records[0].status is MemoryCleanupStatus.CLEANUP_FAILED
    cleanup_lifecycle = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, LifecyclePhaseEvidence)
        and envelope.payload.policy_field is DeadlinePolicyField.MEMORY_CLEANUP
    ]
    assert len(cleanup_lifecycle) == 1
    assert cleanup_lifecycle[0].termination_reason is LifecycleTerminationReason.DEADLINE
    assert cleanup_lifecycle[0].attribution is IncidentActor.INFRASTRUCTURE
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


@pytest.mark.parametrize(
    "rejected_phase",
    [EvaluationPhase.PRE_SETUP, EvaluationPhase.TASK_ENTRY],
)
def test_recorder_rejected_pre_agent_evaluation_is_bounded_and_sealed(
    tmp_path: Path,
    rejected_phase: EvaluationPhase,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="invalid .* evaluation evidence"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-recorder-rejection",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                RecorderRejectedEvaluationEnvironment(rejected_phase),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


@pytest.mark.parametrize(
    "environment",
    [DuplicatePhaseIdentityEvaluationEnvironment(), ConflictingErrorEvidenceEnvironment()],
    ids=["duplicate-phase-identity", "conflicting-error-evidence"],
)
def test_duplicate_or_conflicting_evaluation_evidence_is_bounded_and_sealed(
    tmp_path: Path,
    environment: ExecutionEnvironment,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-conflicting-evidence",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


@pytest.mark.parametrize(
    ("error", "expected_disposition"),
    [
        (
            ExecutionEnvironmentError("synthetic evaluator control failure"),
            BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        ),
        (
            GuardAssetDivergence("synthetic pristine guard mismatch"),
            BenchmarkRunDisposition.BENCHMARK_INVALID,
        ),
    ],
)
def test_direct_evaluator_errors_still_seal_reached_position(
    tmp_path: Path,
    error: Exception,
    expected_disposition: BenchmarkRunDisposition,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-direct-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                RaisingEvaluationEnvironment(error),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is expected_disposition


@pytest.mark.parametrize(
    ("failure_mode", "expected_disposition", "expected_flags", "expected_termination"),
    [
        (
            "not-created",
            EnvironmentResourceDisposition.NOT_CREATED,
            (False, True, True),
            None,
        ),
        (
            "destroyed",
            EnvironmentResourceDisposition.DESTROYED,
            (True, True, True),
            LifecycleTerminationReason.COMPLETED,
        ),
        (
            "destruction-unproven",
            EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
            (False, False, False),
            LifecycleTerminationReason.ERROR,
        ),
        (
            "ordinary",
            EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
            (False, False, False),
            LifecycleTerminationReason.ERROR,
        ),
        (
            "ordinary-deadline",
            EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
            (False, False, False),
            LifecycleTerminationReason.DEADLINE,
        ),
    ],
)
def test_environment_open_failure_records_one_typed_close_verdict_and_seals(
    tmp_path: Path,
    failure_mode: str,
    expected_disposition: EnvironmentResourceDisposition,
    expected_flags: tuple[bool, bool, bool],
    expected_termination: LifecycleTerminationReason | None,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    clock = (
        iter((0.0, 0.0, 0.0, 10.0, 10.0, 10.0, 20.0, 23.0)).__next__
        if failure_mode == "ordinary-deadline"
        else lambda: 0.0
    )

    with pytest.raises(DiagnosticRunError, match="open failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-open-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                OpenFailingEnvironment(failure_mode),
                SanitizedFailureFeedbackProjector(),
                recorder,
                monotonic_clock=clock,
            )
        )

    close_records = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, EnvironmentCloseEvidence)
    ]
    assert len(close_records) == 1
    close_record = close_records[0]
    assert close_record.resource_disposition is expected_disposition
    assert (
        close_record.environment_closed,
        close_record.credential_state_destroyed,
        close_record.evidence_integrity,
    ) == expected_flags
    close_lifecycle = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, LifecyclePhaseEvidence)
        and envelope.payload.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
    ]
    if expected_termination is None:
        assert close_record.phase_evidence_id is None
        assert close_lifecycle == []
    else:
        assert len(close_lifecycle) == 1
        assert close_record.phase_evidence_id == close_lifecycle[0].evidence_id
        assert close_lifecycle[0].termination_reason is expected_termination
        expected_actor = (
            None
            if expected_termination is LifecycleTerminationReason.COMPLETED
            else IncidentActor.INFRASTRUCTURE
        )
        assert close_lifecycle[0].attribution is expected_actor
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_partial_agent_close_is_recorded_before_incident_and_excluded_from_metrics(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="partial Agent close"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-close-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                PartialAgentCloseEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    partial_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, AgentPhaseClosePartialRecord)
    )
    close_lifecycle_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, LifecyclePhaseEvidence)
        and payload.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
    )
    incident_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, BenchmarkRunIncident) and payload.kind is IncidentKind.INFRASTRUCTURE
    )
    assert partial_index < close_lifecycle_index < incident_index
    partial = payloads[partial_index]
    assert isinstance(partial, AgentPhaseClosePartialRecord)
    assert partial.completed_safe_prefix == ("grant_revoke_started",)
    assert partial.grant_state is AttemptGrantState.REVOKING
    assert partial.evidence_segment_sealed is False
    assert partial.grant_revoked is False
    assert not any(isinstance(payload, AttemptRecord) for payload in payloads)
    assert any(isinstance(payload, RunAbort) for payload in payloads)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_normal_environment_close_failure_uses_incident_rule(tmp_path: Path) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="synthetic close failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-close-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                CloseFailingEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_untyped_environment_close_failure_is_fail_closed_and_seals(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(DiagnosticRunError, match="synthetic untyped close failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "run-close-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                UntypedCloseFailingEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    close_records = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, EnvironmentCloseEvidence)
    ]
    assert len(close_records) == 1
    assert (
        close_records[0].resource_disposition is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    )
    assert close_records[0].evidence_integrity is False
    close_lifecycle = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, LifecyclePhaseEvidence)
        and envelope.payload.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
    ]
    assert len(close_lifecycle) == 1
    assert close_lifecycle[0].termination_reason is LifecycleTerminationReason.ERROR
    assert close_lifecycle[0].attribution is IncidentActor.INFRASTRUCTURE
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_workspace_materialization_failure_aborts_before_position_reached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    def fail_materialization(*args, **kwargs):
        del args, kwargs
        raise CodingTaskMaterializationError("synthetic reset schema failure")

    monkeypatch.setattr(WorkspaceManager, "materialize_coding_task", fail_materialization)

    with pytest.raises(DiagnosticRunError, match="synthetic reset schema failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "workspace-prepare-failure",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                FailingEvaluationEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert recorder.reached_positions == ()
    assert not any(isinstance(envelope.payload, PositionReached) for envelope in recorder.envelopes)
    incident, abort, disposition = [envelope.payload for envelope in recorder.envelopes[-3:]]
    assert isinstance(incident, BenchmarkRunIncident)
    assert incident.kind is IncidentKind.BENCHMARK
    assert isinstance(abort, RunAbort)
    assert abort.phase is RunPhase.WORKSPACE_PREPARE
    assert abort.target_task_position == 1
    assert abort.reached_task_position is None
    assert disposition is BenchmarkRunDisposition.BENCHMARK_INVALID


def test_workspace_materialization_io_failure_is_infrastructure_not_benchmark_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")

    def fail_materialization(*args, **kwargs):
        del args, kwargs
        raise OSError("synthetic candidate seed copy failure")

    monkeypatch.setattr(WorkspaceManager, "materialize_coding_task", fail_materialization)

    with pytest.raises(DiagnosticRunError, match="candidate seed copy failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "workspace-prepare-io-failure",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                FailingEvaluationEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    incident, abort, disposition = [envelope.payload for envelope in recorder.envelopes[-3:]]
    assert isinstance(incident, BenchmarkRunIncident)
    assert incident.kind is IncidentKind.INFRASTRUCTURE
    assert isinstance(abort, RunAbort)
    assert abort.phase is RunPhase.WORKSPACE_PREPARE
    assert abort.reached_task_position is None
    assert disposition is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_missing_git_bootstrap_is_infrastructure_before_position_reached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    monkeypatch.setattr(workspace_manager_module.shutil, "which", lambda *args, **kwargs: None)

    with pytest.raises(DiagnosticRunError, match="Git is required"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "workspace-git-bootstrap-missing",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                FailingEvaluationEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert recorder.reached_positions == ()
    assert not any(isinstance(envelope.payload, PositionReached) for envelope in recorder.envelopes)
    incident, abort, disposition = [envelope.payload for envelope in recorder.envelopes[-3:]]
    assert isinstance(incident, BenchmarkRunIncident)
    assert incident.kind is IncidentKind.INFRASTRUCTURE
    assert isinstance(abort, RunAbort)
    assert abort.phase is RunPhase.WORKSPACE_PREPARE
    assert abort.target_task_position == 1
    assert abort.reached_task_position is None
    assert disposition is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_workspace_destination_collision_is_infrastructure_not_benchmark_invalid(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs()
    recorder = RunRecorder(tmp_path / "records")
    destination = tmp_path / "work/coding-tasks/position-1/materialized-task"
    destination.mkdir(parents=True)

    with pytest.raises(DiagnosticRunError, match="destination already exists"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "workspace-destination-collision",
                scenario,
                1,
                tmp_path / "work",
                policies,
                ReferenceSolutionAgent(scenario.bundle_root / "private/reference_solutions"),
                NoneMemoryMechanism(),
                FailingEvaluationEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    incident, abort, disposition = [envelope.payload for envelope in recorder.envelopes[-3:]]
    assert isinstance(incident, BenchmarkRunIncident)
    assert incident.kind is IncidentKind.INFRASTRUCTURE
    assert isinstance(abort, RunAbort)
    assert abort.phase is RunPhase.WORKSPACE_PREPARE
    assert abort.reached_task_position is None
    assert disposition is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def diagnostic_inputs():
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(1, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 1, 3, 1, 2, 2, 2),
    )
    return expansion.repository_scenarios[0], policies
