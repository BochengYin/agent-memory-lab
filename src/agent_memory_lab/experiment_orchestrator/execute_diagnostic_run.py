"""One-task diagnostic slice using the same public lifecycle contracts."""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from agent_memory_lab.execution.host_deadline import (
    HostDeadlineControlError,
    HostDeadlineExpired,
    interrupt_at_host_deadline,
    require_host_deadline_interrupt_support,
)
from agent_memory_lab.execution.lifecycle_deadline import LifecycleDeadlineTracker
from agent_memory_lab.feedback.sanitized_failure_feedback import FeedbackLeakGuard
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
    CodingTaskEnvironmentOpenError,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
    FinalizationDeadlineExceeded,
)
from agent_memory_lab.interfaces.feedback_projector import (
    FeedbackProjectionError,
    FeedbackProjector,
)
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.interfaces.transport import FinalizationPhaseLease
from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.models.agent import (
    AgentPhaseErrorKind,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.audit import MemoryAuditResult
from agent_memory_lab.models.benchmark import (
    GuardVisibility,
    MaterializedCodingTask,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationPhaseRequest,
    GuardAssetDivergence,
    GuardAssetDivergenceOrigin,
    PrivateEvaluationResult,
    validate_evaluation_result_for_request,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    FinalizationEvidence,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemorySetupContext,
    MemorySetupStatus,
    MemoryStateView,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    Exhausted,
    FailedAt,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
    TerminalCodingTaskFailure,
    TerminalCodingTaskFailureEvent,
)
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PartialAttemptRecord,
    PolicyResolutionRecord,
)
from agent_memory_lab.repository_scenario.materialization import materialize_coding_task
from agent_memory_lab.run_records.recorder import (
    CodingTaskPositionJournal,
    PositionJournalStateError,
    RunRecorder,
)


class DiagnosticRunError(RuntimeError):
    pass


@dataclass(frozen=True)
class DiagnosticRunRequest:
    benchmark_run_id: str
    scenario: RepositoryScenario
    task_position: int
    work_root: Path
    policies: ResolvedPolicies
    agent: CodingAgent
    memory_mechanism: MemoryMechanism
    execution_environment: ExecutionEnvironment
    feedback_projector: FeedbackProjector
    recorder: RunRecorder
    monotonic_clock: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class DiagnosticRunResult:
    materialized_task: MaterializedCodingTask
    raw_coding_task_result: CodingTaskResult
    raw_benchmark_run_outcome: BenchmarkRunOutcome
    disposition: BenchmarkRunDisposition
    memory_audit: MemoryAuditResult


