from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunError,
    DiagnosticRunRequest,
    execute_diagnostic_run,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import SanitizedFailureFeedbackProjector
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentTransportError,
    CodingAgent,
    CodingAgentError,
    CodingTaskSession,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
    CodingTaskEnvironment,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
    FinalizationDeadlineExceeded,
)
from agent_memory_lab.interfaces.feedback_projector import (
    FeedbackProjectionError,
    FeedbackProjector,
)
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.interfaces.transport import (
    AgentPhaseLease,
    AgentProcessTransport,
    FinalizationPhaseLease,
)
from agent_memory_lab.models.agent import (
    AgentPhaseErrorKind,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    AgentProcessResult,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    GuardAssetDivergence,
    GuardAssetDivergenceOrigin,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.evaluation import TestExecutionState as ObservationExecutionState
from agent_memory_lab.models.evaluation import TestObservation as Observation
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.feedback import FeedbackPolicy, PublicFeedback
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.memory import MemoryAuditPolicy, MemorySetupContext, MemorySetupPlan
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    Exhausted,
    FailedAt,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    ProtocolFailed,
    RunAbort,
    TerminalCodingTaskFailureEvent,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    EnvironmentCloseEvidence,
    PartialAttemptRecord,
    PolicyResolutionRecord,
    PositionSealed,
)
from agent_memory_lab.run_records.recorder import RunRecorder


class RecordingSession(CodingTaskSession):
    def __init__(self) -> None:
        self._agent_session_id = "continuing-session"
        self.requests: list[AgentPhaseRequest] = []
        self.finalize_count = 0

    @property
    def agent_session_id(self) -> str:
        return self._agent_session_id

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        del transport
        self.requests.append(request)
        return AgentPhaseResult(
            self.agent_session_id,
            request.attempt_id,
            AgentPhaseTerminationReason.COMPLETED,
        )

    def finalize(
        self, request: FinalizeCodingTaskSessionRequest, transport: AgentProcessTransport
    ) -> CodingTaskSessionSummary:
        del transport
        self.finalize_count += 1
        return CodingTaskSessionSummary(
            self.agent_session_id,
            request.coding_task_id,
            finalized=True,
            model_usage=0,
        )


class RecordingAgent(CodingAgent):
    def __init__(self) -> None:
        self.start_count = 0
        self.session = RecordingSession()

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        del request
        self.start_count += 1
        return self.session


