from __future__ import annotations

import json
from dataclasses import dataclass, replace
from queue import Empty, Queue

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticControlCompletion,
    DiagnosticControlStep,
    DiagnosticControlStepStatus,
    DiagnosticEventSink,
    DiagnosticExecutionFailureKind,
    DiagnosticStopLifecycleEvidence,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_liveness import (
    TrustedProgressEvent,
    TrustedProgressKind,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationControlStep,
    LearningOperationControlStepEvidence,
    LearningOperationControlStepStatus,
    LearningOperationPhase,
    LearningOperationStopLifecycleEvidence,
)
from agent_memory_lab.execution.learning_production_adapters import (
    SupervisedLearningOperationBlocked,
    SupervisedLearningOperationFailed,
    SupervisedLearningOperationStopped,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    CandidateDiagnosticEvidence,
    DiagnosticEvaluationEvidence,
    LearningActivePositionEvidence,
    LearningCaptureEvidence,
    LearningCaptureRequest,
    LearningDiagnosticAttemptRequest,
    LearningEvaluationRunner,
    LearningFinalizationFailureReason,
    LearningMemoryCleanupFailureReason,
    LearningPositionCloseEvidence,
    LearningPositionOpenFailed,
    LearningPositionOpenRequest,
    LearningPositionStopReason,
    LearningSequenceFinished,
    LearningSequencePartial,
    LearningSignalObservation,
    LearningSignalTrace,
    LearningTaskVerdict,
    summarize_learning_sequence,
)
from agent_memory_lab.experiment_orchestrator.learning_evidence_encoder import (
    encode_learning_sequence_partial,
    seal_learning_position_result,
    seal_learning_sequence_finished,
    seal_learning_sequence_partial,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    EVALUATION_REUSE_POLICY_ID,
    LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION,
    TIMING_EVIDENCE_SCHEMA_ID,
    LearningProtocolManifest,
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_status import (
    LearningStatusWireError,
    build_learning_execution_status,
    build_learning_run_observability_projection,
)
from agent_memory_lab.models.experiment import (
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
)
from agent_memory_lab.models.learning_evidence import (
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
    ReusedTiming,
)
from agent_memory_lab.models.learning_execution import (
    LearningPartialReason,
    LearningPartialSubreason,
)
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartition,
    EvaluationPartitionStatus,
    EvaluationPartitionVerdict,
    StructuredDiagnosticFeedback,
)
from agent_memory_lab.models.learning_plan import LearningPositionPlan, LearningRunPlan
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
)
from agent_memory_lab.models.policies import PhaseDeadlinePolicy

LEARNING_PHASE_DEADLINES = PhaseDeadlinePolicy(
    agent_phase_close_timeout_seconds=120,
    memory_setup_timeout_seconds=900,
    evaluation_invocation_timeout_seconds=1800,
    evaluation_phase_timeout_seconds=3780,
    evaluation_overhead_margin_seconds=180,
    finalization_timeout_seconds=180,
    memory_cleanup_timeout_seconds=180,
    environment_close_timeout_seconds=120,
)


def timing(evidence_id: str, start: float) -> MeasuredTiming:
    return MeasuredTiming(
        evidence_id=evidence_id,
        clock_domain_id="fake-monotonic",
        started_monotonic=start,
        ended_monotonic=start + 1.0,
        duration_seconds=1.0,
    )


class ImmediateControlOperation:
    def __init__(self, step: DiagnosticControlStep) -> None:
        self.step = step

    def wait(self, timeout_seconds: float) -> DiagnosticControlCompletion:
        assert timeout_seconds > 0
        return DiagnosticControlCompletion(self.step)


class ImmediateDiagnosticHandle:
    def __init__(self, session, request) -> None:
        self.session = session
        self.request = request

    def start_async(self, events: DiagnosticEventSink) -> None:
        events.candidate_completed(self.session.run_diagnostic_attempt(self.request))

    def begin_revoke(self) -> ImmediateControlOperation:
        return ImmediateControlOperation(DiagnosticControlStep.REVOKE)

    def begin_stop(self) -> ImmediateControlOperation:
        return ImmediateControlOperation(DiagnosticControlStep.STOP)

    def begin_reap(self) -> ImmediateControlOperation:
        return ImmediateControlOperation(DiagnosticControlStep.REAP)

    def begin_drain(self) -> ImmediateControlOperation:
        return ImmediateControlOperation(DiagnosticControlStep.DRAIN)


class ManualClock:
    def __init__(self, initial: float = 0.0) -> None:
        self.value = initial

    def __call__(self) -> float:
        return self.value


class DeadlineAdvancingWaiter:
    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock

    def wait(self, events: Queue[object], timeout_seconds: float) -> object | None:
        try:
            return events.get_nowait()
        except Empty:
            self.clock.value += timeout_seconds
            return None


class TrustedProgressUntilAbsoluteWaiter:
    """Keep inactivity live, then let the immutable absolute deadline win."""

    def __init__(
        self,
        clock: ManualClock,
        handle: NeverCompletingDiagnosticHandle,
    ) -> None:
        self.clock = clock
        self.handle = handle

    def wait(self, events: Queue[object], timeout_seconds: float) -> object | None:
        absolute_deadline = 1900.0
        if self.clock.value + timeout_seconds >= absolute_deadline:
            self.clock.value = absolute_deadline
            return None
        self.clock.value += min(timeout_seconds, 500.0)
        assert self.handle.events is not None
        self.handle.events.trusted_progress(
            TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
        )
        return events.get_nowait()


class NeverCompletingDiagnosticHandle:
    def __init__(self, *, blocked_step: DiagnosticControlStep | None = None) -> None:
        self.blocked_step = blocked_step
        self.calls: list[DiagnosticControlStep] = []
        self.events: DiagnosticEventSink | None = None

    def start_async(self, events: DiagnosticEventSink) -> None:
        self.events = events

    def _begin(self, step: DiagnosticControlStep):
        self.calls.append(step)
        if step is self.blocked_step:
            return UnprovenControlOperation()
        return ImmediateControlOperation(step)

    def begin_revoke(self):
        return self._begin(DiagnosticControlStep.REVOKE)

    def begin_stop(self):
        return self._begin(DiagnosticControlStep.STOP)

    def begin_reap(self):
        return self._begin(DiagnosticControlStep.REAP)

    def begin_drain(self):
        return self._begin(DiagnosticControlStep.DRAIN)


class FailingDiagnosticHandle:
    def __init__(
        self,
        failure_kind: DiagnosticExecutionFailureKind,
        candidate_snapshot_failure_reason: (DiagnosticCandidateSnapshotFailureReason | None) = None,
    ) -> None:
        self.failure_kind = failure_kind
        self.candidate_snapshot_failure_reason = candidate_snapshot_failure_reason

    def start_async(self, events: DiagnosticEventSink) -> None:
        events.candidate_failed(
            self.failure_kind,
            candidate_snapshot_failure_reason=(self.candidate_snapshot_failure_reason),
        )

    def begin_revoke(self):
        raise AssertionError("completed failure must not enter stop control")

    def begin_stop(self):
        raise AssertionError("completed failure must not enter stop control")

    def begin_reap(self):
        raise AssertionError("completed failure must not enter stop control")

    def begin_drain(self):
        raise AssertionError("completed failure must not enter stop control")


class UnprovenControlOperation:
    def wait(self, timeout_seconds: float) -> None:
        assert timeout_seconds > 0
        return None


@dataclass
class FakePositionSession:
    request: LearningPositionOpenRequest
    candidate_trees: tuple[str, ...]
    close_safe: bool = True
    delta_bases: tuple[str, ...] | None = None
    memory_use: tuple[bool, tuple[str, ...], tuple[str, ...]] = (False, (), ())

    def __post_init__(self) -> None:
        self.session_id = f"session-position-{self.request.task_position}"
        self.provider_session_generation = self.request.task_position
        self.attempt_requests = []
        self.capture_requests: list[LearningCaptureRequest] = []
        self.closed = False
        self.close_calls = 0
        self.close_diagnostic_lifecycles: list[DiagnosticStopLifecycleEvidence | None] = []
        self.terminal_memory_state_sha256 = self.request.prior_memory_state_sha256 or "1" * 64

    @staticmethod
    def semantic_commitment() -> EvaluationSemanticCommitment:
        return EvaluationSemanticCommitment(
            evaluator_id="learning-evaluator",
            evaluator_runtime_sha256="e" * 64,
            evaluator_configuration_sha256="e" * 64,
            invocation_plan_sha256="e" * 64,
            authoritative_guard_assets_sha256="e" * 64,
            evaluation_request_context_sha256="e" * 64,
        )

    def run_diagnostic_attempt(self, request):
        self.attempt_requests.append(request)
        tree = self.candidate_trees[request.attempt_number - 1]
        if self.delta_bases is not None:
            delta_base = self.delta_bases[request.attempt_number - 1]
        elif request.attempt_number == 1:
            delta_base = "0" * 64
        else:
            delta_base = self.candidate_trees[request.attempt_number - 2]
        return CandidateDiagnosticEvidence(
            attempt_id=request.attempt_id,
            task_position=request.task_position,
            attempt_number=request.attempt_number,
            agent_session_id=self.session_id,
            provider_session_generation=self.request.task_position,
            memory_state_at_session_start_sha256=(self.request.prior_memory_state_sha256),
            candidate_evidence_id=f"candidate:{request.attempt_id}",
            delta_base_tree_sha256=delta_base,
            evaluator_snapshot_tree_sha256=tree,
            candidate_snapshot_frozen=True,
            agent_write_grant_revoked=True,
            semantic_commitment=self.semantic_commitment(),
            timing=timing(f"agent:{request.attempt_id}", request.attempt_number * 10.0),
            reasoning_effort=request.phase_policy.effort,
            absolute_timeout_seconds=request.phase_policy.absolute_timeout_seconds,
            no_progress_timeout_seconds=request.phase_policy.no_progress_timeout_seconds,
            memory_use_observed=self.memory_use[0],
            recalled_capture_ids=self.memory_use[1],
            applied_capture_ids=self.memory_use[2],
        )

    def start_diagnostic_attempt(self, request):
        return ImmediateDiagnosticHandle(self, request)

    def run_learning_capture(self, request: LearningCaptureRequest) -> LearningCaptureEvidence:
        self.capture_requests.append(request)
        tree = self.candidate_trees[len(self.attempt_requests) - 1]
        evidence = LearningCaptureEvidence(
            capture_id=request.capture_id,
            task_position=request.task_position,
            source_attempt_id=request.source_attempt_id,
            source_feedback_id=request.source_feedback_id,
            agent_session_id=self.session_id,
            read_only_workspace_lease_id=(request.read_only_workspace_lease.lease_id),
            read_only_workspace_enforcement_evidence_id=(
                request.read_only_workspace_lease.enforcement_evidence_id
            ),
            read_only_workspace_lease_activated_before_agent=True,
            candidate_write_capability_absent_throughout=True,
            candidate_write_attempt_count=0,
            read_only_workspace_lease_closed=True,
            candidate_tree_before_sha256=tree,
            candidate_tree_after_sha256=tree,
            memory_before_sha256="1" * 64,
            memory_after_sha256="2" * 64,
            timing=timing(f"capture:{request.capture_id}", 80.0),
            reasoning_effort=request.phase_policy.effort,
            absolute_timeout_seconds=request.phase_policy.absolute_timeout_seconds,
            grant_revoked=True,
            process_reaped=True,
            streams_drained=True,
        )
        self.terminal_memory_state_sha256 = evidence.memory_after_sha256
        return evidence

    def close(
        self,
        diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None = None,
    ) -> LearningPositionCloseEvidence:
        self.close_calls += 1
        self.close_diagnostic_lifecycles.append(diagnostic_stop_lifecycle)
        self.closed = True
        if diagnostic_stop_lifecycle is None:
            agent_close_facts = (True, True, True, True, True)
        else:
            statuses = {step.step: step.status for step in diagnostic_stop_lifecycle.steps}
            agent_close_facts = (
                diagnostic_stop_lifecycle.completed,
                statuses[DiagnosticControlStep.REVOKE] is DiagnosticControlStepStatus.COMPLETED,
                statuses[DiagnosticControlStep.STOP] is DiagnosticControlStepStatus.COMPLETED,
                statuses[DiagnosticControlStep.REAP] is DiagnosticControlStepStatus.COMPLETED,
                statuses[DiagnosticControlStep.DRAIN] is DiagnosticControlStepStatus.COMPLETED,
            )
        return LearningPositionCloseEvidence(
            task_position=self.request.task_position,
            agent_session_id=self.session_id,
            terminal_memory_state_sha256=self.terminal_memory_state_sha256,
            agent_phase_close_completed=agent_close_facts[0],
            agent_write_grant_revoked=agent_close_facts[1],
            agent_process_stopped=agent_close_facts[2],
            agent_process_reaped=agent_close_facts[3],
            agent_streams_drained=agent_close_facts[4],
            finalization_completed=True,
            finalization_failure_reason=LearningFinalizationFailureReason.NONE,
            memory_cleanup_completed=self.close_safe,
            environment_closed=self.close_safe,
            credential_state_destroyed=self.close_safe,
            isolation_proven=self.close_safe,
            diagnostic_stop_lifecycle_reused=(diagnostic_stop_lifecycle is not None),
            timing=MeasuredTiming(
                evidence_id=f"close:position-{self.request.task_position}",
                clock_domain_id="fake-monotonic",
                started_monotonic=(90.0 if diagnostic_stop_lifecycle is None else 91.0),
                ended_monotonic=94.0,
                duration_seconds=(4.0 if diagnostic_stop_lifecycle is None else 3.0),
            ),
            agent_phase_close_timing=(
                timing(
                    f"agent-close:position-{self.request.task_position}",
                    90.0,
                )
                if diagnostic_stop_lifecycle is None
                else ReusedTiming(
                    evidence_id=(f"agent-close-reuse:position-{self.request.task_position}"),
                    source_evidence_id=diagnostic_stop_lifecycle.evidence_id,
                )
            ),
            finalization_timing=timing(f"finalize:position-{self.request.task_position}", 91.0),
            memory_cleanup_timing=timing(
                f"memory-cleanup:position-{self.request.task_position}", 92.0
            ),
            environment_close_timing=timing(
                f"environment-close:position-{self.request.task_position}", 93.0
            ),
            credential_destruction_evidence_id=(
                f"credential-destroyed:position-{self.request.task_position}"
            ),
            isolation_evidence_id=f"isolation:position-{self.request.task_position}",
        )


