from __future__ import annotations

import hashlib
import multiprocessing
import os
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunError,
    DiagnosticRunPaused,
    DiagnosticRunRequest,
    execute_diagnostic_run,
    execute_raw_diagnostic_run,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import SanitizedFailureFeedbackProjector
from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.memory_mechanisms.synthetic_setup import (
    SyntheticSetupMechanism,
)
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
    CodingAgent,
    CodingAgentError,
    CodingTaskSession,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
    AgentPhasePauseRequested,
    AgentProcessOutputLimitExceeded,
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
from agent_memory_lab.memory.filesystem_contributions import (
    MemoryStateMountApplier,
    WorkspaceOverlayApplier,
)
from agent_memory_lab.memory.setup_manager import (
    MemoryContributionRemovalError,
    RemovedContribution,
)
from agent_memory_lab.memory.state_observer import MemorySurfaceObserver
from agent_memory_lab.models.agent import (
    AgentCapability,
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
from agent_memory_lab.models.agent_setup import AgentInstructions
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditStatus,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.benchmark import CodeStatePolicy, GuardVisibility
from agent_memory_lab.models.candidate_evidence import AttemptCandidateEvidence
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
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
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
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemoryMountTarget,
    MemorySetupContext,
    MemorySetupPlan,
    MemoryStateMount,
    MemoryStateScope,
)
from agent_memory_lab.models.memory_observation import (
    MemoryObservationEvidence,
    MemoryObservationPoint,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    Exhausted,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolFailed,
    RunAbort,
    TerminalCodingTaskFailureEvent,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PartialAttemptRecord,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
)
from agent_memory_lab.run_records.candidate_evidence import CandidateEvidenceError
from agent_memory_lab.run_records.recorder import RunRecorder
from agent_memory_lab.workspace import WorkspaceManager, WorkspaceProtocolDivergence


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


class PauseDuringAgentSession(RecordingSession):
    def __init__(self, pause_signal) -> None:
        super().__init__()
        self.pause_signal = pause_signal

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        result = super().run_agent_phase(request, transport)
        self.pause_signal.set()
        return result


class PauseDuringAgent(RecordingAgent):
    def __init__(self, pause_signal) -> None:
        super().__init__()
        self.session = PauseDuringAgentSession(pause_signal)


class SetupAwareRecordingAgent(RecordingAgent):
    def __init__(self) -> None:
        super().__init__()
        self.start_requests: list[StartCodingTaskSessionRequest] = []

    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        return frozenset({AgentCapability.INSTRUCTIONS})

    @property
    def setup_renderer(self) -> CodexAgentSetupRenderer:
        return CodexAgentSetupRenderer()

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        self.start_requests.append(request)
        return super().start_coding_task_session(request)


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
    def __init__(
        self,
        request: OpenFinalizationPhaseRequest,
        ordinal: int,
        *,
        on_quiesce: Callable[[], None] | None = None,
    ) -> None:
        self.request = request
        self.ordinal = ordinal
        self._evidence: LifecyclePhaseEvidence | None = None
        self._on_quiesce = on_quiesce
        self.quiesced = False

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        del request
        return AgentProcessResult(0, "", "")

    @property
    def evidence(self) -> LifecyclePhaseEvidence:
        if self._evidence is None:
            raise ExecutionEnvironmentError("finalization evidence is not sealed")
        return self._evidence

    def quiesce(self) -> None:
        if self.quiesced:
            return
        if self._on_quiesce is not None:
            self._on_quiesce()
        self.quiesced = True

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
            lease.quiesce()
            lease.seal(LifecycleTerminationReason.ERROR, IncidentActor.INFRASTRUCTURE)
            raise
        else:
            lease.quiesce()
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


class ActivePauseCodingTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        lease = FakeLease(request, len(self.leases) + 1)
        self.leases.append(lease)
        try:
            yield lease
        finally:
            pause_signal = getattr(request, "pause_signal", None)
            if pause_signal is not None and pause_signal.is_set():
                lease.seal(AgentPhaseExitReason.EXCEPTION)
                raise AgentPhasePauseRequested(evidence=lease.evidence)
            lease.seal()


class ActivePauseCloseFailureCodingTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        lease = FakeLease(request, len(self.leases) + 1)
        self.leases.append(lease)
        try:
            yield lease
        finally:
            pause_signal = getattr(request, "pause_signal", None)
            if pause_signal is not None and pause_signal.is_set():
                raise AgentPhasePauseRequested(
                    evidence=None,
                    close_error=ExecutionEnvironmentError(
                        "synthetic pause close barrier failure",
                        evidence_integrity=False,
                    ),
                )
            lease.seal()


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


class ActivePauseEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = ActivePauseCodingTaskEnvironment()


class ActivePauseCloseFailureEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = ActivePauseCloseFailureCodingTaskEnvironment()


class PauseAfterFirstAttemptEvaluationEnvironment(SequencedEvaluationEnvironment):
    def __init__(self, pause_signal) -> None:
        super().__init__(passing_attempt=2)
        self.pause_signal = pause_signal

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        execution = super().run_evaluation_phase(request)
        if request.phase is EvaluationPhase.ATTEMPT and request.attempt_number == 1:
            self.pause_signal.set()
        return execution