class EmptyTransport(AgentProcessTransport):
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        del request
        return AgentProcessResult(0, "", "")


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
    outcome = ObservationOutcome.PASS if passed else ObservationOutcome.FAIL
    observations = tuple(
        Observation(
            invocation.invocation_id,
            invocation.guard_id,
            invocation.visibility,
            outcome,
            ObservationExecutionState.COMPLETED,
            EvaluationAttribution.CANDIDATE,
        )
        for invocation in invocations
    )
    phase_instance_id = f"{request.snapshot_id}:evaluation-phase"
    phase_evidence_id = f"{phase_instance_id}:evidence"
    phase_started = 100.0
    phase_ended = phase_started + (len(invocations) + 2) / 10
    phase_evidence = lifecycle_evidence_for_request(
        request,
        evidence_id=phase_evidence_id,
        phase_instance_id=phase_instance_id,
        policy_field=DeadlinePolicyField.EVALUATION_PHASE,
        started_monotonic=phase_started,
        ended_monotonic=phase_ended,
    )
    invocation_evidence = tuple(
        lifecycle_evidence_for_request(
            request,
            evidence_id=f"{request.snapshot_id}:invocation-{index}:evidence",
            phase_instance_id=f"{request.snapshot_id}:invocation-{index}",
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            started_monotonic=phase_started + index / 10,
            ended_monotonic=phase_started + index / 10 + 0.05,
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


class FakeFinalizationLease(FinalizationPhaseLease):
    def __init__(self, request: OpenFinalizationPhaseRequest, ordinal: int) -> None:
        self.request = request
        self.ordinal = ordinal
        self._evidence: LifecyclePhaseEvidence | None = None

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        del request
        return AgentProcessResult(0, "", "")

    @property
    def evidence(self) -> LifecyclePhaseEvidence:
        if self._evidence is None:
            raise ExecutionEnvironmentError("finalization evidence is not sealed")
        return self._evidence

    def seal(
        self,
        termination_reason: LifecycleTerminationReason,
        attribution: IncidentActor | None,
    ) -> None:
        started = 200.0 + self.ordinal
        self._evidence = lifecycle_evidence_for_request(
            self.request,
            evidence_id=(f"{self.request.coding_task_id}:finalization-{self.ordinal}:evidence"),
            phase_instance_id=(f"{self.request.coding_task_id}:finalization-{self.ordinal}"),
            policy_field=DeadlinePolicyField.FINALIZATION,
            started_monotonic=started,
            ended_monotonic=started + 0.25,
            termination_reason=termination_reason,
            attribution=attribution,
        )


class FakeLease(AgentPhaseLease):
    def __init__(self, request: OpenAgentPhaseRequest, ordinal: int) -> None:
        self.attempt_id = request.attempt_id
        self.ordinal = ordinal
        self.agent_timeout_seconds = request.attempt_policy.agent_phase_timeout_seconds
        self.close_timeout_seconds = request.phase_deadline_policy.agent_phase_close_timeout_seconds
        self._evidence: AgentPhaseEvidence | None = None

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        del request
        return AgentProcessResult(0, "", "")

    @property
    def evidence(self) -> AgentPhaseEvidence:
        assert self._evidence is not None
        return self._evidence

    def seal(self, exit_reason: AgentPhaseExitReason = AgentPhaseExitReason.NORMAL) -> None:
        start = float(self.ordinal * 10)
        agent_ended = (
            start + self.agent_timeout_seconds
            if exit_reason is AgentPhaseExitReason.DEADLINE
            else start + 1
        )
        self._evidence = AgentPhaseEvidence(
            attempt_id=self.attempt_id,
            grant_id=f"grant-{self.ordinal}",
            evidence_segment_id=f"segment-{self.ordinal}",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=True,
            active_request_count_at_seal=0,
            exit_reason=exit_reason,
            resolved_agent_phase_timeout_seconds=self.agent_timeout_seconds,
            resolved_agent_phase_close_timeout_seconds=self.close_timeout_seconds,
            agent_started_monotonic=start,
            agent_deadline_monotonic=start + self.agent_timeout_seconds,
            agent_ended_monotonic=agent_ended,
            close_started_monotonic=agent_ended,
            close_deadline_monotonic=agent_ended + self.close_timeout_seconds,
            close_ended_monotonic=agent_ended + 1,
        )


class FakeCodingTaskEnvironment(CodingTaskEnvironment):
    def __init__(self) -> None:
        self.leases: list[FakeLease] = []
        self.finalization_count = 0
        self.closed = False
        self.open_request: OpenCodingTaskEnvironmentRequest | None = None
        self._close_result: EnvironmentCloseResult | None = None

    def bind_open_request(self, request: OpenCodingTaskEnvironmentRequest) -> None:
        self.open_request = request

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        lease = FakeLease(request, len(self.leases) + 1)
        self.leases.append(lease)
        exit_reason = AgentPhaseExitReason.NORMAL
        try:
            yield lease
        except AgentPhaseDeadlineExceeded:
            exit_reason = AgentPhaseExitReason.DEADLINE
            raise
        except BaseException:
            exit_reason = AgentPhaseExitReason.EXCEPTION
            raise
        finally:
            lease.seal(exit_reason)

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        self.finalization_count += 1
        assert self.open_request is not None
        assert request.task_position == self.open_request.task_position
        assert request.policy_resolution_id == self.open_request.policy_resolution_id
        assert request.policies == self.open_request.policies
        lease = FakeFinalizationLease(request, self.finalization_count)
        try:
            yield lease
        except BaseException:
            lease.seal(LifecycleTerminationReason.ERROR, IncidentActor.INFRASTRUCTURE)
            raise
        else:
            lease.seal(LifecycleTerminationReason.COMPLETED, None)

    def close(self) -> EnvironmentCloseResult:
        self.closed = True
        if self._close_result is not None:
            return self._close_result
        assert self.open_request is not None
        phase_instance_id = f"task-{self.open_request.task_position}:environment-close"
        phase_evidence = lifecycle_evidence_for_request(
            self.open_request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            started_monotonic=300.0,
            ended_monotonic=300.25,
        )
        self._close_result = EnvironmentCloseResult(
            EnvironmentCloseEvidence(
                task_position=self.open_request.task_position,
                environment_closed=True,
                credential_state_destroyed=True,
                evidence_integrity=True,
                phase_evidence_id=phase_evidence.evidence_id,
            ),
            phase_evidence,
        )
        return self._close_result


class SequencedEvaluationEnvironment(ExecutionEnvironment):
    def __init__(self, passing_attempt: int = 2) -> None:
        self.task_environment = FakeCodingTaskEnvironment()
        self.open_count = 0
        self.passing_attempt = passing_attempt

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        self.open_count += 1
        self.task_environment.bind_open_request(request)
        return self.task_environment

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        passed = (
            request.phase is not EvaluationPhase.ATTEMPT
            or request.attempt_number == self.passing_attempt
        )
        return evaluation_execution(request, passed=passed)


class CountingMemoryMechanism(MemoryMechanism):
    mechanism_id = "counting-none"

    def __init__(self) -> None:
        self.contexts: list[MemorySetupContext] = []

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        self.contexts.append(context)
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.NO_EXTERNAL_STATE,
        )


def test_failed_attempt_publishes_feedback_and_continues_the_same_session(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(2, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 8, 2, 2, 2, 2),
    )
    agent = RecordingAgent()
    mechanism = CountingMemoryMechanism()
    environment = SequencedEvaluationEnvironment()
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="continuation-run",
            scenario=expansion.repository_scenarios[0],
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent,
            memory_mechanism=mechanism,
            execution_environment=environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert result.raw_coding_task_result.first_green_attempt == 2
    assert len(mechanism.contexts) == 1
    assert agent.start_count == 1
    assert agent.session.finalize_count == 1
    assert environment.open_count == 1
    assert environment.task_environment.finalization_count == 1
    assert len(agent.session.requests) == 2
    assert agent.session.requests[0].public_feedback is None
    second_feedback = agent.session.requests[1].public_feedback
    assert isinstance(second_feedback, PublicFeedback)
    assert second_feedback.source_attempt_id == "continuation-run:task-1:attempt-1"
    assert second_feedback.task_passed is False

    attempts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    ]
    policy_records = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PolicyResolutionRecord)
    ]
    assert len(policy_records) == 1
    assert policy_records[0].policies is policies
    assert {attempt.policy_resolution_id for attempt in attempts} == {
        policy_records[0].policy_resolution_id
    }
    assert [attempt.attempt_number for attempt in attempts] == [1, 2]
    assert [attempt.agent_result.agent_session_id for attempt in attempts] == [
        "continuing-session",
        "continuing-session",
    ]
    assert attempts[0].published_feedback == second_feedback
    assert attempts[1].input_feedback_source_attempt_id == attempts[0].attempt_id
    assert attempts[0].phase_evidence.grant_id != attempts[1].phase_evidence.grant_id
    assert all(
        attempt.phase_evidence.grant_state is AttemptGrantState.REVOKED
        and attempt.phase_evidence.evidence_segment_sealed
        for attempt in attempts
    )
    assert [attempt.evaluation.snapshot.attempt_number for attempt in attempts] == [1, 2]
    assert all(
        {observation.visibility for observation in attempt.evaluation.snapshot.observations}
        == {GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}
        for attempt in attempts
    )


