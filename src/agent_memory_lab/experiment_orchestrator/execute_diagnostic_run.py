"""One-task diagnostic slice using the same public lifecycle contracts."""

from __future__ import annotations

import hashlib
import hmac
import os
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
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
from agent_memory_lab.interfaces.transport import AgentPhaseLease, FinalizationPhaseLease
from agent_memory_lab.memory.agent_setup_contributions import (
    require_exact_tool_bundle_artifacts,
    resolve_authoritative_tool_descriptor,
)
from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    create_filesystem_memory_setup_manager,
)
from agent_memory_lab.memory.setup_manager import (
    MemorySetupHarnessFailed,
    MemorySetupManager,
    MemorySetupMaterializationFailed,
    MemorySetupTransactionFailed,
)
from agent_memory_lab.memory.state_observer import (
    MemorySurfaceObservationError,
    MemorySurfaceObserver,
)
from agent_memory_lab.memory.state_store import (
    MemoryStateContentViolation,
    MemoryStateStoreError,
    RunMemoryStateStore,
)
from agent_memory_lab.metrics.regressions import (
    derive_scenario_regression_ledger_from_run_records,
)
from agent_memory_lab.models.agent import (
    AgentPhaseErrorKind,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentInstructions,
    ResolvedToolArtifact,
    SkillBundle,
    ToolBundle,
)
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditResult,
)
from agent_memory_lab.models.benchmark import (
    MaterializedCodingTask,
    RepositoryScenario,
)
from agent_memory_lab.models.candidate_evidence import (
    CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS,
    AttemptCandidateEvidence,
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
    AuthoritativeHookDescriptor,
    CodingTaskHookAuthorization,
    FinalizationEvidence,
    HarnessHookHandlerBinding,
    HarnessMemoryMountBinding,
    HarnessSourceFileSeal,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.experiment_execution import (
    PausableOpenAgentPhaseRequest,
    PauseSignal,
    begin_unless_paused,
    pause_is_requested,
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
    MemorySetupPlan,
    MemorySetupStatus,
    MemoryStateMount,
    MemoryStateScope,
    MemoryStateView,
    WorkspaceOverlay,
)
from agent_memory_lab.models.memory_observation import (
    HarnessOwnedMemorySurface,
    MemoryObservationEvidence,
    MemoryObservationPoint,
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
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
    TerminalCodingTaskFailure,
    TerminalCodingTaskFailureEvent,
    reduce_terminal_coding_task_outcome,
)
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    AgentPhaseClosePartialRecord,
    AttemptRecord,
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PartialAttemptRecord,
    PolicyResolutionRecord,
)
from agent_memory_lab.models.tool_mediator import CodingTaskToolAuthorization
from agent_memory_lab.run_records.candidate_evidence import CandidateEvidenceError
from agent_memory_lab.run_records.recorder import (
    CodingTaskPositionJournal,
    PositionJournalStateError,
    RunRecorder,
)
from agent_memory_lab.workspace import (
    CodingTaskMaterializationError,
    WorkspaceControlPlaneError,
    WorkspaceManager,
    WorkspaceProtocolDivergence,
)


class DiagnosticRunError(RuntimeError):
    pass


class DiagnosticRunPaused(DiagnosticRunError):
    """A non-terminal raw run stopped at a neutral, durable lifecycle seam."""

    def __init__(
        self,
        *,
        evidence: BenchmarkRunPauseEvidence,
        materialized_tasks: tuple[MaterializedCodingTask, ...],
        raw_coding_task_results: tuple[CodingTaskResult, ...],
    ) -> None:
        if type(evidence) is not BenchmarkRunPauseEvidence:
            raise TypeError("evidence must be BenchmarkRunPauseEvidence")
        if type(materialized_tasks) is not tuple or any(
            type(task) is not MaterializedCodingTask for task in materialized_tasks
        ):
            raise TypeError("materialized_tasks must contain MaterializedCodingTask values")
        if type(raw_coding_task_results) is not tuple or any(
            type(result) is not CodingTaskResult for result in raw_coding_task_results
        ):
            raise TypeError("raw_coding_task_results must contain CodingTaskResult values")
        self.evidence = evidence
        self.materialized_tasks = materialized_tasks
        self.raw_coding_task_results = raw_coding_task_results
        super().__init__("formal BenchmarkRun paused before terminal outcome reduction")

    def prepend_completed_prefix(
        self,
        *,
        materialized_tasks: tuple[MaterializedCodingTask, ...],
        raw_coding_task_results: tuple[CodingTaskResult, ...],
    ) -> DiagnosticRunPaused:
        return DiagnosticRunPaused(
            evidence=self.evidence,
            materialized_tasks=materialized_tasks + self.materialized_tasks,
            raw_coding_task_results=(raw_coding_task_results + self.raw_coding_task_results),
        )


class _MemoryMechanismContractMismatch(RuntimeError):
    pass


_MEMORY_OBSERVATION_ERRORS = (
    DiagnosticRunError,
    MemorySurfaceObservationError,
    MemoryStateStoreError,
    PositionJournalStateError,
    OSError,
    ValueError,
)


@dataclass(frozen=True)
class DiagnosticRunRequest:
    benchmark_run_id: str
    scenario: RepositoryScenario
    task_position: int | None
    work_root: Path
    policies: ResolvedPolicies
    agent: CodingAgent
    memory_mechanism: MemoryMechanism
    execution_environment: ExecutionEnvironment
    feedback_projector: FeedbackProjector
    recorder: RunRecorder
    monotonic_clock: Callable[[], float] = time.monotonic
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...] = ()
    formal_tool_authorizations: tuple[CodingTaskToolAuthorization, ...] | None = None
    formal_hook_authorizations: tuple[CodingTaskHookAuthorization, ...] | None = None
    pause_signal: PauseSignal | None = field(default=None, repr=False, compare=False)
    _memory_setup_runtime: _TaskMemorySetupRuntime | None = field(
        default=None,
        repr=False,
        compare=False,
    )


def _require_formal_tool_authorization_coverage(request: DiagnosticRunRequest) -> None:
    authorizations = request.formal_tool_authorizations
    if authorizations is None:
        return
    if type(authorizations) is not tuple or any(
        type(authorization) is not CodingTaskToolAuthorization for authorization in authorizations
    ):
        raise DiagnosticRunError(
            "formal_tool_authorizations must contain typed task authorizations"
        )
    authorized_task_ids = tuple(authorization.coding_task_id for authorization in authorizations)
    scenario_task_ids = tuple(task.coding_task_id for task in request.scenario.coding_tasks)
    if len(authorized_task_ids) != len(set(authorized_task_ids)) or set(authorized_task_ids) != set(
        scenario_task_ids
    ):
        raise DiagnosticRunError(
            "formal tool authorizations must exactly cover the scenario CodingTasks"
        )


def _require_formal_hook_authorization_coverage(request: DiagnosticRunRequest) -> None:
    authorizations = request.formal_hook_authorizations
    if authorizations is None:
        return
    if type(authorizations) is not tuple or any(
        type(authorization) is not CodingTaskHookAuthorization for authorization in authorizations
    ):
        raise DiagnosticRunError(
            "formal_hook_authorizations must contain typed task authorizations"
        )
    authorized_task_ids = tuple(authorization.coding_task_id for authorization in authorizations)
    scenario_task_ids = tuple(task.coding_task_id for task in request.scenario.coding_tasks)
    if len(authorized_task_ids) != len(set(authorized_task_ids)) or set(authorized_task_ids) != set(
        scenario_task_ids
    ):
        raise DiagnosticRunError(
            "formal hook authorizations must exactly cover the scenario CodingTasks"
        )


def _require_formal_tool_authorization(
    request: DiagnosticRunRequest,
    plan: MemorySetupPlan,
) -> None:
    authorizations = request.formal_tool_authorizations
    if authorizations is None:
        return
    expected = tuple(
        authorization
        for authorization in authorizations
        if authorization.coding_task_id == plan.coding_task_id
    )
    if len(expected) != 1:
        raise _MemoryMechanismContractMismatch(
            "formal tool authorization is missing for the CodingTask"
        )
    actual_descriptors = []
    for contribution in plan.contributions:
        if not isinstance(contribution, ToolBundle):
            continue
        matching_artifacts = tuple(
            artifact
            for artifact in request.verified_tool_artifacts
            if artifact.executable == contribution.executable
            and artifact.version == contribution.version
            and artifact.source_revision == contribution.source_revision
        )
        if len(matching_artifacts) != 1:
            raise _MemoryMechanismContractMismatch(
                "formal ToolBundle no longer resolves to one admitted artifact"
            )
        actual_descriptors.append(
            resolve_authoritative_tool_descriptor(
                contribution,
                matching_artifacts[0],
            )
        )
    observed = tuple(sorted(actual_descriptors, key=lambda descriptor: descriptor.contribution_id))
    if observed != expected[0].descriptors:
        raise _MemoryMechanismContractMismatch(
            "memory setup authoritative tool descriptors differ from formal admission"
        )