class PauseWinsAtomicBeginGate:
    """Deterministically publish pause at one lifecycle check-and-begin call."""

    def __init__(self, *, pause_on_begin_call: int) -> None:
        self.pause_on_begin_call = pause_on_begin_call
        self.begin_calls = 0
        self.paused = False

    def is_set(self) -> bool:
        return self.paused

    def set(self) -> None:
        self.paused = True

    def wait(self, timeout: float | None = None) -> bool:
        del timeout
        return self.paused

    def begin_unless_paused(self, begin):
        self.begin_calls += 1
        if self.begin_calls == self.pause_on_begin_call:
            self.paused = True
            return False, None
        return True, begin()


class AgentSetupBindingEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.instruction_bytes: bytes | None = None

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        instruction_binding = next(
            binding
            for binding in request.memory_mount_bindings
            if binding.relative_target == PurePosixPath("AGENTS.md")
        )
        self.instruction_bytes = instruction_binding.host_source.read_bytes()
        return super().open_coding_task_environment(request)


class SnapshotOverlayEvaluationEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.overlay_content_by_phase: dict[EvaluationPhase, str | None] = {}

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        overlay = request.candidate_snapshot / ".agent-memory/setup/task-position.txt"
        self.overlay_content_by_phase[request.phase] = (
            overlay.read_text(encoding="utf-8") if overlay.exists() else None
        )
        return super().run_evaluation_phase(request)


class MarkerTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        assert self.open_request is not None
        if self.open_request.task_position == 1:
            (self.open_request.candidate_source / "continue-marker.txt").write_text(
                "created in task 1\n",
                encoding="utf-8",
            )
        lease = FakeLease(request, self.open_request.task_position)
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


class ContinueTrackingEnvironment(ExecutionEnvironment):
    def __init__(self) -> None:
        self.task_environments: list[MarkerTaskEnvironment] = []
        self.task_two_pre_setup_marker: str | None = None

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        environment = MarkerTaskEnvironment()
        environment.bind_open_request(request)
        self.task_environments.append(environment)
        return environment

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        if request.task_position == 2 and request.phase is EvaluationPhase.PRE_SETUP:
            marker = request.candidate_snapshot / "continue-marker.txt"
            self.task_two_pre_setup_marker = (
                marker.read_text(encoding="utf-8") if marker.exists() else None
            )
        return evaluation_execution(request, passed=True)


class SpecialStateTaskEnvironment(FakeCodingTaskEnvironment):
    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest):
        assert self.open_request is not None
        writable_state = next(
            binding for binding in self.open_request.memory_mount_bindings if binding.writable
        )
        os.mkfifo(writable_state.host_source / "candidate-created-fifo")
        with super().agent_phase(request) as lease:
            yield lease


class SpecialStateEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = SpecialStateTaskEnvironment()


class FinalizationQuiescenceTaskEnvironment(FakeCodingTaskEnvironment):
    def __init__(self) -> None:
        super().__init__()
        self.finalization_context_exited = False
        self.active_finalization_lease: FakeFinalizationLease | None = None

    @contextmanager
    def finalization_phase(self, request: OpenFinalizationPhaseRequest):
        self.finalization_count += 1
        assert self.open_request is not None

        def flush_stopped_finalization_process() -> None:
            assert self.open_request is not None
            writable_state = next(
                binding for binding in self.open_request.memory_mount_bindings if binding.writable
            )
            (writable_state.host_source / "finalization-flush.txt").write_text(
                "flushed while the finalization lease became quiescent\n",
                encoding="utf-8",
            )

        lease = FakeFinalizationLease(
            request,
            self.finalization_count,
            on_quiesce=flush_stopped_finalization_process,
        )
        self.active_finalization_lease = lease
        try:
            yield lease
        except BaseException:
            lease.quiesce()
            lease.seal(LifecycleTerminationReason.ERROR, IncidentActor.INFRASTRUCTURE)
            raise
        else:
            lease.quiesce()
            lease.seal(LifecycleTerminationReason.COMPLETED, None)
        finally:
            self.finalization_context_exited = True


class FinalizationQuiescenceEnvironment(SequencedEvaluationEnvironment):
    def __init__(self) -> None:
        super().__init__(passing_attempt=1)
        self.task_environment = FinalizationQuiescenceTaskEnvironment()


class FreshSessionAgent(CodingAgent):
    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        session = RecordingSession()
        session._agent_session_id = f"session-{request.task_position}"
        return session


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


class InstructionMemoryMechanism(MemoryMechanism):
    mechanism_id = "instruction-memory-v1"

    def __init__(self) -> None:
        self.contexts: list[MemorySetupContext] = []

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        self.contexts.append(context)
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(
                AgentInstructions(
                    contribution_id="instruction-memory",
                    owner=self.mechanism_id,
                    managed_block_id="workflow-v1",
                    content="Read the declared memory before editing.",
                ),
            ),
            state_scopes=(),
            required_agent_capabilities=frozenset({AgentCapability.INSTRUCTIONS}),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