def execute_diagnostic_run(request: DiagnosticRunRequest) -> DiagnosticRunResult:
    if request.task_position != 1:
        raise DiagnosticRunError("the one-task diagnostic slice only accepts task_position=1")
    if getattr(request.feedback_projector, "policy", None) is not request.policies.feedback_policy:
        raise DiagnosticRunError("feedback projector does not match suite-owned canonical policy")
    materialized = materialize_coding_task(
        request.scenario,
        task_position=request.task_position,
        destination=request.work_root / "materialized-task",
    )
    policy_resolution_id = f"{request.benchmark_run_id}:policy-resolution"
    request.recorder.record_policy_resolution(
        PolicyResolutionRecord(
            policy_resolution_id=policy_resolution_id,
            policies=request.policies,
        )
    )
    position = request.recorder.open_position(request.task_position)
    try:
        pre_setup = _evaluate_snapshot(
            request,
            materialized,
            position,
            phase=EvaluationPhase.PRE_SETUP,
            attempt_number=None,
            destination=request.work_root / "snapshots/pre-setup",
        )
    except (ExecutionEnvironmentError, OSError) as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.PRE_SETUP_EVALUATION,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=str(error),
        )
    except GuardAssetDivergence as error:
        if error.evidence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE:
            _abort_benchmark_invalid(
                request,
                materialized,
                position,
                phase=RunPhase.PRE_SETUP_EVALUATION,
                partial_state=RunPartialState.POSITION_REACHED,
                reason=str(error),
            )
        return _finish_pre_agent_guard_protocol_failure(
            request,
            materialized,
            position,
            error,
        )
    _record_pre_agent_evaluation(
        request,
        materialized,
        position,
        pre_setup,
        run_phase=RunPhase.PRE_SETUP_EVALUATION,
    )

    setup_phase_instance_id = (
        f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:memory-setup"
    )
    setup_tracker = LifecycleDeadlineTracker(
        evidence_id=f"{setup_phase_instance_id}:evidence",
        phase_instance_id=setup_phase_instance_id,
        task_position=materialized.coding_task.position,
        policy_resolution_id=policy_resolution_id,
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        policies=request.policies,
        monotonic_clock=request.monotonic_clock,
    )
    try:
        require_host_deadline_interrupt_support(phase_label="memory setup")
        with interrupt_at_host_deadline(
            deadline_monotonic=setup_tracker.deadline_monotonic,
            monotonic_clock=request.monotonic_clock,
            phase_label="memory setup",
        ):
            plan = request.memory_mechanism.build_coding_task_setup(
                MemorySetupContext(
                    benchmark_run_id=request.benchmark_run_id,
                    scenario_id=request.scenario.scenario_id,
                    coding_task_id=materialized.coding_task.coding_task_id,
                    task_position=materialized.coding_task.position,
                    public_task_specification=materialized.coding_task.specification,
                    agent_capabilities=frozenset(),
                    memory_state_view=MemoryStateView(scopes=()),
                )
            )
    except HostDeadlineExpired:
        setup = _record_unmaterialized_setup_failure(
            request,
            materialized,
            position,
            setup_tracker,
        )
        return _finish_pre_agent_scored_failure(
            request,
            materialized,
            position,
            failure_event_id=(
                f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
                "memory-setup-timeout"
            ),
            failure=MechanismFailed(MechanismFailurePhase.SETUP),
            setup=setup,
        )
    except HostDeadlineControlError as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.MEMORY_SETUP,
            partial_state=RunPartialState.SETUP_PARTIAL,
            reason=str(error),
        )
    except Exception:
        setup = _record_unmaterialized_setup_failure(
            request,
            materialized,
            position,
            setup_tracker,
        )
        return _finish_pre_agent_scored_failure(
            request,
            materialized,
            position,
            failure_event_id=(
                f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
                "memory-setup-error"
            ),
            failure=MechanismFailed(MechanismFailurePhase.SETUP),
            setup=setup,
        )
    setup_journal = AppliedMemorySetupJournal(
        request.work_root / "run-evidence/memory-setup.jsonl",
        plan,
    )
    setup_lifecycle_evidence = setup_tracker.seal_completed_or_deadline(IncidentActor.MECHANISM)
    setup_status = (
        MemorySetupStatus.COMPLETE
        if setup_lifecycle_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
        else MemorySetupStatus.PARTIAL_TIMEOUT
    )
    setup = setup_journal.seal(
        setup_status,
        phase_evidence_id=setup_lifecycle_evidence.evidence_id,
    )
    position.record_lifecycle_phase(setup_lifecycle_evidence)
    position.record_memory_setup(setup)
    if setup_status is MemorySetupStatus.PARTIAL_TIMEOUT:
        return _finish_pre_agent_scored_failure(
            request,
            materialized,
            position,
            failure_event_id=(
                f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
                "memory-setup-timeout"
            ),
            failure=MechanismFailed(MechanismFailurePhase.SETUP),
            setup=setup,
        )

    try:
        task_entry = _evaluate_snapshot(
            request,
            materialized,
            position,
            phase=EvaluationPhase.TASK_ENTRY,
            attempt_number=None,
            destination=request.work_root / "snapshots/task-entry",
        )
    except (ExecutionEnvironmentError, OSError) as error:
        _record_execution_error_lifecycle_evidence(request, position, error)
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.TASK_ENTRY_EVALUATION,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=str(error),
            setup=setup,
        )
    except GuardAssetDivergence as error:
        if error.evidence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE:
            _abort_benchmark_invalid(
                request,
                materialized,
                position,
                phase=RunPhase.TASK_ENTRY_EVALUATION,
                partial_state=RunPartialState.POSITION_REACHED,
                reason=str(error),
                setup=setup,
            )
        return _finish_pre_agent_guard_protocol_failure(
            request,
            materialized,
            position,
            error,
            setup=setup,
        )
    _record_pre_agent_evaluation(
        request,
        materialized,
        position,
        task_entry,
        run_phase=RunPhase.TASK_ENTRY_EVALUATION,
        setup=setup,
    )

    try:
        task_environment = request.execution_environment.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=materialized.candidate_source,
                task_position=materialized.coding_task.position,
                policy_resolution_id=policy_resolution_id,
                policies=request.policies,
                visible_guard_root=materialized.visible_guard_root,
            )
        )
    except (ExecutionEnvironmentError, OSError) as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.AGENT,
            partial_state=RunPartialState.AGENT_PARTIAL,
            reason=str(error),
            setup=setup,
            environment_open_error=error,
        )
    try:
        session = request.agent.start_coding_task_session(
            StartCodingTaskSessionRequest(
                benchmark_run_id=request.benchmark_run_id,
                scenario_id=request.scenario.scenario_id,
                coding_task_id=materialized.coding_task.coding_task_id,
                task_position=materialized.coding_task.position,
                initial_input=materialized.coding_task.specification,
            )
        )
        agent_session_id = _read_agent_session_id(session)
    except CodingAgentError as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.AGENT,
            partial_state=RunPartialState.AGENT_PARTIAL,
            reason=str(error),
            setup=setup,
            task_environment=task_environment,
        )
    first_green_attempt = None
    terminal_failure = None
    current_feedback = None
    current_feedback_rendered_text = None
    maximum_attempts = request.policies.attempt_policy.max_attempts_per_coding_task
    for attempt_number in range(1, maximum_attempts + 1):
        attempt_id = (
            f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
            f"attempt-{attempt_number}"
        )
        lease = None
        try:
            with task_environment.agent_phase(
                OpenAgentPhaseRequest(
                    attempt_id,
                    request.policies.attempt_policy,
                    request.policies.phase_deadline_policy,
                )
            ) as lease:
                agent_result = session.run_agent_phase(
                    AgentPhaseRequest(
                        attempt_id,
                        (
                            materialized.coding_task.specification
                            if current_feedback is None
                            else current_feedback_rendered_text
                        ),
                        request.policies.attempt_policy,
                        public_feedback=current_feedback,
                    ),
                    lease,
                )
        except AgentOutputParserError:
            if _sealed_agent_phase_evidence(lease) is None:
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason="Agent parser error occurred without a sealed close barrier",
                    setup=setup,
                    task_environment=task_environment,
                )
            agent_result = AgentPhaseResult(
                agent_session_id=agent_session_id,
                attempt_id=attempt_id,
                termination_reason=AgentPhaseTerminationReason.ERROR,
                error_kind=AgentPhaseErrorKind.PARSER,
            )
        except AgentTransportError as error:
            if _sealed_agent_phase_evidence(lease) is None:
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=str(error),
                    setup=setup,
                    task_environment=task_environment,
                )
            agent_result = AgentPhaseResult(
                agent_session_id=agent_session_id,
                attempt_id=attempt_id,
                termination_reason=AgentPhaseTerminationReason.ERROR,
                error_kind=AgentPhaseErrorKind.TRANSPORT,
            )
        except CodingAgentError as error:
            if _sealed_agent_phase_evidence(lease) is None:
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=str(error),
                    setup=setup,
                    task_environment=task_environment,
                )
            agent_result = AgentPhaseResult(
                agent_session_id=agent_session_id,
                attempt_id=attempt_id,
                termination_reason=AgentPhaseTerminationReason.ERROR,
                error_kind=AgentPhaseErrorKind.UNKNOWN,
            )
        except AgentPhaseDeadlineExceeded:
            if _sealed_agent_phase_evidence(lease) is None:
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason="Agent deadline ended without a sealed close barrier",
                    setup=setup,
                    task_environment=task_environment,
                )
            agent_result = AgentPhaseResult(
                agent_session_id=agent_session_id,
                attempt_id=attempt_id,
                termination_reason=AgentPhaseTerminationReason.TIMEOUT,
            )
        except ExecutionEnvironmentError as error:
            _record_execution_error_lifecycle_evidence(request, position, error)
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.AGENT,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason=str(error),
                setup=setup,
                task_environment=task_environment,
                evidence_integrity=error.evidence_integrity,
            )

        phase_evidence = _sealed_agent_phase_evidence(lease)
        if phase_evidence is None:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.AGENT,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason="Agent phase ended without a sealed close barrier",
                setup=setup,
                task_environment=task_environment,
            )
        try:
            _validate_agent_attempt_identity(
                session=session,
                expected_agent_session_id=agent_session_id,
                expected_attempt_id=attempt_id,
                agent_result=agent_result,
                phase_evidence=phase_evidence,
            )
        except CodingAgentError as error:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.AGENT,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason=str(error),
                setup=setup,
                task_environment=task_environment,
            )

        try:
            attempt = _evaluate_snapshot(
                request,
                materialized,
                position,
                phase=EvaluationPhase.ATTEMPT,
                attempt_number=attempt_number,
                destination=request.work_root / f"snapshots/attempt-{attempt_number}",
            )
        except (ExecutionEnvironmentError, OSError) as error:
            _record_execution_error_lifecycle_evidence(request, position, error)
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.EVALUATION,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason=str(error),
                setup=setup,
                task_environment=task_environment,
            )
        except GuardAssetDivergence as error:
            reason = str(error)
            try:
                position.record_partial_attempt(
                    _build_partial_attempt_record(
                        task_position=materialized.coding_task.position,
                        attempt_number=attempt_number,
                        attempt_id=attempt_id,
                        policy_resolution_id=policy_resolution_id,
                        input_feedback=current_feedback,
                        phase_evidence=phase_evidence,
                        agent_result=agent_result,
                        divergence=error,
                    )
                )
            except (PositionJournalStateError, ValueError) as record_error:
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=f"invalid partial Attempt evidence: {record_error}",
                    setup=setup,
                    task_environment=task_environment,
                )
            if error.evidence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE:
                _abort_benchmark_invalid(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.EVALUATION,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=reason,
                    setup=setup,
                    task_environment=task_environment,
                )
            position.record_incident(
                BenchmarkRunIncident(
                    incident_id=(
                        f"{request.benchmark_run_id}:task-"
                        f"{materialized.coding_task.position}:attempt-{attempt_number}:"
                        "guard-asset-divergence"
                    ),
                    kind=IncidentKind.PROTOCOL,
                    reason=reason,
                    actor=error.evidence.actor,
                    earliest_affected_task_position=materialized.coding_task.position,
                    evidence_integrity=error.evidence.evidence_integrity,
                )
            )
            terminal_failure = position.record_terminal_failure(
                (
                    f"{request.benchmark_run_id}:task-"
                    f"{materialized.coding_task.position}:attempt-{attempt_number}:"
                    "protocol-failed"
                ),
                ProtocolFailed(error.evidence.actor, reason),
            )
            break

        published_feedback = None
        published_feedback_rendered_text = None
        if (
            attempt.infrastructure_failure_reason is None
            and not attempt.passed
            and attempt_number < maximum_attempts
        ):
            try:
                published_feedback = request.feedback_projector.project(
                    source_attempt_id=attempt_id,
                    private_result=attempt.private_result,
                )
                published_feedback_rendered_text = _validate_projected_feedback(
                    source_attempt_id=attempt_id,
                    private_result=attempt.private_result,
                    feedback=published_feedback,
                )
            except FeedbackProjectionError as error:
                try:
                    position.record_attempt(
                        _build_attempt_record(
                            task_position=materialized.coding_task.position,
                            attempt_number=attempt_number,
                            attempt_id=attempt_id,
                            policy_resolution_id=policy_resolution_id,
                            input_feedback=current_feedback,
                            phase_evidence=phase_evidence,
                            agent_result=agent_result,
                            evaluation=attempt,
                            published_feedback=None,
                        )
                    )
                except (PositionJournalStateError, ValueError) as record_error:
                    _abort_infrastructure(
                        request,
                        materialized,
                        position,
                        phase=RunPhase.AGENT,
                        partial_state=RunPartialState.AGENT_PARTIAL,
                        reason=f"invalid Attempt evidence: {record_error}",
                        setup=setup,
                        task_environment=task_environment,
                    )
                _abort_benchmark_invalid(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.EVALUATION,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=str(error),
                    setup=setup,
                    task_environment=task_environment,
                )
        try:
            position.record_attempt(
                _build_attempt_record(
                    task_position=materialized.coding_task.position,
                    attempt_number=attempt_number,
                    attempt_id=attempt_id,
                    policy_resolution_id=policy_resolution_id,
                    input_feedback=current_feedback,
                    phase_evidence=phase_evidence,
                    agent_result=agent_result,
                    evaluation=attempt,
                    published_feedback=published_feedback,
                )
            )
        except (PositionJournalStateError, ValueError) as record_error:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.AGENT,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason=f"invalid Attempt evidence: {record_error}",
                setup=setup,
                task_environment=task_environment,
            )
        if attempt.infrastructure_failure_reason is not None:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.EVALUATION,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason=attempt.infrastructure_failure_reason,
                setup=setup,
                task_environment=task_environment,
            )
        if attempt.passed:
            first_green_attempt = attempt_number
            break
        current_feedback = published_feedback
        current_feedback_rendered_text = published_feedback_rendered_text

    if first_green_attempt is None and terminal_failure is None:
        terminal_failure = position.record_terminal_failure(
            "attempts-exhausted",
            Exhausted(maximum_attempts),
        )

    finalization_lease: FinalizationPhaseLease | None = None
    finalization_lifecycle_recorded = False
    try:
        with task_environment.finalization_phase(
            OpenFinalizationPhaseRequest(
                coding_task_id=materialized.coding_task.coding_task_id,
                task_position=materialized.coding_task.position,
                policy_resolution_id=policy_resolution_id,
                policies=request.policies,
            )
        ) as finalization_lease:
            session_summary = session.finalize(
                FinalizeCodingTaskSessionRequest(materialized.coding_task.coding_task_id),
                finalization_lease,
            )
            _validate_finalization_summary_identity(
                session_summary,
                expected_agent_session_id=agent_session_id,
                expected_coding_task_id=materialized.coding_task.coding_task_id,
            )
        finalization_lifecycle_evidence = finalization_lease.evidence
        position.record_lifecycle_phase(finalization_lifecycle_evidence)
        finalization_lifecycle_recorded = True
        position.record_finalization(
            FinalizationEvidence(
                task_position=materialized.coding_task.position,
                session_summary=session_summary,
                finalize_call_count=1,
                candidate_code_read_only=True,
                network_disabled=True,
                model_gateway_available=False,
                phase_evidence_id=finalization_lifecycle_evidence.evidence_id,
            )
        )
    except FinalizationDeadlineExceeded as error:
        finalization_error_evidence = ()
        if not finalization_lifecycle_recorded:
            finalization_error_evidence = _record_finalization_error_evidence_bounded(
                request,
                materialized,
                position,
                finalization_lease,
                error,
                setup,
                task_environment,
                terminal_failure,
                first_green_attempt,
                reason_prefix="invalid finalization deadline evidence",
            )
        if len(finalization_error_evidence) != 1 or not (
            finalization_error_evidence[0].policy_field is DeadlinePolicyField.FINALIZATION
            and finalization_error_evidence[0].attribution is IncidentActor.MECHANISM
            and finalization_error_evidence[0].termination_reason
            is LifecycleTerminationReason.DEADLINE
        ):
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.FINALIZATION,
                partial_state=RunPartialState.FINALIZATION_PARTIAL,
                reason="invalid finalization deadline evidence",
                setup=setup,
                task_environment=task_environment,
                sealed_scored_failure=terminal_failure,
                first_green_attempt=first_green_attempt,
            )
        finalization_failure = position.record_terminal_failure(
            (
                f"{request.benchmark_run_id}:task-"
                f"{materialized.coding_task.position}:finalization-deadline"
            ),
            MechanismFailed(MechanismFailurePhase.FINALIZATION),
        )
        if terminal_failure is None or isinstance(terminal_failure.failure, Exhausted):
            terminal_failure = finalization_failure
    except CodingAgentError as error:
        finalization_error_evidence = ()
        if not finalization_lifecycle_recorded:
            finalization_error_evidence = _record_finalization_error_evidence_bounded(
                request,
                materialized,
                position,
                finalization_lease,
                error,
                setup,
                task_environment,
                terminal_failure,
                first_green_attempt,
                reason_prefix="invalid finalization Agent error evidence",
            )
        mechanism_evidence = tuple(
            item
            for item in finalization_error_evidence
            if item.policy_field is DeadlinePolicyField.FINALIZATION
            and item.attribution is IncidentActor.MECHANISM
            and item.termination_reason is LifecycleTerminationReason.ERROR
        )
        if len(mechanism_evidence) != 1:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.FINALIZATION,
                partial_state=RunPartialState.FINALIZATION_PARTIAL,
                reason=str(error),
                setup=setup,
                task_environment=task_environment,
                sealed_scored_failure=terminal_failure,
                first_green_attempt=first_green_attempt,
            )
        finalization_failure = position.record_terminal_failure(
            (
                f"{request.benchmark_run_id}:task-"
                f"{materialized.coding_task.position}:finalization-error"
            ),
            MechanismFailed(MechanismFailurePhase.FINALIZATION),
        )
        if terminal_failure is None or isinstance(terminal_failure.failure, Exhausted):
            terminal_failure = finalization_failure
    except (
        ExecutionEnvironmentError,
        PositionJournalStateError,
        ValueError,
    ) as error:
        if not finalization_lifecycle_recorded:
            _record_finalization_error_evidence_bounded(
                request,
                materialized,
                position,
                finalization_lease,
                error,
                setup,
                task_environment,
                terminal_failure,
                first_green_attempt,
                reason_prefix="invalid finalization failure evidence",
            )
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.FINALIZATION,
            partial_state=RunPartialState.FINALIZATION_PARTIAL,
            reason=str(error),
            setup=setup,
            task_environment=task_environment,
            sealed_scored_failure=terminal_failure,
            first_green_attempt=first_green_attempt,
            evidence_integrity=getattr(error, "evidence_integrity", True),
        )

    cleanup = _record_empty_memory_cleanup(
        request,
        materialized,
        position,
        setup,
    )
    if cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.MEMORY_CLEANUP,
            partial_state=RunPartialState.FINALIZATION_PARTIAL,
            reason=cleanup.reason or "memory cleanup deadline expired",
            setup=setup,
            task_environment=task_environment,
            cleanup_already_recorded=True,
            sealed_scored_failure=terminal_failure,
            first_green_attempt=first_green_attempt,
            evidence_integrity=True,
        )
    _, close_error = _record_environment_close(
        request,
        materialized,
        position,
        task_environment,
    )
    if close_error is not None:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.ENVIRONMENT_CLOSE,
            partial_state=RunPartialState.FINALIZATION_PARTIAL,
            reason=str(close_error),
            setup=setup,
            task_environment=task_environment,
            cleanup_already_recorded=True,
            sealed_scored_failure=terminal_failure,
            first_green_attempt=first_green_attempt,
            evidence_integrity=close_error.evidence_integrity,
        )
    if terminal_failure is None:
        raw_task_result = CodingTaskResult(
            materialized.coding_task.position, first_green_attempt, Completed()
        )
        raw_run_outcome: BenchmarkRunOutcome = CompletedBenchmarkRun()
    else:
        failure = terminal_failure.failure
        raw_task_result = CodingTaskResult(
            materialized.coding_task.position,
            first_green_attempt,
            failure,
            primary_failure_event_id=terminal_failure.event_id,
        )
        raw_run_outcome = FailedAt(materialized.coding_task.position, failure)
    position.record_raw_outcome(raw_task_result)
    position.seal()
    request.recorder.record_benchmark_run_outcome(raw_run_outcome)
    request.recorder.record_disposition(BenchmarkRunDisposition.SCORED)

    audit = MemoryAudit().audit(
        benchmark_run_id=request.benchmark_run_id,
        raw_results=(raw_task_result,),
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
        run_records=request.recorder.envelopes,
        expected_mechanism_id=plan.mechanism_id,
    )
    request.recorder.record_memory_audit(audit.verdict)
    return DiagnosticRunResult(
        materialized_task=materialized,
        raw_coding_task_result=raw_task_result,
        raw_benchmark_run_outcome=raw_run_outcome,
        disposition=BenchmarkRunDisposition.SCORED,
        memory_audit=audit,
    )