def _require_formal_hook_authorization(
    request: DiagnosticRunRequest,
    plan: MemorySetupPlan,
) -> None:
    authorization = _task_hook_authorization(request, plan.coding_task_id)
    if authorization is None:
        return
    hook_contributions = tuple(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, AgentHookBundle)
    )
    actual_descriptors: list[AuthoritativeHookDescriptor] = []
    if hook_contributions:
        renderer = request.agent.setup_renderer
        if renderer is None:
            raise _MemoryMechanismContractMismatch(
                "formal AgentHookBundle no longer has a setup renderer"
            )
    for contribution in hook_contributions:
        try:
            rendered = renderer.render_hook_bundle(contribution)
        except ValueError as error:
            raise _MemoryMechanismContractMismatch(
                "formal AgentHookBundle no longer renders exactly"
            ) from error
        actual_descriptors.extend(
            AuthoritativeHookDescriptor(
                contribution_id=contribution.contribution_id,
                provider_id=rendered.provider_id,
                resolved_hook=hook,
            )
            for hook in rendered.resolved_hooks
        )
    observed = tuple(sorted(actual_descriptors, key=lambda descriptor: descriptor.identity))
    if observed != authorization.descriptors:
        raise _MemoryMechanismContractMismatch(
            "memory setup authoritative hook descriptors differ from formal admission"
        )


def _task_hook_authorization(
    request: DiagnosticRunRequest,
    coding_task_id: str,
) -> CodingTaskHookAuthorization | None:
    authorizations = request.formal_hook_authorizations
    if authorizations is None:
        return None
    matches = tuple(
        authorization
        for authorization in authorizations
        if authorization.coding_task_id == coding_task_id
    )
    if len(matches) != 1:
        raise _MemoryMechanismContractMismatch(
            "formal hook authorization is missing for the CodingTask"
        )
    return matches[0]


@dataclass(frozen=True)
class RawDiagnosticRunResult:
    """A run whose position journals and raw BenchmarkRun outcome are sealed."""

    materialized_tasks: tuple[MaterializedCodingTask, ...]
    raw_coding_task_results: tuple[CodingTaskResult, ...]
    raw_benchmark_run_outcome: BenchmarkRunOutcome
    scenario_regression_ledger: ScenarioRegressionLedger

    @property
    def materialized_task(self) -> MaterializedCodingTask:
        if len(self.materialized_tasks) != 1:
            raise DiagnosticRunError("materialized_task is only available for a one-task slice")
        return self.materialized_tasks[0]

    @property
    def raw_coding_task_result(self) -> CodingTaskResult:
        if len(self.raw_coding_task_results) != 1:
            raise DiagnosticRunError(
                "raw_coding_task_result is only available for a one-task slice"
            )
        return self.raw_coding_task_results[0]


@dataclass(frozen=True)
class DiagnosticRunResult(RawDiagnosticRunResult):
    disposition: BenchmarkRunDisposition
    memory_audit: MemoryAuditResult


@dataclass(frozen=True)
class _CodingTaskExecutionResult:
    materialized_task: MaterializedCodingTask
    raw_coding_task_result: CodingTaskResult
    mechanism_id: str
    state_scopes: tuple[MemoryStateScope, ...]
    cleanup_observation: MemoryObservationEvidence | None = None

    def __post_init__(self) -> None:
        if isinstance(self.raw_coding_task_result.outcome, Completed) and (
            self.cleanup_observation is None
            or self.cleanup_observation.observation_point
            is not MemoryObservationPoint.AFTER_CLEANUP
        ):
            raise ValueError("a completed CodingTask requires after-cleanup observer evidence")


class _ScoredCodingTaskTerminated(RuntimeError):
    """Internal control flow for a sealed Scored task with a secondary infra incident."""

    def __init__(self, execution: _CodingTaskExecutionResult) -> None:
        super().__init__("sealed Scored CodingTask requires normal run finalization")
        self.execution = execution


@dataclass
class _TaskMemorySetupRuntime:
    manager: MemorySetupManager
    context: FilesystemContributionContext
    state_store: RunMemoryStateStore
    state_scopes: tuple[MemoryStateScope, ...]
    observation_surfaces: tuple[HarnessOwnedMemorySurface, ...] = ()
    previous_observation: MemoryObservationEvidence | None = None
    state_content_violation: MemoryStateContentViolation | None = None


def execute_diagnostic_run(request: DiagnosticRunRequest) -> DiagnosticRunResult:
    """Execute and immediately reduce one diagnostic run.

    Formal experiment orchestration uses :func:`execute_raw_diagnostic_run` so every
    scheduled run reaches its raw seal before any post-batch audit or disposition.
    """

    raw = execute_raw_diagnostic_run(request)
    selected_mechanism_id = getattr(request.memory_mechanism, "mechanism_id", None)
    audit = MemoryAudit().audit(
        benchmark_run_id=request.benchmark_run_id,
        raw_results=raw.raw_coding_task_results,
        raw_run_outcome=raw.raw_benchmark_run_outcome,
        boundary_evidence=(),
        run_records=request.recorder.envelopes,
        expected_mechanism_id=selected_mechanism_id,
    )
    final_disposition = audit.verdict.disposition
    request.recorder.record_disposition(final_disposition)
    request.recorder.record_memory_audit(audit.verdict)
    return DiagnosticRunResult(
        materialized_tasks=raw.materialized_tasks,
        raw_coding_task_results=raw.raw_coding_task_results,
        raw_benchmark_run_outcome=raw.raw_benchmark_run_outcome,
        scenario_regression_ledger=raw.scenario_regression_ledger,
        disposition=final_disposition,
        memory_audit=audit,
    )


