"""Credential-free execution doubles for formal composition contract tests."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    ExecutionEnvironment,
)
from agent_memory_lab.interfaces.transport import AgentPhaseLease, FinalizationPhaseLease
from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState,
    TestObservation,
    TestOutcome,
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
from agent_memory_lab.models.run_records import EnvironmentCloseEvidence


def _lifecycle_evidence(
    request: (
        EvaluationPhaseRequest | OpenCodingTaskEnvironmentRequest | OpenFinalizationPhaseRequest
    ),
    *,
    evidence_id: str,
    phase_instance_id: str,
    policy_field: DeadlinePolicyField,
    started: float,
    ended: float,
    parent_phase_instance_id: str | None = None,
    parent_deadline_monotonic: float | None = None,
) -> LifecyclePhaseEvidence:
    timeout = policy_field.resolve(request.policies)
    deadline = started + timeout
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
        started_monotonic=started,
        deadline_monotonic=deadline,
        ended_monotonic=ended,
        actual_duration_seconds=ended - started,
        termination_reason=LifecycleTerminationReason.COMPLETED,
        attribution=None,
        parent_phase_instance_id=parent_phase_instance_id,
        parent_deadline_monotonic=parent_deadline_monotonic,
    )


class CredentialFreeTraceEnvironment(ExecutionEnvironment):
    """Apply reference overlays and return deterministic all-pass guard evidence."""

    def __init__(self) -> None:
        self.open_requests: list[OpenCodingTaskEnvironmentRequest] = []

    def open_coding_task_environment(
        self,
        request: OpenCodingTaskEnvironmentRequest,
    ) -> CodingTaskEnvironment:
        self.open_requests.append(request)
        return _TraceCodingTaskEnvironment(request)

    def run_evaluation_phase(
        self,
        request: EvaluationPhaseRequest,
    ) -> EvaluationPhaseExecution:
        if request.phase is EvaluationPhase.ATTEMPT:
            assert "answer = 42" in (request.candidate_snapshot / "product.py").read_text(
                encoding="utf-8"
            )
        invocations = request.invocation_plan.invocations_for(request.phase)
        observations = tuple(
            TestObservation(
                invocation.invocation_id,
                invocation.guard_id,
                invocation.visibility,
                TestOutcome.PASS,
                TestExecutionState.COMPLETED,
                EvaluationAttribution.CANDIDATE,
            )
            for invocation in invocations
        )
        phase_instance_id = f"{request.snapshot_id}:evaluation"
        phase_evidence = _lifecycle_evidence(
            request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.EVALUATION_PHASE,
            started=100.0,
            ended=101.0,
        )
        invocation_evidence = tuple(
            _lifecycle_evidence(
                request,
                evidence_id=f"{request.snapshot_id}:invocation-{index}:evidence",
                phase_instance_id=f"{request.snapshot_id}:invocation-{index}",
                policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
                started=100.0 + index / 10,
                ended=100.0 + index / 10 + 0.01,
                parent_phase_instance_id=phase_instance_id,
                parent_deadline_monotonic=phase_evidence.deadline_monotonic,
            )
            for index, _ in enumerate(invocations, start=1)
        )
        result = EvaluationExecutionResult(
            private_result=PrivateEvaluationResult(
                snapshot=EvaluationSnapshot(
                    request.snapshot_id,
                    request.phase,
                    request.task_position,
                    request.attempt_number,
                    observations,
                ),
                correctness=TaskCorrectnessVerdict.PASS,
                details=tuple(
                    PrivateTestDetail(observation.invocation_id, "", "")
                    for observation in observations
                ),
            ),
            guard_assets_verified=True,
            evaluator_containers_removed=True,
            phase_evidence_id=phase_evidence.evidence_id,
            invocation_evidence_ids=tuple(evidence.evidence_id for evidence in invocation_evidence),
        )
        return EvaluationPhaseExecution(result, phase_evidence, invocation_evidence)


class _TraceCodingTaskEnvironment(CodingTaskEnvironment):
    def __init__(self, request: OpenCodingTaskEnvironmentRequest) -> None:
        self._request = request
        self._close_result: EnvironmentCloseResult | None = None

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        lease = _TraceAgentLease(request, self._request.candidate_source)
        try:
            yield lease
        finally:
            lease.seal()

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        lease = _TraceFinalizationLease(request)
        try:
            yield lease
        finally:
            lease.quiesce()
            lease.seal()

    def close(self) -> EnvironmentCloseResult:
        if self._close_result is None:
            phase_instance_id = f"task-{self._request.task_position}:environment-close"
            evidence = _lifecycle_evidence(
                self._request,
                evidence_id=f"{phase_instance_id}:evidence",
                phase_instance_id=phase_instance_id,
                policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
                started=300.0,
                ended=300.1,
            )
            self._close_result = EnvironmentCloseResult(
                EnvironmentCloseEvidence(
                    task_position=self._request.task_position,
                    environment_closed=True,
                    credential_state_destroyed=True,
                    evidence_integrity=True,
                    phase_evidence_id=evidence.evidence_id,
                ),
                evidence,
            )
        return self._close_result


class _TraceAgentLease(AgentPhaseLease):
    def __init__(self, request: OpenAgentPhaseRequest, candidate_source: Path) -> None:
        self._request = request
        self._candidate_source = candidate_source
        self._evidence: AgentPhaseEvidence | None = None

    @property
    def evidence(self) -> AgentPhaseEvidence:
        assert self._evidence is not None
        return self._evidence

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        relative_path, content, append = ReferenceSolutionAgent.decode_solution_operation(
            dict(request.environment)
        )
        destination = self._candidate_source / Path(*relative_path.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("a" if append else "w", encoding="utf-8") as handle:
            handle.write(content)
        return AgentProcessResult(0, "", "")

    def seal(self) -> None:
        timeout = self._request.attempt_policy.agent_phase_timeout_seconds
        close_timeout = self._request.phase_deadline_policy.agent_phase_close_timeout_seconds
        self._evidence = AgentPhaseEvidence(
            attempt_id=self._request.attempt_id,
            grant_id=f"{self._request.attempt_id}:grant",
            evidence_segment_id=f"{self._request.attempt_id}:evidence",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=True,
            active_request_count_at_seal=0,
            exit_reason=AgentPhaseExitReason.NORMAL,
            resolved_agent_phase_timeout_seconds=timeout,
            resolved_agent_phase_close_timeout_seconds=close_timeout,
            agent_started_monotonic=10.0,
            agent_deadline_monotonic=10.0 + timeout,
            agent_ended_monotonic=11.0,
            close_started_monotonic=11.0,
            close_deadline_monotonic=11.0 + close_timeout,
            close_ended_monotonic=12.0,
        )


class _TraceFinalizationLease(FinalizationPhaseLease):
    def __init__(self, request: OpenFinalizationPhaseRequest) -> None:
        self._request = request
        self._evidence: LifecyclePhaseEvidence | None = None

    @property
    def evidence(self) -> LifecyclePhaseEvidence:
        assert self._evidence is not None
        return self._evidence

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        del request
        return AgentProcessResult(0, "", "")

    def quiesce(self) -> None:
        return None

    def seal(self) -> None:
        phase_instance_id = f"{self._request.coding_task_id}:finalization"
        self._evidence = _lifecycle_evidence(
            self._request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.FINALIZATION,
            started=200.0,
            ended=200.1,
        )