def _record_unmaterialized_setup_failure(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    tracker: LifecycleDeadlineTracker,
) -> AppliedMemorySetupRecord:
    lifecycle_evidence = tracker.seal_failure(IncidentActor.MECHANISM)
    mechanism_id = getattr(request.memory_mechanism, "mechanism_id", None)
    if not isinstance(mechanism_id, str) or not mechanism_id:
        mechanism_id = type(request.memory_mechanism).__name__
    setup = AppliedMemorySetupRecord(
        mechanism_id=mechanism_id,
        coding_task_id=materialized.coding_task.coding_task_id,
        entries=(),
        setup_status=(
            MemorySetupStatus.PARTIAL_TIMEOUT
            if lifecycle_evidence.termination_reason is LifecycleTerminationReason.DEADLINE
            else MemorySetupStatus.PARTIAL_FAILED
        ),
        phase_evidence_id=lifecycle_evidence.evidence_id,
    )
    position.record_lifecycle_phase(lifecycle_evidence)
    position.record_memory_setup(setup)
    return setup


def _finish_pre_agent_guard_protocol_failure(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    divergence: GuardAssetDivergence,
    *,
    setup: AppliedMemorySetupRecord | None = None,
) -> DiagnosticRunResult:
    evidence = divergence.evidence
    if evidence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE:
        raise AssertionError("pristine divergence must use BenchmarkInvalid")
    reason = str(divergence)
    position.record_incident(
        BenchmarkRunIncident(
            incident_id=(
                f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
                "guard-asset-divergence"
            ),
            kind=IncidentKind.PROTOCOL,
            reason=reason,
            actor=evidence.actor,
            earliest_affected_task_position=materialized.coding_task.position,
            evidence_integrity=evidence.evidence_integrity,
        )
    )
    return _finish_pre_agent_scored_failure(
        request,
        materialized,
        position,
        failure_event_id=(
            f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
            "protocol-failed"
        ),
        failure=ProtocolFailed(evidence.actor, reason),
        setup=setup,
    )