class FakeSessionFactory:
    def __init__(
        self,
        trees_by_position: dict[int, tuple[str, ...]],
        *,
        close_safe=True,
        delta_bases_by_position: dict[int, tuple[str, ...]] | None = None,
        memory_use_by_position: dict[
            int,
            tuple[bool, tuple[str, ...], tuple[str, ...]],
        ]
        | None = None,
    ) -> None:
        self.trees_by_position = trees_by_position
        self.close_safe = close_safe
        self.delta_bases_by_position = delta_bases_by_position or {}
        self.memory_use_by_position = memory_use_by_position or {}
        self.open_requests: list[LearningPositionOpenRequest] = []
        self.sessions: list[FakePositionSession] = []

    def open_position(self, request: LearningPositionOpenRequest) -> FakePositionSession:
        self.open_requests.append(request)
        session = FakePositionSession(
            request,
            self.trees_by_position[request.task_position],
            close_safe=self.close_safe,
            delta_bases=self.delta_bases_by_position.get(request.task_position),
            memory_use=self.memory_use_by_position.get(
                request.task_position,
                (False, (), ()),
            ),
        )
        self.sessions.append(session)
        return session


class FakeEvaluator:
    def __init__(self, passing_attempts: set[tuple[int, int]]) -> None:
        self.passing_attempts = passing_attempts
        self.calls: list[CandidateDiagnosticEvidence] = []

    def evaluate(self, candidate: CandidateDiagnosticEvidence) -> DiagnosticEvaluationEvidence:
        self.calls.append(candidate)
        passed = (candidate.task_position, candidate.attempt_number) in self.passing_attempts
        feedback_payload = None
        if not passed:
            feedback_payload = StructuredDiagnosticFeedback(
                source_attempt_id=candidate.attempt_id,
                task_position=candidate.task_position,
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
        return DiagnosticEvaluationEvidence(
            evaluation_id=f"evaluation:{candidate.attempt_id}",
            source_attempt_id=candidate.attempt_id,
            task_position=candidate.task_position,
            evaluator_snapshot_tree_sha256=candidate.evaluator_snapshot_tree_sha256,
            target_passed=passed,
            regression_passed=True,
            infrastructure_failure=False,
            semantic_commitment=candidate.semantic_commitment,
            timing=timing(f"evaluation:{candidate.attempt_id}", 40.0),
            feedback_payload=feedback_payload,
            feedback_projection_timing=(
                NotRunTiming(
                    evidence_id=f"feedback-projection:{candidate.attempt_id}",
                    reason_code=NotRunReasonCode.TASK_PASSED,
                )
                if passed
                else timing(
                    f"feedback-projection:{candidate.attempt_id}",
                    42.0,
                )
            ),
        )


class FailedOperationEvaluator(FakeEvaluator):
    def evaluate(self, candidate: CandidateDiagnosticEvidence) -> DiagnosticEvaluationEvidence:
        self.calls.append(candidate)
        raise SupervisedLearningOperationFailed(
            phase=LearningOperationPhase.EVALUATION,
            lifecycle=None,
            message="payload-free evaluation operation failure",
            clock_domain_id="fake-monotonic",
            started_monotonic=40.0,
            terminal_monotonic=41.0,
            deadline_monotonic=100.0,
        )


def run_plan(task_count: int) -> LearningRunPlan:
    return LearningRunPlan(
        run_id="run-1",
        planned_ordinal=1,
        scenario_id="scenario-1",
        scenario_content_sha256="a" * 64,
        coding_agent_id="codex",
        variant_id="ai-wiki",
        mechanism_id="ai-wiki",
        repetition=1,
        positions=tuple(
            LearningPositionPlan(
                task_position=position,
                coding_task_id=f"task-{position}",
                evaluation_semantic_commitment=FakePositionSession.semantic_commitment(),
            )
            for position in range(1, task_count + 1)
        ),
    )


def execute_learning(factory: FakeSessionFactory, evaluator: FakeEvaluator, task_count: int):
    plan = run_plan(task_count)
    return LearningEvaluationRunner(
        protocol_manifest=protocol_manifest(plan),
        run_id=plan.run_id,
        session_factory=factory,
        evaluator=evaluator,
    ).run()


def test_evaluation_operation_failure_keeps_operation_typed_reason() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FailedOperationEvaluator(set()),
        1,
    )

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.EVALUATION_OPERATION_FAILED
    assert result.active_position_evidence.active_candidate is not None
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe


def protocol_manifest(plan: LearningRunPlan) -> LearningProtocolManifest:
    return LearningProtocolManifest(
        schema_version=LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION,
        suite_id="learning-v1",
        suite_version="1.0.0",
        suite_content_sha256="b" * 64,
        scoring_protocol_id="evaluation-driven-learning-v1",
        coding_agent_ids=(plan.coding_agent_id,),
        runs=(plan,),
        lane_protocol=FormalExecutionLaneProtocol(
            dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
            max_concurrent_benchmark_runs=1,
            max_concurrent_per_lane=1,
            strict_serial_per_provider=True,
            lanes=(
                FormalExecutionLane(
                    lane_id=f"lane:codex:{plan.coding_agent_id}",
                    lane_ordinal=1,
                    coding_agent_id=plan.coding_agent_id,
                    provider_id="codex",
                    ordered_run_ids=(plan.run_id,),
                ),
            ),
        ),
        learning_policy=CANONICAL_LEARNING_V1_POLICY,
        phase_deadline_policy=LEARNING_PHASE_DEADLINES,
        runtime_bindings=(),
        capture_prompt_sha256=LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
        evaluation_reuse_policy_id=EVALUATION_REUSE_POLICY_ID,
        timing_evidence_schema_id=TIMING_EVIDENCE_SCHEMA_ID,
    )


def test_three_failed_diagnostics_publish_final_feedback_then_capture_once() -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    evaluator = FakeEvaluator(set())

    result = execute_learning(factory, evaluator, 1)

    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    assert position.verdict is LearningTaskVerdict.UNSOLVED
    assert [attempt.attempt_number for attempt in position.attempts] == [1, 2, 3]
    assert all(attempt.feedback is not None for attempt in position.attempts)
    assert all(
        type(attempt.feedback_projection_timing) is MeasuredTiming for attempt in position.attempts
    )
    assert all(
        type(attempt.feedback.payload) is StructuredDiagnosticFeedback
        for attempt in position.attempts
        if attempt.feedback is not None
    )
    rendered = position.attempts[0].feedback.payload.rendered_text
    assert "Target checks did not pass" in rendered
    assert "Regression checks passed" in rendered
    assert "test_" not in rendered
    assert position.capture is not None
    assert position.capture_timing == position.capture.timing
    assert position.capture.source_attempt_id == position.attempts[-1].attempt_id
    assert position.capture.source_feedback_id == position.attempts[-1].feedback.feedback_id
    assert len(factory.sessions[0].capture_requests) == 1
    capture_request = factory.sessions[0].capture_requests[0]
    assert capture_request.phase_policy.effort.value == "low"
    assert capture_request.phase_policy.absolute_timeout_seconds == 90
    assert capture_request.read_only_workspace_lease.agent_session_id == (
        factory.sessions[0].session_id
    )
    assert capture_request.read_only_workspace_lease.candidate_workspace_read_only
    assert capture_request.read_only_workspace_lease.candidate_write_grant_revoked
    assert position.capture.read_only_workspace_lease_id == (
        capture_request.read_only_workspace_lease.lease_id
    )
    assert position.capture.read_only_workspace_enforcement_evidence_id == (
        capture_request.read_only_workspace_lease.enforcement_evidence_id
    )
    assert factory.sessions[0].capture_requests[0].feedback is position.attempts[-1].feedback
    capture_input = factory.sessions[0].capture_requests[0].input_text
    assert "Target checks did not pass" in capture_input
    assert "Make at most one durable-memory update" in capture_input
    assert "terminate immediately" in capture_input
    assert "test_" not in capture_input
    assert factory.sessions[0].closed is True
    contradictory_close = replace(
        position.close_evidence,
        diagnostic_stop_lifecycle_reused=True,
        timing=replace(
            position.close_evidence.timing,
            started_monotonic=91.0,
            duration_seconds=3.0,
        ),
        agent_phase_close_timing=ReusedTiming(
            evidence_id="agent-close-reuse:contradictory-completed-position",
            source_evidence_id="diagnostic-stop-lifecycle:absent",
        ),
    )
    with pytest.raises(ValueError, match="completed position"):
        replace(position, close_evidence=contradictory_close)

    for field_name in (
        "agent_phase_close_completed",
        "agent_write_grant_revoked",
        "agent_process_stopped",
        "agent_process_reaped",
        "agent_streams_drained",
    ):
        with pytest.raises(ValueError, match="continuation-safe close evidence"):
            replace(
                position,
                close_evidence=replace(
                    position.close_evidence,
                    **{field_name: False},
                ),
            )


def test_memory_cleanup_failure_reasons_are_typed_canonical_and_failure_only() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )

    assert type(result) is LearningSequenceFinished
    close = result.positions[0].close_evidence
    mount_failure = LearningMemoryCleanupFailureReason.MOUNT_DETACH_FAILED
    deadline_failure = LearningMemoryCleanupFailureReason.DEADLINE_EXCEEDED

    with pytest.raises(ValueError, match="completed memory cleanup"):
        replace(close, memory_cleanup_failure_reasons=(mount_failure,))
    with pytest.raises(ValueError, match="exact typed tuple"):
        replace(
            close,
            memory_cleanup_completed=False,
            memory_cleanup_failure_reasons=[mount_failure],  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="unique and canonical"):
        replace(
            close,
            memory_cleanup_completed=False,
            memory_cleanup_failure_reasons=(deadline_failure, mount_failure),
        )
    with pytest.raises(ValueError, match="unique and canonical"):
        replace(
            close,
            memory_cleanup_completed=False,
            memory_cleanup_failure_reasons=(mount_failure, mount_failure),
        )


def test_memory_cleanup_failure_reason_reaches_sanitized_observability() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )

    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    unsafe_close = replace(
        position.close_evidence,
        memory_cleanup_completed=False,
        isolation_proven=False,
        memory_cleanup_failure_reasons=(
            LearningMemoryCleanupFailureReason.RECONCILIATION_HARNESS_FAILED,
        ),
    )
    partial = LearningSequencePartial(
        run_id=result.run_id,
        run_plan_sha256=result.run_plan_sha256,
        completed_positions=(),
        active_task_position=1,
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=unsafe_close,
        active_position_evidence=LearningActivePositionEvidence(
            task_position=1,
            attempts=position.attempts,
            active_candidate=None,
            diagnostic_stop=None,
            capture=position.capture,
        ),
    )

    projection = build_learning_run_observability_projection(partial)

    assert projection.partial_subreason is not None
    assert projection.partial_subreason.value == "reconciliation_harness_failed"


def test_completed_status_rejects_capture_policy_drift() -> None:
    plan = run_plan(1)
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )

    assert type(result) is LearningSequenceFinished
    capture = result.positions[0].capture
    assert capture is not None
    object.__setattr__(capture, "absolute_timeout_seconds", 999)

    with pytest.raises(LearningStatusWireError, match="manifest"):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(result,),
        )