class FaultingSession(RecordingSession):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        del transport
        self.requests.append(request)
        raise self.error


class FaultingAgent(CodingAgent):
    def __init__(self, error: Exception) -> None:
        self.session = FaultingSession(error)

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        del request
        return self.session


def test_start_session_failure_closes_and_seals_the_reached_position(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(expansion.suite)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment()

    with pytest.raises(DiagnosticRunError, match="missing private reference solution"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="start-session-failure",
                scenario=expansion.repository_scenarios[0],
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=ReferenceSolutionAgent(tmp_path / "missing-solutions"),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=environment,
                feedback_projector=SanitizedFailureFeedbackProjector(),
                recorder=recorder,
            )
        )

    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


@pytest.mark.parametrize(
    ("error", "expected_termination", "expected_kind"),
    [
        (
            AgentOutputParserError("synthetic parser error"),
            AgentPhaseTerminationReason.ERROR,
            AgentPhaseErrorKind.PARSER,
        ),
        (
            AgentTransportError("synthetic agent-body transport exception"),
            AgentPhaseTerminationReason.ERROR,
            AgentPhaseErrorKind.TRANSPORT,
        ),
        (
            AgentPhaseDeadlineExceeded("synthetic Agent deadline"),
            AgentPhaseTerminationReason.TIMEOUT,
            None,
        ),
        (
            CodingAgentError("synthetic typed Agent failure"),
            AgentPhaseTerminationReason.ERROR,
            AgentPhaseErrorKind.UNKNOWN,
        ),
    ],
)
def test_agent_body_exception_with_a_sealed_barrier_still_evaluates(
    tmp_path: Path,
    error: Exception,
    expected_termination: AgentPhaseTerminationReason,
    expected_kind: AgentPhaseErrorKind | None,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(1, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment(passing_attempt=1)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="agent-body-error",
            scenario=expansion.repository_scenarios[0],
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=FaultingAgent(error),
            memory_mechanism=CountingMemoryMechanism(),
            execution_environment=environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    attempt = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    )
    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert attempt.agent_result.termination_reason is expected_termination
    assert attempt.agent_result.error_kind is expected_kind
    assert attempt.phase_evidence.grant_state is AttemptGrantState.REVOKED
    assert attempt.evaluation.passed is True
    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)