def _finish_pre_agent_scored_failure(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    failure_event_id: str,
    failure: TerminalCodingTaskFailure,
    setup: AppliedMemorySetupRecord | None,
) -> DiagnosticRunResult:
    failure_event = position.record_terminal_failure(
        failure_event_id,
        failure,
    )
    cleanup = _record_empty_memory_cleanup(
        request,
        materialized,
        position,
        setup,
    )
    if cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED:
        position.record_incident(
            BenchmarkRunIncident(
                incident_id=(
                    f"{request.benchmark_run_id}:memory_cleanup:" "secondary-infrastructure"
                ),
                kind=IncidentKind.INFRASTRUCTURE,
                reason=cleanup.reason or "memory cleanup deadline expired",
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=materialized.coding_task.position,
                evidence_integrity=True,
            )
        )
    _record_environment_close(
        request,
        materialized,
        position,
        None,
    )
    failure = failure_event.failure
    raw_task_result = CodingTaskResult(
        task_position=materialized.coding_task.position,
        first_green_attempt=None,
        outcome=failure,
        primary_failure_event_id=failure_event.event_id,
    )
    raw_run_outcome: BenchmarkRunOutcome = FailedAt(
        materialized.coding_task.position,
        failure,
    )
    position.record_raw_outcome(raw_task_result)
    position.seal()
    request.recorder.record_benchmark_run_outcome(raw_run_outcome)
    request.recorder.record_disposition(BenchmarkRunDisposition.SCORED)
    audit = MemoryAudit().audit(
        benchmark_run_id=request.benchmark_run_id,
        raw_results=(raw_task_result,),
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
        run_records=request.recorder.envelopes,
        expected_mechanism_id=(
            setup.mechanism_id
            if setup is not None
            else getattr(request.memory_mechanism, "mechanism_id", None)
        ),
    )
    request.recorder.record_memory_audit(audit.verdict)
    return DiagnosticRunResult(
        materialized_task=materialized,
        raw_coding_task_result=raw_task_result,
        raw_benchmark_run_outcome=raw_run_outcome,
        disposition=BenchmarkRunDisposition.SCORED,
        memory_audit=audit,
    )