def _as_infrastructure_failure(attempt):
    assert attempt.evaluation is not None
    feedback_timing = NotRunTiming(
        evidence_id=f"feedback-projection:{attempt.attempt_id}",
        reason_code=NotRunReasonCode.INFRASTRUCTURE_FAILURE,
    )
    return replace(
        attempt,
        evaluation=replace(
            attempt.evaluation,
            target_passed=False,
            regression_passed=False,
            infrastructure_failure=True,
            feedback_payload=None,
            feedback_projection_timing=feedback_timing,
        ),
        evaluation_reuse=None,
        feedback=None,
        feedback_projection_timing=feedback_timing,
    )


def test_completed_position_cannot_conceal_evaluator_infrastructure_failure() -> None:
    finished = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )

    assert type(finished) is LearningSequenceFinished
    position = finished.positions[0]
    first, second, third = position.attempts

    with pytest.raises(
        ValueError,
        match="completed position cannot contain evaluator infrastructure failure",
    ):
        replace(
            position,
            attempts=(_as_infrastructure_failure(first), second, third),
        )


def test_terminal_evaluation_outcome_cannot_have_follow_on_partial_work() -> None:
    unsolved = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    solved = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )

    assert type(unsolved) is LearningSequenceFinished
    assert type(solved) is LearningSequenceFinished
    first, second, third = unsolved.positions[0].attempts
    passing_attempt = solved.positions[0].attempts[0]

    with pytest.raises(ValueError, match="terminal evaluation Attempt must be final"):
        LearningActivePositionEvidence(
            task_position=1,
            attempts=(_as_infrastructure_failure(first), second),
            active_candidate=None,
            diagnostic_stop=None,
            capture=None,
        )

    with pytest.raises(ValueError, match="terminal evaluation cannot have follow-on work"):
        LearningActivePositionEvidence(
            task_position=1,
            attempts=(passing_attempt,),
            active_candidate=second.candidate,
            diagnostic_stop=None,
            capture=None,
        )

    with pytest.raises(ValueError, match="terminal evaluation cannot have follow-on work"):
        LearningActivePositionEvidence(
            task_position=1,
            attempts=(first, second, _as_infrastructure_failure(third)),
            active_candidate=None,
            diagnostic_stop=None,
            capture=unsolved.positions[0].capture,
        )


def test_partial_failure_code_cross_binds_terminal_evaluation_outcome() -> None:
    unsolved = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    solved = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )

    assert type(unsolved) is LearningSequenceFinished
    assert type(solved) is LearningSequenceFinished
    first, second, third = unsolved.positions[0].attempts
    infrastructure_prefix = LearningActivePositionEvidence(
        task_position=1,
        attempts=(first, second, _as_infrastructure_failure(third)),
        active_candidate=None,
        diagnostic_stop=None,
        capture=None,
    )
    infrastructure_partial = LearningSequencePartial(
        run_id=unsolved.run_id,
        run_plan_sha256=unsolved.run_plan_sha256,
        completed_positions=(),
        active_task_position=1,
        failure_code=LearningPartialReason.EVALUATION_INFRASTRUCTURE_FAILURE,
        close_evidence=unsolved.positions[0].close_evidence,
        active_position_evidence=infrastructure_prefix,
    )
    assert infrastructure_partial.formal_score_allowed is False

    with pytest.raises(ValueError, match="failure reason must bind terminal infrastructure"):
        replace(
            infrastructure_partial,
            failure_code=LearningPartialReason.LEARNING_POSITION_FAILED,
        )

    passing_prefix = LearningActivePositionEvidence(
        task_position=1,
        attempts=(solved.positions[0].attempts[0],),
        active_candidate=None,
        diagnostic_stop=None,
        capture=None,
    )
    close_unproven = LearningSequencePartial(
        run_id=solved.run_id,
        run_plan_sha256=solved.run_plan_sha256,
        completed_positions=(),
        active_task_position=1,
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=None,
        active_position_evidence=passing_prefix,
    )
    assert close_unproven.formal_score_allowed is False

    with pytest.raises(ValueError, match="close-unproven reason requires unproven close"):
        replace(
            close_unproven,
            close_evidence=solved.positions[0].close_evidence,
        )

    with pytest.raises(ValueError, match="passing terminal Attempt requires close failure"):
        replace(
            close_unproven,
            failure_code=LearningPartialReason.EVALUATION_INFRASTRUCTURE_FAILURE,
        )

    ordinary_prefix = LearningActivePositionEvidence(
        task_position=1,
        attempts=(first,),
        active_candidate=None,
        diagnostic_stop=None,
        capture=None,
    )
    with pytest.raises(ValueError, match="requires a terminal infrastructure failure"):
        replace(
            infrastructure_partial,
            active_position_evidence=ordinary_prefix,
        )

    unsafe_close = replace(
        unsolved.positions[0].close_evidence,
        memory_cleanup_completed=False,
    )
    with pytest.raises(ValueError, match="unsafe close requires close-unproven reason"):
        replace(infrastructure_partial, close_evidence=unsafe_close)
    with pytest.raises(ValueError, match="requires close evidence or close failure"):
        replace(infrastructure_partial, close_evidence=None)


def test_partial_failure_reason_cross_binds_the_evidence_phase() -> None:
    finished = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )

    assert type(finished) is LearningSequenceFinished
    position = finished.positions[0]
    assert position.capture is not None
    captured = LearningActivePositionEvidence(
        task_position=1,
        attempts=position.attempts,
        active_candidate=None,
        diagnostic_stop=None,
        capture=position.capture,
    )
    close_partial = LearningSequencePartial(
        run_id=finished.run_id,
        run_plan_sha256=finished.run_plan_sha256,
        completed_positions=(),
        active_task_position=1,
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=None,
        active_position_evidence=captured,
    )
    for concealed_reason in (
        LearningPartialReason.CANDIDATE_LINEAGE_INVALID,
        LearningPartialReason.POSITION_OPEN_FAILED,
        LearningPartialReason.CAPTURE_EVIDENCE_INVALID,
    ):
        with pytest.raises(ValueError, match="capture evidence requires close failure"):
            replace(close_partial, failure_code=concealed_reason)

    capture_invalid = LearningSequencePartial(
        run_id=finished.run_id,
        run_plan_sha256=finished.run_plan_sha256,
        completed_positions=(),
        active_task_position=1,
        failure_code=LearningPartialReason.CAPTURE_EVIDENCE_INVALID,
        close_evidence=position.close_evidence,
        active_position_evidence=replace(captured, capture=None),
    )
    with pytest.raises(ValueError, match="complete failed Attempt prefix"):
        replace(
            capture_invalid,
            active_position_evidence=LearningActivePositionEvidence(
                task_position=1,
                attempts=(position.attempts[0],),
                active_candidate=None,
                diagnostic_stop=None,
                capture=None,
            ),
        )

    with pytest.raises(ValueError, match="position-open failure cannot contain work"):
        replace(
            capture_invalid,
            failure_code=LearningPartialReason.POSITION_OPEN_FAILED,
        )


def test_unsolved_position_continues_to_next_position_in_a_fresh_session() -> None:
    factory = FakeSessionFactory(
        {
            1: ("a" * 64, "b" * 64, "c" * 64),
            2: ("d" * 64,),
        }
    )
    evaluator = FakeEvaluator({(2, 1)})

    result = execute_learning(factory, evaluator, 2)

    assert type(result) is LearningSequenceFinished
    assert [position.verdict for position in result.positions] == [
        LearningTaskVerdict.UNSOLVED,
        LearningTaskVerdict.SOLVED,
    ]
    assert [request.task_position for request in factory.open_requests] == [1, 2]
    assert factory.open_requests[1].run_id == "run-1"
    assert factory.open_requests[1].scenario_id == "scenario-1"
    assert factory.open_requests[1].coding_agent_id == "codex"
    assert factory.open_requests[1].variant_id == "ai-wiki"
    assert factory.open_requests[1].mechanism_id == "ai-wiki"
    assert factory.open_requests[1].coding_task_id == "task-2"
    assert factory.sessions[0].session_id != factory.sessions[1].session_id
    assert (
        factory.sessions[0].provider_session_generation
        != factory.sessions[1].provider_session_generation
    )
    assert factory.open_requests[1].prior_capture_ids == (result.positions[0].capture.capture_id,)
    assert (
        factory.open_requests[1].prior_memory_state_sha256
        == result.positions[0].capture.memory_after_sha256
    )
    assert (
        result.positions[1].attempts[0].candidate.memory_state_at_session_start_sha256
        == result.positions[0].capture.memory_after_sha256
    )
    assert type(result.positions[1].capture_timing) is NotRunTiming
    assert result.positions[1].capture_timing.reason_code is NotRunReasonCode.TASK_SOLVED

    with pytest.raises(ValueError, match="capture terminal memory state"):
        replace(
            result.positions[0],
            close_evidence=replace(
                result.positions[0].close_evidence,
                terminal_memory_state_sha256="f" * 64,
            ),
        )


def test_every_position_terminal_memory_state_flows_to_the_next_session() -> None:
    factory = FakeSessionFactory(
        {
            1: ("a" * 64,),
            2: ("b" * 64,),
        }
    )
    result = execute_learning(factory, FakeEvaluator({(1, 1), (2, 1)}), 2)

    assert type(result) is LearningSequenceFinished
    first, second = result.positions
    assert first.capture is None
    assert factory.open_requests[1].prior_memory_state_sha256 == (
        first.close_evidence.terminal_memory_state_sha256
    )
    assert second.memory_state_at_session_start_sha256 == (
        first.close_evidence.terminal_memory_state_sha256
    )
    drifted_first = replace(
        first,
        close_evidence=replace(
            first.close_evidence,
            terminal_memory_state_sha256="f" * 64,
        ),
    )
    with pytest.raises(ValueError, match="durable memory continuity"):
        replace(result, positions=(drifted_first, second))


def test_exact_unchanged_candidate_reuses_evaluation_and_stops_at_cutoff() -> None:
    unchanged = "a" * 64
    factory = FakeSessionFactory({1: (unchanged, unchanged, unchanged)})
    evaluator = FakeEvaluator(set())

    result = execute_learning(factory, evaluator, 1)

    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    assert position.verdict is LearningTaskVerdict.UNSOLVED
    assert len(position.attempts) == 3
    assert len(evaluator.calls) == 1
    assert position.attempts[0].evaluation_reuse is None
    assert position.attempts[1].evaluation_reuse is not None
    assert position.attempts[2].evaluation_reuse is not None
    assert type(position.attempts[0].feedback_projection_timing) is MeasuredTiming
    assert type(position.attempts[1].feedback_projection_timing) is ReusedTiming
    assert type(position.attempts[2].feedback_projection_timing) is ReusedTiming
    assert (
        position.attempts[1].feedback_projection_timing.source_evidence_id
        == position.attempts[0].feedback_projection_timing.evidence_id
    )
    assert (
        position.attempts[2].feedback_projection_timing.source_evidence_id
        == position.attempts[1].feedback_projection_timing.evidence_id
    )
    assert position.stop_reason is LearningPositionStopReason.CONSECUTIVE_UNCHANGED_LIMIT
    assert position.capture is not None


def test_partial_attempt_prefix_rejects_forged_evaluation_reuse_chain() -> None:
    unchanged = "a" * 64
    finished = execute_learning(
        FakeSessionFactory({1: (unchanged, unchanged, unchanged)}),
        FakeEvaluator(set()),
        1,
    )

    assert type(finished) is LearningSequenceFinished
    first, second, _ = finished.positions[0].attempts
    assert second.evaluation_reuse is not None
    forged_second = replace(
        second,
        evaluation_reuse=replace(
            second.evaluation_reuse,
            source_attempt_id="different-attempt",
        ),
    )

    with pytest.raises(ValueError, match="immediately preceding Attempt"):
        LearningActivePositionEvidence(
            task_position=1,
            attempts=(first, forged_second),
            active_candidate=None,
            diagnostic_stop=None,
            capture=None,
        )

    assert second.feedback is not None
    changed_feedback = replace(
        second.feedback,
        payload=replace(
            second.feedback.payload,
            partition_verdicts=(
                EvaluationPartitionVerdict(
                    EvaluationPartition.TARGET,
                    EvaluationPartitionStatus.PASS,
                ),
                EvaluationPartitionVerdict(
                    EvaluationPartition.REGRESSION,
                    EvaluationPartitionStatus.FAIL,
                ),
            ),
        ),
    )
    changed_feedback_attempt = replace(second, feedback=changed_feedback)
    with pytest.raises(ValueError, match="reused feedback"):
        replace(
            finished.positions[0],
            attempts=(first, changed_feedback_attempt, finished.positions[0].attempts[2]),
        )

    assert type(second.feedback_projection_timing) is ReusedTiming
    unrelated_feedback_timing = replace(
        second.feedback_projection_timing,
        source_evidence_id="unrelated-feedback-projection",
    )
    unrelated_feedback_attempt = replace(
        second,
        feedback=replace(
            second.feedback,
            projection_timing=unrelated_feedback_timing,
        ),
        feedback_projection_timing=unrelated_feedback_timing,
    )
    with pytest.raises(ValueError, match="reused feedback"):
        LearningActivePositionEvidence(
            task_position=1,
            attempts=(first, unrelated_feedback_attempt),
            active_candidate=None,
            diagnostic_stop=None,
            capture=None,
        )