class AgentHomeStateMemoryMechanism(MemoryMechanism):
    mechanism_id = "agent-home-state-v1"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        scope = MemoryStateScope(
            scope_id="agent-home-state",
            relative_path=PurePosixPath("agent-home-state"),
            writable=True,
        )
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(
                MemoryStateMount(
                    contribution_id="agent-home-state-mount",
                    owner=self.mechanism_id,
                    state_scope_id=scope.scope_id,
                    mount_path=PurePosixPath("memory/system"),
                    mount_target=MemoryMountTarget.AGENT_HOME,
                    initializer=DeterministicFileInitializer(
                        files=(
                            DeterministicFile(
                                PurePosixPath("state-version.txt"),
                                b"agent-home-state-v1\n",
                            ),
                        )
                    ),
                ),
            ),
            state_scopes=(scope,),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


class ForgedIdentityMemoryMechanism(CountingMemoryMechanism):
    mechanism_id = "trusted-mechanism"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        plan = super().build_coding_task_setup(context)
        return replace(plan, mechanism_id="forged-mechanism")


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
    assert all(attempt.candidate_evidence is not None for attempt in attempts)
    candidate_evidence = tuple(
        attempt.candidate_evidence for attempt in attempts if attempt.candidate_evidence is not None
    )
    assert len(candidate_evidence) == 2
    assert [evidence.attempt_number for evidence in candidate_evidence] == [1, 2]
    assert all(
        (recorder.root / evidence.task_cumulative.relative_path).is_file()
        for evidence in candidate_evidence
    )
    assert all(
        evidence.evaluator_snapshot_tree_sha256 == evidence.task_cumulative.result_tree_sha256
        for evidence in candidate_evidence
    )
    assert all(
        {observation.visibility for observation in attempt.evaluation.snapshot.observations}
        == {GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}
        for attempt in attempts
    )


def test_canonical_attempt_limit_exhausts_after_exactly_ten_attempts(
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
        phase_deadline_policy_override=PhaseDeadlinePolicy(2, 2, 3, 8, 2, 2, 2, 2),
    )
    agent = RecordingAgent()
    mechanism = CountingMemoryMechanism()
    environment = SequencedEvaluationEnvironment(passing_attempt=11)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="ten-attempt-exhaustion",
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

    assert policies.attempt_policy.max_attempts_per_coding_task == 10
    assert isinstance(result.raw_coding_task_result.outcome, Exhausted)
    assert result.raw_coding_task_result.outcome.max_attempts == 10
    assert result.raw_coding_task_result.first_green_attempt is None
    assert len(agent.session.requests) == 10
    assert len(environment.task_environment.leases) == 10
    assert len(mechanism.contexts) == 1
    assert agent.start_count == 1
    assert agent.session.finalize_count == 1
    assert [
        envelope.payload.attempt_number
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    ] == list(range(1, 11))


def test_evaluator_snapshots_include_the_workspace_overlay_seen_by_the_agent(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    environment = SnapshotOverlayEvaluationEnvironment()

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "overlay-snapshot-run",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            environment,
            SanitizedFailureFeedbackProjector(),
            RunRecorder(tmp_path / "records"),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert environment.overlay_content_by_phase == {
        EvaluationPhase.PRE_SETUP: None,
        EvaluationPhase.TASK_ENTRY: "task-position=1\n",
        EvaluationPhase.ATTEMPT: "task-position=1\n",
    }


def test_diagnostic_composition_uses_agent_capabilities_renderer_and_readonly_binding(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    agent = SetupAwareRecordingAgent()
    mechanism = InstructionMemoryMechanism()
    environment = AgentSetupBindingEnvironment()

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "agent-setup-composition-run",
            scenario,
            1,
            tmp_path / "work",
            policies,
            agent,
            mechanism,
            environment,
            SanitizedFailureFeedbackProjector(),
            RunRecorder(tmp_path / "records"),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert mechanism.contexts[0].agent_capabilities == agent.capabilities
    assert agent.start_requests[0].agent_capabilities == agent.capabilities
    assert environment.instruction_bytes == (
        b"<!-- agent-memory-lab:instruction-memory:workflow-v1:start -->\n"
        b"Read the declared memory before editing.\n"
        b"<!-- agent-memory-lab:instruction-memory:workflow-v1:end -->\n"
    )


def test_public_diagnostic_observes_agent_home_binding_without_host_home_surface(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "agent-home-observation-run",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            AgentHomeStateMemoryMechanism(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    observations = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryObservationEvidence)
    ]
    observed_surfaces = [observation.snapshot.surfaces for observation in observations]

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert [observation.observation_point for observation in observations] == [
        MemoryObservationPoint.AFTER_SETUP,
        MemoryObservationPoint.AFTER_FINALIZATION,
        MemoryObservationPoint.AFTER_CLEANUP,
    ]
    assert all(len(surfaces) == 1 for surfaces in observed_surfaces)
    assert [surfaces[0].present for surfaces in observed_surfaces] == [True, True, False]
    observed_path = observed_surfaces[0][0].path
    assert observed_path.is_relative_to(tmp_path / "work")
    assert observed_path.parts[-4:] == (
        "harness-memory-surfaces",
        "agent-home-state-bindings",
        "agent-home-state-mount",
        "binding.json",
    )
    assert not observed_path.is_relative_to(Path.home())
    assert all(surfaces[0].path == observed_path for surfaces in observed_surfaces)


def test_after_finalization_observation_waits_for_lease_quiescence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    environment = FinalizationQuiescenceEnvironment()
    recorder = RunRecorder(tmp_path / "records")
    original_capture = MemorySurfaceObserver.capture
    post_finalization_capture_count = 0

    def require_quiescent_finalization(self, surfaces, *, memory_state_view):
        nonlocal post_finalization_capture_count
        if environment.task_environment.finalization_count:
            post_finalization_capture_count += 1
            if post_finalization_capture_count == 1:
                lease = environment.task_environment.active_finalization_lease
                assert lease is not None
                assert lease.quiesced is True
                assert environment.task_environment.finalization_context_exited is False
        return original_capture(
            self,
            surfaces,
            memory_state_view=memory_state_view,
        )

    monkeypatch.setattr(MemorySurfaceObserver, "capture", require_quiescent_finalization)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "quiescent-finalization-observation",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            environment,
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    observations = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryObservationEvidence)
    ]
    after_finalization = next(
        item
        for item in observations
        if item.observation_point is MemoryObservationPoint.AFTER_FINALIZATION
    )
    after_cleanup = next(
        item
        for item in observations
        if item.observation_point is MemoryObservationPoint.AFTER_CLEANUP
    )
    finalization_phase = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, LifecyclePhaseEvidence)
        and envelope.payload.policy_field is DeadlinePolicyField.FINALIZATION
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert environment.task_environment.finalization_context_exited is True
    assert finalization_phase.termination_reason is LifecycleTerminationReason.COMPLETED
    assert (
        finalization_phase.resolved_timeout_seconds
        == policies.phase_deadline_policy.finalization_timeout_seconds
    )
    assert after_finalization.snapshot.memory_state_view == after_cleanup.snapshot.memory_state_view