def execute_raw_diagnostic_run(request: DiagnosticRunRequest) -> RawDiagnosticRunResult:
    """Execute through the append-only raw run seal without post-batch reduction."""

    _require_formal_tool_authorization_coverage(request)
    _require_formal_hook_authorization_coverage(request)
    if getattr(request.feedback_projector, "policy", None) is not request.policies.feedback_policy:
        raise DiagnosticRunError("feedback projector does not match suite-owned canonical policy")
    if request.task_position is None:
        selected_positions = tuple(task.position for task in request.scenario.coding_tasks)
    else:
        if request.task_position != 1:
            raise DiagnosticRunError("a focused diagnostic slice must start at task_position=1")
        selected_positions = (request.task_position,)
    if not selected_positions:
        raise DiagnosticRunError("a diagnostic run requires at least one CodingTask")
    selected_mechanism_id = getattr(request.memory_mechanism, "mechanism_id", None)
    if not isinstance(selected_mechanism_id, str) or not selected_mechanism_id:
        raise DiagnosticRunError("the selected MemoryMechanism requires a stable mechanism_id")

    policy_resolution_id = f"{request.benchmark_run_id}:policy-resolution"
    request.recorder.record_policy_resolution(
        PolicyResolutionRecord(
            policy_resolution_id=policy_resolution_id,
            policies=request.policies,
        )
    )
    task_executions: list[_CodingTaskExecutionResult] = []
    raw_results: list[CodingTaskResult] = []
    state_store = RunMemoryStateStore(
        request.work_root / "run-memory-state",
        benchmark_run_id=request.benchmark_run_id,
    )
    workspace_manager = WorkspaceManager(
        scenario=request.scenario,
        work_root=request.work_root,
    )
    known_state_scopes: dict[str, MemoryStateScope] = {}
    setup_manager = create_filesystem_memory_setup_manager()
    boundary_outcome: FailedBetweenPositions | None = None
    for task_position in selected_positions:
        if pause_is_requested(request.pause_signal):
            _pause_before_coding_task(
                request,
                target_task_position=task_position,
                materialized_tasks=tuple(
                    execution.materialized_task for execution in task_executions
                ),
                raw_coding_task_results=tuple(raw_results),
            )
        if task_executions:
            stale_ids = tuple(
                sorted(
                    set(_reappeared_task_surface_ids(task_executions[-1]))
                    | set(workspace_manager.unresolved_task_surface_ids)
                )
            )
            boundary_reason = None
            if stale_ids:
                boundary_reason = (
                    "task-scoped memory surfaces remained after cleanup: " + ", ".join(stale_ids)
                )
            if boundary_reason is not None:
                after_task_position = task_position - 1
                boundary_outcome = request.recorder.record_failed_between_positions(
                    after_task_position=after_task_position,
                    before_task_position=task_position,
                    incident=BenchmarkRunIncident(
                        incident_id=(
                            f"{request.benchmark_run_id}:between-{after_task_position}-"
                            f"{task_position}:stale-memory-surfaces"
                        ),
                        kind=IncidentKind.PROTOCOL,
                        reason=boundary_reason,
                        actor=IncidentActor.UNKNOWN,
                        earliest_affected_task_position=after_task_position,
                        evidence_integrity=True,
                    ),
                )
                raw_results.extend(
                    CodingTaskResult(position, None, NotReached())
                    for position in selected_positions
                    if position >= task_position
                )
                break
        task_root = request.work_root / "coding-tasks" / f"position-{task_position}"
        try:
            materialized = workspace_manager.materialize_coding_task(task_position=task_position)
        except CodingTaskMaterializationError as error:
            _abort_unreached_workspace_prepare(
                request,
                task_position=task_position,
                reason=str(error),
                disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
                incident_kind=IncidentKind.BENCHMARK,
                incident_actor=IncidentActor.BENCHMARK,
            )
        except WorkspaceProtocolDivergence as error:
            after_task_position = task_position - 1
            boundary_outcome = request.recorder.record_failed_between_positions(
                after_task_position=after_task_position,
                before_task_position=task_position,
                incident=BenchmarkRunIncident(
                    incident_id=(
                        f"{request.benchmark_run_id}:between-{after_task_position}-"
                        f"{task_position}:workspace-divergence"
                    ),
                    kind=IncidentKind.PROTOCOL,
                    reason=str(error),
                    actor=IncidentActor.UNKNOWN,
                    earliest_affected_task_position=after_task_position,
                    evidence_integrity=True,
                ),
            )
            raw_results.extend(
                CodingTaskResult(position, None, NotReached())
                for position in selected_positions
                if position >= task_position
            )
            break
        except (OSError, WorkspaceControlPlaneError) as error:
            _abort_unreached_workspace_prepare(
                request,
                task_position=task_position,
                reason=str(error),
                disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
                incident_kind=IncidentKind.INFRASTRUCTURE,
                incident_actor=IncidentActor.INFRASTRUCTURE,
            )
        try:
            execution = _execute_coding_task(
                replace(
                    request,
                    task_position=task_position,
                    work_root=task_root,
                ),
                materialized=materialized,
                memory_state_view=(
                    task_executions[-1].cleanup_observation.snapshot.memory_state_view
                    if task_executions and task_executions[-1].cleanup_observation is not None
                    else MemoryStateView(())
                ),
                state_store=state_store,
                setup_manager=setup_manager,
                workspace_manager=workspace_manager,
                selected_mechanism_id=selected_mechanism_id,
            )
        except DiagnosticRunPaused as paused:
            raise paused.prepend_completed_prefix(
                materialized_tasks=tuple(prior.materialized_task for prior in task_executions),
                raw_coding_task_results=tuple(raw_results),
            ) from None
        except _ScoredCodingTaskTerminated as termination:
            execution = termination.execution
        task_executions.append(execution)
        raw_results.append(execution.raw_coding_task_result)
        for scope in execution.state_scopes:
            previous = known_state_scopes.setdefault(scope.scope_id, scope)
            if previous != scope:
                raise DiagnosticRunError(
                    "a memory state scope cannot change within one BenchmarkRun"
                )
        if not isinstance(execution.raw_coding_task_result.outcome, Completed):
            raw_results.extend(
                CodingTaskResult(position, None, NotReached())
                for position in selected_positions
                if position > task_position
            )
            break

    regression_ledger = derive_scenario_regression_ledger_from_run_records(
        code_state_policy=request.scenario.code_state_policy,
        guards=request.scenario.authoritative_guards,
        records=request.recorder.envelopes,
    )
    request.recorder.record_scenario_regression_ledger(regression_ledger)

    if boundary_outcome is not None:
        raw_run_outcome: BenchmarkRunOutcome = boundary_outcome
    else:
        first_failure = next(
            (
                result
                for result in raw_results
                if not isinstance(result.outcome, (Completed, NotReached))
            ),
            None,
        )
        if first_failure is None:
            raw_run_outcome = CompletedBenchmarkRun()
        else:
            raw_run_outcome = FailedAt(first_failure.task_position, first_failure.outcome)
        request.recorder.record_benchmark_run_outcome(raw_run_outcome)
    return RawDiagnosticRunResult(
        materialized_tasks=tuple(execution.materialized_task for execution in task_executions),
        raw_coding_task_results=tuple(raw_results),
        raw_benchmark_run_outcome=raw_run_outcome,
        scenario_regression_ledger=regression_ledger,
    )


def _reappeared_task_surface_ids(
    execution: _CodingTaskExecutionResult,
) -> tuple[str, ...]:
    evidence = execution.cleanup_observation
    if evidence is None:
        return ()
    return tuple(
        sorted(
            {
                surface.contribution_id
                for surface in evidence.snapshot.surfaces
                if os.path.lexists(surface.path)
            }
        )
    )


def _pause_before_coding_task(
    request: DiagnosticRunRequest,
    *,
    target_task_position: int,
    materialized_tasks: tuple[MaterializedCodingTask, ...],
    raw_coding_task_results: tuple[CodingTaskResult, ...],
) -> NoReturn:
    pause_request = BenchmarkRunPauseRequest(
        benchmark_run_id=request.benchmark_run_id,
        seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        target_task_position=target_task_position,
        completed_task_positions=tuple(range(1, target_task_position)),
    )
    request.recorder.record_pause_before_coding_task_request(pause_request)
    evidence = BenchmarkRunPauseEvidence(
        request=pause_request,
        candidate_evidence=None,
        memory_cleanup_phase_evidence_id=None,
        environment_close_phase_evidence_id=None,
        memory_cleanup_complete=True,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        isolation_proven=True,
    )
    request.recorder.record_pause_before_coding_task_evidence(evidence)
    raise DiagnosticRunPaused(
        evidence=evidence,
        materialized_tasks=materialized_tasks,
        raw_coding_task_results=raw_coding_task_results,
    )


def _abort_unreached_workspace_prepare(
    request: DiagnosticRunRequest,
    *,
    task_position: int,
    reason: str,
    disposition: BenchmarkRunDisposition,
    incident_kind: IncidentKind,
    incident_actor: IncidentActor,
) -> NoReturn:
    incident = BenchmarkRunIncident(
        incident_id=(
            f"{request.benchmark_run_id}:task-{task_position}:workspace-prepare:"
            f"{incident_kind.value}"
        ),
        kind=incident_kind,
        reason=reason or "workspace preparation failed",
        actor=incident_actor,
        earliest_affected_task_position=task_position,
        evidence_integrity=False,
    )
    abort = RunAbort(
        phase=RunPhase.WORKSPACE_PREPARE,
        target_task_position=task_position,
        reached_task_position=None,
        partial_state=RunPartialState.NOT_STARTED,
        evidence_integrity=False,
    )
    request.recorder.record_unreached_abort(incident=incident, abort=abort)
    request.recorder.record_disposition(disposition)
    raise DiagnosticRunError(reason or "workspace preparation failed")


class _PauseBeforeAttempt(RuntimeError):
    """The experiment gate won before an Agent phase lease was opened."""


@contextmanager
def _agent_phase_at_pause_gate(
    task_environment: CodingTaskEnvironment,
    request: OpenAgentPhaseRequest,
    pause_signal: PauseSignal | None,
) -> Iterator[AgentPhaseLease]:
    """Linearize Attempt lease entry with publication of experiment pause."""

    with ExitStack() as stack:
        started, lease = begin_unless_paused(
            pause_signal,
            lambda: stack.enter_context(task_environment.agent_phase(request)),
        )
        if not started:
            raise _PauseBeforeAttempt
        if not isinstance(lease, AgentPhaseLease):
            raise DiagnosticRunError("Agent phase gate returned an invalid lease")
        yield lease