def test_changed_candidate_resets_unchanged_streak_and_is_evaluated_fresh() -> None:
    first = "a" * 64
    changed = "b" * 64
    factory = FakeSessionFactory({1: (first, first, changed)})
    evaluator = FakeEvaluator(set())

    result = execute_learning(factory, evaluator, 1)

    assert type(result) is LearningSequenceFinished
    assert len(evaluator.calls) == 2
    assert result.positions[0].attempts[1].evaluation_reuse is not None
    assert result.positions[0].attempts[2].evaluation_reuse is None
    assert result.positions[0].stop_reason is LearningPositionStopReason.MAX_DIAGNOSTIC_ATTEMPTS


def test_candidate_lineage_drift_fails_closed_without_another_evaluator_call() -> None:
    first = "a" * 64
    factory = FakeSessionFactory(
        {1: (first, first, first)},
        delta_bases_by_position={1: ("0" * 64, "f" * 64, first)},
    )
    evaluator = FakeEvaluator(set())

    result = execute_learning(factory, evaluator, 1)

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.CANDIDATE_LINEAGE_INVALID
    assert len(evaluator.calls) == 1
    assert len(result.active_position_evidence.attempts) == 1
    assert result.active_position_evidence.active_candidate is not None
    assert result.active_position_evidence.active_candidate.attempt_number == 2
    assert factory.sessions[0].closed is True


def test_typed_agent_execution_failure_is_not_candidate_lineage() -> None:
    factory = FakeSessionFactory({1: ("a" * 64,)})
    evaluator = FakeEvaluator(set())
    original = FakePositionSession.start_diagnostic_attempt
    clock = ManualClock(100.0)
    supervisor = LearningDiagnosticSupervisor(monotonic_clock=clock)

    class GatewayTransportFailingHandle(FailingDiagnosticHandle):
        def start_async(self, events: DiagnosticEventSink) -> None:
            events.observe_activity(
                DiagnosticActivityKind.AGENT_PROCESS_STARTED,
                source_sequence_number=1,
            )
            clock.value = 107.0
            events.observe_activity(
                DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_FAILED,
                source_sequence_number=2,
            )
            super().start_async(events)

    FakePositionSession.start_diagnostic_attempt = lambda self, request: (
        GatewayTransportFailingHandle(DiagnosticExecutionFailureKind.AGENT_EXECUTION)
    )
    try:
        plan = run_plan(1)
        result = LearningEvaluationRunner(
            protocol_manifest=protocol_manifest(plan),
            run_id=plan.run_id,
            session_factory=factory,
            evaluator=evaluator,
            diagnostic_supervisor=supervisor,
        ).run()
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.DIAGNOSTIC_AGENT_EXECUTION_FAILED
    assert result.active_position_evidence.attempts == ()
    failure = result.active_position_evidence.diagnostic_failure
    assert failure is not None
    assert failure.failure_kind is DiagnosticExecutionFailureKind.AGENT_EXECUTION
    assert failure.agent_failure_reason.value == (
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_FAILED.value
    )
    assert failure.timing.duration_seconds == 7.0
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe is True
    assert evaluator.calls == []
    projection = build_learning_run_observability_projection(result)
    assert projection.diagnostic_attempt_count == 1
    assert projection.fresh_evaluation_count == 0
    assert projection.reused_evaluation_count == 0
    assert projection.agent_timing.measured_count == 1
    assert projection.agent_timing.measured_seconds == 7.0
    assert projection.evaluation_timing.not_run_count == 1
    assert projection.partial_subreason.value == ("agent_process_gateway_control_transport_failed")

    payload = json.loads(encode_learning_sequence_partial(result))
    assert payload["active_position"]["diagnostic_failure"] == {
        "attempt_id": "run-1:task-1:attempt-1",
        "attempt_number": 1,
        "task_position": 1,
        "failure_kind": "agent_execution",
        "agent_failure_reason": "agent_process_gateway_control_transport_failed",
        "timing": {
            "kind": "measured",
            "evidence_id": "diagnostic-failure:run-1:task-1:attempt-1",
            "clock_domain_id": "learning-diagnostic-supervisor-monotonic",
            "started_monotonic": 100.0,
            "ended_monotonic": 107.0,
            "duration_seconds": 7.0,
        },
    }


@pytest.mark.parametrize(
    "activity_kind",
    (
        DiagnosticActivityKind.AGENT_PROCESS_MODEL_REQUEST_LIMIT_EXHAUSTED,
        DiagnosticActivityKind.AGENT_SESSION_TURN_FAILED,
    ),
)
def test_agent_execution_failure_projects_terminal_activity_subreason(
    activity_kind: DiagnosticActivityKind,
) -> None:
    factory = FakeSessionFactory({1: ("a" * 64,)})
    original = FakePositionSession.start_diagnostic_attempt

    class ActivityFailingHandle(FailingDiagnosticHandle):
        def start_async(self, events: DiagnosticEventSink) -> None:
            events.observe_activity(activity_kind, source_sequence_number=1)
            super().start_async(events)

    FakePositionSession.start_diagnostic_attempt = lambda self, request: (
        ActivityFailingHandle(DiagnosticExecutionFailureKind.AGENT_EXECUTION)
    )
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    failure = result.active_position_evidence.diagnostic_failure
    assert failure is not None
    assert failure.agent_failure_reason.value == activity_kind.value


def test_unsafe_close_overrides_diagnostic_failure_without_losing_evidence() -> None:
    factory = FakeSessionFactory({1: ("a" * 64,)}, close_safe=False)
    original = FakePositionSession.start_diagnostic_attempt

    class RequestLimitFailingHandle(FailingDiagnosticHandle):
        def start_async(self, events: DiagnosticEventSink) -> None:
            events.observe_activity(
                DiagnosticActivityKind.AGENT_PROCESS_MODEL_REQUEST_LIMIT_EXHAUSTED,
                source_sequence_number=1,
            )
            super().start_async(events)

    FakePositionSession.start_diagnostic_attempt = lambda self, request: (
        RequestLimitFailingHandle(DiagnosticExecutionFailureKind.AGENT_EXECUTION)
    )
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe is False
    assert result.active_position_evidence.diagnostic_failure is not None


@pytest.mark.parametrize(
    ("failure_kind", "expected_reason"),
    (
        (
            DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
            LearningPartialReason.CANDIDATE_SNAPSHOT_FAILED,
        ),
        (
            DiagnosticExecutionFailureKind.CANDIDATE_TREE_HASH,
            LearningPartialReason.CANDIDATE_TREE_HASH_FAILED,
        ),
        (
            DiagnosticExecutionFailureKind.CANDIDATE_PROJECTION,
            LearningPartialReason.CANDIDATE_EVIDENCE_PROJECTION_FAILED,
        ),
    ),
)
def test_candidate_sealing_failure_keeps_exact_payload_free_substage(
    failure_kind: DiagnosticExecutionFailureKind,
    expected_reason: LearningPartialReason,
) -> None:
    factory = FakeSessionFactory({1: ("a" * 64,)})
    evaluator = FakeEvaluator(set())
    original = FakePositionSession.start_diagnostic_attempt
    FakePositionSession.start_diagnostic_attempt = lambda self, request: (
        FailingDiagnosticHandle(
            failure_kind,
            (
                DiagnosticCandidateSnapshotFailureReason.FILESYSTEM_OPERATION_FAILED
                if failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
                else None
            ),
        )
    )
    try:
        result = execute_learning(factory, evaluator, 1)
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is expected_reason
    assert result.active_position_evidence.candidate_snapshot_failure_reason is (
        DiagnosticCandidateSnapshotFailureReason.FILESYSTEM_OPERATION_FAILED
        if failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
        else None
    )
    assert result.active_position_evidence.attempts == ()
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe
    assert evaluator.calls == []
    projection = build_learning_run_observability_projection(result)
    if failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT:
        assert projection.partial_subreason is not None
        assert projection.partial_subreason.value == "filesystem_operation_failed"
    else:
        assert projection.partial_subreason is None


def test_partial_evidence_rejects_cross_session_attempt_candidate_capture_and_close() -> None:
    lineage_partial = execute_learning(
        FakeSessionFactory(
            {1: ("a" * 64, "b" * 64)},
            delta_bases_by_position={1: ("0" * 64, "f" * 64)},
        ),
        FakeEvaluator(set()),
        1,
    )

    assert type(lineage_partial) is LearningSequencePartial
    active = lineage_partial.active_position_evidence
    assert len(active.attempts) == 1
    assert active.active_candidate is not None
    assert lineage_partial.close_evidence is not None
    first_attempt = active.attempts[0]

    with pytest.raises(ValueError, match="single Agent session"):
        replace(
            active,
            attempts=(
                replace(
                    first_attempt,
                    candidate=replace(
                        first_attempt.candidate,
                        agent_session_id="forged-attempt-session",
                    ),
                ),
            ),
        )
    with pytest.raises(ValueError, match="single Agent session"):
        replace(
            active,
            active_candidate=replace(
                active.active_candidate,
                agent_session_id="forged-candidate-session",
            ),
        )
    with pytest.raises(ValueError, match="close session"):
        replace(
            lineage_partial,
            close_evidence=replace(
                lineage_partial.close_evidence,
                agent_session_id="forged-close-session",
            ),
        )

    finished = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    assert type(finished) is LearningSequenceFinished
    unsolved = finished.positions[0]
    assert unsolved.capture is not None
    with pytest.raises(ValueError, match="single Agent session"):
        LearningActivePositionEvidence(
            task_position=1,
            attempts=unsolved.attempts,
            active_candidate=None,
            diagnostic_stop=None,
            capture=replace(
                unsolved.capture,
                agent_session_id="forged-capture-session",
            ),
        )


@pytest.mark.parametrize(
    "unsafe_change",
    (
        {"candidate_snapshot_frozen": False},
        {"agent_write_grant_revoked": False},
    ),
)
def test_candidate_completion_requires_frozen_snapshot_and_revoked_write_grant(
    unsafe_change: dict[str, bool],
) -> None:
    factory = FakeSessionFactory({1: ("a" * 64,)})
    session = factory.open_position(
        LearningPositionOpenRequest(
            run_id="run-1",
            scenario_id="scenario-1",
            coding_agent_id="codex",
            variant_id="ai-wiki",
            mechanism_id="ai-wiki",
            coding_task_id="task-1",
            task_position=1,
            prior_capture_ids=(),
            prior_memory_state_sha256=None,
        )
    )
    candidate = session.run_diagnostic_attempt(
        LearningDiagnosticAttemptRequest(
            attempt_id="run-1:task-1:attempt-1",
            task_position=1,
            attempt_number=1,
            input_feedback=None,
            phase_policy=CANONICAL_LEARNING_V1_POLICY.diagnostic,
        )
    )

    with pytest.raises(ValueError, match="frozen snapshot|write grant"):
        replace(candidate, **unsafe_change)