def _record_empty_memory_cleanup(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    setup: AppliedMemorySetupRecord | None,
) -> MemoryCleanupRecord:
    """Seal the no-surface cleanup phase before its domain verdict is appended."""
    phase_instance_id = (
        f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:memory-cleanup"
    )
    evidence_id = f"{phase_instance_id}:evidence"
    tracker = LifecycleDeadlineTracker(
        evidence_id=evidence_id,
        phase_instance_id=phase_instance_id,
        task_position=materialized.coding_task.position,
        policy_resolution_id=f"{request.benchmark_run_id}:policy-resolution",
        policy_field=DeadlinePolicyField.MEMORY_CLEANUP,
        policies=request.policies,
        monotonic_clock=request.monotonic_clock,
    )
    lifecycle_evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
    if lifecycle_evidence.termination_reason is LifecycleTerminationReason.COMPLETED:
        if setup is not None and not setup.entries:
            if setup.setup_status is MemorySetupStatus.COMPLETE:
                cleanup = MemoryCleanupRecord.for_empty_setup(
                    setup,
                    phase_evidence_id=evidence_id,
                )
            else:
                cleanup = MemoryCleanupRecord(
                    mechanism_id=setup.mechanism_id,
                    coding_task_id=setup.coding_task_id,
                    status=MemoryCleanupStatus.ROLLED_BACK,
                    removed_contribution_ids=(),
                    attribution=MemoryCleanupAttribution.HARNESS,
                    phase_evidence_id=evidence_id,
                )
        else:
            cleanup = MemoryCleanupRecord(
                mechanism_id=getattr(
                    request.memory_mechanism,
                    "mechanism_id",
                    "not-initialized",
                ),
                coding_task_id=materialized.coding_task.coding_task_id,
                status=MemoryCleanupStatus.CLEANED,
                removed_contribution_ids=(),
                attribution=MemoryCleanupAttribution.HARNESS,
                phase_evidence_id=evidence_id,
            )
    else:
        cleanup = MemoryCleanupRecord(
            mechanism_id=getattr(
                request.memory_mechanism,
                "mechanism_id",
                "not-initialized",
            ),
            coding_task_id=materialized.coding_task.coding_task_id,
            status=MemoryCleanupStatus.CLEANUP_FAILED,
            removed_contribution_ids=(),
            attribution=MemoryCleanupAttribution.HARNESS,
            phase_evidence_id=evidence_id,
            reason="memory cleanup deadline expired",
        )
    position.record_lifecycle_phase(lifecycle_evidence)
    position.record_memory_cleanup(cleanup)
    return cleanup


def _record_environment_close(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    task_environment: CodingTaskEnvironment | None,
    environment_open_error: BaseException | None = None,
) -> tuple[EnvironmentCloseEvidence, ExecutionEnvironmentError | None]:
    existing = next(
        (
            envelope.payload
            for envelope in request.recorder.envelopes
            if isinstance(envelope.payload, EnvironmentCloseEvidence)
            and envelope.payload.task_position == materialized.coding_task.position
        ),
        None,
    )
    if existing is not None:
        return existing, None

    if task_environment is None and isinstance(
        environment_open_error, CodingTaskEnvironmentOpenError
    ):
        if environment_open_error.close_result is not None:
            _record_lifecycle_evidence_once(
                request,
                position,
                environment_open_error.close_result.phase_evidence,
            )
        close_evidence = environment_open_error.to_environment_close_evidence(
            task_position=materialized.coding_task.position,
        )
        position.record_environment_close(close_evidence)
        return close_evidence, None

    if task_environment is None and environment_open_error is not None:
        phase_instance_id = (
            f"{request.benchmark_run_id}:task-"
            f"{materialized.coding_task.position}:environment-close"
        )
        tracker = LifecycleDeadlineTracker(
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            task_position=materialized.coding_task.position,
            policy_resolution_id=f"{request.benchmark_run_id}:policy-resolution",
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            policies=request.policies,
            monotonic_clock=request.monotonic_clock,
        )
        lifecycle_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
        close_evidence = EnvironmentCloseEvidence(
            task_position=materialized.coding_task.position,
            environment_closed=False,
            credential_state_destroyed=False,
            evidence_integrity=False,
            phase_evidence_id=lifecycle_evidence.evidence_id,
            resource_disposition=EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
        )
        position.record_lifecycle_phase(lifecycle_evidence)
        position.record_environment_close(close_evidence)
        return close_evidence, None

    if task_environment is None:
        close_evidence = EnvironmentCloseEvidence(
            task_position=materialized.coding_task.position,
            environment_closed=False,
            credential_state_destroyed=True,
            evidence_integrity=True,
            phase_evidence_id=None,
            resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
        )
        position.record_environment_close(close_evidence)
        return close_evidence, None

    try:
        close_result = task_environment.close()
    except ExecutionEnvironmentError as error:
        close_lifecycle_evidence = tuple(
            item
            for item in error.lifecycle_evidence
            if item.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
        )
        if len(close_lifecycle_evidence) != 1:
            return _record_unproven_environment_close(
                request,
                materialized,
                position,
                reason=str(error),
            )
        lifecycle_evidence = close_lifecycle_evidence[0]
        try:
            if (
                lifecycle_evidence.task_position != materialized.coding_task.position
                or lifecycle_evidence.policy_resolution_id
                != f"{request.benchmark_run_id}:policy-resolution"
                or lifecycle_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
                or lifecycle_evidence.attribution is not IncidentActor.INFRASTRUCTURE
            ):
                raise ValueError("environment close error carried invalid close evidence")
            lifecycle_evidence.validate_against(request.policies)
            close_evidence = EnvironmentCloseEvidence(
                task_position=materialized.coding_task.position,
                environment_closed=False,
                credential_state_destroyed=False,
                evidence_integrity=error.evidence_integrity,
                phase_evidence_id=lifecycle_evidence.evidence_id,
                resource_disposition=EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
            )
            _record_lifecycle_evidence_once(request, position, lifecycle_evidence)
            position.record_environment_close(close_evidence)
        except (
            DiagnosticRunError,
            PositionJournalStateError,
            TypeError,
            ValueError,
        ):
            return _record_unproven_environment_close(
                request,
                materialized,
                position,
                reason=str(error),
            )
        return close_evidence, error

    _record_lifecycle_evidence_once(request, position, close_result.phase_evidence)
    position.record_environment_close(close_result.close_evidence)
    return close_result.close_evidence, None