def test_continue_policy_seeds_the_next_task_with_the_prior_candidate_product(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    scenario = replace(scenario, code_state_policy=CodeStatePolicy.CONTINUE)
    environment = ContinueTrackingEnvironment()
    recorder = RunRecorder(tmp_path / "records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "continue-workspace-run",
            scenario,
            None,
            tmp_path / "work",
            policies,
            FreshSessionAgent(),
            CountingMemoryMechanism(),
            environment,
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert isinstance(result.raw_benchmark_run_outcome, CompletedBenchmarkRun)
    assert environment.task_two_pre_setup_marker == "created in task 1\n"
    assert len(environment.task_environments) == 2
    ledger_records = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, ScenarioRegressionLedger)
    ]
    assert ledger_records == [result.scenario_regression_ledger]


def test_special_memory_state_content_is_scored_protocol_not_infrastructure(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "special-memory-state-run",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            SpecialStateEnvironment(),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    cleanup = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryCleanupRecord)
    )
    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.UNKNOWN
    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert result.memory_audit.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert result.memory_audit.verdict.actor is IncidentActor.UNKNOWN
    boundary_evidence = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryAuditBoundaryEvidence)
    ]
    assert len(boundary_evidence) == 1
    assert boundary_evidence[0].kind is MemoryAuditEvidenceKind.INVALID_STATE_CONTENT
    assert not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)