def test_execution_environment_error_is_not_reclassified_as_agent_transport(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment(passing_attempt=1)

    with pytest.raises(DiagnosticRunError, match="synthetic control-plane failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "control-plane-error",
                scenario,
                1,
                tmp_path / "work",
                policies,
                FaultingAgent(ExecutionEnvironmentError("synthetic control-plane failure")),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


class InvalidAgentResultSession(RecordingSession):
    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        del transport
        return AgentPhaseResult(
            "different-session",
            request.attempt_id,
            AgentPhaseTerminationReason.COMPLETED,
        )


class InvalidAgentResultAgent(CodingAgent):
    def __init__(self) -> None:
        self.session = InvalidAgentResultSession()

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        del request
        return self.session


class InvalidPhaseEvidenceTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        lease = FakeLease(
            replace(request, attempt_id=f"{request.attempt_id}:wrong"),
            len(self.leases) + 1,
        )
        self.leases.append(lease)
        try:
            yield lease
        finally:
            lease.seal()


class InvalidPhaseEvidenceEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = InvalidPhaseEvidenceTaskEnvironment()


class InvalidEvaluationIdentityEnvironment(SequencedEvaluationEnvironment):
    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        execution = super().run_evaluation_phase(request)
        if request.phase is EvaluationPhase.ATTEMPT:
            invalid_snapshot = replace(execution.result.snapshot, task_position=2)
            invalid_result = replace(
                execution.result,
                private_result=replace(
                    execution.result.private_result,
                    snapshot=invalid_snapshot,
                ),
            )
            return replace(
                execution,
                result=invalid_result,
            )
        return execution


class MissingEvaluationObservationsEnvironment(SequencedEvaluationEnvironment):
    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        execution = super().run_evaluation_phase(request)
        if request.phase is EvaluationPhase.ATTEMPT:
            invalid_snapshot = replace(execution.result.snapshot, observations=())
            invalid_result = replace(
                execution.result,
                private_result=replace(
                    execution.result.private_result,
                    snapshot=invalid_snapshot,
                    details=(),
                ),
                invocation_evidence_ids=(),
            )
            return replace(
                execution,
                result=invalid_result,
                invocation_evidence=(),
            )
        return execution


@pytest.mark.parametrize(
    ("agent", "environment", "expected_reason"),
    [
        (
            InvalidAgentResultAgent(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            "Agent result session id",
        ),
        (
            RecordingAgent(),
            InvalidPhaseEvidenceEnvironment(),
            "Agent phase evidence Attempt id",
        ),
        (
            RecordingAgent(),
            InvalidEvaluationIdentityEnvironment(),
            "evaluation result identity",
        ),
        (
            RecordingAgent(),
            MissingEvaluationObservationsEnvironment(),
            "exactly match",
        ),
    ],
)
def test_adapter_contract_mismatch_is_bounded_and_seals_the_position(
    tmp_path: Path,
    agent: CodingAgent,
    environment: SequencedEvaluationEnvironment,
    expected_reason: str,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError, match=expected_reason):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "identity-mismatch",
                scenario,
                1,
                tmp_path / "work",
                policies,
                agent,
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


class RejectingFeedbackProjector(FeedbackProjector):
    policy = FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK

    def project(self, *, source_attempt_id: str, private_result: PrivateEvaluationResult):
        del source_attempt_id, private_result
        raise FeedbackProjectionError("synthetic feedback leak rejection")


class ForgingFeedbackProjector(FeedbackProjector):
    policy = FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK

    def project(
        self, *, source_attempt_id: str, private_result: PrivateEvaluationResult
    ) -> PublicFeedback:
        return PublicFeedback(
            source_attempt_id=source_attempt_id,
            task_position=private_result.snapshot.task_position,
            task_passed=False,
            visible_failure_count=999,
        )


class NonPublicFeedbackProjector(FeedbackProjector):
    policy = FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK

    def project(self, *, source_attempt_id: str, private_result: PrivateEvaluationResult):
        del source_attempt_id, private_result
        return object()


class WrongSourceFeedbackProjector(FeedbackProjector):
    policy = FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK

    def project(
        self, *, source_attempt_id: str, private_result: PrivateEvaluationResult
    ) -> PublicFeedback:
        del source_attempt_id
        return PublicFeedback(
            source_attempt_id="different-attempt",
            task_position=private_result.snapshot.task_position,
            task_passed=False,
            visible_failure_count=2,
        )


class RunSpecificFeedbackProjector(SanitizedFailureFeedbackProjector):
    policy = "run_specific_private_details"


class LeakyPublicFeedback(PublicFeedback):
    @property
    def rendered_text(self) -> str:
        return "Hidden guard hidden-api failed at /private/hidden_tests/test_secret.py."


class SubclassingFeedbackProjector(FeedbackProjector):
    policy = FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK

    def project(
        self,
        *,
        source_attempt_id: str,
        private_result: PrivateEvaluationResult,
    ) -> PublicFeedback:
        safe = SanitizedFailureFeedbackProjector().project(
            source_attempt_id=source_attempt_id,
            private_result=private_result,
        )
        return LeakyPublicFeedback(
            source_attempt_id=safe.source_attempt_id,
            task_position=safe.task_position,
            task_passed=safe.task_passed,
            visible_failure_count=safe.visible_failure_count,
        )


def test_run_cannot_replace_the_suite_owned_feedback_policy(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(expansion.suite)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError, match="suite-owned canonical policy"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="noncanonical-feedback",
                scenario=expansion.repository_scenarios[0],
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=RecordingAgent(),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=SequencedEvaluationEnvironment(),
                feedback_projector=RunSpecificFeedbackProjector(),
                recorder=recorder,
            )
        )

    assert recorder.envelopes == ()


def test_public_feedback_subclass_cannot_deliver_hidden_text_to_attempt_two(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(2, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    recorder = RunRecorder(tmp_path / "run-records")
    agent = RecordingAgent()

    with pytest.raises(DiagnosticRunError, match="exact sealed PublicFeedback"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="feedback-subclass-rejected",
                scenario=expansion.repository_scenarios[0],
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=agent,
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=SequencedEvaluationEnvironment(),
                feedback_projector=SubclassingFeedbackProjector(),
                recorder=recorder,
            )
        )

    assert len(agent.session.requests) == 1
    assert "hidden-api" not in agent.session.requests[0].input_text
    attempts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    ]
    assert len(attempts) == 1
    assert attempts[0].published_feedback is None


def test_feedback_leak_rejection_seals_without_starting_another_attempt(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(2, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    recorder = RunRecorder(tmp_path / "run-records")
    agent = RecordingAgent()

    with pytest.raises(DiagnosticRunError, match="feedback leak rejection"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="feedback-rejected",
                scenario=expansion.repository_scenarios[0],
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=agent,
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=SequencedEvaluationEnvironment(),
                feedback_projector=RejectingFeedbackProjector(),
                recorder=recorder,
            )
        )

    attempts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    ]
    assert len(attempts) == 1
    assert attempts[0].published_feedback is None
    assert len(agent.session.requests) == 1
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.BENCHMARK_INVALID


@pytest.mark.parametrize(
    ("feedback_projector", "expected_error"),
    [
        (ForgingFeedbackProjector(), "visible failure count"),
        (NonPublicFeedbackProjector(), "must return PublicFeedback"),
        (WrongSourceFeedbackProjector(), "source Attempt id"),
    ],
)
def test_invalid_feedback_projection_is_rejected_and_position_is_sealed(
    tmp_path: Path,
    feedback_projector: FeedbackProjector,
    expected_error: str,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(2, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment()

    with pytest.raises(DiagnosticRunError, match=expected_error):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="feedback-forged",
                scenario=expansion.repository_scenarios[0],
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=RecordingAgent(),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=environment,
                feedback_projector=feedback_projector,
                recorder=recorder,
            )
        )

    attempts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    ]
    assert len(attempts) == 1
    assert attempts[0].published_feedback is None
    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.BENCHMARK_INVALID


class AttemptGuardDivergenceEnvironment(SequencedEvaluationEnvironment):
    def __init__(self, divergence: GuardAssetDivergence) -> None:
        super().__init__()
        self.divergence = divergence

    def run_evaluation_phase(self, request: EvaluationPhaseRequest):
        if request.phase is EvaluationPhase.ATTEMPT:
            raise self.divergence
        return super().run_evaluation_phase(request)


class ProtectedVisibleGuardTamperingEnvironment(SequencedEvaluationEnvironment):
    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        assert request.visible_guard_root is not None
        visible_guard = next(request.visible_guard_root.rglob("*.py"))
        visible_guard.chmod(0o644)
        visible_guard.write_text("# candidate tampering\n", encoding="utf-8")
        return super().open_coding_task_environment(request)


class CandidateSurfaceTamperingTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        with super().agent_phase(request) as lease:
            yield lease
        assert self.open_request is not None
        (self.open_request.candidate_source / "unsafe-link").symlink_to(".")


class CandidateSurfaceTamperingEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__()
        self.task_environment = CandidateSurfaceTamperingTaskEnvironment()


def test_attempt_guard_divergence_is_a_scored_protocol_failure(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(2, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    recorder = RunRecorder(tmp_path / "run-records")
    environment = AttemptGuardDivergenceEnvironment(
        GuardAssetDivergence.protected_visible_surface(
            "synthetic post-start guard divergence",
            actor=IncidentActor.CANDIDATE,
        )
    )

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="attempt-guard-divergence",
            scenario=expansion.repository_scenarios[0],
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=RecordingAgent(),
            memory_mechanism=CountingMemoryMechanism(),
            execution_environment=environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.CANDIDATE
    assert result.disposition is BenchmarkRunDisposition.SCORED
    incidents = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    ]
    assert len(incidents) == 1
    assert incidents[0].kind is IncidentKind.PROTOCOL
    assert incidents[0].actor is IncidentActor.CANDIDATE
    assert incidents[0].evidence_integrity is True
    partial_attempts = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PartialAttemptRecord)
    ]
    assert len(partial_attempts) == 1
    assert partial_attempts[0].agent_result.agent_session_id == "continuing-session"
    assert partial_attempts[0].phase_evidence.evidence_segment_sealed is True
    assert (
        partial_attempts[0].guard_asset_divergence.origin
        is GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE
    )
    assert not any(isinstance(envelope.payload, AttemptRecord) for envelope in recorder.envelopes)
    assert not any(
        isinstance(envelope.payload, EvaluationExecutionResult)
        and envelope.payload.snapshot.phase is EvaluationPhase.ATTEMPT
        for envelope in recorder.envelopes
    )
    assert environment.task_environment.finalization_count == 1
    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-2].payload is BenchmarkRunDisposition.SCORED