def test_capture_cannot_mutate_candidate_or_leave_grant_cleanup_incomplete() -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    evaluator = FakeEvaluator(set())
    original = FakePositionSession.run_learning_capture

    def mutate_candidate(self, request):
        evidence = original(self, request)
        return LearningCaptureEvidence(
            **{
                **evidence.__dict__,
                "candidate_tree_after_sha256": "f" * 64,
            }
        )

    FakePositionSession.run_learning_capture = mutate_candidate
    try:
        result = execute_learning(factory, evaluator, 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequencePartial
    assert result.formal_score_allowed is False
    assert result.failure_code is LearningPartialReason.CAPTURE_EVIDENCE_INVALID
    assert len(result.active_position_evidence.attempts) == 3
    assert factory.sessions[0].closed is True


def test_capture_deadline_stop_is_not_reported_as_invalid_capture_evidence() -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    original = FakePositionSession.run_learning_capture

    def stop_at_deadline(self, request):
        self.capture_requests.append(request)
        steps = tuple(
            LearningOperationControlStepEvidence(
                step=step,
                status=LearningOperationControlStepStatus.COMPLETED,
                started_monotonic=170.0 + index / 10,
                deadline_monotonic=171.0 + index / 10,
                ended_monotonic=170.1 + index / 10,
            )
            for index, step in enumerate(LearningOperationControlStep)
        )
        lifecycle = LearningOperationStopLifecycleEvidence(
            evidence_id=f"capture-stop-lifecycle:{request.capture_id}",
            phase=LearningOperationPhase.CAPTURE,
            steps=steps,
            aggregate_started_monotonic=170.0,
            aggregate_deadline_monotonic=174.0,
        )
        raise SupervisedLearningOperationStopped(
            phase=LearningOperationPhase.CAPTURE,
            lifecycle=lifecycle,
            message="capture operation stopped at its deadline",
            clock_domain_id="fake-monotonic",
            started_monotonic=80.0,
            terminal_monotonic=170.0,
            deadline_monotonic=170.0,
        )

    FakePositionSession.run_learning_capture = stop_at_deadline
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code.value == "capture_deadline_stopped"
    assert len(result.active_position_evidence.attempts) == 3
    assert result.active_position_evidence.capture_failure is not None
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe is True
    assert seal_learning_sequence_partial(result).byte_count > 0
    projection = build_learning_run_observability_projection(result)
    assert projection.partial_reason is LearningPartialReason.CAPTURE_DEADLINE_STOPPED
    assert projection.diagnostic_attempt_count == 3
    assert projection.fresh_evaluation_count == 3
    assert projection.capture_attempt_count == 1
    assert projection.memory_write_observed_count == 0
    assert projection.capture_timing.measured_count == 1
    assert projection.capture_timing.measured_seconds == 90.0


@pytest.mark.parametrize(
    "error_type,expected_reason,blocked",
    (
        (
            SupervisedLearningOperationBlocked,
            "capture_stop_blocked",
            True,
        ),
        (
            SupervisedLearningOperationFailed,
            "capture_operation_failed",
            False,
        ),
    ),
)
def test_capture_supervision_failure_keeps_its_typed_reason(
    error_type,
    expected_reason: str,
    blocked: bool,
) -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    original = FakePositionSession.run_learning_capture

    def fail_capture(self, request):
        self.capture_requests.append(request)
        lifecycle = None
        terminal = 100.0
        if blocked:
            steps = tuple(
                LearningOperationControlStepEvidence(
                    step=step,
                    status=(
                        LearningOperationControlStepStatus.COMPLETION_UNPROVEN
                        if index == 1
                        else LearningOperationControlStepStatus.COMPLETED
                    ),
                    started_monotonic=170.0 + index / 10,
                    deadline_monotonic=171.0 + index / 10,
                    ended_monotonic=170.1 + index / 10,
                )
                for index, step in enumerate(LearningOperationControlStep)
            )
            lifecycle = LearningOperationStopLifecycleEvidence(
                evidence_id=f"capture-stop-lifecycle:{request.capture_id}",
                phase=LearningOperationPhase.CAPTURE,
                steps=steps,
                aggregate_started_monotonic=170.0,
                aggregate_deadline_monotonic=174.0,
            )
            terminal = 170.0
        raise error_type(
            phase=LearningOperationPhase.CAPTURE,
            lifecycle=lifecycle,
            message="payload-free capture supervision failure",
            clock_domain_id="fake-monotonic",
            started_monotonic=80.0,
            terminal_monotonic=terminal,
            deadline_monotonic=170.0,
        )

    FakePositionSession.run_learning_capture = fail_capture
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code.value == expected_reason
    assert result.active_position_evidence.capture_failure is not None
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe is True


def test_capture_transient_write_then_restore_fails_read_only_lease_contract() -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    original = FakePositionSession.run_learning_capture

    def transient_write_then_restore(self, request):
        evidence = original(self, request)
        return replace(
            evidence,
            candidate_write_capability_absent_throughout=False,
            candidate_write_attempt_count=1,
        )

    FakePositionSession.run_learning_capture = transient_write_then_restore
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.CAPTURE_EVIDENCE_INVALID
    request = factory.sessions[0].capture_requests[0]
    assert request.read_only_workspace_lease.candidate_workspace_read_only is True
    assert request.read_only_workspace_lease.candidate_write_grant_revoked is True


@pytest.mark.parametrize(
    "drift",
    (
        {"read_only_workspace_lease_id": "forged-capture-lease"},
        {"read_only_workspace_enforcement_evidence_id": ("forged-capture-enforcement")},
    ),
)
def test_capture_evidence_binds_exact_read_only_lease_identity(
    drift: dict[str, str],
) -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    original = FakePositionSession.run_learning_capture

    def drift_lease_identity(self, request):
        return replace(original(self, request), **drift)

    FakePositionSession.run_learning_capture = drift_lease_identity
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.CAPTURE_EVIDENCE_INVALID


def test_capture_must_start_from_the_final_diagnostic_candidate_tree() -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    original = FakePositionSession.run_learning_capture

    def unrelated_tree(self, request):
        evidence = original(self, request)
        return replace(
            evidence,
            candidate_tree_before_sha256="f" * 64,
            candidate_tree_after_sha256="f" * 64,
        )

    FakePositionSession.run_learning_capture = unrelated_tree
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.CAPTURE_EVIDENCE_INVALID

    finished = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    assert type(finished) is LearningSequenceFinished
    position = finished.positions[0]
    assert position.capture is not None
    with pytest.raises(ValueError, match="capture evidence drifted"):
        replace(
            position,
            capture=replace(
                position.capture,
                candidate_tree_before_sha256="f" * 64,
                candidate_tree_after_sha256="f" * 64,
            ),
        )


def test_unsafe_close_blocks_next_position_and_partial_cannot_be_scored() -> None:
    factory = FakeSessionFactory(
        {
            1: ("a" * 64, "b" * 64, "c" * 64),
            2: ("d" * 64,),
        },
        close_safe=False,
    )
    evaluator = FakeEvaluator({(2, 1)})

    result = execute_learning(factory, evaluator, 2)

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN
    assert [request.task_position for request in factory.open_requests] == [1]
    assert result.formal_score_allowed is False
    with pytest.raises(ValueError, match="complete learning sequence"):
        summarize_learning_sequence(run_plan(2), result)


def test_sequence_metrics_treat_unsolved_as_progress_not_infrastructure() -> None:
    factory = FakeSessionFactory(
        {
            1: ("a" * 64, "b" * 64, "c" * 64),
            2: ("d" * 64,),
        }
    )
    result = execute_learning(factory, FakeEvaluator({(2, 1)}), 2)

    score = summarize_learning_sequence(run_plan(2), result)

    assert score.completed_position_count == 2
    assert score.solved_position_count == 1
    assert score.unsolved_position_count == 1
    assert score.infrastructure_failure_count == 0
    assert score.capture_attempt_count == 1
    assert score.memory_written_count == 1
    assert result.protocol_complete is True
    assert result.formal_score_allowed is False
    assert score.formal_score_allowed is False


def test_capture_records_when_memory_state_did_not_change() -> None:
    factory = FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)})
    original = FakePositionSession.run_learning_capture

    def leave_memory_unchanged(self, request):
        evidence = original(self, request)
        unchanged = LearningCaptureEvidence(
            **{
                **evidence.__dict__,
                "memory_after_sha256": evidence.memory_before_sha256,
            }
        )
        self.terminal_memory_state_sha256 = unchanged.memory_after_sha256
        return unchanged

    FakePositionSession.run_learning_capture = leave_memory_unchanged
    try:
        result = execute_learning(factory, FakeEvaluator(set()), 1)
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequenceFinished
    assert result.positions[0].capture.memory_write_observed is False
    score = summarize_learning_sequence(run_plan(1), result)
    assert score.capture_attempt_count == 1
    assert score.memory_written_count == 0


def test_capture_is_measured_as_recalled_and_applied_only_at_position_n_plus_1() -> None:
    capture_id = "run-1:task-1:capture"
    factory = FakeSessionFactory(
        {
            1: ("a" * 64, "b" * 64, "c" * 64),
            2: ("d" * 64,),
        },
        memory_use_by_position={
            2: (True, (capture_id,), (capture_id,)),
        },
    )

    result = execute_learning(factory, FakeEvaluator({(2, 1)}), 2)

    assert type(result) is LearningSequenceFinished
    assert len(result.learning_traces) == 1
    trace = result.learning_traces[0]
    assert trace.capture_id == capture_id
    assert trace.source_task_position == 1
    assert trace.observed_task_position == 2
    assert trace.recalled_at_next_position is LearningSignalObservation.OBSERVED
    assert trace.applied_at_next_position is LearningSignalObservation.OBSERVED
    assert trace.observation_timing_evidence_ids == (
        "diagnostic-supervisor:run-1:task-2:attempt-1",
    )
    assert factory.sessions[0].session_id != factory.sessions[1].session_id

    score = summarize_learning_sequence(run_plan(2), result)
    assert score.captured_signal_count == 1
    assert score.recalled_at_next_position_count == 1
    assert score.applied_at_next_position_count == 1
    projection = build_learning_run_observability_projection(result)
    assert projection.capture_attempt_count == 1
    assert projection.memory_write_observed_count == 1
    assert projection.n_plus_1_recall_opportunity_count == 1
    assert projection.n_plus_1_recall_observed_count == 1
    assert projection.n_plus_1_application_opportunity_count == 1
    assert projection.n_plus_1_application_observed_count == 1

    with pytest.raises(ValueError, match=r"derived from position N\+1 candidates"):
        replace(
            result,
            learning_traces=(
                replace(
                    trace,
                    recalled_at_next_position=LearningSignalObservation.NOT_OBSERVED,
                    applied_at_next_position=LearningSignalObservation.NOT_OBSERVED,
                ),
            ),
        )


def test_reversed_capture_registry_order_fails_before_evaluator_invocation() -> None:
    capture_1 = "run-1:task-1:capture"
    capture_2 = "run-1:task-2:capture"
    factory = FakeSessionFactory(
        {
            1: ("a" * 64, "b" * 64, "c" * 64),
            2: ("d" * 64, "e" * 64, "f" * 64),
            3: ("1" * 64, "2" * 64, "3" * 64),
        },
        memory_use_by_position={
            3: (True, (capture_2, capture_1), (capture_2, capture_1)),
        },
    )
    evaluator = FakeEvaluator(set())

    result = execute_learning(factory, evaluator, 3)

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.CANDIDATE_LINEAGE_INVALID
    assert len(evaluator.calls) == 6
    assert all(candidate.task_position < 3 for candidate in evaluator.calls)