def test_setup_plan_cannot_forge_the_selected_memory_mechanism_identity(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "forged-mechanism-run",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            ForgedIdentityMemoryMechanism(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            SanitizedFailureFeedbackProjector(),
            RunRecorder(tmp_path / "records"),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.MECHANISM
    assert result.disposition is BenchmarkRunDisposition.SCORED


def test_memory_audit_verdict_controls_the_single_final_disposition(tmp_path: Path) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    environment = ContinueTrackingEnvironment()
    recorder = RunRecorder(tmp_path / "records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "audit-disposition-run",
            scenario,
            None,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            CountingMemoryMechanism(),
            environment,
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert result.memory_audit.verdict.disposition is (
        BenchmarkRunDisposition.INFRASTRUCTURE_INVALID
    )
    assert result.disposition is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID
    dispositions = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunDisposition)
    ]
    assert dispositions == [BenchmarkRunDisposition.INFRASTRUCTURE_INVALID]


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


def synthetic_output_limit_error() -> AgentProcessOutputLimitExceeded:
    return AgentProcessOutputLimitExceeded(
        "synthetic Agent output quota exceeded",
        partial_stdout="x",
        partial_stderr="",
        output_evidence=AgentProcessOutputEvidence(
            output_limit_bytes=1,
            stdout=AgentProcessStreamCaptureEvidence(
                2,
                1,
                hashlib.sha256(b"xx").hexdigest(),
                True,
            ),
            stderr=AgentProcessStreamCaptureEvidence(
                0,
                0,
                hashlib.sha256(b"").hexdigest(),
                True,
            ),
            output_limit_exceeded=True,
            termination_requested=True,
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        ),
    )


def test_session_continuity_failure_aborts_before_attempt_evaluation(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    class EvaluationTrackingEnvironment(SequencedEvaluationEnvironment):
        def __init__(self) -> None:
            super().__init__(passing_attempt=1)
            self.evaluation_phases: list[EvaluationPhase] = []

        def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
            self.evaluation_phases.append(request.phase)
            return super().run_evaluation_phase(request)

    environment = EvaluationTrackingEnvironment()

    with pytest.raises(
        DiagnosticRunError,
        match="provider session continuity could not be proven",
    ):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="session-continuity-failure",
                scenario=scenario,
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=FaultingAgent(
                    AgentSessionContinuityError("provider session continuity could not be proven")
                ),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=environment,
                feedback_projector=SanitizedFailureFeedbackProjector(),
                recorder=recorder,
            )
        )

    assert EvaluationPhase.ATTEMPT not in environment.evaluation_phases
    assert environment.task_environment.closed is True
    incident = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
    )
    assert incident.kind is IncidentKind.INFRASTRUCTURE
    assert incident.actor is IncidentActor.INFRASTRUCTURE
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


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
        (
            synthetic_output_limit_error(),
            AgentPhaseTerminationReason.ERROR,
            AgentPhaseErrorKind.RESOURCE_LIMIT,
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


def test_abort_detaches_memory_bindings_then_reconciles_then_closes_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment(passing_attempt=1)
    events: list[str] = []

    class OrderedTaskEnvironment(FakeCodingTaskEnvironment):
        def detach_memory_mount_bindings(self, *, deadline_monotonic: float) -> None:
            assert deadline_monotonic > 0
            events.append("detach")

        def close(self) -> EnvironmentCloseResult:
            events.append("close")
            return super().close()

    environment.task_environment = OrderedTaskEnvironment()
    original_remove = MemoryStateMountApplier.remove

    def require_detached_environment_before_remove(self, cleanup, context):
        assert events == ["detach"]
        assert environment.task_environment.closed is False
        events.append("reconcile")
        return original_remove(self, cleanup, context)

    monkeypatch.setattr(
        MemoryStateMountApplier,
        "remove",
        require_detached_environment_before_remove,
    )

    with pytest.raises(DiagnosticRunError, match="synthetic control-plane failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "abort-close-before-cleanup",
                scenario,
                1,
                tmp_path / "work",
                policies,
                FaultingAgent(ExecutionEnvironmentError("synthetic control-plane failure")),
                SyntheticSetupMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    assert environment.task_environment.closed is True
    assert events == ["detach", "reconcile", "close"]
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)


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
    assert partial_attempts[0].candidate_evidence is not None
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
    def __init__(self, *, evidence_integrity: bool = True) -> None:
        super().__init__()
        self.evidence_integrity = evidence_integrity
        self.close_count = 0

    def close(self) -> EnvironmentCloseResult:
        self.close_count += 1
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
            evidence_integrity=self.evidence_integrity,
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
        self.task_environment = CloseFailingTaskEnvironment(evidence_integrity=False)


def test_finalization_infrastructure_failure_cannot_erase_sealed_exhaustion(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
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
    assert result.raw_coding_task_result == task_result
    assert result.raw_benchmark_run_outcome == run_outcome
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert (
        len(
            [
                envelope
                for envelope in recorder.envelopes
                if isinstance(envelope.payload, ScenarioRegressionLedger)
            ]
        )
        == 1
    )
    assert (
        len(
            [
                envelope
                for envelope in recorder.envelopes
                if isinstance(envelope.payload, MemoryAuditVerdict)
            ]
        )
        == 1
    )


def test_secondary_infrastructure_path_retains_later_scored_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    def reject_workspace_cleanup(self, cleanup, context):
        del self, cleanup, context
        raise MemoryContributionRemovalError(
            "synthetic managed surface divergence",
            attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
        )

    monkeypatch.setattr(WorkspaceOverlayApplier, "remove", reject_workspace_cleanup)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "exhausted-infra-then-cleanup-protocol",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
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
    cleanup_failure = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
        and isinstance(envelope.payload.failure, ProtocolFailed)
    )
    assert isinstance(task_result.outcome, ProtocolFailed)
    assert task_result.primary_failure_event_id == cleanup_failure.event_id
    assert result.raw_coding_task_result == task_result
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert result.memory_audit.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION


def test_later_harness_cleanup_failure_cannot_be_hidden_by_protocol_divergence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    def reject_state_mount_as_protocol(self, cleanup, context):
        del self, cleanup, context
        raise MemoryContributionRemovalError(
            "synthetic state mount divergence",
            attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
        )

    def fail_workspace_removal_in_harness(self, cleanup, context):
        del self, cleanup, context
        raise RuntimeError("synthetic harness removal failure")

    monkeypatch.setattr(MemoryStateMountApplier, "remove", reject_state_mount_as_protocol)
    monkeypatch.setattr(
        WorkspaceOverlayApplier,
        "remove",
        fail_workspace_removal_in_harness,
    )

    with pytest.raises(DiagnosticRunError, match="synthetic harness removal failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                "mixed-cleanup-attribution",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                SyntheticSetupMechanism(),
                SequencedEvaluationEnvironment(passing_attempt=1),
                SanitizedFailureFeedbackProjector(),
                recorder,
            )
        )

    cleanup = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryCleanupRecord)
    )
    assert cleanup.attribution is MemoryCleanupAttribution.HARNESS
    assert any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert not any(
        isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
        and isinstance(envelope.payload.failure, ProtocolFailed)
        for envelope in recorder.envelopes
    )
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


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