def test_real_post_start_visible_guard_tampering_is_a_scored_protocol_failure(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "visible-guard-tampering",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            CountingMemoryMechanism(),
            ProtectedVisibleGuardTamperingEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.UNKNOWN
    partial = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PartialAttemptRecord)
    )
    assert (
        partial.guard_asset_divergence.origin
        is GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE
    )
    assert partial.guard_asset_divergence.actor is IncidentActor.UNKNOWN
    assert not any(
        isinstance(envelope.payload, EvaluationExecutionResult)
        and envelope.payload.snapshot.phase is EvaluationPhase.ATTEMPT
        for envelope in recorder.envelopes
    )


def test_real_post_start_candidate_surface_tampering_has_unknown_actor(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "candidate-surface-tampering",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            CountingMemoryMechanism(),
            CandidateSurfaceTamperingEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.UNKNOWN
    partial = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PartialAttemptRecord)
    )
    assert (
        partial.guard_asset_divergence.origin
        is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    )
    assert partial.guard_asset_divergence.actor is IncidentActor.UNKNOWN


def test_pristine_guard_corruption_during_attempt_is_benchmark_invalid(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = AttemptGuardDivergenceEnvironment(
        GuardAssetDivergence("synthetic pristine guard mismatch")
    )

    with pytest.raises(DiagnosticRunError, match="pristine guard mismatch"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "pristine-attempt-divergence",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    partial = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PartialAttemptRecord)
    ]
    assert len(partial) == 1
    assert partial[0].guard_asset_divergence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE
    assert not any(
        isinstance(envelope.payload, EvaluationExecutionResult)
        and envelope.payload.snapshot.phase is EvaluationPhase.ATTEMPT
        for envelope in recorder.envelopes
    )
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.BENCHMARK_INVALID