def _record_unproven_environment_close(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    reason: str,
) -> tuple[EnvironmentCloseEvidence, ExecutionEnvironmentError]:
    """Fail closed when an adapter cannot provide one valid close interval."""

    phase_instance_id = (
        f"{request.benchmark_run_id}:task-"
        f"{materialized.coding_task.position}:environment-close:fallback"
    )
    tracker = LifecycleDeadlineTracker(
        evidence_id=f"{phase_instance_id}:evidence",
        phase_instance_id=phase_instance_id,
        task_position=materialized.coding_task.position,
        policy_resolution_id=f"{request.benchmark_run_id}:policy-resolution",
        policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
        policies=request.policies,
        monotonic_clock=request.monotonic_clock,
    )
    lifecycle_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
    close_evidence = EnvironmentCloseEvidence(
        task_position=materialized.coding_task.position,
        environment_closed=False,
        credential_state_destroyed=False,
        evidence_integrity=False,
        phase_evidence_id=lifecycle_evidence.evidence_id,
        resource_disposition=EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
    )
    position.record_lifecycle_phase(lifecycle_evidence)
    position.record_environment_close(close_evidence)
    bounded_error = ExecutionEnvironmentError(
        reason,
        evidence_integrity=False,
        lifecycle_evidence=(lifecycle_evidence,),
    )
    return close_evidence, bounded_error


def _record_finalization_error_evidence(
    request: DiagnosticRunRequest,
    position: CodingTaskPositionJournal,
    lease: FinalizationPhaseLease | None,
    error: BaseException,
) -> tuple[LifecyclePhaseEvidence, ...]:
    evidence = tuple(getattr(error, "lifecycle_evidence", ()))
    if not evidence and lease is not None:
        try:
            evidence = (lease.evidence,)
        except ExecutionEnvironmentError:
            evidence = ()
    for item in evidence:
        _record_lifecycle_evidence_once(request, position, item)
    return evidence


def _record_finalization_error_evidence_bounded(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    lease: FinalizationPhaseLease | None,
    error: BaseException,
    setup: AppliedMemorySetupRecord | None,
    task_environment: CodingTaskEnvironment,
    terminal_failure: TerminalCodingTaskFailureEvent | None,
    first_green_attempt: int | None,
    *,
    reason_prefix: str,
) -> tuple[LifecyclePhaseEvidence, ...]:
    try:
        return _record_finalization_error_evidence(request, position, lease, error)
    except (
        DiagnosticRunError,
        PositionJournalStateError,
        TypeError,
        ValueError,
    ) as evidence_error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.FINALIZATION,
            partial_state=RunPartialState.FINALIZATION_PARTIAL,
            reason=f"{reason_prefix}: {evidence_error}",
            setup=setup,
            task_environment=task_environment,
            sealed_scored_failure=terminal_failure,
            first_green_attempt=first_green_attempt,
        )


def _record_lifecycle_evidence_once(
    request: DiagnosticRunRequest,
    position: CodingTaskPositionJournal,
    evidence: LifecyclePhaseEvidence,
) -> None:
    existing = next(
        (
            envelope.payload
            for envelope in request.recorder.envelopes
            if isinstance(envelope.payload, LifecyclePhaseEvidence)
            and envelope.payload.evidence_id == evidence.evidence_id
        ),
        None,
    )
    if existing is None:
        position.record_lifecycle_phase(evidence)
        return
    if existing != evidence:
        raise DiagnosticRunError(f"conflicting lifecycle evidence for {evidence.evidence_id}")


def _record_execution_error_lifecycle_evidence(
    request: DiagnosticRunRequest,
    position: CodingTaskPositionJournal,
    error: BaseException,
) -> None:
    for evidence in tuple(getattr(error, "lifecycle_evidence", ())):
        _record_lifecycle_evidence_once(request, position, evidence)


def _abort_infrastructure(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    phase: RunPhase,
    partial_state: RunPartialState,
    reason: str,
    setup: AppliedMemorySetupRecord | None = None,
    task_environment: CodingTaskEnvironment | None = None,
    cleanup_already_recorded: bool = False,
    sealed_scored_failure: TerminalCodingTaskFailureEvent | None = None,
    first_green_attempt: int | None = None,
    evidence_integrity: bool = False,
    environment_open_error: BaseException | None = None,
) -> NoReturn:
    if sealed_scored_failure is not None and evidence_integrity:
        _abort_after_secondary_infrastructure_incident(
            request,
            materialized,
            position,
            phase=phase,
            reason=reason,
            setup=setup,
            task_environment=task_environment,
            cleanup_already_recorded=cleanup_already_recorded,
            sealed_scored_failure=sealed_scored_failure,
            first_green_attempt=first_green_attempt,
        )
    _abort_excluded_run(
        request,
        materialized,
        position,
        phase=phase,
        partial_state=partial_state,
        reason=reason,
        incident_kind=IncidentKind.INFRASTRUCTURE,
        incident_actor=IncidentActor.INFRASTRUCTURE,
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        setup=setup,
        task_environment=task_environment,
        cleanup_already_recorded=cleanup_already_recorded,
        environment_open_error=environment_open_error,
    )


def _abort_after_secondary_infrastructure_incident(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    phase: RunPhase,
    reason: str,
    setup: AppliedMemorySetupRecord | None,
    task_environment: CodingTaskEnvironment | None,
    cleanup_already_recorded: bool,
    sealed_scored_failure: TerminalCodingTaskFailureEvent,
    first_green_attempt: int | None,
) -> NoReturn:
    position.record_incident(
        BenchmarkRunIncident(
            incident_id=f"{request.benchmark_run_id}:{phase.value}:secondary-infrastructure",
            kind=IncidentKind.INFRASTRUCTURE,
            reason=reason,
            actor=IncidentActor.INFRASTRUCTURE,
            earliest_affected_task_position=materialized.coding_task.position,
            evidence_integrity=True,
        )
    )
    if not cleanup_already_recorded:
        _record_empty_memory_cleanup(
            request,
            materialized,
            position,
            setup,
        )

    close_evidence, close_error = _record_environment_close(
        request,
        materialized,
        position,
        task_environment,
    )
    if close_error is not None:
        position.record_incident(
            BenchmarkRunIncident(
                incident_id=f"{request.benchmark_run_id}:environment_close:secondary-close",
                kind=IncidentKind.INFRASTRUCTURE,
                reason=str(close_error),
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=materialized.coding_task.position,
                evidence_integrity=close_error.evidence_integrity,
            )
        )
    if not close_evidence.evidence_integrity:
        position.record_run_abort(
            RunAbort(
                phase=RunPhase.ENVIRONMENT_CLOSE,
                target_task_position=materialized.coding_task.position,
                reached_task_position=materialized.coding_task.position,
                partial_state=RunPartialState.FINALIZATION_PARTIAL,
                evidence_integrity=False,
            )
        )
        position.seal()
        request.recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)
        raise DiagnosticRunError(reason)

    failure = sealed_scored_failure.failure
    raw_task_result = CodingTaskResult(
        task_position=materialized.coding_task.position,
        first_green_attempt=first_green_attempt,
        outcome=failure,
        primary_failure_event_id=sealed_scored_failure.event_id,
    )
    raw_run_outcome = FailedAt(materialized.coding_task.position, failure)
    position.record_raw_outcome(raw_task_result)
    position.seal()
    request.recorder.record_benchmark_run_outcome(raw_run_outcome)
    request.recorder.record_disposition(BenchmarkRunDisposition.SCORED)
    raise DiagnosticRunError(reason)