def test_mechanism_cleanup_failure_after_first_green_preserves_first_green(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    def refuse_workspace_cleanup(self, cleanup, context):
        del self, cleanup, context
        raise MemoryContributionRemovalError(
            "synthetic mechanism cleanup refusal",
            attribution=MemoryCleanupAttribution.MECHANISM,
        )

    monkeypatch.setattr(WorkspaceOverlayApplier, "remove", refuse_workspace_cleanup)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "first-green-then-mechanism-cleanup-failure",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    cleanup = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, MemoryCleanupRecord)
    )
    assert result.raw_coding_task_result.first_green_attempt == 1
    assert isinstance(result.raw_coding_task_result.outcome, MechanismFailed)
    assert result.raw_coding_task_result.outcome.phase is MechanismFailurePhase.CLEANUP
    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.MECHANISM
    assert result.disposition is BenchmarkRunDisposition.SCORED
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


def test_finalization_infrastructure_uncertainty_cannot_erase_sealed_exhaustion(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "exhausted-finalization-uncertain",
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

    task_result = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, CodingTaskResult)
    )
    incident = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
        and envelope.payload.kind is IncidentKind.INFRASTRUCTURE
    )
    assert isinstance(task_result.outcome, Exhausted)
    assert incident.evidence_integrity is False
    assert result.raw_coding_task_result == task_result
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)


def test_unproven_close_cannot_erase_sealed_protocol_failure(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = GuardDivergenceThenCloseFailureEnvironment()

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "protocol-then-close-infra",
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
    close_evidence = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, EnvironmentCloseEvidence)
    )
    assert isinstance(task_result.outcome, ProtocolFailed)
    assert task_result.outcome.actor is IncidentActor.CANDIDATE
    assert [incident.kind for incident in incidents] == [
        IncidentKind.PROTOCOL,
        IncidentKind.INFRASTRUCTURE,
    ]
    assert [incident.evidence_integrity for incident in incidents] == [True, False]
    assert close_evidence.evidence_integrity is False
    assert (
        close_evidence.resource_disposition is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    )
    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    terminal_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, TerminalCodingTaskFailureEvent)
    )
    close_index = payloads.index(close_evidence)
    secondary_incident_index = payloads.index(incidents[-1])
    result_index = payloads.index(task_result)
    seal_index = next(
        index for index, payload in enumerate(payloads) if isinstance(payload, PositionSealed)
    )
    assert terminal_index < close_index < secondary_incident_index < result_index < seal_index
    assert environment.task_environment.close_count == 1
    assert (
        sum(
            isinstance(payload, BenchmarkRunIncident)
            and payload.kind is IncidentKind.INFRASTRUCTURE
            for payload in payloads
        )
        == 1
    )
    assert not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)
    assert result.raw_coding_task_result == task_result
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert any(
        isinstance(envelope.payload, ScenarioRegressionLedger) for envelope in recorder.envelopes
    )
    assert any(isinstance(envelope.payload, MemoryAuditVerdict) for envelope in recorder.envelopes)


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


def test_stale_surface_observed_before_seal_fails_the_current_position(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    def leave_workspace_surface_installed(
        self,
        request,
        context,
    ) -> RemovedContribution:
        del self, context
        return RemovedContribution(request.cleanup_descriptor.contribution_id)

    monkeypatch.setattr(
        WorkspaceOverlayApplier,
        "remove",
        leave_workspace_surface_installed,
    )

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "stale-surface-between-tasks",
            scenario,
            None,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert isinstance(result.raw_coding_task_results[0].outcome, ProtocolFailed)
    assert isinstance(result.raw_coding_task_results[1].outcome, NotReached)
    assert isinstance(result.raw_benchmark_run_outcome, FailedAt)
    assert result.raw_benchmark_run_outcome.task_position == 1
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert recorder.reached_positions == (1,)
    assert [
        envelope.payload.task_position
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PositionReached)
    ] == [1]
    incident = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
        and envelope.payload.kind is IncidentKind.PROTOCOL
    )
    assert incident.kind is IncidentKind.PROTOCOL
    assert incident.earliest_affected_task_position == 1
    assert "task-position-overlay" in incident.reason


def test_candidate_root_divergence_between_positions_never_reaches_the_next_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    def reject_changed_candidate_root(self: WorkspaceManager) -> None:
        del self
        raise WorkspaceProtocolDivergence("canonical candidate root identity changed")

    monkeypatch.setattr(
        WorkspaceManager,
        "verify_ready_for_next_task",
        reject_changed_candidate_root,
    )

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "candidate-root-between-tasks",
            scenario,
            None,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert isinstance(result.raw_coding_task_results[0].outcome, Completed)
    assert isinstance(result.raw_coding_task_results[1].outcome, NotReached)
    assert isinstance(result.raw_benchmark_run_outcome, FailedBetweenPositions)
    assert result.raw_benchmark_run_outcome.after_task_position == 1
    assert result.raw_benchmark_run_outcome.before_task_position == 2
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert recorder.reached_positions == (1,)
    incident = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
        and envelope.payload.reason == "canonical candidate root identity changed"
    )
    assert incident.kind is IncidentKind.PROTOCOL
    assert incident.earliest_affected_task_position == 1