def _execute_coding_task(
    request: DiagnosticRunRequest,
    *,
    materialized: MaterializedCodingTask,
    memory_state_view: MemoryStateView,
    state_store: RunMemoryStateStore,
    setup_manager: MemorySetupManager,
    workspace_manager: WorkspaceManager,
    selected_mechanism_id: str,
) -> _CodingTaskExecutionResult:
    if request.task_position is None:
        raise DiagnosticRunError("the CodingTask executor requires one concrete task position")
    if pause_is_requested(request.pause_signal):
        _pause_before_coding_task(
            request,
            target_task_position=request.task_position,
            materialized_tasks=(),
            raw_coding_task_results=(),
        )
    policy_resolution_id = f"{request.benchmark_run_id}:policy-resolution"
    position_started, position = begin_unless_paused(
        request.pause_signal,
        lambda: request.recorder.open_position(request.task_position),
    )
    if not position_started:
        _pause_before_coding_task(
            request,
            target_task_position=request.task_position,
            materialized_tasks=(),
            raw_coding_task_results=(),
        )
    if position is None:
        raise DiagnosticRunError("position start gate returned no position journal")
    try:
        pre_setup = _evaluate_snapshot(
            request,
            materialized,
            position,
            workspace_manager=workspace_manager,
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
    setup_evidence_id = f"{setup_phase_instance_id}:evidence"
    setup_tracker = LifecycleDeadlineTracker(
        evidence_id=setup_evidence_id,
        phase_instance_id=setup_phase_instance_id,
        task_position=materialized.coding_task.position,
        policy_resolution_id=policy_resolution_id,
        policy_field=DeadlinePolicyField.MEMORY_SETUP,
        policies=request.policies,
        monotonic_clock=request.monotonic_clock,
    )
    setup: AppliedMemorySetupRecord | None = None
    setup_observation: MemoryObservationEvidence | None = None
    setup_lifecycle_evidence: LifecyclePhaseEvidence | None = None
    pending_setup_failure: MemorySetupMaterializationFailed | None = None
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
                    agent_capabilities=request.agent.capabilities,
                    memory_state_view=memory_state_view,
                )
            )
            if plan.coding_task_id != materialized.coding_task.coding_task_id:
                raise ValueError("memory setup plan coding_task_id does not match the request")
            if plan.mechanism_id != selected_mechanism_id:
                raise _MemoryMechanismContractMismatch(
                    "memory setup plan mechanism_id differs from the selected mechanism"
                )
            missing_capabilities = plan.required_agent_capabilities - request.agent.capabilities
            if missing_capabilities:
                raise ValueError(
                    "the selected Agent does not provide required memory capabilities: "
                    + ", ".join(sorted(capability.value for capability in missing_capabilities))
                )
            require_exact_tool_bundle_artifacts(
                plan.contributions,
                request.verified_tool_artifacts,
            )
            _require_formal_tool_authorization(request, plan)
            _require_formal_hook_authorization(request, plan)
            contribution_context = FilesystemContributionContext(
                benchmark_run_id=request.benchmark_run_id,
                coding_task_id=materialized.coding_task.coding_task_id,
                workspace_manager=workspace_manager,
                task_surface_root=request.work_root / "harness-memory-surfaces",
                memory_state_store=state_store,
                state_scopes=plan.state_scopes,
                agent_setup_renderer=request.agent.setup_renderer,
                verified_tool_artifacts=request.verified_tool_artifacts,
            )
            request = replace(
                request,
                _memory_setup_runtime=_TaskMemorySetupRuntime(
                    manager=setup_manager,
                    context=contribution_context,
                    state_store=state_store,
                    state_scopes=plan.state_scopes,
                ),
            )

            def resolve_setup_terminal_status() -> MemorySetupStatus:
                nonlocal setup_observation
                runtime = request._memory_setup_runtime
                if runtime is None:
                    raise DiagnosticRunError("memory setup runtime disappeared before seal")
                runtime.observation_surfaces = runtime.context.observation_surfaces
                setup_observation = _capture_memory_observation(
                    runtime,
                    task_position=materialized.coding_task.position,
                    observation_point=MemoryObservationPoint.AFTER_SETUP,
                )
                _validate_materialized_setup_preflight(
                    plan,
                    runtime.context,
                    setup_observation,
                )
                termination = setup_tracker.resolve_completed_or_deadline(IncidentActor.MECHANISM)
                if termination is LifecycleTerminationReason.DEADLINE:
                    return MemorySetupStatus.PARTIAL_TIMEOUT
                return MemorySetupStatus.COMPLETE

            try:
                setup = setup_manager.materialize(
                    plan,
                    journal_path=request.work_root / "run-evidence/memory-setup.jsonl",
                    apply_context=contribution_context,
                    setup_phase_evidence_id=setup_evidence_id,
                    terminal_status_resolver=resolve_setup_terminal_status,
                )
                setup_lifecycle_evidence = setup_tracker.seal_resolved_completion()
            except MemorySetupMaterializationFailed as error:
                pending_setup_failure = error
        if pending_setup_failure is not None:
            raise pending_setup_failure
    except _MemoryMechanismContractMismatch as error:
        setup = _record_unmaterialized_setup_failure(
            request,
            materialized,
            position,
            setup_tracker,
        )
        position.record_incident(
            BenchmarkRunIncident(
                incident_id=(
                    f"{request.benchmark_run_id}:task-"
                    f"{materialized.coding_task.position}:mechanism-contract"
                ),
                kind=IncidentKind.PROTOCOL,
                reason=str(error),
                actor=IncidentActor.MECHANISM,
                earliest_affected_task_position=materialized.coding_task.position,
                evidence_integrity=True,
            )
        )
        return _finish_pre_agent_scored_failure(
            request,
            materialized,
            position,
            failure_event_id=(
                f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
                "mechanism-contract-protocol-failed"
            ),
            failure=ProtocolFailed(IncidentActor.MECHANISM, str(error)),
            setup=setup,
        )
    except MemorySetupTransactionFailed as error:
        setup = error.setup_record
        if setup_lifecycle_evidence is None:
            setup_lifecycle_evidence = setup_tracker.seal_failure(IncidentActor.MECHANISM)
        position.record_lifecycle_phase(setup_lifecycle_evidence)
        position.record_memory_setup(setup)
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
    except MemorySetupHarnessFailed as error:
        setup = error.setup_record
        if setup_lifecycle_evidence is None:
            setup_lifecycle_evidence = setup_tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
        position.record_lifecycle_phase(setup_lifecycle_evidence)
        position.record_memory_setup(setup)
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.MEMORY_SETUP,
            partial_state=RunPartialState.SETUP_PARTIAL,
            reason=str(error),
            setup=setup,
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
        recoverable_setup = setup
        if recoverable_setup is None and pending_setup_failure is not None:
            recoverable_setup = pending_setup_failure.setup_record
        if recoverable_setup is not None:
            if setup_lifecycle_evidence is None:
                setup_lifecycle_evidence = setup_tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
            position.record_lifecycle_phase(setup_lifecycle_evidence)
            position.record_memory_setup(recoverable_setup)
            if setup_observation is not None and request._memory_setup_runtime is not None:
                _append_memory_observation(
                    request._memory_setup_runtime,
                    position,
                    setup_observation,
                )
        _abort_infrastructure(
            request,
            materialized,
            position,
            phase=RunPhase.MEMORY_SETUP,
            partial_state=RunPartialState.SETUP_PARTIAL,
            reason=str(error),
            setup=recoverable_setup,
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
    if setup is None or setup_lifecycle_evidence is None:
        raise DiagnosticRunError("memory setup returned without sealed lifecycle evidence")
    position.record_lifecycle_phase(setup_lifecycle_evidence)
    position.record_memory_setup(setup)
    setup_runtime = request._memory_setup_runtime
    if setup_runtime is None:
        raise DiagnosticRunError("completed memory setup is missing its task runtime")
    if setup_observation is not None:
        _append_memory_observation(setup_runtime, position, setup_observation)
    if setup.setup_status is MemorySetupStatus.PARTIAL_TIMEOUT:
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
            workspace_manager=workspace_manager,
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
        hook_handler_bindings = _resolve_authoritative_hook_handler_bindings(
            request,
            setup_runtime,
            coding_task_id=materialized.coding_task.coding_task_id,
        )
        private_hook_targets = {
            (
                binding.descriptor.contribution_id,
                binding.descriptor.resolved_hook.handler_path,
            )
            for binding in hook_handler_bindings
        }
        memory_mount_bindings = tuple(
            HarnessMemoryMountBinding(
                host_source=binding.source_path,
                relative_target=binding.workspace_relative_target,
                writable=binding.writable,
                source_file_seal=_seal_workspace_binding_source(
                    binding.source_path,
                    expected_content_sha256=binding.content_sha256,
                    expected_mode=binding.source_mode,
                ),
            )
            for binding in setup_runtime.context.resolved_workspace_bindings
            if (
                binding.contribution_id,
                binding.workspace_relative_target,
            )
            not in private_hook_targets
        ) + tuple(
            HarnessMemoryMountBinding(
                host_source=binding.source_root,
                relative_target=binding.relative_target,
                writable=binding.writable,
                mount_target=binding.mount_target,
                path_policy=binding.path_policy,
                package_managed_seals=binding.package_managed_seals,
            )
            for binding in setup_runtime.context.resolved_mount_bindings
        )
        task_environment = request.execution_environment.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=materialized.candidate_source,
                task_position=materialized.coding_task.position,
                policy_resolution_id=policy_resolution_id,
                policies=request.policies,
                coding_task_id=materialized.coding_task.coding_task_id,
                visible_guard_root=materialized.visible_guard_root,
                memory_mount_bindings=memory_mount_bindings,
                authoritative_hook_handlers=hook_handler_bindings,
                authoritative_tool_descriptors=tuple(
                    sorted(
                        (
                            entry.authoritative_tool_descriptor
                            for entry in setup.entries
                            if entry.authoritative_tool_descriptor is not None
                        ),
                        key=lambda descriptor: descriptor.contribution_id,
                    )
                ),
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
                agent_capabilities=request.agent.capabilities,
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
        if pause_is_requested(request.pause_signal):
            _pause_reached_coding_task(
                request,
                materialized,
                position,
                setup=setup,
                task_environment=task_environment,
                workspace_manager=workspace_manager,
                seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
                attempt_number=attempt_number,
            )
        attempt_id = (
            f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
            f"attempt-{attempt_number}"
        )
        lease = None
        try:
            agent_phase_request = (
                OpenAgentPhaseRequest(
                    attempt_id,
                    request.policies.attempt_policy,
                    request.policies.phase_deadline_policy,
                )
                if request.pause_signal is None
                else PausableOpenAgentPhaseRequest(
                    attempt_id,
                    request.policies.attempt_policy,
                    request.policies.phase_deadline_policy,
                    pause_signal=request.pause_signal,
                )
            )
            with _agent_phase_at_pause_gate(
                task_environment,
                agent_phase_request,
                request.pause_signal,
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
        except _PauseBeforeAttempt:
            _pause_reached_coding_task(
                request,
                materialized,
                position,
                setup=setup,
                task_environment=task_environment,
                workspace_manager=workspace_manager,
                seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
                attempt_number=attempt_number,
            )
        except AgentPhasePauseRequested as paused:
            _pause_reached_coding_task(
                request,
                materialized,
                position,
                setup=setup,
                task_environment=task_environment,
                workspace_manager=workspace_manager,
                seam=BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
                attempt_number=attempt_number,
                agent_phase_evidence=paused.evidence,
                agent_phase_close_error=paused.close_error,
            )
        except AgentProcessOutputLimitExceeded as error:
            if _sealed_agent_phase_evidence(lease) is None:
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=(
                        "Agent output quota termination ended without a sealed close barrier: "
                        f"{error}"
                    ),
                    setup=setup,
                    task_environment=task_environment,
                )
            agent_result = AgentPhaseResult(
                agent_session_id=agent_session_id,
                attempt_id=attempt_id,
                termination_reason=AgentPhaseTerminationReason.ERROR,
                error_kind=AgentPhaseErrorKind.RESOURCE_LIMIT,
            )
        except AgentSessionContinuityError as error:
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
            try:
                _record_agent_phase_close_partial_record(position, error)
            except (PositionJournalStateError, TypeError, ValueError) as record_error:
                _record_execution_error_lifecycle_evidence(request, position, error)
                _abort_infrastructure(
                    request,
                    materialized,
                    position,
                    phase=RunPhase.AGENT,
                    partial_state=RunPartialState.AGENT_PARTIAL,
                    reason=f"invalid partial Agent close evidence: {record_error}",
                    setup=setup,
                    task_environment=task_environment,
                    evidence_integrity=False,
                )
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
        except ValueError as error:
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

        if pause_is_requested(request.pause_signal):
            _pause_reached_coding_task(
                request,
                materialized,
                position,
                setup=setup,
                task_environment=task_environment,
                workspace_manager=workspace_manager,
                seam=BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
                attempt_number=attempt_number,
                agent_phase_evidence=phase_evidence,
            )

        attempt_snapshot_path = request.work_root / f"snapshots/attempt-{attempt_number}"
        candidate_evidence: AttemptCandidateEvidence | None = None
        try:
            require_host_deadline_interrupt_support(phase_label="candidate evidence seal")
            seal_clock = time.monotonic
            with interrupt_at_host_deadline(
                deadline_monotonic=(seal_clock() + CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS),
                monotonic_clock=seal_clock,
                phase_label="candidate evidence seal",
            ):
                frozen_attempt_snapshot = workspace_manager.freeze_evaluation_snapshot(
                    destination=attempt_snapshot_path,
                )
                candidate_evidence = request.recorder.seal_candidate_evidence(
                    task_position=materialized.coding_task.position,
                    attempt_number=attempt_number,
                    attempt_id=attempt_id,
                    baseline_revision=(
                        materialized.coding_task.repository_source.revision
                        if materialized.coding_task.repository_source is not None
                        else request.scenario.source_revision
                    ),
                    task_entry_snapshot=request.work_root / "snapshots/task-entry",
                    previous_snapshot=(
                        request.work_root / "snapshots/task-entry"
                        if attempt_number == 1
                        else request.work_root / f"snapshots/attempt-{attempt_number - 1}"
                    ),
                    evaluator_snapshot=frozen_attempt_snapshot,
                )
            position.record_candidate_evidence(candidate_evidence)
            attempt = _evaluate_frozen_snapshot(
                request,
                materialized,
                position,
                phase=EvaluationPhase.ATTEMPT,
                attempt_number=attempt_number,
                snapshot=frozen_attempt_snapshot,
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
                        candidate_evidence=candidate_evidence,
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
        except CandidateEvidenceError:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.EVALUATION,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason="candidate evidence could not be sealed",
                setup=setup,
                task_environment=task_environment,
            )
        except HostDeadlineExpired:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.EVALUATION,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason="candidate evidence seal reached its safety deadline",
                setup=setup,
                task_environment=task_environment,
            )
        except HostDeadlineControlError:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.EVALUATION,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason="candidate evidence seal deadline control failed",
                setup=setup,
                task_environment=task_environment,
            )
        except (PositionJournalStateError, ValueError) as record_error:
            _abort_infrastructure(
                request,
                materialized,
                position,
                phase=RunPhase.EVALUATION,
                partial_state=RunPartialState.AGENT_PARTIAL,
                reason=f"invalid candidate evidence record: {record_error}",
                setup=setup,
                task_environment=task_environment,
            )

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
                            candidate_evidence=candidate_evidence,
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
                    candidate_evidence=candidate_evidence,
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
        if pause_is_requested(request.pause_signal):
            next_attempt_number = attempt_number + 1
            pause_seam = BenchmarkRunPauseSeam.BEFORE_ATTEMPT
            if attempt.passed or next_attempt_number > maximum_attempts:
                pause_seam = BenchmarkRunPauseSeam.AFTER_ATTEMPT
                next_attempt_number = attempt_number
            _pause_reached_coding_task(
                request,
                materialized,
                position,
                setup=setup,
                task_environment=task_environment,
                workspace_manager=workspace_manager,
                seam=pause_seam,
                attempt_number=next_attempt_number,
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
    finalization_observation: MemoryObservationEvidence | None = None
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
            finalization_lease.quiesce()
            try:
                finalization_observation = _capture_memory_observation(
                    setup_runtime,
                    task_position=materialized.coding_task.position,
                    observation_point=MemoryObservationPoint.AFTER_FINALIZATION,
                )
            except MemoryStateContentViolation as error:
                setup_runtime.state_content_violation = error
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
        if finalization_observation is not None:
            _append_memory_observation(
                setup_runtime,
                position,
                finalization_observation,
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
        MemoryStateStoreError,
        MemorySurfaceObservationError,
        OSError,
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

    (
        cleanup_lifecycle_evidence,
        cleanup,
        cleanup_observation,
        state_content_violation,
    ) = _execute_memory_cleanup(
        request,
        materialized,
        setup,
        task_environment=task_environment,
    )
    position.record_lifecycle_phase(cleanup_lifecycle_evidence)
    _record_state_content_violation(
        request,
        materialized,
        position,
        state_content_violation,
    )
    _record_scored_cleanup_failure(
        request,
        materialized,
        position,
        cleanup,
    )
    position.record_memory_cleanup(cleanup)
    if cleanup_observation is not None:
        _append_memory_observation(setup_runtime, position, cleanup_observation)
    _, close_error = _record_environment_close(
        request,
        materialized,
        position,
        task_environment,
    )
    terminal_reduction = reduce_terminal_coding_task_outcome(
        position.terminal_failure_events,
        first_green_attempt=first_green_attempt,
    )
    terminal_failure = next(
        (
            event
            for event in position.terminal_failure_events
            if event.event_id == terminal_reduction.primary_failure_event_id
        ),
        None,
    )
    if (
        cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
        and cleanup.attribution is MemoryCleanupAttribution.HARNESS
    ):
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
            environment_close_already_recorded=True,
            sealed_scored_failure=terminal_failure,
            first_green_attempt=first_green_attempt,
            evidence_integrity=True,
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
            environment_close_already_recorded=True,
            sealed_scored_failure=terminal_failure,
            first_green_attempt=first_green_attempt,
            evidence_integrity=close_error.evidence_integrity,
        )
    raw_task_result = CodingTaskResult(
        materialized.coding_task.position,
        first_green_attempt,
        terminal_reduction.outcome,
        primary_failure_event_id=terminal_reduction.primary_failure_event_id,
    )
    position.record_raw_outcome(raw_task_result)
    position.seal()
    return _CodingTaskExecutionResult(
        materialized_task=materialized,
        raw_coding_task_result=raw_task_result,
        mechanism_id=plan.mechanism_id,
        state_scopes=plan.state_scopes,
        cleanup_observation=setup_runtime.previous_observation,
    )


def _pause_reached_coding_task(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    setup: AppliedMemorySetupRecord,
    task_environment: CodingTaskEnvironment,
    workspace_manager: WorkspaceManager,
    seam: BenchmarkRunPauseSeam,
    attempt_number: int,
    agent_phase_evidence: AgentPhaseEvidence | None = None,
    agent_phase_close_error: ExecutionEnvironmentError | None = None,
) -> NoReturn:
    """Seal a neutral partial position after its complete cleanup boundary."""

    pause_request = BenchmarkRunPauseRequest(
        benchmark_run_id=request.benchmark_run_id,
        seam=seam,
        target_task_position=materialized.coding_task.position,
        completed_task_positions=tuple(range(1, materialized.coding_task.position)),
        attempt_number=attempt_number,
        agent_phase_evidence=agent_phase_evidence,
    )
    position.record_pause_request(pause_request)
    agent_close_evidence_integrity = agent_phase_close_error is None
    if agent_phase_close_error is not None:
        try:
            _record_agent_phase_close_partial_record(position, agent_phase_close_error)
            _record_execution_error_lifecycle_evidence(
                request,
                position,
                agent_phase_close_error,
            )
        except (
            DiagnosticRunError,
            PositionJournalStateError,
            TypeError,
            ValueError,
        ):
            pass
    candidate_evidence: AttemptCandidateEvidence | None = None
    candidate_evidence_integrity = agent_close_evidence_integrity
    if (
        seam
        in {
            BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
            BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
        }
        and agent_phase_evidence is not None
    ):
        try:
            require_host_deadline_interrupt_support(phase_label="paused candidate evidence seal")
            seal_clock = time.monotonic
            with interrupt_at_host_deadline(
                deadline_monotonic=(seal_clock() + CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS),
                monotonic_clock=seal_clock,
                phase_label="paused candidate evidence seal",
            ):
                frozen_snapshot = workspace_manager.freeze_evaluation_snapshot(
                    destination=(request.work_root / f"snapshots/paused-attempt-{attempt_number}"),
                )
                agent_evidence = pause_request.agent_phase_evidence
                if agent_evidence is None:
                    raise DiagnosticRunError("Agent pause lost its sealed Agent phase evidence")
                candidate_evidence = request.recorder.seal_candidate_evidence(
                    task_position=materialized.coding_task.position,
                    attempt_number=attempt_number,
                    attempt_id=agent_evidence.attempt_id,
                    baseline_revision=(
                        materialized.coding_task.repository_source.revision
                        if materialized.coding_task.repository_source is not None
                        else request.scenario.source_revision
                    ),
                    task_entry_snapshot=request.work_root / "snapshots/task-entry",
                    previous_snapshot=(
                        request.work_root / "snapshots/task-entry"
                        if attempt_number == 1
                        else request.work_root / f"snapshots/attempt-{attempt_number - 1}"
                    ),
                    evaluator_snapshot=frozen_snapshot,
                )
            position.record_candidate_evidence(candidate_evidence)
        except (
            CandidateEvidenceError,
            DiagnosticRunError,
            HostDeadlineControlError,
            HostDeadlineExpired,
            OSError,
            PositionJournalStateError,
            ValueError,
        ):
            candidate_evidence = None
            candidate_evidence_integrity = False
    (
        cleanup_lifecycle_evidence,
        cleanup,
        cleanup_observation,
        _state_content_violation,
    ) = _execute_memory_cleanup(
        request,
        materialized,
        setup,
        task_environment=task_environment,
    )
    position.record_lifecycle_phase(cleanup_lifecycle_evidence)
    position.record_memory_cleanup(cleanup)
    setup_runtime = request._memory_setup_runtime
    if cleanup_observation is not None and setup_runtime is not None:
        _append_memory_observation(setup_runtime, position, cleanup_observation)
    close, _close_error = _record_environment_close(
        request,
        materialized,
        position,
        task_environment,
    )
    cleanup_complete = cleanup.status is not MemoryCleanupStatus.CLEANUP_FAILED
    evidence_integrity = close.evidence_integrity and candidate_evidence_integrity
    isolation_proven = (
        cleanup_complete
        and close.environment_closed
        and close.credential_state_destroyed
        and evidence_integrity
    )
    evidence = BenchmarkRunPauseEvidence(
        request=pause_request,
        candidate_evidence=candidate_evidence,
        memory_cleanup_phase_evidence_id=cleanup.phase_evidence_id,
        environment_close_phase_evidence_id=close.phase_evidence_id,
        memory_cleanup_complete=cleanup_complete,
        environment_closed=close.environment_closed,
        credential_state_destroyed=close.credential_state_destroyed,
        evidence_integrity=evidence_integrity,
        isolation_proven=isolation_proven,
    )
    position.record_pause_evidence(evidence)
    position.seal()
    raise DiagnosticRunPaused(
        evidence=evidence,
        materialized_tasks=(materialized,),
        raw_coding_task_results=(),
    )


def _record_memory_observation(
    runtime: _TaskMemorySetupRuntime,
    position: CodingTaskPositionJournal,
    observation_point: MemoryObservationPoint,
) -> MemoryObservationEvidence:
    """Capture one immutable observer snapshot and append its exact predecessor link."""

    evidence = _capture_memory_observation(
        runtime,
        task_position=position.task_position,
        observation_point=observation_point,
    )
    _append_memory_observation(runtime, position, evidence)
    return evidence


def _capture_memory_observation(
    runtime: _TaskMemorySetupRuntime,
    *,
    task_position: int,
    observation_point: MemoryObservationPoint,
) -> MemoryObservationEvidence:
    """Capture evidence without mutating the append-only run journal."""

    snapshot = MemorySurfaceObserver().capture(
        runtime.observation_surfaces,
        memory_state_view=runtime.state_store.build_view(runtime.state_scopes),
    )
    previous = runtime.previous_observation
    if observation_point is MemoryObservationPoint.AFTER_SETUP:
        if previous is not None:
            raise DiagnosticRunError("after-setup memory observation must be first")
        evidence = MemoryObservationEvidence(
            task_position=task_position,
            observation_point=observation_point,
            snapshot=snapshot,
            compared_to=None,
            diff_from_previous=None,
        )
    else:
        if previous is None:
            raise DiagnosticRunError("later memory observation requires an earlier snapshot")
        evidence = MemoryObservationEvidence(
            task_position=task_position,
            observation_point=observation_point,
            snapshot=snapshot,
            compared_to=previous.observation_point,
            diff_from_previous=MemorySurfaceObserver.diff(
                previous.snapshot,
                snapshot,
            ),
        )
    return evidence


def _validate_materialized_setup_preflight(
    plan: MemorySetupPlan,
    context: FilesystemContributionContext,
    observation: MemoryObservationEvidence,
) -> None:
    """Prove every declared contribution produced its exact derived bindings/surfaces."""

    expected_ids = {contribution.contribution_id for contribution in plan.contributions}
    expected_workspace_binding_counts: dict[str, int] = {}
    for contribution in plan.contributions:
        if isinstance(contribution, (WorkspaceOverlay, SkillBundle)):
            expected_workspace_binding_counts[contribution.contribution_id] = len(
                contribution.files
            )
        elif isinstance(contribution, (AgentInstructions, ToolBundle)):
            expected_workspace_binding_counts[contribution.contribution_id] = 1
        elif isinstance(contribution, AgentHookBundle):
            expected_workspace_binding_counts[contribution.contribution_id] = 1 + len(
                {hook.handler.relative_path for hook in contribution.hooks}
            )
    actual_workspace_binding_counts: dict[str, int] = {}
    for binding in context.resolved_workspace_bindings:
        actual_workspace_binding_counts[binding.contribution_id] = (
            actual_workspace_binding_counts.get(binding.contribution_id, 0) + 1
        )
    expected_state_binding_ids = {
        contribution.contribution_id
        for contribution in plan.contributions
        if isinstance(contribution, MemoryStateMount)
    }
    actual_state_binding_ids = {
        binding.contribution_id for binding in context.resolved_mount_bindings
    }
    observed_ids = {surface.contribution_id for surface in observation.snapshot.surfaces}
    if actual_workspace_binding_counts != expected_workspace_binding_counts:
        raise DiagnosticRunError(
            "memory setup workspace bindings do not cover the frozen setup plan"
        )
    if actual_state_binding_ids != expected_state_binding_ids:
        raise DiagnosticRunError("memory setup state bindings do not cover the frozen setup plan")
    if observed_ids != expected_ids or any(
        not surface.present for surface in observation.snapshot.surfaces
    ):
        raise DiagnosticRunError(
            "memory setup observer coverage does not prove every declared contribution"
        )


def _seal_workspace_binding_source(
    source_path: Path,
    *,
    expected_content_sha256: str,
    expected_mode: int,
) -> HarnessSourceFileSeal:
    """Seal the exact staged inode authorized for the forthcoming Docker bind."""

    lexical_source = Path(os.path.abspath(source_path))
    metadata = lexical_source.lstat()
    if not stat.S_ISREG(metadata.st_mode):
        raise OSError("workspace binding source must be a real regular file")
    mode = stat.S_IMODE(metadata.st_mode)
    if mode != expected_mode:
        raise OSError("workspace binding source mode changed before execution")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lexical_source, flags)
    try:
        opened_metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened_metadata.st_mode)
            or opened_metadata.st_dev != metadata.st_dev
            or opened_metadata.st_ino != metadata.st_ino
            or stat.S_IMODE(opened_metadata.st_mode) != mode
        ):
            raise OSError("workspace binding source identity changed while sealing")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
    finally:
        os.close(descriptor)
    content_sha256 = digest.hexdigest()
    if not hmac.compare_digest(content_sha256, expected_content_sha256):
        raise OSError("workspace binding source content changed before execution")
    return HarnessSourceFileSeal(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        mode=mode,
        content_sha256=content_sha256,
    )


