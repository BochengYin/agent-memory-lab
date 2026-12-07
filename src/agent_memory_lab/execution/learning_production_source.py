"""Concrete production position source for provider-backed learning-v1 runs.

This is the composition seam missing from the credential-free protocol.  It
owns one repository workspace and one durable memory-state store for a whole
``LearningRunPlan`` while allocating a fresh CodingTaskSession and Docker task
environment for every position.  Private evaluator results and candidate trees
are consumed only inside the run-owned transient root; callers receive the
allowlisted learning evidence types.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import stat
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityObservation,
    DiagnosticCandidateEvidenceFailure,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticControlStep,
    DiagnosticControlStepStatus,
    DiagnosticExecutionFailureKind,
    DiagnosticStopLifecycleEvidence,
)
from agent_memory_lab.execution.learning_lifecycle_trace import (
    LearningLifecycleObservation,
    LearningLifecycleStage,
    LearningLifecycleStatus,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationSupervisor,
)
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningCaptureOperation,
    DockerLearningDiagnosticOperation,
    DockerLearningEvaluationOperation,
    ProductionLearningEvaluatorAdapter,
    ProductionLearningPositionSessionFactory,
    ProductionLearningSessionCloseOperation,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalEvaluatorCatalog,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    AgentPhaseCloseEvidenceRejectionReason,
    AgentPhaseCompletionRejectionReason,
    CandidateDiagnosticEvidence,
    DiagnosticEvaluationEvidence,
    LearningAgentPhaseCloseFailureCategory,
    LearningAgentPhaseCloseOperation,
    LearningCaptureEvidence,
    LearningCaptureRequest,
    LearningDiagnosticAttemptRequest,
    LearningFinalizationFailureReason,
    LearningMemoryCleanupFailureReason,
    LearningPositionCloseEvidence,
    LearningPositionOpenFailed,
    LearningPositionOpenRequest,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import (
    LearningEvaluatorProjectionAdapter,
    compile_evaluation_semantic_commitment,
)
from agent_memory_lab.interfaces.coding_agent import CodingTaskSession
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironment
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.memory.agent_setup_contributions import (
    require_exact_tool_bundle_artifacts,
)
from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    create_filesystem_memory_setup_manager,
)
from agent_memory_lab.memory.setup_manager import (
    MemorySetupManager,
    MemorySetupMaterializationFailed,
)
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.agent_setup import AgentHookBundle
from agent_memory_lab.models.benchmark import MaterializedCodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluatorSemanticDescriptor,
    GuardAssetDivergence,
    GuardAssetDivergenceEvidence,
    GuardAssetDivergenceOrigin,
    candidate_surface_diagnostic_projection,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
    AuthoritativeHookDescriptor,
    HarnessHookHandlerBinding,
    HarnessMemoryMountBinding,
    HarnessSourceFileSeal,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.learning_evidence import (
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
    ReusedTiming,
)
from agent_memory_lab.models.learning_execution import (
    LEARNING_ENVIRONMENT_OPEN_FAILURE_SUBREASONS,
    LearningPartialReason,
    LearningPartialSubreason,
)
from agent_memory_lab.models.learning_plan import LearningRunPlan
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningOpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.learning_protocol import ResolvedLearningPolicies
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.lifecycle import LifecycleTerminationReason
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupAttribution,
    MemoryCleanupFailureObservation,
    MemoryCleanupStatus,
    MemorySetupContext,
    MemorySetupPlan,
    MemorySetupStatus,
    MemoryStateScope,
    MemoryStateView,
)
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.run_records import AgentPhaseClosePartialRecord
from agent_memory_lab.workspace import (
    WorkspaceManager,
    WorkspaceMutationError,
    WorkspaceProtocolDivergence,
)

LEARNING_PRODUCTION_CLOCK_DOMAIN_ID = "learning-production-host-monotonic-v1"


def _source_adapter_sha256(adapter_id: str, purpose: str) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "adapter_id": adapter_id,
                "candidate_payload_boundary": "run-owned-transient-root-only",
                "durable_memory_scope": "one-learning-run",
                "fresh_provider_session_scope": "one-coding-task-position",
                "purpose": purpose,
                "schema_version": "agent-memory-lab.learning-position-source/v1",
            },
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
    ).hexdigest()


LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_ID = "learning-production-position-source-v22"
LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_SHA256 = _source_adapter_sha256(
    LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_ID,
    "typed-open-close-live-lifecycle-capture-activity-finalization-boundary-"
    "granular-agent-and-memory-close-failure-projection-non-short-circuiting-cleanup-and-"
    "candidate-sealing-substage-snapshot-reason-surface-origin-and-environment-open-"
    "subreason-projection-identity-bounded-owned-parent-permission-recovery-and-"
    "bounded-detach-release-window-retry-with-identity-revalidation-and-"
    "allowlisted-live-memory-cleanup-reason-projection",
)
LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_ID = "learning-production-transient-cleanup-v2"
LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_SHA256 = _source_adapter_sha256(
    LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_ID,
    "remove-exact-run-owned-frozen-transient-tree-after-public-seal",
)


def _environment_open_subreason(error: BaseException) -> LearningPartialSubreason:
    """Retain only an allowlisted environment-open reason code."""

    safe_reason = getattr(error, "safe_reason_code", None)
    try:
        projected = LearningPartialSubreason(safe_reason)
    except (TypeError, ValueError):
        return LearningPartialSubreason.ENVIRONMENT_OPEN_UNCLASSIFIED
    if projected not in LEARNING_ENVIRONMENT_OPEN_FAILURE_SUBREASONS:
        return LearningPartialSubreason.ENVIRONMENT_OPEN_UNCLASSIFIED
    return projected


class LearningProductionSourceError(RuntimeError):
    """A position could not produce complete, payload-free production evidence."""


@dataclass(frozen=True)
class LearningProductionRunAdapters:
    """Exact runner-facing adapters built over one concrete run source."""

    session_factory: ProductionLearningPositionSessionFactory
    evaluator: ProductionLearningEvaluatorAdapter[
        CandidateDiagnosticEvidence,
        DiagnosticEvaluationEvidence,
    ]


class ProductionLearningPositionSourceFactory:
    """Allocate exact, sequential production sources for one LearningRunPlan."""

    def __init__(
        self,
        *,
        run_plan: LearningRunPlan,
        scenario: RepositoryScenario,
        agent_runtime: FormalAgentRuntime,
        memory_mechanism: MemoryMechanism,
        execution_environment: ExecutionEnvironment,
        evaluator_catalog: FormalEvaluatorCatalog,
        work_root: Path,
        policies: ResolvedPolicies,
        learning_policies: ResolvedLearningPolicies,
        pause_signal: object,
        lifecycle_observer: Callable[[int, LearningLifecycleObservation], None] | None = None,
        capture_activity_observer: Callable[[int, DiagnosticActivityObservation], None]
        | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
        probe_mode: bool = False,
        probe_codex_cli_version: str | None = None,
        public_repository_link_scope=None,
    ) -> None:
        if type(run_plan) is not LearningRunPlan:
            raise TypeError("run_plan must be a LearningRunPlan")
        if not isinstance(scenario, RepositoryScenario):
            raise TypeError("scenario must be a RepositoryScenario")
        if type(agent_runtime) is not FormalAgentRuntime:
            raise TypeError("agent_runtime must be a FormalAgentRuntime")
        if not isinstance(memory_mechanism, MemoryMechanism):
            raise TypeError("memory_mechanism must implement MemoryMechanism")
        if not isinstance(execution_environment, ExecutionEnvironment):
            raise TypeError("execution_environment must implement ExecutionEnvironment")
        if type(evaluator_catalog) is not FormalEvaluatorCatalog:
            raise TypeError("evaluator_catalog must be a FormalEvaluatorCatalog")
        if not isinstance(work_root, Path) or work_root.exists():
            raise ValueError("work_root must be a new Path")
        if type(policies) is not ResolvedPolicies:
            raise TypeError("policies must be ResolvedPolicies")
        if type(learning_policies) is not ResolvedLearningPolicies:
            raise TypeError("learning_policies must be ResolvedLearningPolicies")
        if not callable(getattr(pause_signal, "is_set", None)):
            raise TypeError("pause_signal must expose callable is_set()")
        if lifecycle_observer is not None and not callable(lifecycle_observer):
            raise TypeError("lifecycle_observer must be callable or None")
        if capture_activity_observer is not None and not callable(capture_activity_observer):
            raise TypeError("capture_activity_observer must be callable or None")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        if (
            run_plan.scenario_id != scenario.scenario_id
            or run_plan.coding_agent_id != agent_runtime.coding_agent_id
            or run_plan.mechanism_id != memory_mechanism.mechanism_id
            or tuple(item.coding_task_id for item in run_plan.positions)
            != tuple(task.coding_task_id for task in scenario.coding_tasks)
        ):
            raise ValueError("production source inputs drifted from the run plan")
        if learning_policies.phase_deadline_policy != policies.phase_deadline_policy:
            raise ValueError("learning and execution lifecycle policies drifted")

        if type(probe_mode) is not bool:
            raise TypeError("probe_mode must be bool")
        if probe_codex_cli_version is not None and (
            not probe_mode or type(probe_codex_cli_version) is not str
            or probe_codex_cli_version != "0.159.1"
        ):
            raise ValueError("versioned Codex sandbox preparation is restricted to the finite probe")
        self._probe_mode = probe_mode
        self._probe_codex_cli_version = probe_codex_cli_version
        if public_repository_link_scope is not None:
            from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
            if not probe_mode or type(public_repository_link_scope) is not NewFivePublicLinkScope:
                raise ValueError("public repository links require the exact finite probe scope")
            public_repository_link_scope.require_scenario(scenario)
            configure_links = getattr(execution_environment, "configure_public_repository_links", None)
            if not callable(configure_links):
                raise TypeError("execution environment must support the exact public link scope")
            configure_links(public_repository_link_scope)
        self._public_repository_link_scope = public_repository_link_scope
        work_root.mkdir(parents=True, exist_ok=False)
        self._run_plan = run_plan
        self._scenario = scenario
        self._agent_runtime = agent_runtime
        self._mechanism = memory_mechanism
        self._environment = execution_environment
        self._evaluator_catalog = evaluator_catalog
        self._work_root = work_root
        self._policies = policies
        self._learning_policies = learning_policies
        self._pause_signal = pause_signal
        self._lifecycle_observer = lifecycle_observer
        self._capture_activity_observer = capture_activity_observer
        self._clock = monotonic_clock
        self._workspace = WorkspaceManager(
            scenario=scenario,
            work_root=work_root,
            **({"public_repository_link_scope": public_repository_link_scope}
               if public_repository_link_scope is not None else {}),
        )
        self._state_store = RunMemoryStateStore(
            work_root / "memory-state",
            benchmark_run_id=run_plan.run_id,
        )
        self._setup_manager = create_filesystem_memory_setup_manager()
        self._state_scopes: tuple[MemoryStateScope, ...] = ()
        self._next_position = 1
        self._provider_session_generation = 0
        self._active_source: ProductionLearningPositionSource | None = None

    def probe_memory_scope_root(self, scope_id: str) -> Path:
        """Read a declared probe capture surface after the supervised phase closes."""
        if not self._probe_mode:
            raise ValueError("probe memory access requires the diagnostic protocol")
        scopes = tuple(scope for scope in self._state_scopes if scope.scope_id == scope_id)
        if len(scopes) != 1:
            raise ValueError("probe scope was not declared by this task")
        return self._state_store.scope_root(scopes[0])

    def build_adapters(self) -> LearningProductionRunAdapters:
        operation_supervisor = LearningOperationSupervisor(
            monotonic_clock=self._clock,
        )
        control_timeout = self._policies.phase_deadline_policy.agent_phase_close_timeout_seconds / 4
        close_timeout = sum(
            (
                self._policies.phase_deadline_policy.agent_phase_close_timeout_seconds,
                self._policies.phase_deadline_policy.finalization_timeout_seconds,
                self._policies.phase_deadline_policy.memory_cleanup_timeout_seconds,
                self._policies.phase_deadline_policy.environment_close_timeout_seconds,
            )
        )
        return LearningProductionRunAdapters(
            session_factory=ProductionLearningPositionSessionFactory(
                source_factory=self,
                operation_supervisor=operation_supervisor,
                capture_timeout_seconds=(
                    self._learning_policies.learning_policy.capture.absolute_timeout_seconds
                ),
                close_timeout_seconds=close_timeout,
                control_operation_timeout_seconds=control_timeout,
                capture_activity_observer=self._capture_activity_observer,
            ),
            evaluator=ProductionLearningEvaluatorAdapter(
                start_evaluation_operation=self.start_evaluation_operation,
                operation_supervisor=operation_supervisor,
                absolute_timeout_seconds=(
                    self._policies.phase_deadline_policy.evaluation_phase_timeout_seconds
                ),
                control_operation_timeout_seconds=control_timeout,
            ),
        )

    def open_position(
        self,
        request: LearningPositionOpenRequest,
    ) -> ProductionLearningPositionSource:
        if type(request) is not LearningPositionOpenRequest:
            raise TypeError("request must be a LearningPositionOpenRequest")
        if self._active_source is not None:
            raise LearningProductionSourceError("the preceding position is still active")
        if request.task_position != self._next_position:
            raise LearningProductionSourceError("position source order drifted")
        plan = self._run_plan.position(request.task_position)
        if (
            request.run_id != self._run_plan.run_id
            or request.scenario_id != self._run_plan.scenario_id
            or request.coding_agent_id != self._run_plan.coding_agent_id
            or request.variant_id != self._run_plan.variant_id
            or request.mechanism_id != self._run_plan.mechanism_id
            or request.coding_task_id != plan.coding_task_id
        ):
            raise LearningProductionSourceError("position open request drifted from manifest")

        source = self._open_position(request)
        self._active_source = source
        self._provider_session_generation += 1
        self._next_position += 1
        return source

    def start_evaluation_operation(
        self,
        candidate: CandidateDiagnosticEvidence,
    ) -> DockerLearningEvaluationOperation[DiagnosticEvaluationEvidence]:
        source = self._active_source
        if source is None or source.session_id != candidate.agent_session_id:
            raise LearningProductionSourceError(
                "evaluation candidate has no active production position"
            )
        return source.start_evaluation_operation(candidate)

    def _open_position(
        self,
        request: LearningPositionOpenRequest,
    ) -> ProductionLearningPositionSource:
        try:
            materialized = self._workspace.materialize_coding_task(
                task_position=request.task_position,
            )
            if self._probe_mode:
                from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import (
                    prepare_probe_sandbox_directories,
                )
                version = getattr(self, "_probe_codex_cli_version", None)
                prepare_probe_sandbox_directories(materialized.candidate_source,
                    **({"codex_cli_version": version} if version is not None else {}))
        except Exception:
            raise LearningPositionOpenFailed(
                LearningPartialReason.POSITION_WORKSPACE_MATERIALIZATION_FAILED
            ) from None

        try:
            prior_view = self._state_store.build_view(self._state_scopes)
            prior_hash = memory_state_view_sha256(prior_view)
            if request.task_position == 1:
                if request.prior_memory_state_sha256 is not None:
                    raise LearningProductionSourceError(
                        "first position cannot bind a prior memory state"
                    )
            elif request.prior_memory_state_sha256 != prior_hash:
                raise LearningProductionSourceError(
                    "durable memory state drifted at the position boundary"
                )

            setup_plan = self._mechanism.build_coding_task_setup(
                MemorySetupContext(
                    benchmark_run_id=request.run_id,
                    scenario_id=request.scenario_id,
                    coding_task_id=request.coding_task_id,
                    task_position=request.task_position,
                    public_task_specification=materialized.coding_task.specification,
                    agent_capabilities=self._agent_runtime.agent.capabilities,
                    memory_state_view=prior_view,
                )
            )
            self._validate_setup_plan(setup_plan, request)
            if request.task_position == 1:
                self._state_scopes = setup_plan.state_scopes
            elif setup_plan.state_scopes != self._state_scopes:
                raise LearningProductionSourceError(
                    "durable state scope declarations changed between positions"
                )
            require_exact_tool_bundle_artifacts(
                setup_plan.contributions,
                self._agent_runtime.verified_tool_artifacts,
            )
            context = FilesystemContributionContext(
                benchmark_run_id=request.run_id,
                coding_task_id=request.coding_task_id,
                workspace_manager=self._workspace,
                task_surface_root=(self._work_root / "harness-memory-surfaces"),
                memory_state_store=self._state_store,
                state_scopes=setup_plan.state_scopes,
                agent_setup_renderer=self._agent_runtime.agent.setup_renderer,
                verified_tool_artifacts=self._agent_runtime.verified_tool_artifacts,
            )
        except Exception:
            raise LearningPositionOpenFailed(
                LearningPartialReason.POSITION_MEMORY_SETUP_FAILED
            ) from None
        try:
            setup = self._setup_manager.materialize(
                setup_plan,
                journal_path=(
                    self._work_root
                    / "private-setup-journals"
                    / f"position-{request.task_position}.jsonl"
                ),
                apply_context=context,
                setup_phase_evidence_id=(
                    f"{request.run_id}:task-{request.task_position}:memory-setup:evidence"
                ),
            )
        except MemorySetupMaterializationFailed as error:
            cleanup_safe = _best_effort_position_cleanup(
                setup_manager=self._setup_manager,
                setup=error.setup_record,
                context=context,
                task_environment=None,
                clock=self._clock,
                cleanup_timeout_seconds=(
                    self._policies.phase_deadline_policy.memory_cleanup_timeout_seconds
                ),
            )
            raise LearningPositionOpenFailed(
                LearningPartialReason.POSITION_MEMORY_SETUP_FAILED
                if cleanup_safe
                else LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN
            ) from None
        except Exception:
            raise LearningPositionOpenFailed(
                LearningPartialReason.POSITION_MEMORY_SETUP_FAILED
            ) from None
        if setup.setup_status is not MemorySetupStatus.COMPLETE:
            cleanup_safe = _best_effort_position_cleanup(
                setup_manager=self._setup_manager,
                setup=setup,
                context=context,
                task_environment=None,
                clock=self._clock,
                cleanup_timeout_seconds=(
                    self._policies.phase_deadline_policy.memory_cleanup_timeout_seconds
                ),
            )
            raise LearningPositionOpenFailed(
                LearningPartialReason.POSITION_MEMORY_SETUP_FAILED
                if cleanup_safe
                else LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN
            ) from None

        task_environment = None
        failure_code = LearningPartialReason.POSITION_MEMORY_SETUP_FAILED
        environment_open_subreason: LearningPartialSubreason | None = None
        try:
            hook_handlers = _build_hook_handler_bindings(
                setup_plan=setup_plan,
                context=context,
                agent_runtime=self._agent_runtime,
            )
            mounts = _build_memory_mount_bindings(context, hook_handlers)
            if getattr(self._environment, "matplotlib_diagnostic_artifact_scope", None) is not None:
                self._environment.prepare_matplotlib_diagnostic_artifacts(self._workspace, mounts)
            failure_code = LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED
            task_environment = self._environment.open_coding_task_environment(
                LearningOpenCodingTaskEnvironmentRequest(
                    candidate_source=materialized.candidate_source,
                    task_position=request.task_position,
                    policy_resolution_id=(f"{request.run_id}:learning-policy-resolution"),
                    policies=self._policies,
                    coding_task_id=request.coding_task_id,
                    visible_guard_root=materialized.visible_guard_root,
                    memory_mount_bindings=mounts,
                    authoritative_hook_handlers=hook_handlers,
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
            failure_code = LearningPartialReason.POSITION_AGENT_SESSION_START_FAILED
            session = self._agent_runtime.agent.start_coding_task_session(
                StartCodingTaskSessionRequest(
                    benchmark_run_id=request.run_id,
                    scenario_id=request.scenario_id,
                    coding_task_id=request.coding_task_id,
                    task_position=request.task_position,
                    initial_input=materialized.coding_task.specification,
                    agent_capabilities=self._agent_runtime.agent.capabilities,
                )
            )
            if not isinstance(session, CodingTaskSession):
                raise LearningProductionSourceError("CodingAgent returned an invalid task session")
            failure_code = LearningPartialReason.POSITION_TASK_ENTRY_FAILED
            generation = self._provider_session_generation + 1
            source = ProductionLearningPositionSource(
                owner=self,
                request=request,
                run_plan=self._run_plan,
                scenario=self._scenario,
                materialized=materialized,
                agent_runtime=self._agent_runtime,
                session=session,
                provider_session_generation=generation,
                task_environment=task_environment,
                execution_environment=self._environment,
                evaluator_catalog=self._evaluator_catalog,
                workspace=self._workspace,
                state_store=self._state_store,
                state_scopes=self._state_scopes,
                setup_manager=self._setup_manager,
                setup=setup,
                setup_context=context,
                policies=self._policies,
                learning_policies=self._learning_policies,
                pause_signal=self._pause_signal,
                work_root=self._work_root,
                lifecycle_observer=self._lifecycle_observer,
                monotonic_clock=self._clock,
            )
            source.prepare_task_entry()
            return source
        except Exception as error:
            if failure_code is LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED:
                environment_open_subreason = _environment_open_subreason(error)
            cleanup_safe = _best_effort_position_cleanup(
                setup_manager=self._setup_manager,
                setup=setup,
                context=context,
                task_environment=task_environment,
                clock=self._clock,
                cleanup_timeout_seconds=(
                    self._policies.phase_deadline_policy.memory_cleanup_timeout_seconds
                ),
            )
            if not cleanup_safe:
                failure_code = LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN
            elif type(error) is LearningPositionOpenFailed:
                failure_code = error.failure_code
                environment_open_subreason = error.position_environment_open_failure_reason
            if failure_code is not LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED:
                environment_open_subreason = None
            raise LearningPositionOpenFailed(
                failure_code,
                position_environment_open_failure_reason=(environment_open_subreason),
            ) from None
        except BaseException:
            _best_effort_position_cleanup(
                setup_manager=self._setup_manager,
                setup=setup,
                context=context,
                task_environment=task_environment,
                clock=self._clock,
                cleanup_timeout_seconds=(
                    self._policies.phase_deadline_policy.memory_cleanup_timeout_seconds
                ),
            )
            raise

    def _validate_setup_plan(
        self,
        setup_plan: MemorySetupPlan,
        request: LearningPositionOpenRequest,
    ) -> None:
        if type(setup_plan) is not MemorySetupPlan:
            raise LearningProductionSourceError("MemoryMechanism returned an invalid setup plan")
        if (
            setup_plan.mechanism_id != request.mechanism_id
            or setup_plan.coding_task_id != request.coding_task_id
        ):
            raise LearningProductionSourceError("memory setup identity drifted")
        missing = setup_plan.required_agent_capabilities - self._agent_runtime.agent.capabilities
        if missing:
            raise LearningProductionSourceError("CodingAgent lacks a required memory capability")

    def _position_closed(self, source: ProductionLearningPositionSource) -> None:
        if self._active_source is not source:
            raise LearningProductionSourceError("position close source drifted")
        self._active_source = None


class ProductionLearningPositionSource:
    """One fresh provider session implementing all cancellable position operations."""

    def __init__(
        self,
        *,
        owner: ProductionLearningPositionSourceFactory,
        request: LearningPositionOpenRequest,
        run_plan: LearningRunPlan,
        scenario: RepositoryScenario,
        materialized: MaterializedCodingTask,
        agent_runtime: FormalAgentRuntime,
        session: CodingTaskSession,
        provider_session_generation: int,
        task_environment: object,
        execution_environment: ExecutionEnvironment,
        evaluator_catalog: FormalEvaluatorCatalog,
        workspace: WorkspaceManager,
        state_store: RunMemoryStateStore,
        state_scopes: tuple[MemoryStateScope, ...],
        setup_manager: MemorySetupManager,
        setup: AppliedMemorySetupRecord,
        setup_context: FilesystemContributionContext,
        policies: ResolvedPolicies,
        learning_policies: ResolvedLearningPolicies,
        pause_signal: object,
        work_root: Path,
        lifecycle_observer: Callable[[int, LearningLifecycleObservation], None] | None,
        monotonic_clock: Callable[[], float],
    ) -> None:
        self._owner = owner
        self._request = request
        self._run_plan = run_plan
        self._scenario = scenario
        self._materialized = materialized
        self._agent_runtime = agent_runtime
        self._session = session
        self._task_environment = task_environment
        self._execution_environment = execution_environment
        self._evaluator_catalog = evaluator_catalog
        self._workspace = workspace
        self._state_store = state_store
        self._state_scopes = state_scopes
        self._setup_manager = setup_manager
        self._setup = setup
        self._setup_context = setup_context
        self._policies = policies
        self._learning_policies = learning_policies
        self._pause_signal = pause_signal
        self._work_root = work_root
        self._lifecycle_observer = lifecycle_observer
        self._clock = monotonic_clock
        self._generation = provider_session_generation
        self._task_entry_hash: str | None = None
        self._delta_base_hash: str | None = None
        self._candidate_snapshots: dict[str, Path] = {}
        self._last_phase_evidence: AgentPhaseEvidence | None = None
        self._test_first_host_witness = None
        self._active_diagnostic_operation: (
            DockerLearningDiagnosticOperation[CandidateDiagnosticEvidence] | None
        ) = None
        self._active_capture_operation: (
            DockerLearningCaptureOperation[LearningCaptureEvidence] | None
        ) = None
        self._capture: LearningCaptureEvidence | None = None
        self._closed = False
        self._close_cancel = threading.Event()
        self._close_done = threading.Event()
        self._lifecycle_sequence = 0
        self._last_lifecycle_monotonic: float | None = None

    def _observe_lifecycle(
        self,
        stage: LearningLifecycleStage,
        status: LearningLifecycleStatus,
        *,
        reason: LearningPartialSubreason | None = None,
    ) -> None:
        observed = self._clock()
        if self._last_lifecycle_monotonic is not None:
            observed = max(observed, self._last_lifecycle_monotonic)
        self._last_lifecycle_monotonic = observed
        self._lifecycle_sequence += 1
        observation = LearningLifecycleObservation(
            sequence_number=self._lifecycle_sequence,
            observed_monotonic=observed,
            stage=stage,
            status=status,
            reason=reason,
        )
        if self._lifecycle_observer is None:
            return
        try:
            self._lifecycle_observer(self._request.task_position, observation)
        except BaseException:
            # Observability must never bypass downstream credential-aware close.
            pass

    @property
    def session_id(self) -> str:
        return self._session.agent_session_id

    @property
    def provider_session_generation(self) -> int:
        return self._generation

    def prepare_task_entry(self) -> None:
        destination = self._snapshot_root / "task-entry"
        snapshot = self._workspace.freeze_evaluation_snapshot(
            destination=destination,
        )
        tree_hash = self._candidate_tree_sha256(snapshot)
        self._task_entry_hash = tree_hash
        self._delta_base_hash = tree_hash

    @property
    def _snapshot_root(self) -> Path:
        return (
            self._work_root
            / "private-candidate-snapshots"
            / f"position-{self._request.task_position}"
        )

    def _candidate_tree_sha256(self, snapshot: Path) -> str:
        scope = getattr(self._owner, "_public_repository_link_scope", None)
        return candidate_tree_sha256(snapshot, **({"public_repository_link_scope": scope} if scope is not None else {}))

    def start_diagnostic_operation(
        self,
        request: LearningDiagnosticAttemptRequest,
    ) -> DockerLearningDiagnosticOperation[CandidateDiagnosticEvidence]:
        if self._closed:
            raise LearningProductionSourceError("position source is closed")
        if type(request) is not LearningDiagnosticAttemptRequest:
            raise TypeError("request must be a LearningDiagnosticAttemptRequest")
        if (
            request.task_position != self._request.task_position
            or request.phase_policy != self._learning_policies.learning_policy.diagnostic
        ):
            raise LearningProductionSourceError("diagnostic request drifted")
        operation = DockerLearningDiagnosticOperation(
            task_environment=self._task_environment,
            phase_request=ExternallySupervisedOpenAgentPhaseRequest(
                attempt_id=request.attempt_id,
                attempt_policy=self._policies.attempt_policy,
                phase_deadline_policy=self._policies.phase_deadline_policy,
                learning_phase=LearningWorkPhase.DIAGNOSTIC,
                pause_signal=self._pause_signal,
                probe_effort=(request.phase_policy.effort if getattr(self._owner, "_probe_mode", False) else None),
            ),
            run_candidate=lambda lease: self._run_agent_diagnostic(request, lease),
            finish_candidate=lambda result, evidence: self._finish_candidate(
                request,
                result,
                evidence,
            ),
        )
        self._active_diagnostic_operation = operation
        return operation

    def create_test_first_host_witness(self, frozen_spec):
        """Grant one probe-only host endpoint observer; never expose its root to an agent."""
        from agent_memory_lab.execution.test_first_host_witness import TestFirstHostWitness
        if (not getattr(self._owner, "_probe_mode", False) or self._closed
                or self._active_diagnostic_operation is not None or self._last_phase_evidence is not None
                or self._test_first_host_witness is not None):
            raise LearningProductionSourceError("test-first host witness must precede the first probe diagnostic")
        witness = TestFirstHostWitness(workspace=self._workspace, clock=self._clock, frozen_spec=frozen_spec)
        self._test_first_host_witness = witness
        return witness

    def _run_agent_diagnostic(
        self,
        request: LearningDiagnosticAttemptRequest,
        lease: object,
    ) -> AgentPhaseResult:
        input_text = (
            self._materialized.coding_task.specification
            if request.input_feedback is None
            else request.input_feedback.rendered_text
        )
        if self._test_first_host_witness is not None:
            self._test_first_host_witness.bind_phase(request.attempt_id, lease.deadline_monotonic)
        return self._session.run_agent_phase(
            AgentPhaseRequest(
                attempt_id=request.attempt_id,
                input_text=input_text,
                attempt_policy=self._policies.attempt_policy,
            ),
            lease,  # type: ignore[arg-type]
        )

    def _finish_candidate(
        self,
        request: LearningDiagnosticAttemptRequest,
        result: AgentPhaseResult,
        evidence: AgentPhaseEvidence,
    ) -> CandidateDiagnosticEvidence:
        try:
            if (
                type(result) is not AgentPhaseResult
                or result.agent_session_id != self.session_id
                or result.attempt_id != request.attempt_id
                or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED
            ):
                raise LearningProductionSourceError(
                    "diagnostic Agent result did not complete with exact identity"
                )
            _require_completed_agent_phase(evidence, request.attempt_id)
            candidate_evidence_id = (
                f"candidate:{self._request.run_id}:task-{request.task_position}:"
                f"attempt-{request.attempt_number}"
            )
        except (RuntimeError, TypeError, ValueError):
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_PROJECTION
            ) from None

        try:
            snapshot = self._workspace.freeze_evaluation_snapshot(
                destination=(self._snapshot_root / f"attempt-{request.attempt_number}"),
            )
        except GuardAssetDivergence as error:
            reasons_by_origin = {
                GuardAssetDivergenceOrigin.PRISTINE_BUNDLE: (
                    DiagnosticCandidateSnapshotFailureReason.PRISTINE_BUNDLE_DIVERGED
                ),
                GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE: (
                    DiagnosticCandidateSnapshotFailureReason.PROTECTED_VISIBLE_SURFACE_DIVERGED
                ),
                GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE: (
                    DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED
                ),
            }
            reason = reasons_by_origin[error.evidence.origin]
            diagnostic = (getattr(error.evidence, "candidate_surface_diagnostic", None)
                if type(error.evidence) is GuardAssetDivergenceEvidence
                and reason is DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED
                else None)
            if candidate_surface_diagnostic_projection(diagnostic) is None:
                diagnostic = None
            details = ({"candidate_surface_diagnostic": diagnostic} if diagnostic is not None else {})
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
                candidate_snapshot_failure_reason=reason,
                **details,
            ) from None
        except WorkspaceProtocolDivergence:
            reason = DiagnosticCandidateSnapshotFailureReason.WORKSPACE_PROTOCOL_DIVERGED
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
                candidate_snapshot_failure_reason=reason,
            ) from None
        except WorkspaceMutationError:
            reason = DiagnosticCandidateSnapshotFailureReason.WORKSPACE_MUTATION_REFUSED
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
                candidate_snapshot_failure_reason=reason,
            ) from None
        except OSError:
            reason = DiagnosticCandidateSnapshotFailureReason.FILESYSTEM_OPERATION_FAILED
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
                candidate_snapshot_failure_reason=reason,
            ) from None
        except (RuntimeError, TypeError, ValueError):
            reason = DiagnosticCandidateSnapshotFailureReason.SNAPSHOT_CONTRACT_FAILED
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
                candidate_snapshot_failure_reason=reason,
            ) from None

        try:
            tree_hash = self._candidate_tree_sha256(snapshot)
        except (OSError, RuntimeError, TypeError, ValueError):
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_TREE_HASH
            ) from None

        try:
            delta_base = self._delta_base_hash
            if delta_base is None:
                raise LearningProductionSourceError("candidate delta base is unavailable")
            candidate = CandidateDiagnosticEvidence(
                attempt_id=request.attempt_id,
                task_position=request.task_position,
                attempt_number=request.attempt_number,
                agent_session_id=self.session_id,
                provider_session_generation=self.provider_session_generation,
                memory_state_at_session_start_sha256=(self._request.prior_memory_state_sha256),
                candidate_evidence_id=candidate_evidence_id,
                delta_base_tree_sha256=delta_base,
                evaluator_snapshot_tree_sha256=tree_hash,
                candidate_snapshot_frozen=True,
                agent_write_grant_revoked=True,
                semantic_commitment=(
                    self._run_plan.position(request.task_position).evaluation_semantic_commitment
                ),
                timing=_agent_timing(
                    f"diagnostic-adapter:{request.attempt_id}",
                    evidence,
                ),
                reasoning_effort=request.phase_policy.effort,
                absolute_timeout_seconds=request.phase_policy.absolute_timeout_seconds,
                no_progress_timeout_seconds=(request.phase_policy.no_progress_timeout_seconds),
                memory_use_observed=False,
            )
            self._delta_base_hash = tree_hash
            self._candidate_snapshots[candidate_evidence_id] = snapshot
            self._last_phase_evidence = evidence
            return candidate
        except (RuntimeError, TypeError, ValueError):
            raise DiagnosticCandidateEvidenceFailure(
                DiagnosticExecutionFailureKind.CANDIDATE_PROJECTION
            ) from None

    def start_evaluation_operation(
        self,
        candidate: CandidateDiagnosticEvidence,
    ) -> DockerLearningEvaluationOperation[DiagnosticEvaluationEvidence]:
        snapshot = self._candidate_snapshots.get(candidate.candidate_evidence_id)
        if snapshot is None:
            raise LearningProductionSourceError("evaluation candidate snapshot is unavailable")
        request = self._evaluation_request(candidate, snapshot)
        return DockerLearningEvaluationOperation(
            execution_environment=self._execution_environment,
            request=request,
            finish_evaluation=lambda execution: self._finish_evaluation(
                candidate,
                request,
                execution,
            ),
        )

    def _evaluation_request(
        self,
        candidate: CandidateDiagnosticEvidence,
        snapshot: Path,
    ) -> EvaluationPhaseRequest:
        repository_source = self._materialized.coding_task.repository_source
        if repository_source is None:
            raise LearningProductionSourceError("production learning requires a repository source")
        matching_routes = tuple(
            route
            for route in self._evaluator_catalog.routes
            if route.scenario_id == self._scenario.scenario_id
            and repository_source.revision in route.repository_revisions
        )
        if len(matching_routes) != 1:
            raise LearningProductionSourceError(
                "evaluator catalog route is not exact for the CodingTask"
            )
        route = matching_routes[0]
        request = EvaluationPhaseRequest(
            snapshot_id=candidate.candidate_evidence_id,
            phase=EvaluationPhase.ATTEMPT,
            task_position=candidate.task_position,
            attempt_number=candidate.attempt_number,
            candidate_snapshot=snapshot,
            scenario_bundle_root=self._scenario.bundle_root,
            authoritative_guards=self._scenario.guards_for_task(candidate.task_position),
            invocation_plan=(
                self._scenario.learning_evaluation_invocation_plan_for_task(candidate.task_position)
            ),
            policy_resolution_id=(f"{self._request.run_id}:learning-policy-resolution"),
            policies=self._policies,
            candidate_python_path=self._scenario.candidate_python_path,
            repository_source=repository_source,
            evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(
                evaluator_id=self._evaluator_catalog.evaluator_id,
                evaluator_runtime_sha256=(route.image.image_content_id.removeprefix("sha256:")),
                evaluator_configuration_sha256=(self._evaluator_catalog.configuration_sha256),
            ),
            cancellation_signal=self._pause_signal,
        )
        expected = self._run_plan.position(candidate.task_position).evaluation_semantic_commitment
        if compile_evaluation_semantic_commitment(request) != expected:
            raise LearningProductionSourceError(
                "live evaluation semantics drifted from the manifest"
            )
        return request

    def _finish_evaluation(
        self,
        candidate: CandidateDiagnosticEvidence,
        request: EvaluationPhaseRequest,
        execution: object,
    ) -> DiagnosticEvaluationEvidence:
        from agent_memory_lab.models.lifecycle_execution import EvaluationPhaseExecution

        if type(execution) is not EvaluationPhaseExecution:
            raise LearningProductionSourceError(
                "evaluation returned an invalid lifecycle execution"
            )
        phase = execution.phase_evidence
        if phase.termination_reason not in (
            LifecycleTerminationReason.COMPLETED,
            LifecycleTerminationReason.ERROR,
        ):
            raise LearningProductionSourceError(
                "evaluation phase has no terminal lifecycle evidence"
            )
        semantic = compile_evaluation_semantic_commitment(request)
        private_result = replace(
            execution.result,
            semantic_commitment=semantic,
        )
        timing = MeasuredTiming(
            evidence_id=phase.evidence_id,
            clock_domain_id=LEARNING_PRODUCTION_CLOCK_DOMAIN_ID,
            started_monotonic=phase.started_monotonic,
            ended_monotonic=phase.ended_monotonic,
            duration_seconds=phase.actual_duration_seconds,
        )
        return LearningEvaluatorProjectionAdapter(
            clock_domain_id=LEARNING_PRODUCTION_CLOCK_DOMAIN_ID,
            monotonic_clock=self._clock,
            include_scalar_diagnostics=getattr(self._owner, "_probe_mode", False),
        ).project(
            candidate=candidate,
            request=request,
            result=private_result,
            learning_policies=self._learning_policies,
            expected_semantic_commitment=semantic,
            evaluation_timing=timing,
            feedback_projection_evidence_id=(f"feedback-projection:{candidate.attempt_id}"),
        )

    def start_capture_operation(
        self,
        request: LearningCaptureRequest,
    ) -> DockerLearningCaptureOperation[LearningCaptureEvidence]:
        from agent_memory_lab.experiment_orchestrator.memory_probe_capture import ProbeSuccessCaptureRequest

        if type(request) is ProbeSuccessCaptureRequest:
            if not getattr(self._owner, "_probe_mode", False):
                raise ValueError("success capture is restricted to memory-probe-v1")
        elif type(request) is not LearningCaptureRequest:
            raise TypeError("request must be an exact capture request")
        if request.task_position != self._request.task_position:
            raise LearningProductionSourceError("capture position drifted")
        memory_before = self._memory_sha256()
        operation = DockerLearningCaptureOperation(
            task_environment=self._task_environment,
            phase_request=ExternallySupervisedOpenAgentPhaseRequest(
                attempt_id=request.capture_id,
                attempt_policy=self._policies.attempt_policy,
                phase_deadline_policy=self._policies.phase_deadline_policy,
                learning_phase=LearningWorkPhase.CAPTURE,
                pause_signal=self._pause_signal,
                probe_effort=(request.phase_policy.effort if getattr(self._owner, "_probe_mode", False) else None),
            ),
            run_capture=lambda lease: self._session.run_agent_phase(
                AgentPhaseRequest(
                    attempt_id=request.capture_id,
                    input_text=request.input_text,
                    attempt_policy=self._policies.attempt_policy,
                ),
                lease,  # type: ignore[arg-type]
            ),
            finish_capture=lambda result, evidence: self._finish_capture(
                request,
                memory_before,
                result,
                evidence,
            ),
        )
        # A capture is a new Agent phase.  Its close evidence must replace, not
        # silently fall back to, the preceding diagnostic phase seal.
        self._last_phase_evidence = None
        self._active_capture_operation = operation
        return operation

    def _finish_capture(
        self,
        request: LearningCaptureRequest,
        memory_before: str,
        result: AgentPhaseResult,
        evidence: AgentPhaseEvidence,
    ) -> LearningCaptureEvidence:
        if (
            type(result) is not AgentPhaseResult
            or result.agent_session_id != self.session_id
            or result.attempt_id != request.capture_id
            or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED
        ):
            raise LearningProductionSourceError(
                "capture Agent result did not complete with exact identity"
            )
        _require_completed_agent_phase(evidence, request.capture_id)
        after_snapshot = self._workspace.freeze_evaluation_snapshot(
            destination=self._snapshot_root / "capture-after",
        )
        candidate_after = self._candidate_tree_sha256(after_snapshot)
        expected_candidate = request.read_only_workspace_lease.candidate_tree_sha256
        if candidate_after != expected_candidate:
            raise LearningProductionSourceError("capture changed the candidate tree")
        workspace_evidence = getattr(
            self._task_environment,
            "last_learning_capture_workspace_evidence",
        )
        from agent_memory_lab.models.learning_production import (
            LearningCaptureWorkspaceLeaseEvidence,
        )

        if type(workspace_evidence) is not LearningCaptureWorkspaceLeaseEvidence or not (
            workspace_evidence.diagnostic_container_paused
            and workspace_evidence.candidate_bind_read_only
            and workspace_evidence.home_state_shared_tmpfs
            and workspace_evidence.credential_state_shared_tmpfs
            and workspace_evidence.memory_bindings_preserved
            and workspace_evidence.gateway_network_preserved
            and workspace_evidence.capture_container_removed
        ):
            raise LearningProductionSourceError("capture workspace isolation is unproven")
        memory_after = self._memory_sha256()
        capture = LearningCaptureEvidence(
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
            candidate_tree_before_sha256=expected_candidate,
            candidate_tree_after_sha256=candidate_after,
            memory_before_sha256=memory_before,
            memory_after_sha256=memory_after,
            timing=_agent_timing(
                f"capture:{request.capture_id}",
                evidence,
            ),
            reasoning_effort=request.phase_policy.effort,
            absolute_timeout_seconds=request.phase_policy.absolute_timeout_seconds,
            grant_revoked=evidence.grant_state is AttemptGrantState.REVOKED,
            process_reaped=evidence.environment_quiescent,
            streams_drained=evidence.streams_drained,
        )
        self._capture = capture
        self._last_phase_evidence = evidence
        return capture

    def start_close_operation(
        self,
        diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None = None,
    ) -> ProductionLearningSessionCloseOperation[LearningPositionCloseEvidence]:
        if (
            diagnostic_stop_lifecycle is not None
            and type(diagnostic_stop_lifecycle) is not DiagnosticStopLifecycleEvidence
        ):
            raise TypeError("diagnostic_stop_lifecycle must be exact typed evidence or None")
        return ProductionLearningSessionCloseOperation(
            close_session=lambda: self._close_position(
                diagnostic_stop_lifecycle,
            ),
            cancel_session=self._cancel_close,
            stop_session=self._stop_close,
            session_quiescent=self._session_quiescent,
        )

    def _cancel_close(self) -> bool:
        self._close_cancel.set()
        return True

    def _stop_close(self, timeout_seconds: float) -> bool:
        self._close_cancel.set()
        return self._close_done.wait(timeout_seconds)

    def _session_quiescent(self) -> bool:
        return self._close_done.is_set() and self._closed

    def _close_position(
        self,
        diagnostic_stop_lifecycle: DiagnosticStopLifecycleEvidence | None,
    ) -> LearningPositionCloseEvidence:
        if self._closed:
            raise LearningProductionSourceError("position source cannot close twice")
        self._observe_lifecycle(
            LearningLifecycleStage.POSITION_CLOSE,
            LearningLifecycleStatus.STARTED,
        )
        position_trace_terminal = False
        aggregate_started = self._clock()
        reused = diagnostic_stop_lifecycle is not None
        agent_close_failure_category = None
        agent_close_failed_operation = None
        agent_close_failure_reason = None
        agent_close_evidence_rejection_reason = None
        if reused:
            assert diagnostic_stop_lifecycle is not None
            agent_close: MeasuredTiming | ReusedTiming = ReusedTiming(
                evidence_id=(
                    f"agent-close-reused:{self._request.run_id}:"
                    f"task-{self._request.task_position}"
                ),
                source_evidence_id=diagnostic_stop_lifecycle.evidence_id,
            )
            agent_facts = _diagnostic_lifecycle_facts(diagnostic_stop_lifecycle)
            stop_close_failure = diagnostic_stop_lifecycle.steps[0].agent_close_failure
            if stop_close_failure is not None:
                agent_close_failure_category = LearningAgentPhaseCloseFailureCategory(
                    stop_close_failure.category.value
                )
                agent_close_failed_operation = LearningAgentPhaseCloseOperation(
                    stop_close_failure.failed_operation.value
                )
                agent_close_failure_reason = stop_close_failure.failure_reason
            self._observe_lifecycle(
                LearningLifecycleStage.AGENT_PHASE_CLOSE,
                LearningLifecycleStatus.REUSED,
            )
            aggregate_started = self._clock()
        else:
            active_operation = self._active_capture_operation or self._active_diagnostic_operation
            evidence = (
                getattr(active_operation, "phase_evidence", None)
                if active_operation is not None
                else self._last_phase_evidence
            )
            partial_record = getattr(
                active_operation,
                "agent_phase_close_partial_record",
                None,
            )
            if evidence is None:
                if (
                    type(partial_record) is AgentPhaseClosePartialRecord
                    and partial_record.task_position == self._request.task_position
                ):
                    agent_facts = _partial_agent_close_facts(partial_record)
                    aggregate_started = partial_record.partial_evidence.close_started_monotonic
                    agent_close = _timing(
                        f"agent-close:{self._request.run_id}:"
                        f"task-{self._request.task_position}",
                        partial_record.partial_evidence.close_started_monotonic,
                        partial_record.partial_evidence.close_ended_monotonic,
                    )
                    try:
                        agent_close_failure_category = LearningAgentPhaseCloseFailureCategory(
                            partial_record.failure_kind.value
                        )
                        agent_close_failed_operation = LearningAgentPhaseCloseOperation(
                            partial_record.partial_evidence.failed_operation
                        )
                        agent_close_failure_reason = partial_record.partial_evidence.failure_reason
                    except (TypeError, ValueError):
                        agent_close_failure_category = (
                            LearningAgentPhaseCloseFailureCategory.EVIDENCE_INVALID
                        )
                    agent_close_status = LearningLifecycleStatus.FAILED
                else:
                    agent_facts = (False, False, False, False, False)
                    agent_close = NotRunTiming(
                        evidence_id=(
                            f"agent-close-not-run:{self._request.run_id}:"
                            f"task-{self._request.task_position}"
                        ),
                        reason_code=NotRunReasonCode.INFRASTRUCTURE_FAILURE,
                    )
                    agent_close_failure_category = (
                        LearningAgentPhaseCloseFailureCategory.EVIDENCE_UNAVAILABLE
                    )
                    agent_close_status = LearningLifecycleStatus.NOT_RUN
                self._observe_lifecycle(
                    LearningLifecycleStage.AGENT_PHASE_CLOSE,
                    agent_close_status,
                )
            else:
                try:
                    _require_closed_agent_phase(evidence, evidence.attempt_id)
                except BaseException:
                    agent_close_ended = self._clock()
                    agent_close = _timing(
                        f"agent-close:{self._request.run_id}:"
                        f"task-{self._request.task_position}",
                        aggregate_started,
                        agent_close_ended,
                    )
                    identity_proven = type(evidence) is AgentPhaseEvidence
                    agent_facts = (
                        False,
                        identity_proven and evidence.grant_state is AttemptGrantState.REVOKED,
                        identity_proven and evidence.environment_quiescent,
                        identity_proven and evidence.environment_quiescent,
                        identity_proven and evidence.streams_drained,
                    )
                    if (
                        type(partial_record) is AgentPhaseClosePartialRecord
                        and partial_record.task_position == self._request.task_position
                        and partial_record.attempt_id == evidence.attempt_id
                    ):
                        try:
                            agent_close_failure_category = LearningAgentPhaseCloseFailureCategory(
                                partial_record.failure_kind.value
                            )
                            agent_close_failed_operation = LearningAgentPhaseCloseOperation(
                                partial_record.partial_evidence.failed_operation
                            )
                            agent_close_failure_reason = (
                                partial_record.partial_evidence.failure_reason
                            )
                        except (TypeError, ValueError):
                            agent_close_failure_category = (
                                LearningAgentPhaseCloseFailureCategory.EVIDENCE_INVALID
                            )
                            agent_close_failed_operation = None
                            agent_close_failure_reason = None
                    else:
                        agent_close_failure_category = (
                            LearningAgentPhaseCloseFailureCategory.EVIDENCE_INVALID
                        )
                        agent_close_evidence_rejection_reason = (
                            _closed_agent_phase_rejection_reason(
                                evidence,
                                evidence.attempt_id,
                            )
                        )
                    if (
                        agent_close_failure_category
                        is LearningAgentPhaseCloseFailureCategory.EVIDENCE_INVALID
                        and agent_close_evidence_rejection_reason is None
                    ):
                        agent_close_evidence_rejection_reason = (
                            _closed_agent_phase_rejection_reason(
                                evidence,
                                evidence.attempt_id,
                            )
                        )
                    self._observe_lifecycle(
                        LearningLifecycleStage.AGENT_PHASE_CLOSE,
                        LearningLifecycleStatus.FAILED,
                    )
                else:
                    agent_close_ended = self._clock()
                    agent_close = _timing(
                        f"agent-close:{self._request.run_id}:"
                        f"task-{self._request.task_position}",
                        aggregate_started,
                        agent_close_ended,
                    )
                    agent_facts = (
                        True,
                        evidence.grant_state is AttemptGrantState.REVOKED,
                        evidence.environment_quiescent,
                        evidence.environment_quiescent,
                        evidence.streams_drained,
                    )
                    self._observe_lifecycle(
                        LearningLifecycleStage.AGENT_PHASE_CLOSE,
                        (
                            LearningLifecycleStatus.SUCCEEDED
                            if all(agent_facts)
                            else LearningLifecycleStatus.FAILED
                        ),
                    )

        try:
            finalization_started = (
                agent_close.ended_monotonic
                if type(agent_close) is MeasuredTiming
                else aggregate_started
            )
            finalization_completed = False
            finalization_failure_reason = LearningFinalizationFailureReason.NONE
            self._observe_lifecycle(
                LearningLifecycleStage.FINALIZATION,
                LearningLifecycleStatus.STARTED,
            )
            try:
                if self._close_cancel.is_set():
                    finalization_failure_reason = LearningFinalizationFailureReason.CANCELLED
                    raise LearningProductionSourceError("position finalization was cancelled")
                finalization_stage = (
                    LearningFinalizationFailureReason.ENVIRONMENT_PHASE_ENTER_FAILED
                )
                with self._task_environment.finalization_phase(
                    OpenFinalizationPhaseRequest(
                        coding_task_id=self._request.coding_task_id,
                        task_position=self._request.task_position,
                        policy_resolution_id=(f"{self._request.run_id}:learning-policy-resolution"),
                        policies=self._policies,
                    )
                ) as lease:
                    finalization_stage = LearningFinalizationFailureReason.SESSION_FINALIZE_FAILED
                    summary = self._session.finalize(
                        FinalizeCodingTaskSessionRequest(self._request.coding_task_id),
                        lease,
                    )
                    finalization_stage = LearningFinalizationFailureReason.SESSION_IDENTITY_INVALID
                    if (
                        summary.agent_session_id != self.session_id
                        or summary.coding_task_id != self._request.coding_task_id
                        or not summary.finalized
                    ):
                        raise LearningProductionSourceError("session finalization identity drifted")
                    finalization_stage = LearningFinalizationFailureReason.LEASE_QUIESCE_FAILED
                    lease.quiesce()
                    finalization_stage = (
                        LearningFinalizationFailureReason.ENVIRONMENT_PHASE_EXIT_FAILED
                    )
                finalization_completed = True
                finalization_failure_reason = LearningFinalizationFailureReason.NONE
            except Exception:
                # Finalization failure is itself typed by the false completion
                # fact below.  It must never bypass memory, credential, or
                # environment cleanup.
                if finalization_failure_reason is LearningFinalizationFailureReason.NONE:
                    finalization_failure_reason = finalization_stage
            finalization_ended = self._clock()
            self._observe_lifecycle(
                LearningLifecycleStage.FINALIZATION,
                (
                    LearningLifecycleStatus.SUCCEEDED
                    if finalization_completed
                    else LearningLifecycleStatus.FAILED
                ),
            )
            finalization = _timing(
                f"finalization:{self._request.run_id}:task-{self._request.task_position}",
                finalization_started,
                finalization_ended,
            )

            cleanup_started = finalization_ended
            self._observe_lifecycle(
                LearningLifecycleStage.MEMORY_CLEANUP,
                LearningLifecycleStatus.STARTED,
            )
            cleanup_deadline = (
                cleanup_started
                + self._policies.phase_deadline_policy.memory_cleanup_timeout_seconds
            )
            cleanup_evidence_id = (
                f"memory-cleanup:{self._request.run_id}:"
                f"task-{self._request.task_position}:evidence"
            )
            cleanup_failure_reasons: list[LearningMemoryCleanupFailureReason] = []
            cleanup_failure_observations: tuple[MemoryCleanupFailureObservation, ...] = ()
            mounts_detached = False
            for _detach_attempt in range(2):
                try:
                    self._task_environment.detach_memory_mount_bindings(
                        deadline_monotonic=cleanup_deadline,
                    )
                except Exception:
                    if self._clock() >= cleanup_deadline:
                        break
                else:
                    mounts_detached = True
                    break
            if not mounts_detached:
                cleanup_failure_reasons.append(
                    LearningMemoryCleanupFailureReason.MOUNT_DETACH_FAILED
                )
            try:
                cleanup = self._setup_manager.reconcile(
                    self._setup,
                    removal_context=self._setup_context,
                    cleanup_phase_evidence_id=cleanup_evidence_id,
                )
                if cleanup.status is not MemoryCleanupStatus.CLEANED:
                    cleanup_failure_reasons.append(
                        _reconciliation_failure_reason(cleanup.attribution)
                    )
                    cleanup_failure_observations = getattr(
                        cleanup,
                        "failure_observations",
                        (),
                    )
            except Exception:
                cleanup_failure_reasons.append(
                    LearningMemoryCleanupFailureReason.RECONCILIATION_UNAVAILABLE
                )
            cleanup_ended = self._clock()
            if cleanup_ended >= cleanup_deadline:
                cleanup_failure_reasons.append(LearningMemoryCleanupFailureReason.DEADLINE_EXCEEDED)
            memory_cleanup = _timing(
                cleanup_evidence_id,
                cleanup_started,
                cleanup_ended,
            )
            terminal_memory: str | None = None
            try:
                terminal_memory = self._memory_sha256()
            except Exception:
                pass
            if self._capture is not None and (terminal_memory != self._capture.memory_after_sha256):
                cleanup_failure_reasons.append(
                    LearningMemoryCleanupFailureReason.CAPTURE_MEMORY_STATE_MISMATCH
                )
            cleanup_failure_reasons = list(dict.fromkeys(cleanup_failure_reasons))
            cleanup_completed = terminal_memory is not None and not cleanup_failure_reasons
            self._observe_lifecycle(
                LearningLifecycleStage.MEMORY_CLEANUP,
                (
                    LearningLifecycleStatus.SUCCEEDED
                    if cleanup_completed
                    else LearningLifecycleStatus.FAILED
                ),
                reason=(
                    None
                    if cleanup_completed
                    else LearningPartialSubreason(cleanup_failure_reasons[0].value)
                ),
            )

            environment_started = cleanup_ended
            self._observe_lifecycle(
                LearningLifecycleStage.ENVIRONMENT_CLOSE,
                LearningLifecycleStatus.STARTED,
            )
            environment_result = None
            try:
                environment_result = self._task_environment.close()
            except Exception:
                # Docker close seals its component result before raising when
                # destruction is unproven.  A second idempotent read recovers
                # that typed result without repeating successful destruction.
                try:
                    environment_result = self._task_environment.close()
                except Exception:
                    # Preserve false close facts and finish the public trace
                    # even when no typed environment result can be recovered.
                    pass
            environment_ended = self._clock()
            close = environment_result.close_evidence if environment_result is not None else None
            environment_closed = bool(close is not None and close.environment_closed)
            credential_state_destroyed = bool(
                close is not None and close.credential_state_destroyed
            )
            close_evidence_integrity = bool(close is not None and close.evidence_integrity)
            self._observe_lifecycle(
                LearningLifecycleStage.ENVIRONMENT_CLOSE,
                (
                    LearningLifecycleStatus.SUCCEEDED
                    if environment_closed
                    else LearningLifecycleStatus.FAILED
                ),
            )
            try:
                components = self._task_environment.last_destruction_component_evidence
                isolation = all(
                    getattr(components, name)
                    for name in (
                        "extra_container_removed",
                        "unresolved_containers_removed",
                        "capture_container_removed",
                        "agent_container_removed",
                        "mediator_container_removed",
                        "hook_dispatch_container_removed",
                        "unresolved_volumes_removed",
                        "socket_volume_removed",
                        "home_state_volume_removed",
                        "credential_state_volume_removed",
                        "credential_source_finalized",
                        "additional_resources_removed",
                        "close_deadline_satisfied",
                    )
                )
            except Exception:
                isolation = False
            try:
                self._workspace.verify_ready_for_next_task()
            except Exception:
                isolation = False
            self._observe_lifecycle(
                LearningLifecycleStage.CREDENTIAL_DESTRUCTION,
                (
                    LearningLifecycleStatus.SUCCEEDED
                    if credential_state_destroyed
                    else LearningLifecycleStatus.FAILED
                ),
            )
            self._observe_lifecycle(
                LearningLifecycleStage.ISOLATION,
                (
                    LearningLifecycleStatus.SUCCEEDED
                    if isolation and close_evidence_integrity
                    else LearningLifecycleStatus.FAILED
                ),
            )
            if terminal_memory is None:
                self._closed = True
                self._owner._position_closed(self)
                raise LearningProductionSourceError(
                    "terminal memory state is unavailable after cleanup"
                )
            environment_close = _timing(
                f"environment-close:{self._request.run_id}:" f"task-{self._request.task_position}",
                environment_started,
                environment_ended,
            )
            aggregate = _timing(
                f"position-close:{self._request.run_id}:" f"task-{self._request.task_position}",
                aggregate_started,
                environment_ended,
            )
            evidence = LearningPositionCloseEvidence(
                task_position=self._request.task_position,
                agent_session_id=self.session_id,
                terminal_memory_state_sha256=terminal_memory,
                agent_phase_close_completed=agent_facts[0],
                agent_write_grant_revoked=agent_facts[1],
                agent_process_stopped=agent_facts[2],
                agent_process_reaped=agent_facts[3],
                agent_streams_drained=agent_facts[4],
                finalization_completed=finalization_completed,
                finalization_failure_reason=finalization_failure_reason,
                memory_cleanup_completed=cleanup_completed,
                memory_cleanup_failure_reasons=tuple(cleanup_failure_reasons),
                memory_cleanup_failure_observations=(cleanup_failure_observations),
                environment_closed=environment_closed,
                credential_state_destroyed=credential_state_destroyed,
                isolation_proven=isolation and close_evidence_integrity,
                diagnostic_stop_lifecycle_reused=reused,
                timing=aggregate,
                agent_phase_close_timing=agent_close,
                finalization_timing=finalization,
                memory_cleanup_timing=memory_cleanup,
                environment_close_timing=environment_close,
                credential_destruction_evidence_id=(
                    f"credential-destruction:{self._request.run_id}:"
                    f"task-{self._request.task_position}"
                ),
                isolation_evidence_id=(
                    f"isolation:{self._request.run_id}:" f"task-{self._request.task_position}"
                ),
                agent_phase_close_failure_category=(agent_close_failure_category),
                agent_phase_close_failed_operation=(agent_close_failed_operation),
                agent_phase_close_failure_reason=agent_close_failure_reason,
                agent_phase_close_evidence_rejection_reason=(agent_close_evidence_rejection_reason),
            )
            self._observe_lifecycle(
                LearningLifecycleStage.POSITION_CLOSE,
                (
                    LearningLifecycleStatus.SUCCEEDED
                    if evidence.agent_phase_close_safe and evidence.remaining_close_safe
                    else LearningLifecycleStatus.FAILED
                ),
            )
            position_trace_terminal = True
            self._closed = True
            self._owner._position_closed(self)
            return evidence
        finally:
            if not position_trace_terminal:
                self._observe_lifecycle(
                    LearningLifecycleStage.POSITION_CLOSE,
                    LearningLifecycleStatus.FAILED,
                )
            self._close_done.set()

    def _memory_sha256(self) -> str:
        return memory_state_view_sha256(self._state_store.build_view(self._state_scopes))


def memory_state_view_sha256(view: MemoryStateView) -> str:
    """Commit a typed state view without exposing state paths or contents."""

    if type(view) is not MemoryStateView:
        raise TypeError("view must be a MemoryStateView")
    encoded = json.dumps(
        {
            "schema_version": "agent-memory-lab.learning-memory-state/v1",
            "scopes": [
                {
                    "scope_id": scope.scope_id,
                    "content_sha256": scope.content_sha256,
                }
                for scope in view.scopes
            ],
        },
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def candidate_tree_sha256(root: Path, *, public_repository_link_scope=None) -> str:
    """Hash a frozen candidate tree without retaining candidate file contents."""

    if not isinstance(root, Path) or root.is_symlink() or not root.is_dir():
        raise ValueError("candidate tree root must be a real directory")
    if public_repository_link_scope is not None:
        from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
        if type(public_repository_link_scope) is not NewFivePublicLinkScope:
            raise TypeError("exact public repository link scope required")
    entries: list[dict[str, object]] = []
    for path in sorted(root.rglob("*"), key=lambda item: os.fsencode(str(item.relative_to(root)))):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] == ".git":
            continue
        metadata = path.lstat()
        mode = stat.S_IMODE(metadata.st_mode)
        if stat.S_ISLNK(metadata.st_mode) and public_repository_link_scope is not None:
            entries.append(public_repository_link_scope.validate_public_link(root, path))
            continue
        if stat.S_ISDIR(metadata.st_mode):
            entries.append({"path": relative.as_posix(), "kind": "directory", "mode": mode})
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise LearningProductionSourceError(
                "candidate snapshot contains a link or special file"
            )
        digest = hashlib.sha256()
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(descriptor)
            if (
                opened.st_dev != metadata.st_dev
                or opened.st_ino != metadata.st_ino
                or opened.st_size != metadata.st_size
            ):
                raise LearningProductionSourceError("candidate file changed while hashing")
            while chunk := os.read(descriptor, 1024 * 1024):
                digest.update(chunk)
            closed = os.fstat(descriptor)
            if (
                closed.st_size != metadata.st_size
                or closed.st_mtime_ns != metadata.st_mtime_ns
                or closed.st_ctime_ns != metadata.st_ctime_ns
            ):
                raise LearningProductionSourceError("candidate file changed while hashing")
        finally:
            os.close(descriptor)
        entries.append(
            {
                "path": relative.as_posix(),
                "kind": "regular-file",
                "mode": mode,
                "content_sha256": digest.hexdigest(),
            }
        )
    encoded = json.dumps(
        entries,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _reconciliation_failure_reason(
    attribution: MemoryCleanupAttribution,
) -> LearningMemoryCleanupFailureReason:
    return {
        MemoryCleanupAttribution.HARNESS: (
            LearningMemoryCleanupFailureReason.RECONCILIATION_HARNESS_FAILED
        ),
        MemoryCleanupAttribution.MECHANISM: (
            LearningMemoryCleanupFailureReason.RECONCILIATION_MECHANISM_FAILED
        ),
        MemoryCleanupAttribution.PROTOCOL_DIVERGENCE: (
            LearningMemoryCleanupFailureReason.RECONCILIATION_PROTOCOL_DIVERGENCE
        ),
    }[attribution]


def _build_memory_mount_bindings(
    context: FilesystemContributionContext,
    hook_handlers: tuple[HarnessHookHandlerBinding, ...],
) -> tuple[HarnessMemoryMountBinding, ...]:
    private_hooks = {
        (
            binding.descriptor.contribution_id,
            binding.descriptor.resolved_hook.handler_path,
        )
        for binding in hook_handlers
    }
    workspace = tuple(
        HarnessMemoryMountBinding(
            host_source=binding.source_path,
            relative_target=binding.workspace_relative_target,
            writable=binding.writable,
            source_file_seal=_seal_source_file(
                binding.source_path,
                expected_sha256=binding.content_sha256,
                expected_mode=binding.source_mode,
            ),
        )
        for binding in context.resolved_workspace_bindings
        if (
            binding.contribution_id,
            binding.workspace_relative_target,
        )
        not in private_hooks
    )
    state = tuple(
        HarnessMemoryMountBinding(
            host_source=binding.source_root,
            relative_target=binding.relative_target,
            writable=binding.writable,
            mount_target=binding.mount_target,
            path_policy=binding.path_policy,
            package_managed_seals=binding.package_managed_seals,
        )
        for binding in context.resolved_mount_bindings
    )
    return workspace + state


def _build_hook_handler_bindings(
    *,
    setup_plan: MemorySetupPlan,
    context: FilesystemContributionContext,
    agent_runtime: FormalAgentRuntime,
) -> tuple[HarnessHookHandlerBinding, ...]:
    renderer = agent_runtime.agent.setup_renderer
    bindings: list[HarnessHookHandlerBinding] = []
    for contribution in setup_plan.contributions:
        if not isinstance(contribution, AgentHookBundle):
            continue
        if renderer is None:
            raise LearningProductionSourceError("hook contribution lacks an Agent setup renderer")
        rendered = renderer.render_hook_bundle(contribution)
        for hook in rendered.resolved_hooks:
            descriptor = AuthoritativeHookDescriptor(
                contribution_id=contribution.contribution_id,
                provider_id=agent_runtime.provider_id,
                resolved_hook=hook,
            )
            matching = tuple(
                item
                for item in context.resolved_workspace_bindings
                if item.contribution_id == contribution.contribution_id
                and item.workspace_relative_target == hook.handler_path
            )
            if len(matching) != 1:
                raise LearningProductionSourceError(
                    "hook handler did not resolve to one staged source"
                )
            staged = matching[0]
            bindings.append(
                HarnessHookHandlerBinding(
                    descriptor=descriptor,
                    host_source=staged.source_path,
                    source_file_seal=_seal_source_file(
                        staged.source_path,
                        expected_sha256=hook.handler_content_sha256,
                        expected_mode=0o555,
                    ),
                )
            )
    return tuple(sorted(bindings, key=lambda value: value.descriptor.identity))


def _seal_source_file(
    path: Path,
    *,
    expected_sha256: str,
    expected_mode: int,
) -> HarnessSourceFileSeal:
    lexical = Path(os.path.abspath(path))
    metadata = lexical.lstat()
    if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != expected_mode:
        raise LearningProductionSourceError("staged source identity changed")
    descriptor = os.open(lexical, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(descriptor)
        if opened.st_dev != metadata.st_dev or opened.st_ino != metadata.st_ino:
            raise LearningProductionSourceError("staged source changed while sealing")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
    finally:
        os.close(descriptor)
    observed = digest.hexdigest()
    if not hmac.compare_digest(observed, expected_sha256):
        raise LearningProductionSourceError("staged source content changed")
    return HarnessSourceFileSeal(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        mode=expected_mode,
        content_sha256=observed,
    )


def _require_closed_agent_phase(evidence: AgentPhaseEvidence, attempt_id: str) -> None:
    if _closed_agent_phase_rejection_reason(evidence, attempt_id) is not None:
        raise LearningProductionSourceError("Agent phase close is unproven")


def _require_completed_agent_phase(evidence: AgentPhaseEvidence, attempt_id: str) -> None:
    if _completed_agent_phase_rejection_reason(evidence, attempt_id) is not None:
        raise LearningProductionSourceError("Agent phase did not complete normally")


def _closed_agent_phase_rejection_reason(
    evidence: AgentPhaseEvidence,
    attempt_id: str,
) -> AgentPhaseCloseEvidenceRejectionReason | None:
    """Classify close rejection without retaining provider or candidate payloads."""

    if type(evidence) is not AgentPhaseEvidence:
        return AgentPhaseCloseEvidenceRejectionReason.EVIDENCE_TYPE_INVALID
    if evidence.attempt_id != attempt_id:
        return AgentPhaseCloseEvidenceRejectionReason.ATTEMPT_ID_MISMATCH
    if (
        evidence.grant_state is not AttemptGrantState.REVOKED
        or not evidence.environment_quiescent
        or not evidence.streams_drained
        or evidence.active_request_count_at_seal != 0
        or evidence.gateway_active_request_count_at_seal != 0
    ):
        return AgentPhaseCloseEvidenceRejectionReason.TERMINAL_STATE_INVALID
    return None


def _completed_agent_phase_rejection_reason(
    evidence: AgentPhaseEvidence,
    attempt_id: str,
) -> AgentPhaseCompletionRejectionReason | None:
    """Classify candidate rejection separately from safe close completion."""

    close_rejection = _closed_agent_phase_rejection_reason(evidence, attempt_id)
    if close_rejection is not None:
        return AgentPhaseCompletionRejectionReason(close_rejection.value)
    if evidence.exit_reason is AgentPhaseExitReason.DEADLINE:
        return AgentPhaseCompletionRejectionReason.EXIT_REASON_DEADLINE
    if evidence.exit_reason is AgentPhaseExitReason.EXCEPTION:
        return AgentPhaseCompletionRejectionReason.EXIT_REASON_EXCEPTION
    if evidence.exit_reason is not AgentPhaseExitReason.NORMAL:
        return AgentPhaseCompletionRejectionReason.TERMINAL_STATE_INVALID
    return None


def _agent_timing(
    evidence_id: str,
    evidence: AgentPhaseEvidence,
) -> MeasuredTiming:
    return MeasuredTiming(
        evidence_id=evidence_id,
        clock_domain_id=LEARNING_PRODUCTION_CLOCK_DOMAIN_ID,
        started_monotonic=evidence.agent_started_monotonic,
        ended_monotonic=evidence.agent_ended_monotonic,
        duration_seconds=(evidence.agent_ended_monotonic - evidence.agent_started_monotonic),
    )


def _timing(evidence_id: str, started: float, ended: float) -> MeasuredTiming:
    return MeasuredTiming(
        evidence_id=evidence_id,
        clock_domain_id=LEARNING_PRODUCTION_CLOCK_DOMAIN_ID,
        started_monotonic=started,
        ended_monotonic=ended,
        duration_seconds=ended - started,
    )


def _diagnostic_lifecycle_facts(
    lifecycle: DiagnosticStopLifecycleEvidence,
) -> tuple[bool, bool, bool, bool, bool]:
    status = {item.step: item.status for item in lifecycle.steps}
    return (
        lifecycle.completed,
        status[DiagnosticControlStep.REVOKE] is DiagnosticControlStepStatus.COMPLETED,
        status[DiagnosticControlStep.STOP] is DiagnosticControlStepStatus.COMPLETED,
        status[DiagnosticControlStep.REAP] is DiagnosticControlStepStatus.COMPLETED,
        status[DiagnosticControlStep.DRAIN] is DiagnosticControlStepStatus.COMPLETED,
    )


def _partial_agent_close_facts(
    record: AgentPhaseClosePartialRecord,
) -> tuple[bool, bool, bool, bool, bool]:
    """Project only exact safe-prefix facts without inventing a terminal seal."""

    if type(record) is not AgentPhaseClosePartialRecord:
        raise ValueError("partial Agent close must be exact typed evidence")
    partial = record.partial_evidence
    process_stopped = "agent_processes_stopped" in partial.operations
    process_reaped = (
        "quiescence_observed" in partial.operations
        and partial.process_quiescence is not None
        and partial.process_quiescence.active_process_count == 0
        and partial.gateway_quiescence is not None
        and partial.gateway_quiescence.total_active_request_count == 0
    )
    streams_drained = (
        "streams_drained" in partial.operations
        and partial.stream_drain is not None
        and partial.stream_drain.all_streams_drained
    )
    return (False, False, process_stopped, process_reaped, streams_drained)


def _best_effort_position_cleanup(
    *,
    setup_manager: MemorySetupManager,
    setup: AppliedMemorySetupRecord,
    context: FilesystemContributionContext,
    task_environment: object | None,
    clock: Callable[[], float],
    cleanup_timeout_seconds: int,
) -> bool:
    """Attempt every open-stage cleanup and return payload-free positive proof."""

    deadline = clock() + cleanup_timeout_seconds
    memory_safe = True
    if task_environment is not None:
        try:
            task_environment.detach_memory_mount_bindings(deadline_monotonic=deadline)
        except BaseException:
            memory_safe = False
    try:
        if setup.setup_status is MemorySetupStatus.COMPLETE:
            cleanup = setup_manager.reconcile(
                setup,
                removal_context=context,
                cleanup_phase_evidence_id=(f"best-effort-cleanup:{setup.coding_task_id}:evidence"),
            )
            expected_status = MemoryCleanupStatus.CLEANED
        else:
            cleanup = setup_manager.rollback(
                setup,
                removal_context=context,
                cleanup_phase_evidence_id=(f"best-effort-rollback:{setup.coding_task_id}:evidence"),
            )
            expected_status = MemoryCleanupStatus.ROLLED_BACK
        memory_safe = memory_safe and cleanup.status is expected_status and clock() < deadline
    except BaseException:
        memory_safe = False
    if task_environment is None:
        return memory_safe

    environment_safe = False
    try:
        result = task_environment.close()
        close = result.close_evidence
        components = task_environment.last_destruction_component_evidence
        environment_safe = (
            close.environment_closed
            and close.credential_state_destroyed
            and close.evidence_integrity
            and all(
                getattr(components, name) is True
                for name in (
                    "extra_container_removed",
                    "unresolved_containers_removed",
                    "capture_container_removed",
                    "agent_container_removed",
                    "mediator_container_removed",
                    "hook_dispatch_container_removed",
                    "unresolved_volumes_removed",
                    "socket_volume_removed",
                    "home_state_volume_removed",
                    "credential_state_volume_removed",
                    "credential_source_finalized",
                    "additional_resources_removed",
                    "close_deadline_satisfied",
                )
            )
        )
    except BaseException:
        environment_safe = False
    return memory_safe and environment_safe


def remove_learning_transient_tree(path: Path) -> None:
    """Remove one exact run-owned transient tree after public evidence is sealed."""

    if not isinstance(path, Path) or path.is_symlink() or not path.name:
        raise ValueError("transient path must be an exact real-directory Path")
    if path.exists():

        def retry_read_only_entry(function, target, error_info) -> None:
            error = error_info[1]
            if not isinstance(error, PermissionError):
                raise error
            target_path = Path(target)
            for candidate in (target_path.parent, target_path):
                mode = os.lstat(candidate).st_mode
                if stat.S_ISLNK(mode):
                    continue
                permissions = stat.S_IMODE(mode) | stat.S_IWUSR
                if stat.S_ISDIR(mode):
                    permissions |= stat.S_IRUSR | stat.S_IXUSR
                os.chmod(candidate, permissions)
            function(target)

        shutil.rmtree(path, onerror=retry_read_only_entry)