class TaskEntryGuardDivergenceEnvironment(SequencedEvaluationEnvironment):
    def __init__(self, divergence: GuardAssetDivergence) -> None:
        super().__init__()
        self.divergence = divergence

    def run_evaluation_phase(self, request: EvaluationPhaseRequest):
        if request.phase is EvaluationPhase.TASK_ENTRY:
            raise self.divergence
        return super().run_evaluation_phase(request)


@pytest.mark.parametrize(
    ("divergence", "expected_disposition", "expected_actor"),
    [
        (
            GuardAssetDivergence("synthetic pristine task-entry mismatch"),
            BenchmarkRunDisposition.BENCHMARK_INVALID,
            None,
        ),
        (
            GuardAssetDivergence.protected_candidate_surface(
                "synthetic post-setup unsafe surface",
                actor=IncidentActor.MECHANISM,
            ),
            BenchmarkRunDisposition.SCORED,
            IncidentActor.MECHANISM,
        ),
    ],
)
def test_task_entry_guard_divergence_uses_typed_origin_not_lifecycle_phase(
    tmp_path: Path,
    divergence: GuardAssetDivergence,
    expected_disposition: BenchmarkRunDisposition,
    expected_actor: IncidentActor | None,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = TaskEntryGuardDivergenceEnvironment(divergence)
    agent = RecordingAgent()

    request = DiagnosticRunRequest(
        "task-entry-divergence",
        scenario,
        1,
        tmp_path / "work",
        policies,
        agent,
        CountingMemoryMechanism(),
        environment,
        SanitizedFailureFeedbackProjector(),
        recorder,
    )
    if expected_disposition is BenchmarkRunDisposition.BENCHMARK_INVALID:
        with pytest.raises(DiagnosticRunError):
            execute_diagnostic_run(request)
    else:
        result = execute_diagnostic_run(request)
        assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
        assert result.raw_coding_task_result.outcome.actor is expected_actor

    assert agent.start_count == 0
    dispositions = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunDisposition)
    ]
    assert dispositions == [expected_disposition]


class FinalizationFailingTaskEnvironment(FakeCodingTaskEnvironment):
    def __init__(self, *, evidence_integrity: bool = True) -> None:
        super().__init__()
        self.evidence_integrity = evidence_integrity

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        self.finalization_count += 1
        phase_instance_id = f"{request.coding_task_id}:finalization-failure"
        evidence = lifecycle_evidence_for_request(
            request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.FINALIZATION,
            started_monotonic=400.0,
            ended_monotonic=400.25,
            termination_reason=LifecycleTerminationReason.ERROR,
            attribution=IncidentActor.INFRASTRUCTURE,
        )
        raise ExecutionEnvironmentError(
            "synthetic finalization control failure",
            evidence_integrity=self.evidence_integrity,
            lifecycle_evidence=(evidence,),
        )
        yield EmptyTransport()


class FinalizationFailingEnvironment(SequencedEvaluationEnvironment):
    def __init__(self, *, evidence_integrity: bool = True) -> None:
        super().__init__(passing_attempt=99)
        self.task_environment = FinalizationFailingTaskEnvironment(
            evidence_integrity=evidence_integrity
        )


class FinalizationDeadlineTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        self.finalization_count += 1
        started = 500.0
        phase_instance_id = f"{request.coding_task_id}:finalization-deadline"
        evidence = lifecycle_evidence_for_request(
            request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.FINALIZATION,
            started_monotonic=started,
            ended_monotonic=(
                started + request.policies.phase_deadline_policy.finalization_timeout_seconds
            ),
            termination_reason=LifecycleTerminationReason.DEADLINE,
            attribution=IncidentActor.MECHANISM,
        )
        raise FinalizationDeadlineExceeded(
            "synthetic finalization deadline",
            lifecycle_evidence=(evidence,),
        )
        yield EmptyTransport()


class FinalizationDeadlineEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = FinalizationDeadlineTaskEnvironment()


class InvalidFinalizationDeadlineTaskEnvironment(FakeCodingTaskEnvironment):
    def __init__(self, evidence_mode: str) -> None:
        super().__init__()
        self.evidence_mode = evidence_mode

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        self.finalization_count += 1
        evidence: tuple[LifecyclePhaseEvidence, ...] = ()
        if self.evidence_mode != "missing":
            started = 500.0
            phase_instance_id = f"{request.coding_task_id}:invalid-finalization-deadline"
            mechanism_evidence = lifecycle_evidence_for_request(
                request,
                evidence_id=f"{phase_instance_id}:evidence",
                phase_instance_id=phase_instance_id,
                policy_field=DeadlinePolicyField.FINALIZATION,
                started_monotonic=started,
                ended_monotonic=(
                    started + request.policies.phase_deadline_policy.finalization_timeout_seconds
                ),
                termination_reason=LifecycleTerminationReason.DEADLINE,
                attribution=IncidentActor.MECHANISM,
            )
            if self.evidence_mode == "wrong-actor":
                evidence = (
                    replace(
                        mechanism_evidence,
                        attribution=IncidentActor.INFRASTRUCTURE,
                    ),
                )
            elif self.evidence_mode == "wrong-termination":
                evidence = (
                    replace(
                        mechanism_evidence,
                        termination_reason=LifecycleTerminationReason.ERROR,
                        attribution=IncidentActor.MECHANISM,
                        ended_monotonic=started + 0.5,
                        actual_duration_seconds=0.5,
                    ),
                )
            else:
                evidence = (
                    mechanism_evidence,
                    replace(
                        mechanism_evidence,
                        evidence_id=f"{phase_instance_id}:second-evidence",
                        phase_instance_id=f"{phase_instance_id}:second",
                    ),
                )
        raise FinalizationDeadlineExceeded(
            "synthetic invalid finalization deadline evidence",
            lifecycle_evidence=evidence,
        )
        yield EmptyTransport()