def test_continue_candidate_symlink_between_positions_is_scored_without_reaching_next_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    scenario = replace(scenario, code_state_policy=CodeStatePolicy.CONTINUE)
    recorder = RunRecorder(tmp_path / "run-records")
    original_verify = WorkspaceManager.verify_ready_for_next_task

    def inject_candidate_symlink_after_position_seal(
        self: WorkspaceManager,
    ) -> None:
        original_verify(self)
        outside = tmp_path / "late-boundary-target"
        outside.mkdir()
        (self.candidate_source / "late-boundary-link").symlink_to(
            outside,
            target_is_directory=True,
        )

    monkeypatch.setattr(
        WorkspaceManager,
        "verify_ready_for_next_task",
        inject_candidate_symlink_after_position_seal,
    )

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "continue-symlink-between-tasks",
            scenario,
            None,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            CountingMemoryMechanism(),
            SequencedEvaluationEnvironment(passing_attempt=1),
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    assert isinstance(result.raw_coding_task_results[0].outcome, Completed)
    assert isinstance(result.raw_coding_task_results[1].outcome, NotReached)
    assert isinstance(result.raw_benchmark_run_outcome, FailedBetweenPositions)
    assert result.raw_benchmark_run_outcome.after_task_position == 1
    assert result.raw_benchmark_run_outcome.before_task_position == 2
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert recorder.reached_positions == (1,)
    assert [
        envelope.payload.task_position
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PositionReached)
    ] == [1]
    assert [
        envelope.payload.task_position
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PositionSealed)
    ] == [1]


def test_earlier_attempt_protocol_failure_wins_over_later_cleanup_protocol_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")

    def leave_workspace_surface_installed(
        self,
        request,
        context,
    ) -> RemovedContribution:
        del self, context
        return RemovedContribution(request.cleanup_descriptor.contribution_id)

    monkeypatch.setattr(
        WorkspaceOverlayApplier,
        "remove",
        leave_workspace_surface_installed,
    )
    environment = AttemptGuardDivergenceEnvironment(
        GuardAssetDivergence.protected_visible_surface(
            "first protocol failure",
            actor=IncidentActor.CANDIDATE,
        )
    )

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            "attempt-protocol-then-cleanup-protocol",
            scenario,
            1,
            tmp_path / "work",
            policies,
            RecordingAgent(),
            SyntheticSetupMechanism(),
            environment,
            SanitizedFailureFeedbackProjector(),
            recorder,
        )
    )

    events = [
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
    ]
    assert len(events) == 2
    assert all(isinstance(event.failure, ProtocolFailed) for event in events)
    assert events[0].failure.actor is IncidentActor.CANDIDATE
    assert events[1].failure.actor is IncidentActor.UNKNOWN
    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.CANDIDATE
    assert result.raw_coding_task_result.primary_failure_event_id == events[0].event_id
    assert result.disposition is BenchmarkRunDisposition.SCORED
    assert any(isinstance(envelope.payload, PositionSealed) for envelope in recorder.envelopes)


def test_pause_observed_after_materialization_does_not_start_the_coding_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_signal = multiprocessing.get_context("fork").Event()
    environment = SequencedEvaluationEnvironment(passing_attempt=1)
    recorder = RunRecorder(tmp_path / "run-records")
    materialize = WorkspaceManager.materialize_coding_task

    def materialize_then_pause(self: WorkspaceManager, *, task_position: int):
        result = materialize(self, task_position=task_position)
        pause_signal.set()
        return result

    monkeypatch.setattr(
        WorkspaceManager,
        "materialize_coding_task",
        materialize_then_pause,
    )

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-after-materialization",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_signal,
            )
        )

    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    assert raised.value.evidence.seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK
    assert environment.open_count == 0
    assert not any(isinstance(payload, PositionReached) for payload in payloads)


def test_pause_winning_the_position_start_gate_records_no_coding_task_start(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_gate = PauseWinsAtomicBeginGate(pause_on_begin_call=1)
    environment = SequencedEvaluationEnvironment(passing_attempt=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-wins-position-gate",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_gate,
            )
        )

    assert pause_gate.begin_calls == 1
    assert raised.value.evidence.seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK
    assert environment.open_count == 0
    assert not any(isinstance(envelope.payload, PositionReached) for envelope in recorder.envelopes)


def test_pause_winning_the_attempt_start_gate_opens_no_attempt_lease(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_gate = PauseWinsAtomicBeginGate(pause_on_begin_call=2)
    environment = SequencedEvaluationEnvironment(passing_attempt=1)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-wins-attempt-gate",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_gate,
            )
        )

    assert pause_gate.begin_calls == 2
    assert raised.value.evidence.seam is BenchmarkRunPauseSeam.BEFORE_ATTEMPT
    assert raised.value.evidence.attempt_number == 1
    assert environment.task_environment.leases == []
    assert environment.task_environment.closed is True


