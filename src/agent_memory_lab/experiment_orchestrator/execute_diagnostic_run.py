"""One-task diagnostic slice using the same public lifecycle contracts."""

from __future__ import annotations

import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from agent_memory_lab.interfaces.coding_agent import CodingAgent
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
)
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.audit import MemoryAuditResult
from agent_memory_lab.models.benchmark import MaterializedCodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    EvaluationPhaseRequest,
    GuardAssetDivergence,
)
from agent_memory_lab.models.execution import (
    FinalizationEvidence,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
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
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.run_records import EnvironmentCloseEvidence
from agent_memory_lab.repository_scenario.materialization import materialize_coding_task
from agent_memory_lab.run_records.recorder import CodingTaskPositionJournal, RunRecorder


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
    recorder: RunRecorder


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
    if request.policies.attempt_policy.max_attempts_per_coding_task != 1:
        raise DiagnosticRunError("the one-Attempt diagnostic slice requires max_attempts=1")
    materialized = materialize_coding_task(
        request.scenario,
        task_position=request.task_position,
        destination=request.work_root / "materialized-task",
    )
    position = request.recorder.open_position(request.task_position)
    try:
        pre_setup = _evaluate_snapshot(
            request,
            materialized,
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
        _abort_benchmark_invalid(
            request,
            materialized,
            position,
            phase=RunPhase.PRE_SETUP_EVALUATION,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=str(error),
        )
    position.record_evaluation(pre_setup)
    if pre_setup.infrastructure_failure_reason is not None:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.PRE_SETUP_EVALUATION,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=pre_setup.infrastructure_failure_reason,
        )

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
    setup = AppliedMemorySetupJournal(
        request.work_root / "run-evidence/memory-setup.jsonl", plan
    ).seal(MemorySetupStatus.COMPLETE)
    position.record_memory_setup(setup)

    try:
        task_entry = _evaluate_snapshot(
            request,
            materialized,
            phase=EvaluationPhase.TASK_ENTRY,
            attempt_number=None,
            destination=request.work_root / "snapshots/task-entry",
        )
    except (ExecutionEnvironmentError, OSError) as error:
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
        _abort_benchmark_invalid(
            request,
            materialized,
            position,
            phase=RunPhase.TASK_ENTRY_EVALUATION,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=str(error),
            setup=setup,
        )
    position.record_evaluation(task_entry)
    if task_entry.infrastructure_failure_reason is not None:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.TASK_ENTRY_EVALUATION,
            partial_state=RunPartialState.POSITION_REACHED,
            reason=task_entry.infrastructure_failure_reason,
            setup=setup,
        )

    try:
        task_environment = request.execution_environment.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(materialized.candidate_source)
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
        )
    session = request.agent.start_coding_task_session(
        StartCodingTaskSessionRequest(
            benchmark_run_id=request.benchmark_run_id,
            scenario_id=request.scenario.scenario_id,
            coding_task_id=materialized.coding_task.coding_task_id,
            task_position=materialized.coding_task.position,
            initial_input=materialized.coding_task.specification,
        )
    )
    attempt_id = f"{request.benchmark_run_id}:task-1:attempt-1"
    try:
        with task_environment.agent_phase(
            OpenAgentPhaseRequest(
                attempt_id,
                request.policies.attempt_policy,
                request.policies.phase_deadline_policy,
            )
        ) as transport:
            agent_result = session.run_agent_phase(
                AgentPhaseRequest(
                    attempt_id,
                    materialized.coding_task.specification,
                    request.policies.attempt_policy,
                ),
                transport,
            )
    except ExecutionEnvironmentError as error:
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
    position.record_agent_phase(agent_result)

    try:
        attempt = _evaluate_snapshot(
            request,
            materialized,
            phase=EvaluationPhase.ATTEMPT,
            attempt_number=1,
            destination=request.work_root / "snapshots/attempt-1",
        )
    except (ExecutionEnvironmentError, OSError) as error:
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
    position.record_evaluation(attempt)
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

    first_green_attempt = 1 if attempt.passed else None
    terminal_failure = None
    if first_green_attempt is None:
        terminal_failure = position.record_terminal_failure(
            "attempts-exhausted",
            Exhausted(request.policies.attempt_policy.max_attempts_per_coding_task),
        )

    try:
        with task_environment.finalization_phase(
            OpenFinalizationPhaseRequest(
                materialized.coding_task.coding_task_id,
                request.policies.phase_deadline_policy,
            )
        ) as transport:
            session_summary = session.finalize(
                FinalizeCodingTaskSessionRequest(materialized.coding_task.coding_task_id),
                transport,
            )
    except ExecutionEnvironmentError as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.FINALIZATION,
            partial_state=RunPartialState.FINALIZATION_PARTIAL,
            reason=str(error),
            setup=setup,
            task_environment=task_environment,
        )
    position.record_finalization(
        FinalizationEvidence(
            task_position=materialized.coding_task.position,
            session_summary=session_summary,
            finalize_call_count=1,
            candidate_code_read_only=True,
            network_disabled=True,
            model_gateway_available=False,
        )
    )

    cleanup = MemoryCleanupRecord.for_empty_setup(setup)
    position.record_memory_cleanup(cleanup)
    try:
        task_environment.close()
    except ExecutionEnvironmentError as error:
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.ENVIRONMENT_CLOSE,
            partial_state=RunPartialState.FINALIZATION_PARTIAL,
            reason=str(error),
            setup=setup,
            task_environment=task_environment,
            cleanup_already_recorded=True,
        )
    position.record_environment_close(
        EnvironmentCloseEvidence(
            task_position=materialized.coding_task.position,
            environment_closed=True,
            credential_state_destroyed=True,
            evidence_integrity=True,
        )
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
            None,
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
) -> NoReturn:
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
    )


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
        if setup is not None and not setup.entries:
            cleanup = MemoryCleanupRecord.for_empty_setup(setup)
        else:
            cleanup = MemoryCleanupRecord(
                mechanism_id=getattr(request.memory_mechanism, "mechanism_id", "not-initialized"),
                coding_task_id=materialized.coding_task.coding_task_id,
                status=MemoryCleanupStatus.CLEANED,
                removed_contribution_ids=(),
                attribution=MemoryCleanupAttribution.HARNESS,
            )
        position.record_memory_cleanup(cleanup)
    environment_closed = True
    if task_environment is not None:
        try:
            task_environment.close()
        except ExecutionEnvironmentError:
            environment_closed = False
    position.record_environment_close(
        EnvironmentCloseEvidence(
            materialized.coding_task.position,
            environment_closed,
            True,
            False,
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
    *,
    phase: EvaluationPhase,
    attempt_number: int | None,
    destination: Path,
):
    snapshot = _freeze_candidate_snapshot(materialized.candidate_source, destination)
    return request.execution_environment.run_evaluation_phase(
        EvaluationPhaseRequest(
            snapshot_id=f"{request.benchmark_run_id}:{phase.value}",
            phase=phase,
            task_position=materialized.coding_task.position,
            attempt_number=attempt_number,
            candidate_snapshot=snapshot,
            scenario_bundle_root=request.scenario.bundle_root,
            authoritative_guards=request.scenario.authoritative_guards,
            invocation_plan=request.scenario.evaluation_invocation_plan,
            phase_deadline_policy=request.policies.phase_deadline_policy,
        )
    )


def _freeze_candidate_snapshot(source: Path, destination: Path) -> Path:
    shutil.copytree(source, destination)
    for path in (destination, *destination.rglob("*")):
        mode = stat.S_IMODE(path.stat().st_mode)
        if path.is_dir():
            path.chmod((mode | stat.S_IRUSR | stat.S_IXUSR) & ~stat.S_IWUSR)
        else:
            path.chmod((mode | stat.S_IRUSR) & ~stat.S_IWUSR)
    return destination