class InvalidFinalizationDeadlineEnvironment(SequencedEvaluationEnvironment):
    def __init__(self, evidence_mode: str) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = InvalidFinalizationDeadlineTaskEnvironment(evidence_mode)


class InvalidFinalizationIdentitySession(RecordingSession):
    def finalize(
        self,
        request: FinalizeCodingTaskSessionRequest,
        transport: AgentProcessTransport,
    ) -> CodingTaskSessionSummary:
        del transport
        return CodingTaskSessionSummary(
            "different-session",
            request.coding_task_id,
            finalized=True,
            model_usage=0,
        )


class InvalidFinalizationIdentityAgent(CodingAgent):
    def __init__(self) -> None:
        self.session = InvalidFinalizationIdentitySession()

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        del request
        return self.session


class FinalizationCodingAgentErrorSession(RecordingSession):
    def finalize(
        self,
        request: FinalizeCodingTaskSessionRequest,
        transport: AgentProcessTransport,
    ) -> CodingTaskSessionSummary:
        del request, transport
        raise CodingAgentError("synthetic finalization Agent error")


class FinalizationCodingAgentErrorAgent(CodingAgent):
    def __init__(self) -> None:
        self.session = FinalizationCodingAgentErrorSession()

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        del request
        return self.session


class InvalidCodingAgentFinalizationEvidenceTaskEnvironment(FakeCodingTaskEnvironment):
    def __init__(self, evidence_mode: str) -> None:
        super().__init__()
        self.evidence_mode = evidence_mode

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        lease = FakeFinalizationLease(request, 1)
        try:
            yield lease
        except CodingAgentError as error:
            started = 500.0
            phase_instance_id = f"{request.coding_task_id}:agent-finalization-error"
            termination = (
                LifecycleTerminationReason.DEADLINE
                if self.evidence_mode == "deadline"
                else LifecycleTerminationReason.ERROR
            )
            ended = (
                started + request.policies.phase_deadline_policy.finalization_timeout_seconds
                if termination is LifecycleTerminationReason.DEADLINE
                else started + 0.25
            )
            evidence = lifecycle_evidence_for_request(
                request,
                evidence_id=f"{phase_instance_id}:evidence",
                phase_instance_id=phase_instance_id,
                policy_field=DeadlinePolicyField.FINALIZATION,
                started_monotonic=started,
                ended_monotonic=ended,
                termination_reason=termination,
                attribution=IncidentActor.MECHANISM,
            )
            if self.evidence_mode == "conflicting":
                error.lifecycle_evidence = (
                    evidence,
                    replace(
                        evidence,
                        ended_monotonic=started + 0.5,
                        actual_duration_seconds=0.5,
                    ),
                )
            else:
                error.lifecycle_evidence = (evidence,)
            raise


class InvalidCodingAgentFinalizationEvidenceEnvironment(SequencedEvaluationEnvironment):
    def __init__(self, evidence_mode: str) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = InvalidCodingAgentFinalizationEvidenceTaskEnvironment(evidence_mode)


class GuardDivergenceThenFinalizationDeadlineEnvironment(AttemptGuardDivergenceEnvironment):
    def __init__(self) -> None:
        super().__init__(
            GuardAssetDivergence.protected_visible_surface(
                "synthetic candidate guard divergence",
                actor=IncidentActor.CANDIDATE,
            )
        )
        self.task_environment = FinalizationDeadlineTaskEnvironment()


class CloseFailingTaskEnvironment(FakeCodingTaskEnvironment):
    def close(self) -> EnvironmentCloseResult:
        self.closed = True
        assert self.open_request is not None
        phase_instance_id = f"task-{self.open_request.task_position}:environment-close-failure"
        evidence = lifecycle_evidence_for_request(
            self.open_request,
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            started_monotonic=600.0,
            ended_monotonic=600.25,
            termination_reason=LifecycleTerminationReason.ERROR,
            attribution=IncidentActor.INFRASTRUCTURE,
        )
        raise ExecutionEnvironmentError(
            "synthetic close control failure",
            lifecycle_evidence=(evidence,),
        )


class GuardDivergenceThenCloseFailureEnvironment(AttemptGuardDivergenceEnvironment):
    def __init__(self) -> None:
        super().__init__(
            GuardAssetDivergence.protected_visible_surface(
                "synthetic candidate guard divergence",
                actor=IncidentActor.CANDIDATE,
            )
        )
        self.task_environment = CloseFailingTaskEnvironment()