def test_finished_sequence_rejects_foreign_and_future_capture_references() -> None:
    result = execute_learning(
        FakeSessionFactory(
            {
                1: ("a" * 64, "b" * 64, "c" * 64),
                2: ("d" * 64,),
            }
        ),
        FakeEvaluator({(2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first_position, second_position = result.positions
    assert first_position.capture is not None
    second_attempt = second_position.attempts[0]
    foreign_attempt = replace(
        second_attempt,
        candidate=replace(
            second_attempt.candidate,
            memory_use_observed=True,
            recalled_capture_ids=("foreign-capture",),
        ),
    )
    with pytest.raises(ValueError, match="available prior memory-written captures"):
        replace(
            result,
            positions=(
                first_position,
                replace(second_position, attempts=(foreign_attempt,)),
            ),
        )

    first_attempt, *remaining_attempts = first_position.attempts
    future_attempt = replace(
        first_attempt,
        candidate=replace(
            first_attempt.candidate,
            memory_use_observed=True,
            recalled_capture_ids=(first_position.capture.capture_id,),
        ),
    )
    with pytest.raises(ValueError, match="available prior memory-written captures"):
        replace(
            result,
            positions=(
                replace(
                    first_position,
                    attempts=(future_attempt, *remaining_attempts),
                ),
                second_position,
            ),
        )


def test_finished_sequence_rejects_reference_to_non_written_capture() -> None:
    result = execute_learning(
        FakeSessionFactory(
            {
                1: ("a" * 64, "b" * 64, "c" * 64),
                2: ("d" * 64,),
            }
        ),
        FakeEvaluator({(2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first_position, second_position = result.positions
    assert first_position.capture is not None
    non_written_capture = replace(
        first_position.capture,
        memory_after_sha256=first_position.capture.memory_before_sha256,
    )
    second_attempt = second_position.attempts[0]
    non_written_reference = replace(
        second_attempt,
        candidate=replace(
            second_attempt.candidate,
            memory_state_at_session_start_sha256=(non_written_capture.memory_after_sha256),
            memory_use_observed=True,
            recalled_capture_ids=(non_written_capture.capture_id,),
        ),
    )

    with pytest.raises(ValueError, match="available prior memory-written captures"):
        replace(
            result,
            positions=(
                replace(
                    first_position,
                    capture=non_written_capture,
                    close_evidence=replace(
                        first_position.close_evidence,
                        terminal_memory_state_sha256=(non_written_capture.memory_after_sha256),
                    ),
                ),
                replace(second_position, attempts=(non_written_reference,)),
            ),
            learning_traces=(),
        )


def test_finished_sequence_rejects_duplicate_capture_lease_identities() -> None:
    result = execute_learning(
        FakeSessionFactory(
            {
                1: ("a" * 64, "b" * 64, "c" * 64),
                2: ("d" * 64, "e" * 64, "f" * 64),
            }
        ),
        FakeEvaluator(set()),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first_position, second_position = result.positions
    assert first_position.capture is not None
    assert second_position.capture is not None
    duplicate_id = first_position.capture.capture_id
    duplicate_capture = replace(
        second_position.capture,
        capture_id=duplicate_id,
        read_only_workspace_lease_id=f"capture-read-only-lease:{duplicate_id}",
        read_only_workspace_enforcement_evidence_id=(
            f"capture-read-only-enforcement:{duplicate_id}"
        ),
    )
    duplicate_second = replace(second_position, capture=duplicate_capture)
    first_trace, second_trace = result.learning_traces

    with pytest.raises(ValueError, match="capture identities must be globally unique"):
        replace(
            result,
            positions=(first_position, duplicate_second),
            learning_traces=(
                first_trace,
                replace(second_trace, capture_id=duplicate_id),
            ),
        )


def test_partial_sequence_reconstructs_prior_capture_registry() -> None:
    result = execute_learning(
        FakeSessionFactory(
            {
                1: ("a" * 64, "b" * 64, "c" * 64),
                2: ("d" * 64,),
            }
        ),
        FakeEvaluator({(2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first_position, second_position = result.positions
    second_attempt = second_position.attempts[0]
    foreign_attempt = replace(
        second_attempt,
        candidate=replace(
            second_attempt.candidate,
            memory_use_observed=True,
            recalled_capture_ids=("foreign-capture",),
        ),
    )
    active = LearningActivePositionEvidence(
        task_position=2,
        attempts=(foreign_attempt,),
        active_candidate=None,
        diagnostic_stop=None,
        capture=None,
    )

    with pytest.raises(ValueError, match="available prior memory-written captures"):
        LearningSequencePartial(
            run_id=result.run_id,
            run_plan_sha256=result.run_plan_sha256,
            completed_positions=(first_position,),
            active_task_position=2,
            failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
            close_evidence=None,
            active_position_evidence=active,
        )


def test_seal_and_status_revalidate_tampered_capture_registry() -> None:
    plan = run_plan(2)
    result = execute_learning(
        FakeSessionFactory(
            {
                1: ("a" * 64, "b" * 64, "c" * 64),
                2: ("d" * 64,),
            }
        ),
        FakeEvaluator({(2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first_position, second_position = result.positions
    second_attempt = second_position.attempts[0]
    tampered_attempt = replace(
        second_attempt,
        candidate=replace(
            second_attempt.candidate,
            memory_use_observed=True,
            recalled_capture_ids=("foreign-capture",),
        ),
    )
    object.__setattr__(
        result,
        "positions",
        (
            first_position,
            replace(second_position, attempts=(tampered_attempt,)),
        ),
    )

    with pytest.raises(ValueError, match="available prior memory-written captures"):
        seal_learning_sequence_finished(result)
    with pytest.raises(ValueError, match="available prior memory-written captures"):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(result,),
        )


def test_seal_and_status_revalidate_tampered_close_evidence_registry() -> None:
    plan = run_plan(2)
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,), 2: ("b" * 64,)}),
        FakeEvaluator({(1, 1), (2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first, second = result.positions
    object.__setattr__(
        second.close_evidence,
        "credential_destruction_evidence_id",
        first.close_evidence.credential_destruction_evidence_id,
    )

    with pytest.raises(
        ValueError,
        match="close evidence identities must be globally unique",
    ):
        seal_learning_sequence_finished(result)
    with pytest.raises(
        ValueError,
        match="close evidence identities must be globally unique",
    ):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(result,),
        )


def test_seal_and_status_recursively_revalidate_single_position_close() -> None:
    plan = run_plan(1)
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )

    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    object.__setattr__(
        position.close_evidence,
        "isolation_evidence_id",
        position.close_evidence.credential_destruction_evidence_id,
    )

    for seal in (
        lambda: seal_learning_position_result(position),
        lambda: seal_learning_sequence_finished(result),
        lambda: build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(result,),
        ),
    ):
        with pytest.raises(
            ValueError,
            match="close evidence identities must be (globally )?unique",
        ):
            seal()


@pytest.mark.parametrize(
    "tamper_kind",
    ("candidate", "timing", "feedback"),
)
def test_seal_and_status_recursively_revalidate_nested_evidence(
    tamper_kind: str,
) -> None:
    plan = run_plan(1)
    result = execute_learning(
        FakeSessionFactory(
            {1: (("a" * 64,) if tamper_kind != "feedback" else ("a" * 64, "b" * 64, "c" * 64))}
        ),
        FakeEvaluator({(1, 1)} if tamper_kind != "feedback" else set()),
        1,
    )

    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    candidate = position.attempts[0].candidate
    if tamper_kind == "candidate":
        object.__setattr__(candidate, "candidate_snapshot_frozen", False)
        expected_message = "candidate completion requires a frozen snapshot"
    elif tamper_kind == "timing":
        object.__setattr__(
            candidate.timing,
            "duration_seconds",
            candidate.timing.duration_seconds + 1.0,
        )
        expected_message = "duration_seconds must match the measured interval"
    else:
        feedback = position.attempts[0].feedback
        assert feedback is not None
        object.__setattr__(
            feedback.payload.partition_verdicts[0],
            "status",
            EvaluationPartitionStatus.INFRASTRUCTURE_FAILURE,
        )
        expected_message = (
            "projected feedback drifted|" "infrastructure failure cannot become structured feedback"
        )

    with pytest.raises(ValueError, match=expected_message):
        seal_learning_position_result(position)
    with pytest.raises(ValueError, match=expected_message):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(result,),
        )


def test_partial_seal_and_status_recursively_revalidate_active_evidence() -> None:
    plan = run_plan(1)
    finished = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )

    assert type(finished) is LearningSequenceFinished
    position = finished.positions[0]
    partial = LearningSequencePartial(
        run_id=finished.run_id,
        run_plan_sha256=finished.run_plan_sha256,
        completed_positions=(),
        active_task_position=1,
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=replace(
            position.close_evidence,
            memory_cleanup_completed=False,
        ),
        active_position_evidence=LearningActivePositionEvidence(
            task_position=1,
            attempts=position.attempts,
            active_candidate=None,
            diagnostic_stop=None,
            capture=None,
        ),
    )
    object.__setattr__(
        partial.active_position_evidence.attempts[0].candidate,
        "candidate_snapshot_frozen",
        False,
    )

    with pytest.raises(
        ValueError,
        match="candidate completion requires a frozen snapshot",
    ):
        seal_learning_sequence_partial(partial)
    with pytest.raises(
        ValueError,
        match="candidate completion requires a frozen snapshot",
    ):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(partial,),
        )


@pytest.mark.parametrize(
    ("tamper_kind", "expected_message"),
    (
        ("duplicate_sequence", "trusted progress sequence must be consecutive"),
        ("post_completion", "trusted progress cannot follow candidate completion"),
        (
            "expired_inactivity",
            "trusted progress arrived at or after the inactivity deadline",
        ),
    ),
)
def test_seal_and_status_replay_candidate_progress_chain(
    tamper_kind: str,
    expected_message: str,
) -> None:
    plan = run_plan(1)
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )

    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    candidate = position.attempts[0].candidate
    started = candidate.timing.started_monotonic
    if tamper_kind == "duplicate_sequence":
        progress = (
            TrustedProgressEvent(
                1,
                started,
                TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
            ),
            TrustedProgressEvent(
                1,
                started,
                TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED,
            ),
        )
    elif tamper_kind == "post_completion":
        progress = (
            TrustedProgressEvent(
                1,
                candidate.timing.ended_monotonic + 0.1,
                TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
            ),
        )
    else:
        inactivity_deadline = started + candidate.no_progress_timeout_seconds
        object.__setattr__(
            candidate.timing,
            "ended_monotonic",
            inactivity_deadline + 1.0,
        )
        object.__setattr__(
            candidate.timing,
            "duration_seconds",
            inactivity_deadline + 1.0 - started,
        )
        progress = (
            TrustedProgressEvent(
                1,
                inactivity_deadline,
                TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
            ),
        )
    object.__setattr__(candidate, "trusted_progress_events", progress)

    with pytest.raises(ValueError, match=expected_message):
        seal_learning_position_result(position)
    with pytest.raises(ValueError, match=expected_message):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(result,),
        )


def test_finished_result_rejects_cross_position_identity_and_memory_drift() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,), 2: ("b" * 64,)}),
        FakeEvaluator({(1, 1), (2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first, second = result.positions
    second_attempt = second.attempts[0]

    reused_session_attempt = replace(
        second_attempt,
        candidate=replace(
            second_attempt.candidate,
            agent_session_id=first.close_evidence.agent_session_id,
        ),
    )
    reused_session_position = replace(
        second,
        attempts=(reused_session_attempt,),
        close_evidence=replace(
            second.close_evidence,
            agent_session_id=first.close_evidence.agent_session_id,
        ),
    )
    with pytest.raises(ValueError, match="fresh Agent session"):
        replace(result, positions=(first, reused_session_position))

    reused_generation_position = replace(
        second,
        attempts=(
            replace(
                second_attempt,
                candidate=replace(
                    second_attempt.candidate,
                    provider_session_generation=(
                        first.attempts[0].candidate.provider_session_generation
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(ValueError, match="fresh provider session generation"):
        replace(result, positions=(first, reused_generation_position))

    drifted_memory_position = replace(
        second,
        attempts=(
            replace(
                second_attempt,
                candidate=replace(
                    second_attempt.candidate,
                    memory_state_at_session_start_sha256="f" * 64,
                ),
            ),
        ),
    )
    with pytest.raises(ValueError, match="durable memory continuity"):
        replace(result, positions=(first, drifted_memory_position))


@pytest.mark.parametrize(
    "identity_kind",
    ("credential", "isolation", "timing"),
)
def test_finished_result_rejects_cross_position_close_evidence_stitching(
    identity_kind: str,
) -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,), 2: ("b" * 64,)}),
        FakeEvaluator({(1, 1), (2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first, second = result.positions
    first_close = first.close_evidence
    second_close = second.close_evidence
    if identity_kind == "credential":
        stitched_close = replace(
            second_close,
            credential_destruction_evidence_id=(first_close.credential_destruction_evidence_id),
        )
    elif identity_kind == "isolation":
        stitched_close = replace(
            second_close,
            isolation_evidence_id=first_close.isolation_evidence_id,
        )
    else:
        stitched_close = replace(
            second_close,
            environment_close_timing=replace(
                second_close.environment_close_timing,
                evidence_id=first_close.environment_close_timing.evidence_id,
            ),
        )

    with pytest.raises(
        ValueError,
        match="close evidence identities must be globally unique",
    ):
        replace(
            result,
            positions=(
                first,
                replace(second, close_evidence=stitched_close),
            ),
        )


def test_partial_result_rejects_active_close_evidence_stitched_to_prefix() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,), 2: ("b" * 64,)}),
        FakeEvaluator({(1, 1), (2, 1)}),
        2,
    )

    assert type(result) is LearningSequenceFinished
    first, second = result.positions
    unsafe_stitched_close = replace(
        second.close_evidence,
        memory_cleanup_completed=False,
        credential_destruction_evidence_id=(
            first.close_evidence.credential_destruction_evidence_id
        ),
    )
    active = LearningActivePositionEvidence(
        task_position=2,
        attempts=second.attempts,
        active_candidate=None,
        diagnostic_stop=None,
        capture=None,
    )

    with pytest.raises(
        ValueError,
        match="close evidence identities must be globally unique",
    ):
        LearningSequencePartial(
            run_id=result.run_id,
            run_plan_sha256=result.run_plan_sha256,
            completed_positions=(first,),
            active_task_position=2,
            failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
            close_evidence=unsafe_stitched_close,
            active_position_evidence=active,
        )


def test_position_and_partial_reject_provider_and_memory_identity_stitching() -> None:
    finished = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    assert type(finished) is LearningSequenceFinished
    position = finished.positions[0]
    second_attempt = position.attempts[1]
    with pytest.raises(ValueError, match="one provider session generation"):
        replace(
            position,
            attempts=(
                position.attempts[0],
                replace(
                    second_attempt,
                    candidate=replace(
                        second_attempt.candidate,
                        provider_session_generation=99,
                    ),
                ),
                position.attempts[2],
            ),
        )
    with pytest.raises(ValueError, match="one session-start memory state"):
        replace(
            position,
            attempts=(
                position.attempts[0],
                replace(
                    second_attempt,
                    candidate=replace(
                        second_attempt.candidate,
                        memory_state_at_session_start_sha256="f" * 64,
                    ),
                ),
                position.attempts[2],
            ),
        )

    partial = execute_learning(
        FakeSessionFactory(
            {1: ("a" * 64,), 2: ("b" * 64, "c" * 64)},
            delta_bases_by_position={2: ("0" * 64, "f" * 64)},
        ),
        FakeEvaluator({(1, 1)}),
        2,
    )
    assert type(partial) is LearningSequencePartial
    active = partial.active_position_evidence
    assert len(active.attempts) == 1
    assert active.active_candidate is not None
    assert partial.close_evidence is not None

    reused_generation_active = replace(
        active,
        attempts=tuple(
            replace(
                attempt,
                candidate=replace(
                    attempt.candidate,
                    provider_session_generation=1,
                ),
            )
            for attempt in active.attempts
        ),
        active_candidate=replace(
            active.active_candidate,
            provider_session_generation=1,
        ),
    )
    with pytest.raises(ValueError, match="fresh provider session generation"):
        replace(partial, active_position_evidence=reused_generation_active)

    reused_session_active = replace(
        active,
        attempts=tuple(
            replace(
                attempt,
                candidate=replace(
                    attempt.candidate,
                    agent_session_id="session-position-1",
                ),
            )
            for attempt in active.attempts
        ),
        active_candidate=replace(
            active.active_candidate,
            agent_session_id="session-position-1",
        ),
    )
    with pytest.raises(ValueError, match="fresh Agent session"):
        replace(
            partial,
            active_position_evidence=reused_session_active,
            close_evidence=replace(
                partial.close_evidence,
                agent_session_id="session-position-1",
            ),
        )

    drifted_memory_active = replace(
        active,
        attempts=tuple(
            replace(
                attempt,
                candidate=replace(
                    attempt.candidate,
                    memory_state_at_session_start_sha256="f" * 64,
                ),
            )
            for attempt in active.attempts
        ),
        active_candidate=replace(
            active.active_candidate,
            memory_state_at_session_start_sha256="f" * 64,
        ),
    )
    with pytest.raises(ValueError, match="durable memory continuity"):
        replace(partial, active_position_evidence=drifted_memory_active)


def test_unchanged_capture_memory_is_still_bound_into_the_next_session() -> None:
    original = FakePositionSession.run_learning_capture

    def leave_memory_unchanged(self, request):
        evidence = original(self, request)
        unchanged = replace(
            evidence,
            memory_after_sha256=evidence.memory_before_sha256,
        )
        self.terminal_memory_state_sha256 = unchanged.memory_after_sha256
        return unchanged

    FakePositionSession.run_learning_capture = leave_memory_unchanged
    try:
        result = execute_learning(
            FakeSessionFactory(
                {
                    1: ("a" * 64, "b" * 64, "c" * 64),
                    2: ("d" * 64,),
                }
            ),
            FakeEvaluator({(2, 1)}),
            2,
        )
    finally:
        FakePositionSession.run_learning_capture = original

    assert type(result) is LearningSequenceFinished
    capture = result.positions[0].capture
    assert capture is not None
    assert capture.memory_write_observed is False
    assert (
        result.positions[1].attempts[0].candidate.memory_state_at_session_start_sha256
        == capture.memory_after_sha256
    )


def test_next_position_rejects_durable_memory_state_continuity_drift() -> None:
    original = FakePositionSession.run_diagnostic_attempt

    def drift_memory_state(self, request):
        candidate = original(self, request)
        if request.task_position == 2:
            return replace(
                candidate,
                memory_state_at_session_start_sha256="f" * 64,
            )
        return candidate

    FakePositionSession.run_diagnostic_attempt = drift_memory_state
    evaluator = FakeEvaluator({(2, 1)})
    try:
        result = execute_learning(
            FakeSessionFactory(
                {
                    1: ("a" * 64, "b" * 64, "c" * 64),
                    2: ("d" * 64,),
                }
            ),
            evaluator,
            2,
        )
    finally:
        FakePositionSession.run_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.active_task_position == 2
    assert result.failure_code is LearningPartialReason.CANDIDATE_LINEAGE_INVALID
    assert all(candidate.task_position == 1 for candidate in evaluator.calls)


def test_next_position_rejects_reused_provider_session_generation() -> None:
    class ReusedGenerationFactory(FakeSessionFactory):
        def open_position(self, request):
            session = super().open_position(request)
            session.provider_session_generation = 1
            return session

    factory = ReusedGenerationFactory(
        {
            1: ("a" * 64, "b" * 64, "c" * 64),
            2: ("d" * 64,),
        }
    )

    result = execute_learning(factory, FakeEvaluator({(2, 1)}), 2)

    assert type(result) is LearningSequencePartial
    assert result.active_task_position == 2
    assert result.failure_code is LearningPartialReason.POSITION_OPEN_FAILED
    assert len(factory.sessions) == 2
    assert factory.sessions[1].attempt_requests == []
    assert factory.sessions[1].closed is True
    assert result.close_evidence is not None
    assert result.close_evidence.continuation_safe is True
    with pytest.raises(ValueError, match="LearningPartialReason"):
        replace(result, failure_code="private-provider-detail")


def test_runner_projects_environment_open_failure_without_private_detail() -> None:
    class EnvironmentOpenFailureFactory:
        def open_position(self, request):
            del request
            try:
                raise RuntimeError("private environment detail")
            except RuntimeError:
                raise LearningPositionOpenFailed(
                    LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED
                ) from None

    result = execute_learning(
        EnvironmentOpenFailureFactory(),
        FakeEvaluator(set()),
        1,
    )

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED
    assert result.close_evidence is None
    assert result.active_position_evidence.attempts == ()


def test_formal_score_rejects_a_finished_prefix_of_the_manifest_run_plan() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )

    with pytest.raises(ValueError, match="manifest run plan"):
        summarize_learning_sequence(run_plan(2), result)


def test_runner_rejects_candidate_evaluator_semantics_not_bound_by_run_plan() -> None:
    plan = run_plan(1)
    drifted_position = replace(
        plan.positions[0],
        evaluation_semantic_commitment=EvaluationSemanticCommitment(
            evaluator_id="learning-evaluator",
            evaluator_runtime_sha256="f" * 64,
            evaluator_configuration_sha256="f" * 64,
            invocation_plan_sha256="f" * 64,
            authoritative_guard_assets_sha256="f" * 64,
            evaluation_request_context_sha256="f" * 64,
        ),
    )
    evaluator = FakeEvaluator({(1, 1)})
    result = LearningEvaluationRunner(
        protocol_manifest=protocol_manifest(replace(plan, positions=(drifted_position,))),
        run_id=plan.run_id,
        session_factory=FakeSessionFactory({1: ("a" * 64,)}),
        evaluator=evaluator,
    ).run()

    assert type(result) is LearningSequencePartial
    assert result.formal_score_allowed is False
    assert evaluator.calls == []


def test_never_completing_diagnostic_is_stopped_before_any_follow_on_work() -> None:
    original = FakePositionSession.start_diagnostic_attempt
    handle = NeverCompletingDiagnosticHandle()
    clock = ManualClock(100.0)
    supervisor = LearningDiagnosticSupervisor(
        monotonic_clock=clock,
        event_waiter=DeadlineAdvancingWaiter(clock),
    )
    factory = FakeSessionFactory(
        {
            1: ("a" * 64,),
            2: ("b" * 64,),
        }
    )
    evaluator = FakeEvaluator({(1, 1), (2, 1)})
    plan = run_plan(2)

    FakePositionSession.start_diagnostic_attempt = lambda self, request: handle
    try:
        result = LearningEvaluationRunner(
            protocol_manifest=protocol_manifest(plan),
            run_id=plan.run_id,
            session_factory=factory,
            evaluator=evaluator,
            diagnostic_supervisor=supervisor,
        ).run()
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.DIAGNOSTIC_NO_PROGRESS_STOPPED
    assert result.formal_score_allowed is False
    assert result.completed_positions == ()
    assert result.active_position_evidence.attempts == ()
    assert result.active_position_evidence.active_candidate is None
    assert result.active_position_evidence.capture is None
    assert result.active_position_evidence.diagnostic_stop is not None
    assert result.active_position_evidence.diagnostic_stop.reason.value == "no_progress_timeout"
    lifecycle = result.active_position_evidence.diagnostic_stop_lifecycle
    assert lifecycle is not None
    assert lifecycle.completed is True
    stop_identity = result.active_position_evidence.diagnostic_stop_identity
    assert stop_identity is not None
    assert stop_identity.attempt_id == "run-1:task-1:attempt-1"
    assert stop_identity.task_position == 1
    assert stop_identity.attempt_number == 1
    assert stop_identity.agent_session_id == "session-position-1"
    assert stop_identity.provider_session_generation == 1
    assert handle.calls == list(DiagnosticControlStep)
    assert evaluator.calls == []
    assert len(factory.sessions) == 1
    assert factory.sessions[0].attempt_requests == []
    assert factory.sessions[0].capture_requests == []
    assert factory.sessions[0].close_calls == 1
    assert factory.sessions[0].close_diagnostic_lifecycles == [lifecycle]
    assert result.close_evidence is not None
    assert result.close_evidence.diagnostic_stop_lifecycle_reused is True
    assert type(result.close_evidence.agent_phase_close_timing) is ReusedTiming
    assert (
        result.close_evidence.agent_phase_close_timing.source_evidence_id == lifecycle.evidence_id
    )
    assert result.close_evidence.timing.duration_seconds == 3.0
    assert (
        result.close_evidence.timing.started_monotonic
        == result.close_evidence.finalization_timing.started_monotonic
    )
    assert result.close_evidence.credential_state_destroyed is True
    assert result.close_evidence.isolation_proven is True
    projection = build_learning_run_observability_projection(result)
    assert projection.partial_reason is LearningPartialReason.DIAGNOSTIC_NO_PROGRESS_STOPPED
    assert (
        projection.partial_subreason
        is LearningPartialSubreason.DIAGNOSTIC_NO_PROGRESS_TIMEOUT
    )
    assert projection.diagnostic_attempt_count == 1
    assert projection.agent_timing.measured_count == 1
    assert projection.agent_timing.measured_seconds == 600.0
    assert projection.evaluation_timing.not_run_count == 1
    assert projection.cleanup_timing.measured_count == 3
    assert projection.cleanup_timing.reused_count == 1

    stop = result.active_position_evidence.diagnostic_stop
    assert stop is not None
    drifted_stop = replace(
        stop,
        absolute_timeout_seconds=999,
        absolute_deadline_monotonic=1099.0,
    )
    drifted_result = replace(
        result,
        active_position_evidence=replace(
            result.active_position_evidence,
            diagnostic_stop=drifted_stop,
        ),
    )
    with pytest.raises(LearningStatusWireError, match="manifest"):
        build_learning_execution_status(
            manifest_bytes=encode_learning_protocol_manifest(protocol_manifest(plan)),
            results=(drifted_result,),
        )

    forged_stop_identity = replace(
        stop_identity,
        attempt_id="forged-attempt",
    )
    forged_stop_lifecycle = replace(
        lifecycle,
        evidence_id="diagnostic-stop-lifecycle:forged-attempt",
    )
    with pytest.raises(ValueError, match="canonical stopped Attempt"):
        replace(
            result,
            active_position_evidence=replace(
                result.active_position_evidence,
                diagnostic_stop_identity=forged_stop_identity,
                diagnostic_stop_lifecycle=forged_stop_lifecycle,
            ),
            close_evidence=replace(
                result.close_evidence,
                agent_phase_close_timing=replace(
                    result.close_evidence.agent_phase_close_timing,
                    source_evidence_id=forged_stop_lifecycle.evidence_id,
                ),
            ),
        )
    with pytest.raises(ValueError, match="canonical stop lifecycle"):
        replace(
            result.active_position_evidence,
            diagnostic_stop_lifecycle=replace(
                lifecycle,
                evidence_id="diagnostic-stop-lifecycle:forged-attempt",
            ),
        )
    with pytest.raises(ValueError, match="close session"):
        replace(
            result,
            active_position_evidence=replace(
                result.active_position_evidence,
                diagnostic_stop_identity=replace(
                    stop_identity,
                    agent_session_id="different-session",
                ),
            ),
        )
    with pytest.raises(ValueError, match="failure reason"):
        replace(result, failure_code=LearningPartialReason.EXECUTION_INTERRUPTED)
    measured_agent_close = timing("duplicate-agent-close", 90.0)
    with pytest.raises(ValueError, match="reused Agent close"):
        replace(
            result.close_evidence,
            agent_phase_close_timing=measured_agent_close,
        )
    non_reusing_close = replace(
        result.close_evidence,
        diagnostic_stop_lifecycle_reused=False,
        timing=replace(
            result.close_evidence.timing,
            started_monotonic=90.0,
            duration_seconds=4.0,
        ),
        agent_phase_close_timing=measured_agent_close,
    )
    with pytest.raises(ValueError, match="lifecycle reuse"):
        replace(result, close_evidence=non_reusing_close)


def test_absolute_diagnostic_stop_has_a_distinct_public_reason() -> None:
    original = FakePositionSession.start_diagnostic_attempt
    handle = NeverCompletingDiagnosticHandle()
    clock = ManualClock(100.0)
    supervisor = LearningDiagnosticSupervisor(
        monotonic_clock=clock,
        event_waiter=TrustedProgressUntilAbsoluteWaiter(clock, handle),
    )
    factory = FakeSessionFactory({1: ("a" * 64,)})
    plan = run_plan(1)

    FakePositionSession.start_diagnostic_attempt = lambda self, request: handle
    try:
        result = LearningEvaluationRunner(
            protocol_manifest=protocol_manifest(plan),
            run_id=plan.run_id,
            session_factory=factory,
            evaluator=FakeEvaluator({(1, 1)}),
            diagnostic_supervisor=supervisor,
        ).run()
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.DIAGNOSTIC_ABSOLUTE_TIMEOUT_STOPPED
    stop = result.active_position_evidence.diagnostic_stop
    assert stop is not None
    assert stop.reason.value == "absolute_timeout"
    assert stop.stopped_monotonic == stop.absolute_deadline_monotonic
    assert stop.stopped_monotonic < stop.inactivity_deadline_monotonic
    projection = build_learning_run_observability_projection(result)
    assert projection.partial_reason is LearningPartialReason.DIAGNOSTIC_ABSOLUTE_TIMEOUT_STOPPED
    assert (
        projection.partial_subreason
        is LearningPartialSubreason.DIAGNOSTIC_ABSOLUTE_TIMEOUT
    )


def test_unproven_diagnostic_cleanup_is_typed_scoreless_partial() -> None:
    original = FakePositionSession.start_diagnostic_attempt
    handle = NeverCompletingDiagnosticHandle(blocked_step=DiagnosticControlStep.REAP)
    clock = ManualClock()
    supervisor = LearningDiagnosticSupervisor(
        monotonic_clock=clock,
        event_waiter=DeadlineAdvancingWaiter(clock),
    )
    factory = FakeSessionFactory({1: ("a" * 64,)})
    evaluator = FakeEvaluator({(1, 1)})
    plan = run_plan(1)

    FakePositionSession.start_diagnostic_attempt = lambda self, request: handle
    try:
        result = LearningEvaluationRunner(
            protocol_manifest=protocol_manifest(plan),
            run_id=plan.run_id,
            session_factory=factory,
            evaluator=evaluator,
            diagnostic_supervisor=supervisor,
        ).run()
    finally:
        FakePositionSession.start_diagnostic_attempt = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.DIAGNOSTIC_STOP_BLOCKED
    assert result.failure_code is not LearningPartialReason.EVALUATION_INFRASTRUCTURE_FAILURE
    assert result.formal_score_allowed is False
    assert result.active_position_evidence.active_candidate is None
    lifecycle = result.active_position_evidence.diagnostic_stop_lifecycle
    assert lifecycle is not None
    assert lifecycle.completed is False
    assert result.close_evidence is not None
    assert result.close_evidence.agent_phase_close_completed is False
    assert result.close_evidence.agent_process_reaped is False
    with pytest.raises(ValueError, match="drifted from diagnostic stop lifecycle"):
        replace(
            result,
            close_evidence=replace(
                result.close_evidence,
                agent_process_reaped=True,
            ),
        )
    with pytest.raises(ValueError, match="requires diagnostic-stop-blocked reason"):
        replace(
            result,
            failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        )
    assert result.active_position_evidence.diagnostic_stop_identity is not None
    assert handle.calls == list(DiagnosticControlStep)
    assert evaluator.calls == []
    assert factory.sessions[0].close_calls == 1
    assert factory.sessions[0].close_diagnostic_lifecycles == [lifecycle]


def test_candidate_adapter_cannot_override_supervisor_timing() -> None:
    original = FakePositionSession.run_diagnostic_attempt

    def overdue(self, request):
        candidate = original(self, request)
        return replace(
            candidate,
            timing=MeasuredTiming(
                evidence_id=candidate.timing.evidence_id,
                clock_domain_id="fake-monotonic",
                started_monotonic=0.0,
                ended_monotonic=1800.001,
                duration_seconds=1800.001,
            ),
            trusted_progress_events=(
                TrustedProgressEvent(
                    sequence_number=1,
                    observed_monotonic=500.0,
                    kind=TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
                ),
                TrustedProgressEvent(
                    sequence_number=2,
                    observed_monotonic=1699.0,
                    kind=TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED,
                ),
            ),
        )

    FakePositionSession.run_diagnostic_attempt = overdue
    evaluator = FakeEvaluator({(1, 1)})
    try:
        result = execute_learning(
            FakeSessionFactory({1: ("a" * 64,)}),
            evaluator,
            1,
        )
    finally:
        FakePositionSession.run_diagnostic_attempt = original

    assert type(result) is LearningSequenceFinished
    assert result.formal_score_allowed is False
    assert len(evaluator.calls) == 1
    candidate = evaluator.calls[0]
    assert candidate.timing.evidence_id == ("diagnostic-supervisor:run-1:task-1:attempt-1")
    assert candidate.timing.duration_seconds < 1800
    assert candidate.trusted_progress_events == ()


def test_candidate_adapter_cannot_self_report_a_no_progress_stop() -> None:
    original = FakePositionSession.run_diagnostic_attempt

    def inactive(self, request):
        candidate = original(self, request)
        return replace(
            candidate,
            timing=MeasuredTiming(
                evidence_id=candidate.timing.evidence_id,
                clock_domain_id="fake-monotonic",
                started_monotonic=0.0,
                ended_monotonic=600.0,
                duration_seconds=600.0,
            ),
        )

    FakePositionSession.run_diagnostic_attempt = inactive
    evaluator = FakeEvaluator({(1, 1)})
    try:
        result = execute_learning(
            FakeSessionFactory({1: ("a" * 64,)}),
            evaluator,
            1,
        )
    finally:
        FakePositionSession.run_diagnostic_attempt = original

    assert type(result) is LearningSequenceFinished
    assert len(evaluator.calls) == 1
    assert evaluator.calls[0].timing.duration_seconds < 600


def test_candidate_payload_cannot_forge_trusted_control_plane_progress() -> None:
    original = FakePositionSession.run_diagnostic_attempt

    def progressing(self, request):
        candidate = original(self, request)
        return replace(
            candidate,
            timing=MeasuredTiming(
                evidence_id=candidate.timing.evidence_id,
                clock_domain_id="fake-monotonic",
                started_monotonic=0.0,
                ended_monotonic=1000.0,
                duration_seconds=1000.0,
            ),
            trusted_progress_events=(
                TrustedProgressEvent(
                    sequence_number=1,
                    observed_monotonic=500.0,
                    kind=TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
                ),
            ),
        )

    FakePositionSession.run_diagnostic_attempt = progressing
    try:
        result = execute_learning(
            FakeSessionFactory({1: ("a" * 64,)}),
            FakeEvaluator({(1, 1)}),
            1,
        )
    finally:
        FakePositionSession.run_diagnostic_attempt = original

    assert type(result) is LearningSequenceFinished
    assert result.positions[0].attempts[0].candidate.trusted_progress_events == ()


def test_runner_discards_progress_not_published_through_supervisor_sink() -> None:
    original = FakePositionSession.run_diagnostic_attempt

    def future_progress(self, request):
        candidate = original(self, request)
        return replace(
            candidate,
            trusted_progress_events=(
                TrustedProgressEvent(
                    sequence_number=1,
                    observed_monotonic=candidate.timing.ended_monotonic + 1.0,
                    kind=TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
                ),
            ),
        )

    FakePositionSession.run_diagnostic_attempt = future_progress
    try:
        result = execute_learning(
            FakeSessionFactory({1: ("a" * 64,)}),
            FakeEvaluator({(1, 1)}),
            1,
        )
    finally:
        FakePositionSession.run_diagnostic_attempt = original

    assert type(result) is LearningSequenceFinished
    assert result.positions[0].attempts[0].candidate.trusted_progress_events == ()


def test_runner_rejects_measured_close_duration_beyond_lifecycle_deadlines() -> None:
    original = FakePositionSession.close

    def overdue_close(self):
        evidence = original(self)
        return replace(
            evidence,
            timing=MeasuredTiming(
                evidence_id=evidence.timing.evidence_id,
                clock_domain_id="fake-monotonic",
                started_monotonic=0.0,
                ended_monotonic=600.001,
                duration_seconds=600.001,
            ),
        )

    FakePositionSession.close = overdue_close
    try:
        result = execute_learning(
            FakeSessionFactory({1: ("a" * 64,)}),
            FakeEvaluator({(1, 1)}),
            1,
        )
    finally:
        FakePositionSession.close = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN
    assert result.formal_score_allowed is False


def test_runner_rejects_one_lifecycle_phase_beyond_its_own_deadline() -> None:
    original = FakePositionSession.close

    def overdue_agent_close(self):
        evidence = original(self)
        return replace(
            evidence,
            timing=MeasuredTiming(
                evidence_id=evidence.timing.evidence_id,
                clock_domain_id="fake-monotonic",
                started_monotonic=0.0,
                ended_monotonic=124.0,
                duration_seconds=124.0,
            ),
            agent_phase_close_timing=MeasuredTiming(
                evidence_id=evidence.agent_phase_close_timing.evidence_id,
                clock_domain_id="fake-monotonic",
                started_monotonic=0.0,
                ended_monotonic=120.001,
                duration_seconds=120.001,
            ),
            finalization_timing=timing(
                evidence.finalization_timing.evidence_id,
                120.001,
            ),
            memory_cleanup_timing=timing(
                evidence.memory_cleanup_timing.evidence_id,
                121.001,
            ),
            environment_close_timing=timing(
                evidence.environment_close_timing.evidence_id,
                122.001,
            ),
        )

    FakePositionSession.close = overdue_agent_close
    try:
        result = execute_learning(
            FakeSessionFactory({1: ("a" * 64,)}),
            FakeEvaluator({(1, 1)}),
            1,
        )
    finally:
        FakePositionSession.close = original

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN


def test_trace_without_position_n_plus_1_cannot_claim_recall() -> None:
    with pytest.raises(ValueError, match=r"without position N\+1"):
        LearningSignalTrace(
            source_feedback_id="feedback-1",
            capture_id="capture-1",
            source_task_position=1,
            observed_task_position=None,
            recalled_at_next_position=LearningSignalObservation.OBSERVED,
            applied_at_next_position=LearningSignalObservation.UNKNOWN,
            observation_timing_evidence_ids=(),
        )


def test_finished_sequence_cross_binds_trace_to_its_capture_feedback() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    assert type(result) is LearningSequenceFinished
    trace = result.learning_traces[0]

    with pytest.raises(ValueError, match="exactly cover captured failure signals"):
        replace(
            result,
            learning_traces=(replace(trace, source_feedback_id="feedback-other"),),
        )


def test_position_result_rejects_untyped_attempts_and_impossible_green_index() -> None:
    unsolved = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    solved = execute_learning(
        FakeSessionFactory({1: ("d" * 64,)}),
        FakeEvaluator({(1, 1)}),
        1,
    )
    assert type(unsolved) is LearningSequenceFinished
    assert type(solved) is LearningSequenceFinished

    with pytest.raises(ValueError, match="attempts"):
        replace(unsolved.positions[0], attempts=("untyped",))
    with pytest.raises(ValueError, match="first green"):
        replace(solved.positions[0], first_green_attempt=99)

    unsolved_position = unsolved.positions[0]
    first_attempt = unsolved_position.attempts[0]
    shortened_capture = replace(
        unsolved_position.capture,
        source_attempt_id=first_attempt.attempt_id,
        source_feedback_id=first_attempt.feedback.feedback_id,
    )
    with pytest.raises(ValueError, match="three diagnostic Attempts"):
        replace(
            unsolved_position,
            attempts=(first_attempt,),
            capture=shortened_capture,
        )


def test_attempt_result_cross_binds_candidate_evaluation_feedback_and_outer_identity() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "b" * 64, "c" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    assert type(result) is LearningSequenceFinished
    attempt = result.positions[0].attempts[0]

    with pytest.raises(ValueError, match="identity drifted"):
        replace(attempt, attempt_number=2)
    with pytest.raises(ValueError, match="timing drifted"):
        replace(
            attempt,
            feedback_projection_timing=NotRunTiming(
                evidence_id="feedback-not-run:drift",
                reason_code=NotRunReasonCode.TASK_PASSED,
            ),
        )
    with pytest.raises(ValueError, match="LearningPositionStopReason"):
        replace(result.positions[0], stop_reason="private-provider-detail")


def test_unsolved_position_cross_binds_reuse_to_immediate_predecessor() -> None:
    result = execute_learning(
        FakeSessionFactory({1: ("a" * 64, "a" * 64, "a" * 64)}),
        FakeEvaluator(set()),
        1,
    )
    assert type(result) is LearningSequenceFinished
    position = result.positions[0]
    first, second, third = position.attempts
    assert second.evaluation_reuse is not None
    forged_reuse = replace(
        second.evaluation_reuse,
        source_attempt_id="different-attempt",
    )
    forged_second = replace(second, evaluation_reuse=forged_reuse)

    with pytest.raises(ValueError, match="immediately preceding Attempt"):
        replace(position, attempts=(first, forged_second, third))
    with pytest.raises(ValueError, match="cannot conceal"):
        replace(
            position,
            stop_reason=LearningPositionStopReason.MAX_DIAGNOSTIC_ATTEMPTS,
        )