def test_pause_between_attempts_seals_neutral_partial_evidence_without_a_run_outcome(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_signal = multiprocessing.get_context("fork").Event()
    environment = PauseAfterFirstAttemptEvaluationEnvironment(pause_signal)
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-between-attempts",
                scenario,
                1,
                tmp_path / "work",
                policies,
                RecordingAgent(),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_signal,
            )
        )

    pause = raised.value.evidence
    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    assert pause.seam is BenchmarkRunPauseSeam.BEFORE_ATTEMPT
    assert pause.target_task_position == 1
    assert pause.attempt_number == 2
    assert pause.isolation_proven is True
    assert len(environment.task_environment.leases) == 1
    assert environment.task_environment.finalization_count == 0
    assert environment.task_environment.closed is True
    assert pause == next(
        payload for payload in payloads if isinstance(payload, BenchmarkRunPauseEvidence)
    )
    request_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, BenchmarkRunPauseRequest)
    )
    cleanup_index = next(
        index for index, payload in enumerate(payloads) if isinstance(payload, MemoryCleanupRecord)
    )
    seal_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, BenchmarkRunPauseEvidence)
    )
    assert request_index < cleanup_index < seal_index
    assert any(isinstance(payload, MemoryCleanupRecord) for payload in payloads)
    close = next(payload for payload in payloads if isinstance(payload, EnvironmentCloseEvidence))
    assert close.environment_closed is True
    assert close.credential_state_destroyed is True
    assert any(isinstance(payload, PositionSealed) for payload in payloads)
    assert not any(
        isinstance(
            payload,
            (
                CodingTaskResult,
                RunAbort,
                TerminalCodingTaskFailureEvent,
                BenchmarkRunDisposition,
                CompletedBenchmarkRun,
                FailedAt,
                FailedBetweenPositions,
            ),
        )
        for payload in payloads
    )


def test_active_agent_pause_retains_revoked_grant_and_neutral_cleanup_evidence(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_signal = multiprocessing.get_context("fork").Event()
    environment = ActivePauseEnvironment()
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-active-agent",
                scenario,
                1,
                tmp_path / "work",
                policies,
                PauseDuringAgent(pause_signal),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_signal,
            )
        )

    pause = raised.value.evidence
    phase = pause.request.agent_phase_evidence
    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    assert pause.seam is BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE
    assert phase is not None
    assert phase.exit_reason is AgentPhaseExitReason.EXCEPTION
    assert phase.grant_state is AttemptGrantState.REVOKED
    assert phase.environment_quiescent is True
    assert pause.candidate_evidence is not None
    assert pause.candidate_evidence.attempt_id == phase.attempt_id
    assert pause.isolation_proven is True
    assert environment.task_environment.closed is True
    assert not any(isinstance(payload, AttemptRecord) for payload in payloads)
    marker_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, BenchmarkRunPauseRequest)
    )
    candidate_index = next(
        index
        for index, payload in enumerate(payloads)
        if isinstance(payload, AttemptCandidateEvidence)
    )
    cleanup_index = next(
        index for index, payload in enumerate(payloads) if isinstance(payload, MemoryCleanupRecord)
    )
    assert marker_index < candidate_index < cleanup_index
    assert not any(
        isinstance(
            payload,
            (
                CodingTaskResult,
                RunAbort,
                TerminalCodingTaskFailureEvent,
                BenchmarkRunDisposition,
            ),
        )
        for payload in payloads
    )


def test_active_pause_candidate_seal_failure_stays_neutral_and_still_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_signal = multiprocessing.get_context("fork").Event()
    environment = ActivePauseEnvironment()
    recorder = RunRecorder(tmp_path / "run-records")

    def reject_partial_candidate_evidence(self, **kwargs):
        del self, kwargs
        raise CandidateEvidenceError("synthetic partial candidate seal failure")

    monkeypatch.setattr(
        RunRecorder,
        "seal_candidate_evidence",
        reject_partial_candidate_evidence,
    )

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-active-agent-candidate-unproven",
                scenario,
                1,
                tmp_path / "work",
                policies,
                PauseDuringAgent(pause_signal),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_signal,
            )
        )

    pause = raised.value.evidence
    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    assert pause.seam is BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE
    assert pause.candidate_evidence is None
    assert pause.evidence_integrity is False
    assert pause.isolation_proven is False
    assert environment.task_environment.closed is True
    assert any(isinstance(payload, MemoryCleanupRecord) for payload in payloads)
    assert any(isinstance(payload, EnvironmentCloseEvidence) for payload in payloads)
    assert not any(isinstance(payload, (RunAbort, BenchmarkRunDisposition)) for payload in payloads)


def test_active_pause_close_failure_stays_neutral_and_still_cleans_up(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    pause_signal = multiprocessing.get_context("fork").Event()
    environment = ActivePauseCloseFailureEnvironment()
    recorder = RunRecorder(tmp_path / "run-records")

    with pytest.raises(DiagnosticRunPaused) as raised:
        execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                "pause-active-agent-close-unproven",
                scenario,
                1,
                tmp_path / "work",
                policies,
                PauseDuringAgent(pause_signal),
                CountingMemoryMechanism(),
                environment,
                SanitizedFailureFeedbackProjector(),
                recorder,
                pause_signal=pause_signal,
            )
        )

    pause = raised.value.evidence
    payloads = tuple(envelope.payload for envelope in recorder.envelopes)
    assert pause.seam is BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE
    assert pause.request.agent_phase_evidence is None
    assert pause.candidate_evidence is None
    assert pause.evidence_integrity is False
    assert pause.isolation_proven is False
    assert environment.task_environment.closed is True
    assert any(isinstance(payload, MemoryCleanupRecord) for payload in payloads)
    assert any(isinstance(payload, EnvironmentCloseEvidence) for payload in payloads)
    assert not any(
        isinstance(
            payload,
            (
                CodingTaskResult,
                RunAbort,
                TerminalCodingTaskFailureEvent,
                BenchmarkRunDisposition,
            ),
        )
        for payload in payloads
    )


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