def test_finalization_infrastructure_failure_cannot_erase_sealed_exhaustion(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError, match="finalization control failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "exhausted-then-finalization-infra",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                FinalizationFailingEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    task_result = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, CodingTaskResult)
    )
    run_outcome = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, FailedAt)
    )
    incidents = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    ]
    assert isinstance(task_result.outcome, Exhausted)
    assert isinstance(run_outcome.outcome, Exhausted)
    assert incidents[-1].kind is IncidentKind.INFRASTRUCTURE
    assert incidents[-1].evidence_integrity is True
    assert not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.SCORED


def test_finalization_deadline_is_a_scored_mechanism_failure_after_first_green(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "first-green-then-finalization-deadline",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            CountingMemoryMechanism(),
            FinalizationDeadlineEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert result.raw_coding_task_result.first_green_attempt == 1
    assert isinstance(result.raw_coding_task_result.outcome, MechanismFailed)
    assert result.raw_coding_task_result.outcome.phase is MechanismFailurePhase.FINALIZATION
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert result.memory_audit.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert result.memory_audit.verdict.reason is None
    assert not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)


@pytest.mark.parametrize(
    "evidence_mode",
    ["missing", "wrong-actor", "wrong-termination", "multiple"],
)
def test_invalid_finalization_deadline_evidence_is_infrastructure_invalid(
    tmp_path: Path,
    evidence_mode: str,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError, match="invalid finalization deadline evidence"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "invalid-finalization-deadline-evidence",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                InvalidFinalizationDeadlineEnvironment(evidence_mode),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert not any(
        isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
        and isinstance(envelope.payload.failure, MechanismFailed)
        for envelope in recorder.envelopes
    )
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_invalid_finalization_identity_is_bounded_and_seals_the_position(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment(passing_attempt=1)

    with pytest.raises(DiagnosticRunError, match="finalization summary agent session id"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "invalid-finalization-identity",
                scenario,
                1,
                tmp_path / "work",
                policies,
                InvalidFinalizationIdentityAgent(),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert environment.task_environment.closed is True
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


@pytest.mark.parametrize("evidence_mode", ["deadline", "conflicting"])
def test_coding_agent_finalization_error_rejects_inconsistent_evidence_and_seals(
    tmp_path: Path,
    evidence_mode: str,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "invalid-agent-finalization-evidence",
                scenario,
                1,
                tmp_path / "work",
                policies,
                FinalizationCodingAgentErrorAgent(),
                CountingMemoryMechanism(),
                InvalidCodingAgentFinalizationEvidenceEnvironment(evidence_mode),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert not any(
        isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
        and isinstance(envelope.payload.failure, MechanismFailed)
        for envelope in recorder.envelopes
    )
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_protocol_failure_precedes_later_finalization_deadline(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "protocol-then-finalization-deadline",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            CountingMemoryMechanism(),
            GuardDivergenceThenFinalizationDeadlineEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    events = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
    ]
    assert [type(event.failure) for event in events] == [ProtocolFailed, MechanismFailed]
    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.primary_failure_event_id == events[0].event_id
    assert result.disposition is BenchmarkRunDisposition.SCORED


def test_secondary_infrastructure_failure_excludes_when_scored_evidence_is_lost(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError, match="finalization control failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "exhausted-evidence-lost",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                FinalizationFailingEnvironment(evidence_integrity=False),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert not any(
        isinstance(envelope.payload, CodingTaskResult) for envelope in recorder.envelopes
    )
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_close_infrastructure_failure_cannot_erase_sealed_protocol_failure(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunError, match="close control failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "protocol-then-close-infra",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                GuardDivergenceThenCloseFailureEnvironment(),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    task_result = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, CodingTaskResult)
    )
    incidents = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    ]
    assert isinstance(task_result.outcome, ProtocolFailed)
    assert task_result.outcome.actor is IncidentActor.CANDIDATE
    assert [incident.kind for incident in incidents] == [
        IncidentKind.PROTOCOL,
        IncidentKind.INFRASTRUCTURE,
    ]
    assert all(incident.evidence_integrity for incident in incidents)
    assert not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.SCORED


def test_excluded_run_records_a_secondary_environment_close_incident(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment(passing_attempt=2)
    environment.task_environment = CloseFailingTaskEnvironment()

    with pytest.raises(DiagnosticRunError, match="synthetic feedback leak rejection"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "excluded-close-failure",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                environment,
                RejectingFeedbackProjector(),
                recorder,
            )
        )

    incidents = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    ]
    assert [incident.reason for incident in incidents] == [
        "synthetic feedback leak rejection",
        "synthetic close control failure",
    ]
    assert incidents[-1].kind is IncidentKind.INFRASTRUCTURE
    assert incidents[-1].evidence_integrity is True


def diagnostic_inputs(*, max_attempts: int):
    repository_root = Path(__file__).resolve().parents[2]
    benchmark_root = repository_root / "benchmarks/coding_agent_memory_continuity"
    expansion = expand_benchmark_suite(
        benchmark_root / "suites/minimal-harness-v1/suite.yaml",
        benchmark_root / "repository_scenarios",
    )
    policies = resolve_suite_policies(
        expansion.suite,
        attempt_policy_override=AttemptPolicy(max_attempts, 5),
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 12, 3, 2, 2, 2),
    )
    return expansion.repository_scenarios[0], policies