def _abort_benchmark_invalid(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    phase: RunPhase,
    partial_state: RunPartialState,
    reason: str,
    setup: AppliedMemorySetupRecord | None = None,
    task_environment: CodingTaskEnvironment | None = None,
) -> NoReturn:
    _abort_excluded_run(
        request,
        materialized,
        position,
        phase=phase,
        partial_state=partial_state,
        reason=reason,
        incident_kind=IncidentKind.BENCHMARK,
        incident_actor=IncidentActor.BENCHMARK,
        disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
        setup=setup,
        task_environment=task_environment,
    )


def _abort_excluded_run(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    phase: RunPhase,
    partial_state: RunPartialState,
    reason: str,
    incident_kind: IncidentKind,
    incident_actor: IncidentActor,
    disposition: BenchmarkRunDisposition,
    setup: AppliedMemorySetupRecord | None,
    task_environment: CodingTaskEnvironment | None,
    cleanup_already_recorded: bool = False,
    environment_open_error: BaseException | None = None,
) -> NoReturn:
    position.record_incident(
        BenchmarkRunIncident(
            incident_id=f"{request.benchmark_run_id}:{phase.value}:{incident_kind.value}",
            kind=incident_kind,
            reason=reason,
            actor=incident_actor,
            earliest_affected_task_position=materialized.coding_task.position,
            evidence_integrity=False,
        )
    )
    if not cleanup_already_recorded:
        _record_empty_memory_cleanup(
            request,
            materialized,
            position,
            setup,
        )
    _, close_error = _record_environment_close(
        request,
        materialized,
        position,
        task_environment,
        environment_open_error,
    )
    if close_error is not None:
        position.record_incident(
            BenchmarkRunIncident(
                incident_id=f"{request.benchmark_run_id}:environment_close:secondary-close",
                kind=IncidentKind.INFRASTRUCTURE,
                reason=str(close_error),
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=materialized.coding_task.position,
                evidence_integrity=close_error.evidence_integrity,
            )
        )
    position.record_run_abort(
        RunAbort(
            phase=phase,
            target_task_position=materialized.coding_task.position,
            reached_task_position=materialized.coding_task.position,
            partial_state=partial_state,
            evidence_integrity=False,
        )
    )
    position.seal()
    request.recorder.record_disposition(disposition)
    raise DiagnosticRunError(reason)


def _evaluate_snapshot(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    phase: EvaluationPhase,
    attempt_number: int | None,
    destination: Path,
):
    _verify_protected_visible_guards(
        materialized,
        request.scenario,
        phase=phase,
    )
    snapshot = _freeze_candidate_snapshot(
        materialized.candidate_source,
        destination,
        phase=phase,
    )
    snapshot_suffix = phase.value if attempt_number is None else f"{phase.value}:{attempt_number}"
    phase_request = EvaluationPhaseRequest(
        snapshot_id=f"{request.benchmark_run_id}:{snapshot_suffix}",
        phase=phase,
        task_position=materialized.coding_task.position,
        attempt_number=attempt_number,
        candidate_snapshot=snapshot,
        scenario_bundle_root=request.scenario.bundle_root,
        authoritative_guards=request.scenario.authoritative_guards,
        invocation_plan=request.scenario.evaluation_invocation_plan,
        policy_resolution_id=f"{request.benchmark_run_id}:policy-resolution",
        policies=request.policies,
    )
    try:
        execution = request.execution_environment.run_evaluation_phase(phase_request)
    except (ExecutionEnvironmentError, GuardAssetDivergence) as error:
        try:
            for lifecycle_evidence in getattr(error, "lifecycle_evidence", ()):
                _record_lifecycle_evidence_once(request, position, lifecycle_evidence)
        except (
            DiagnosticRunError,
            PositionJournalStateError,
            TypeError,
            ValueError,
        ) as evidence_error:
            raise ExecutionEnvironmentError(
                f"invalid evaluation lifecycle evidence: {evidence_error}",
                evidence_integrity=False,
            ) from error
        raise
    try:
        for lifecycle_evidence in execution.invocation_evidence:
            position.record_lifecycle_phase(lifecycle_evidence)
        position.record_lifecycle_phase(execution.phase_evidence)
        result = execution.result
        _validate_evaluation_result_contract(result, phase_request)
    except (AttributeError, PositionJournalStateError, TypeError, ValueError) as error:
        raise ExecutionEnvironmentError(
            f"invalid evaluation lifecycle evidence: {error}",
            evidence_integrity=False,
        ) from error
    return result


def _record_pre_agent_evaluation(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    result: EvaluationExecutionResult,
    *,
    run_phase: RunPhase,
    setup: AppliedMemorySetupRecord | None = None,
) -> None:
    try:
        position.record_evaluation(result)
    except (PositionJournalStateError, ValueError) as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=run_phase,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=f"invalid {result.snapshot.phase.value} evaluation evidence: {error}",
            setup=setup,
        )
    if result.infrastructure_failure_reason is not None:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=run_phase,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=result.infrastructure_failure_reason,
            setup=setup,
        )


def _verify_protected_visible_guards(
    materialized: MaterializedCodingTask,
    scenario: RepositoryScenario,
    *,
    phase: EvaluationPhase,
) -> None:
    visible_guards = tuple(
        guard
        for guard in scenario.authoritative_guards
        if guard.visibility is GuardVisibility.VISIBLE
    )
    if not visible_guards:
        return
    root = materialized.visible_guard_root
    for guard in visible_guards:
        target = None if root is None else root / guard.guard_id / Path(guard.source_path.name)
        if target is None or target.is_symlink() or not target.is_file():
            _raise_visible_guard_divergence(
                f"protected visible guard is unavailable: {guard.guard_id}",
                phase,
            )
        actual_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if not hmac.compare_digest(actual_hash, guard.content_sha256):
            _raise_visible_guard_divergence(
                f"protected visible guard hash changed: {guard.guard_id}",
                phase,
            )