def _resolve_authoritative_hook_handler_bindings(
    request: DiagnosticRunRequest,
    setup_runtime: _TaskMemorySetupRuntime,
    *,
    coding_task_id: str,
) -> tuple[HarnessHookHandlerBinding, ...]:
    authorization = _task_hook_authorization(request, coding_task_id)
    if authorization is None:
        return ()
    bindings: list[HarnessHookHandlerBinding] = []
    for descriptor in authorization.descriptors:
        matching = tuple(
            binding
            for binding in setup_runtime.context.resolved_workspace_bindings
            if binding.contribution_id == descriptor.contribution_id
            and binding.workspace_relative_target == descriptor.resolved_hook.handler_path
        )
        if len(matching) != 1:
            raise _MemoryMechanismContractMismatch(
                "formal hook handler does not resolve to one staged private source"
            )
        staged = matching[0]
        bindings.append(
            HarnessHookHandlerBinding(
                descriptor=descriptor,
                host_source=staged.source_path,
                source_file_seal=_seal_workspace_binding_source(
                    staged.source_path,
                    expected_content_sha256=(descriptor.resolved_hook.handler_content_sha256),
                    expected_mode=0o555,
                ),
            )
        )
    return tuple(bindings)


def _append_memory_observation(
    runtime: _TaskMemorySetupRuntime,
    position: CodingTaskPositionJournal,
    evidence: MemoryObservationEvidence,
) -> None:
    """Append a previously captured snapshot after its prerequisite records exist."""

    position.record_memory_observation(evidence)
    runtime.previous_observation = evidence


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
) -> _CodingTaskExecutionResult:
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
) -> _CodingTaskExecutionResult:
    failure_event = position.record_terminal_failure(
        failure_event_id,
        failure,
    )
    (
        cleanup_lifecycle_evidence,
        cleanup,
        cleanup_observation,
        state_content_violation,
    ) = _execute_memory_cleanup(
        request,
        materialized,
        setup,
    )
    position.record_lifecycle_phase(cleanup_lifecycle_evidence)
    state_content_failure_event = _record_state_content_violation(
        request,
        materialized,
        position,
        state_content_violation,
    )
    cleanup_failure_event = _record_scored_cleanup_failure(
        request,
        materialized,
        position,
        cleanup,
    )
    position.record_memory_cleanup(cleanup)
    setup_runtime = request._memory_setup_runtime
    if (
        cleanup_observation is not None
        and setup_runtime is not None
        and setup_runtime.previous_observation is not None
    ):
        _append_memory_observation(setup_runtime, position, cleanup_observation)
    if (
        cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
        and cleanup.attribution is MemoryCleanupAttribution.HARNESS
    ):
        position.record_incident(
            BenchmarkRunIncident(
                incident_id=(
                    f"{request.benchmark_run_id}:memory_cleanup:" "secondary-infrastructure"
                ),
                kind=IncidentKind.INFRASTRUCTURE,
                reason=cleanup.reason or "memory cleanup failed",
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
    terminal_events = (failure_event,) + tuple(
        event for event in (state_content_failure_event, cleanup_failure_event) if event is not None
    )
    reduction = reduce_terminal_coding_task_outcome(
        terminal_events,
        first_green_attempt=None,
    )
    raw_task_result = CodingTaskResult(
        task_position=materialized.coding_task.position,
        first_green_attempt=None,
        outcome=reduction.outcome,
        primary_failure_event_id=reduction.primary_failure_event_id,
    )
    position.record_raw_outcome(raw_task_result)
    position.seal()
    return _CodingTaskExecutionResult(
        materialized_task=materialized,
        raw_coding_task_result=raw_task_result,
        mechanism_id=(
            setup.mechanism_id
            if setup is not None
            else getattr(
                request.memory_mechanism,
                "mechanism_id",
                type(request.memory_mechanism).__name__,
            )
        ),
        state_scopes=(),
    )


def _record_scored_cleanup_failure(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    cleanup: MemoryCleanupRecord,
) -> TerminalCodingTaskFailureEvent | None:
    if cleanup.status is not MemoryCleanupStatus.CLEANUP_FAILED:
        return None
    reason = cleanup.reason or "memory cleanup failed"
    event_id = (
        f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
        "memory-cleanup-failed"
    )
    if cleanup.attribution is MemoryCleanupAttribution.MECHANISM:
        return position.record_terminal_failure(
            event_id,
            MechanismFailed(MechanismFailurePhase.CLEANUP),
        )
    if cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE:
        position.record_incident(
            BenchmarkRunIncident(
                incident_id=f"{event_id}:incident",
                kind=IncidentKind.PROTOCOL,
                reason=reason,
                actor=IncidentActor.UNKNOWN,
                earliest_affected_task_position=materialized.coding_task.position,
                evidence_integrity=True,
            )
        )
        return position.record_terminal_failure(
            event_id,
            ProtocolFailed(IncidentActor.UNKNOWN, reason),
        )
    return None


def _record_state_content_violation(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    violation: MemoryStateContentViolation | None,
) -> TerminalCodingTaskFailureEvent | None:
    if violation is None:
        return None
    reason = str(violation)
    event_id = (
        f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
        "memory-state-content-protocol-failed"
    )
    position.record_memory_audit_evidence(
        MemoryAuditBoundaryEvidence(
            evidence_id=f"{event_id}:audit-evidence",
            kind=MemoryAuditEvidenceKind.INVALID_STATE_CONTENT,
            actor=IncidentActor.UNKNOWN,
            reason=reason,
            task_position=materialized.coding_task.position,
        )
    )
    position.record_incident(
        BenchmarkRunIncident(
            incident_id=f"{event_id}:incident",
            kind=IncidentKind.PROTOCOL,
            reason=reason,
            actor=IncidentActor.UNKNOWN,
            earliest_affected_task_position=materialized.coding_task.position,
            evidence_integrity=True,
        )
    )
    return position.record_terminal_failure(
        event_id,
        ProtocolFailed(IncidentActor.UNKNOWN, reason),
    )


def _execute_memory_cleanup(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    setup: AppliedMemorySetupRecord | None,
    *,
    task_environment: CodingTaskEnvironment | None = None,
) -> tuple[
    LifecyclePhaseEvidence,
    MemoryCleanupRecord,
    MemoryObservationEvidence | None,
    MemoryStateContentViolation | None,
]:
    """Run reconciliation under its independent clock without appending records yet."""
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
    cleanup: MemoryCleanupRecord | None = None
    cleanup_observation: MemoryObservationEvidence | None = None
    state_content_violation: MemoryStateContentViolation | None = None
    try:
        require_host_deadline_interrupt_support(phase_label="memory cleanup")
        with interrupt_at_host_deadline(
            deadline_monotonic=tracker.deadline_monotonic,
            monotonic_clock=request.monotonic_clock,
            phase_label="memory cleanup",
        ):
            if task_environment is not None:
                task_environment.detach_memory_mount_bindings(
                    deadline_monotonic=tracker.deadline_monotonic,
                )
            runtime = request._memory_setup_runtime
            if setup is not None and runtime is not None:
                if setup.setup_status is MemorySetupStatus.COMPLETE:
                    cleanup = runtime.manager.reconcile(
                        setup,
                        removal_context=runtime.context,
                        cleanup_phase_evidence_id=evidence_id,
                    )
                else:
                    cleanup = runtime.manager.rollback(
                        setup,
                        removal_context=runtime.context,
                        cleanup_phase_evidence_id=evidence_id,
                    )
            elif setup is not None and not setup.entries:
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
            if runtime is not None and runtime.previous_observation is not None:
                state_content_violation = runtime.state_content_violation
                if state_content_violation is None:
                    try:
                        cleanup_observation = _capture_memory_observation(
                            runtime,
                            task_position=materialized.coding_task.position,
                            observation_point=MemoryObservationPoint.AFTER_CLEANUP,
                        )
                    except MemoryStateContentViolation as error:
                        runtime.state_content_violation = error
                        state_content_violation = error
            if cleanup_observation is not None:
                stale_ids = tuple(
                    sorted(
                        {
                            surface.contribution_id
                            for surface in cleanup_observation.snapshot.surfaces
                            if surface.present
                        }
                    )
                )
                if stale_ids and cleanup.status is not MemoryCleanupStatus.CLEANUP_FAILED:
                    cleanup = replace(
                        cleanup,
                        status=MemoryCleanupStatus.CLEANUP_FAILED,
                        attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
                        reason=(
                            "task-scoped memory surfaces remained after cleanup: "
                            + ", ".join(stale_ids)
                        ),
                    )
    except (
        HostDeadlineExpired,
        HostDeadlineControlError,
        ExecutionEnvironmentError,
        MemorySurfaceObservationError,
        MemoryStateStoreError,
        DiagnosticRunError,
        OSError,
        ValueError,
    ) as error:
        cleanup = MemoryCleanupRecord(
            mechanism_id=(
                setup.mechanism_id
                if setup is not None
                else getattr(request.memory_mechanism, "mechanism_id", "not-initialized")
            ),
            coding_task_id=materialized.coding_task.coding_task_id,
            status=MemoryCleanupStatus.CLEANUP_FAILED,
            removed_contribution_ids=(
                cleanup.removed_contribution_ids if cleanup is not None else ()
            ),
            attribution=MemoryCleanupAttribution.HARNESS,
            phase_evidence_id=evidence_id,
            reason=str(error) or "memory cleanup deadline expired",
        )
    assert cleanup is not None
    if cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED:
        attribution = {
            MemoryCleanupAttribution.HARNESS: IncidentActor.INFRASTRUCTURE,
            MemoryCleanupAttribution.MECHANISM: IncidentActor.MECHANISM,
            MemoryCleanupAttribution.PROTOCOL_DIVERGENCE: IncidentActor.UNKNOWN,
        }[cleanup.attribution]
        lifecycle_evidence = tracker.seal_failure(attribution)
    else:
        lifecycle_evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
        if lifecycle_evidence.termination_reason is LifecycleTerminationReason.DEADLINE:
            cleanup = MemoryCleanupRecord(
                mechanism_id=cleanup.mechanism_id,
                coding_task_id=cleanup.coding_task_id,
                status=MemoryCleanupStatus.CLEANUP_FAILED,
                removed_contribution_ids=cleanup.removed_contribution_ids,
                attribution=MemoryCleanupAttribution.HARNESS,
                phase_evidence_id=cleanup.phase_evidence_id,
                reason="memory cleanup deadline expired",
            )
    return lifecycle_evidence, cleanup, cleanup_observation, state_content_violation


def _record_memory_cleanup(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    setup: AppliedMemorySetupRecord | None,
    *,
    task_environment: CodingTaskEnvironment | None = None,
) -> MemoryCleanupRecord:
    (
        lifecycle_evidence,
        cleanup,
        cleanup_observation,
        state_content_violation,
    ) = _execute_memory_cleanup(
        request,
        materialized,
        setup,
        task_environment=task_environment,
    )
    position.record_lifecycle_phase(lifecycle_evidence)
    _record_state_content_violation(
        request,
        materialized,
        position,
        state_content_violation,
    )
    _record_scored_cleanup_failure(request, materialized, position, cleanup)
    position.record_memory_cleanup(cleanup)
    runtime = request._memory_setup_runtime
    if cleanup_observation is not None and runtime is not None:
        _append_memory_observation(runtime, position, cleanup_observation)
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


def _record_agent_phase_close_partial_record(
    position: CodingTaskPositionJournal,
    error: BaseException,
) -> None:
    record = getattr(error, "agent_phase_close_partial_record", None)
    if record is None:
        return
    if type(record) is not AgentPhaseClosePartialRecord:
        raise TypeError("agent_phase_close_partial_record must be AgentPhaseClosePartialRecord")
    position.record_agent_phase_close_partial(record)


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
    environment_close_already_recorded: bool = False,
    sealed_scored_failure: TerminalCodingTaskFailureEvent | None = None,
    first_green_attempt: int | None = None,
    evidence_integrity: bool = False,
    environment_open_error: BaseException | None = None,
) -> NoReturn:
    if sealed_scored_failure is not None:
        _abort_after_secondary_infrastructure_incident(
            request,
            materialized,
            position,
            phase=phase,
            reason=reason,
            setup=setup,
            task_environment=task_environment,
            cleanup_already_recorded=cleanup_already_recorded,
            environment_close_already_recorded=environment_close_already_recorded,
            sealed_scored_failure=sealed_scored_failure,
            first_green_attempt=first_green_attempt,
            incident_evidence_integrity=evidence_integrity,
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
        environment_close_already_recorded=environment_close_already_recorded,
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
    environment_close_already_recorded: bool,
    sealed_scored_failure: TerminalCodingTaskFailureEvent,
    first_green_attempt: int | None,
    incident_evidence_integrity: bool,
) -> NoReturn:
    position.record_incident(
        BenchmarkRunIncident(
            incident_id=f"{request.benchmark_run_id}:{phase.value}:secondary-infrastructure",
            kind=IncidentKind.INFRASTRUCTURE,
            reason=reason,
            actor=IncidentActor.INFRASTRUCTURE,
            earliest_affected_task_position=materialized.coding_task.position,
            evidence_integrity=incident_evidence_integrity,
        )
    )
    if not cleanup_already_recorded:
        (
            cleanup_lifecycle,
            cleanup,
            cleanup_observation,
            state_content_violation,
        ) = _execute_memory_cleanup(
            request,
            materialized,
            setup,
            task_environment=task_environment,
        )
        position.record_lifecycle_phase(cleanup_lifecycle)
        _record_state_content_violation(
            request,
            materialized,
            position,
            state_content_violation,
        )
        _record_scored_cleanup_failure(
            request,
            materialized,
            position,
            cleanup,
        )
        position.record_memory_cleanup(cleanup)
        setup_runtime = request._memory_setup_runtime
        if cleanup_observation is not None and setup_runtime is not None:
            _append_memory_observation(setup_runtime, position, cleanup_observation)

    if not environment_close_already_recorded:
        _, close_error = _record_environment_close(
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

    reduction = reduce_terminal_coding_task_outcome(
        position.terminal_failure_events,
        first_green_attempt=first_green_attempt,
    )
    raw_task_result = CodingTaskResult(
        task_position=materialized.coding_task.position,
        first_green_attempt=first_green_attempt,
        outcome=reduction.outcome,
        primary_failure_event_id=reduction.primary_failure_event_id,
    )
    position.record_raw_outcome(raw_task_result)
    position.seal()
    setup_runtime = request._memory_setup_runtime
    raise _ScoredCodingTaskTerminated(
        _CodingTaskExecutionResult(
            materialized_task=materialized,
            raw_coding_task_result=raw_task_result,
            mechanism_id=(
                setup.mechanism_id
                if setup is not None
                else getattr(
                    request.memory_mechanism,
                    "mechanism_id",
                    type(request.memory_mechanism).__name__,
                )
            ),
            state_scopes=(setup_runtime.state_scopes if setup_runtime is not None else ()),
            cleanup_observation=(
                setup_runtime.previous_observation if setup_runtime is not None else None
            ),
        )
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
    environment_close_already_recorded: bool = False,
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
        _record_memory_cleanup(
            request,
            materialized,
            position,
            setup,
            task_environment=task_environment,
        )
    if not environment_close_already_recorded:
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
    workspace_manager: WorkspaceManager,
    phase: EvaluationPhase,
    attempt_number: int | None,
    destination: Path,
) -> EvaluationExecutionResult:
    snapshot = workspace_manager.freeze_evaluation_snapshot(
        destination=destination,
    )
    return _evaluate_frozen_snapshot(
        request,
        materialized,
        position,
        phase=phase,
        attempt_number=attempt_number,
        snapshot=snapshot,
    )


def _evaluate_frozen_snapshot(
    request: DiagnosticRunRequest,
    materialized: MaterializedCodingTask,
    position: CodingTaskPositionJournal,
    *,
    phase: EvaluationPhase,
    attempt_number: int | None,
    snapshot: Path,
) -> EvaluationExecutionResult:
    active_guards = request.scenario.guards_for_task(materialized.coding_task.position)
    snapshot_suffix = phase.value if attempt_number is None else f"{phase.value}:{attempt_number}"
    phase_request = EvaluationPhaseRequest(
        snapshot_id=(
            f"{request.benchmark_run_id}:task-{materialized.coding_task.position}:"
            f"{snapshot_suffix}"
        ),
        phase=phase,
        task_position=materialized.coding_task.position,
        attempt_number=attempt_number,
        candidate_snapshot=snapshot,
        scenario_bundle_root=request.scenario.bundle_root,
        authoritative_guards=active_guards,
        invocation_plan=request.scenario.evaluation_invocation_plan_for_task(
            materialized.coding_task.position
        ),
        policy_resolution_id=f"{request.benchmark_run_id}:policy-resolution",
        policies=request.policies,
        candidate_python_path=request.scenario.candidate_python_path,
        repository_source=materialized.coding_task.repository_source,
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
    candidate_evidence: AttemptCandidateEvidence | None = None,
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
        candidate_evidence=candidate_evidence,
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
    candidate_evidence: AttemptCandidateEvidence | None = None,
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
        candidate_evidence=candidate_evidence,
    )