def _raise_visible_guard_divergence(reason: str, phase: EvaluationPhase) -> NoReturn:
    if phase is EvaluationPhase.PRE_SETUP:
        raise GuardAssetDivergence(reason)
    raise GuardAssetDivergence.protected_visible_surface(
        reason,
        actor=IncidentActor.UNKNOWN,
    )


def _freeze_candidate_snapshot(
    source: Path,
    destination: Path,
    *,
    phase: EvaluationPhase,
) -> Path:
    unsafe_source = _first_unsafe_candidate_entry(source)
    if unsafe_source is not None:
        _raise_candidate_surface_divergence(unsafe_source, source, phase)
    try:
        shutil.copytree(source, destination, symlinks=True)
    except shutil.SpecialFileError as error:
        _raise_candidate_surface_divergence(Path(error.args[0]), source, phase)
    unsafe_snapshot = _first_unsafe_candidate_entry(destination)
    if unsafe_snapshot is not None:
        _raise_candidate_surface_divergence(unsafe_snapshot, destination, phase)
    for path in (destination, *destination.rglob("*")):
        mode = stat.S_IMODE(path.stat().st_mode)
        mode_without_writes = mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
        if path.is_dir():
            path.chmod(mode_without_writes | stat.S_IRUSR | stat.S_IXUSR)
        else:
            path.chmod(mode_without_writes | stat.S_IRUSR)
    return destination


def _first_unsafe_candidate_entry(root: Path) -> Path | None:
    if root.is_symlink() or not root.is_dir():
        return root
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_symlink():
                    return path
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif not entry.is_file(follow_symlinks=False):
                    return path
    return None


def _raise_candidate_surface_divergence(
    unsafe_path: Path,
    root: Path,
    phase: EvaluationPhase,
) -> NoReturn:
    try:
        displayed_path = unsafe_path.relative_to(root).as_posix()
    except ValueError:
        displayed_path = unsafe_path.name
    reason = f"candidate snapshot contains a symlink or special file: {displayed_path}"
    if phase is EvaluationPhase.PRE_SETUP:
        raise GuardAssetDivergence(reason)
    raise GuardAssetDivergence.protected_candidate_surface(
        reason,
        actor=IncidentActor.UNKNOWN,
    )


def _sealed_agent_phase_evidence(lease):
    if lease is None:
        return None
    try:
        return lease.evidence
    except Exception:
        return None


def _read_agent_session_id(session: CodingTaskSession) -> str:
    try:
        agent_session_id = session.agent_session_id
    except Exception as error:
        raise CodingAgentError("CodingTaskSession agent session id is unavailable") from error
    if not isinstance(agent_session_id, str) or not agent_session_id:
        raise CodingAgentError("CodingTaskSession agent session id must be a non-empty string")
    return agent_session_id


def _validate_agent_attempt_identity(
    *,
    session: CodingTaskSession,
    expected_agent_session_id: str,
    expected_attempt_id: str,
    agent_result: AgentPhaseResult,
    phase_evidence: AgentPhaseEvidence,
) -> None:
    if _read_agent_session_id(session) != expected_agent_session_id:
        raise CodingAgentError("CodingTaskSession agent session id changed during the CodingTask")
    if not isinstance(agent_result, AgentPhaseResult):
        raise CodingAgentError("Agent phase must return AgentPhaseResult")
    if agent_result.agent_session_id != expected_agent_session_id:
        raise CodingAgentError("Agent result session id does not match CodingTaskSession")
    if agent_result.attempt_id != expected_attempt_id:
        raise CodingAgentError("Agent result Attempt id does not match AgentPhaseRequest")
    if not isinstance(phase_evidence, AgentPhaseEvidence):
        raise CodingAgentError("Agent phase must produce AgentPhaseEvidence")
    if phase_evidence.attempt_id != expected_attempt_id:
        raise CodingAgentError("Agent phase evidence Attempt id does not match AgentPhaseRequest")


def _validate_finalization_summary_identity(
    summary: CodingTaskSessionSummary,
    *,
    expected_agent_session_id: str,
    expected_coding_task_id: str,
) -> None:
    if not isinstance(summary, CodingTaskSessionSummary):
        raise CodingAgentError("finalization must return CodingTaskSessionSummary")
    if summary.agent_session_id != expected_agent_session_id:
        raise CodingAgentError(
            "finalization summary agent session id does not match CodingTaskSession"
        )
    if summary.coding_task_id != expected_coding_task_id:
        raise CodingAgentError(
            "finalization summary coding task id does not match finalization request"
        )
    if not summary.finalized:
        raise CodingAgentError("finalization summary must mark the CodingTaskSession finalized")


def _validate_evaluation_result_contract(
    result: EvaluationExecutionResult,
    request: EvaluationPhaseRequest,
) -> None:
    try:
        validate_evaluation_result_for_request(result, request)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ExecutionEnvironmentError(str(error)) from error


def _validate_projected_feedback(
    *,
    source_attempt_id: str,
    private_result: PrivateEvaluationResult,
    feedback: PublicFeedback,
) -> str:
    if type(feedback) is not PublicFeedback:
        raise FeedbackProjectionError(
            "FeedbackProjector must return PublicFeedback; "
            "output must be the exact sealed PublicFeedback type"
        )
    if feedback.source_attempt_id != source_attempt_id:
        raise FeedbackProjectionError("feedback source Attempt id does not match projection input")
    rendered_text = feedback.rendered_text
    FeedbackLeakGuard().validate(
        private_result=private_result,
        feedback=feedback,
        rendered_text=rendered_text,
    )
    return rendered_text


def _build_attempt_record(
    *,
    task_position: int,
    attempt_number: int,
    attempt_id: str,
    policy_resolution_id: str,
    input_feedback: PublicFeedback | None,
    phase_evidence: AgentPhaseEvidence,
    agent_result: AgentPhaseResult,
    evaluation: EvaluationExecutionResult,
    published_feedback: PublicFeedback | None,
) -> AttemptRecord:
    return AttemptRecord(
        task_position=task_position,
        attempt_number=attempt_number,
        attempt_id=attempt_id,
        policy_resolution_id=policy_resolution_id,
        input_feedback_source_attempt_id=(
            None if input_feedback is None else input_feedback.source_attempt_id
        ),
        phase_evidence=phase_evidence,
        agent_result=agent_result,
        evaluation=evaluation,
        published_feedback=published_feedback,
    )


def _build_partial_attempt_record(
    *,
    task_position: int,
    attempt_number: int,
    attempt_id: str,
    policy_resolution_id: str,
    input_feedback: PublicFeedback | None,
    phase_evidence: AgentPhaseEvidence,
    agent_result: AgentPhaseResult,
    divergence: GuardAssetDivergence,
) -> PartialAttemptRecord:
    return PartialAttemptRecord(
        task_position=task_position,
        attempt_number=attempt_number,
        attempt_id=attempt_id,
        policy_resolution_id=policy_resolution_id,
        input_feedback_source_attempt_id=(
            None if input_feedback is None else input_feedback.source_attempt_id
        ),
        phase_evidence=phase_evidence,
        agent_result=agent_result,
        guard_asset_divergence=divergence.evidence,
    )
