from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent_memory_lab.execution.learning_production_source as learning_source_module
from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import (
    resolve_learning_suite_policies,
)
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticAgentCloseFailureCategory,
    DiagnosticAgentCloseFailureObservation,
    DiagnosticAgentCloseOperation,
    DiagnosticCandidateEvidenceFailure,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticControlStep,
    DiagnosticControlStepEvidence,
    DiagnosticControlStepStatus,
    DiagnosticExecutionFailureKind,
    DiagnosticStopLifecycleEvidence,
)
from agent_memory_lab.execution.learning_lifecycle_trace import (
    LearningLifecycleStage,
    LearningLifecycleStatus,
)
from agent_memory_lab.execution.learning_production_source import (
    ProductionLearningPositionSource,
    ProductionLearningPositionSourceFactory,
    _closed_agent_phase_rejection_reason,
    _completed_agent_phase_rejection_reason,
    _partial_agent_close_facts,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    AgentPhaseCloseEvidenceRejectionReason,
    AgentPhaseCompletionRejectionReason,
    LearningAgentPhaseCloseFailureCategory,
    LearningAgentPhaseCloseOperation,
    LearningDiagnosticAttemptRequest,
    LearningEvaluationRunner,
    LearningFinalizationFailureReason,
    LearningPositionOpenRequest,
    LearningSequenceFinished,
    LearningSequencePartial,
)
from agent_memory_lab.experiment_orchestrator.learning_evidence_encoder import (
    _close_payload,
)
from agent_memory_lab.experiment_orchestrator.learning_production_application import (
    load_frozen_learning_runtime,
)
from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
    build_exact_learning_production_protocol_manifest,
    resolve_learning_production_policies,
)
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerEnvironmentDestructionComponentEvidence,
    DockerExecutionEnvironment,
    RepositoryRevisionEvaluatorBinding,
)
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    ExecutionEnvironment,
)
from agent_memory_lab.model_gateway import AgentPhaseCloseFailureReason
from agent_memory_lab.models.agent import (
    AgentCapability,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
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
    AgentPhaseExitReason,
    OpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.learning_evidence import NotRunReasonCode, NotRunTiming
from agent_memory_lab.models.learning_execution import (
    LearningPartialReason,
    LearningPartialSubreason,
)
from agent_memory_lab.models.learning_plan import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_production import (
    LearningCaptureWorkspaceLeaseEvidence,
)
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort, LearningPhasePolicy
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
)
from agent_memory_lab.models.lifecycle import DeadlinePolicyField
from agent_memory_lab.models.lifecycle_execution import EvaluationPhaseExecution
from agent_memory_lab.models.memory import (
    MemoryCleanupAttribution,
    MemoryCleanupFailureKind,
    MemoryCleanupFailureObservation,
    MemoryCleanupFailurePoint,
    MemoryCleanupStatus,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.repository_scenario.evaluator_catalog import load_evaluator_catalog
from tests.integration.test_diagnostic_run_multi_attempt import (
    FakeCodingTaskEnvironment,
    lifecycle_evidence_for_request,
)
from tests.integration.test_production_runtime_composition import (
    _planned_long_v1_experiment,
)
from tests.unit.test_learning_production_adapters import (
    _agent_phase_close_partial_record,
    _agent_phase_evidence,
    _agent_phase_usage_seal_partial_record,
)
from tests.unit.test_production_docker_runtime import _resolved_policies

ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = ROOT / "benchmarks/coding_agent_memory_continuity"
LEARNING_SUITE = BENCHMARK_ROOT / "suites/learning-v1/suite.yaml"
LONG_SUITE = BENCHMARK_ROOT / "suites/long-v1/suite.yaml"
SCENARIOS = BENCHMARK_ROOT / "repository_scenarios"
CATALOG = BENCHMARK_ROOT / "suites/long-v1/evaluator-catalog.yaml"


def test_usage_seal_partial_projects_process_safety_without_terminal_close_claims() -> None:
    assert _partial_agent_close_facts(_agent_phase_usage_seal_partial_record()) == (
        False,
        False,
        True,
        True,
        True,
    )


@pytest.mark.parametrize(
    ("stage", "expected_kind"),
    (
        ("snapshot", DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT),
        ("tree-hash", DiagnosticExecutionFailureKind.CANDIDATE_TREE_HASH),
        ("projection", DiagnosticExecutionFailureKind.CANDIDATE_PROJECTION),
    ),
)
def test_candidate_sealing_source_projects_exact_payload_free_substage(
    tmp_path: Path,
    monkeypatch,
    stage: str,
    expected_kind: DiagnosticExecutionFailureKind,
) -> None:
    source = object.__new__(ProductionLearningPositionSource)
    source._owner = SimpleNamespace()
    source._request = SimpleNamespace(
        run_id="run-1",
        task_position=1,
        prior_memory_state_sha256=None,
    )
    source._session = SimpleNamespace(agent_session_id="session-1")
    source._generation = 1
    source._work_root = tmp_path
    source._delta_base_hash = None if stage == "projection" else "b" * 64
    source._candidate_snapshots = {}
    source._last_phase_evidence = None
    source._run_plan = SimpleNamespace(
        position=lambda _position: SimpleNamespace(
            evaluation_semantic_commitment=EvaluationSemanticCommitment(
                evaluator_id="evaluator-1",
                evaluator_runtime_sha256="e" * 64,
                evaluator_configuration_sha256="e" * 64,
                invocation_plan_sha256="e" * 64,
                authoritative_guard_assets_sha256="e" * 64,
                evaluation_request_context_sha256="e" * 64,
            )
        )
    )

    def freeze_evaluation_snapshot(*, destination):
        if stage == "snapshot":
            raise RuntimeError("private snapshot detail")
        destination.mkdir(parents=True)
        return destination

    source._workspace = SimpleNamespace(freeze_evaluation_snapshot=freeze_evaluation_snapshot)

    if stage == "tree-hash":
        monkeypatch.setattr(
            learning_source_module,
            "candidate_tree_sha256",
            lambda _snapshot: (_ for _ in ()).throw(RuntimeError("private tree-hash detail")),
        )
    else:
        monkeypatch.setattr(
            learning_source_module,
            "candidate_tree_sha256",
            lambda _snapshot: "a" * 64,
        )

    request = LearningDiagnosticAttemptRequest(
        attempt_id="attempt-1",
        task_position=1,
        attempt_number=1,
        input_feedback=None,
        phase_policy=LearningPhasePolicy(
            effort=LearningPhaseEffort.MEDIUM,
            absolute_timeout_seconds=1800,
            no_progress_timeout_seconds=600,
        ),
    )
    result = AgentPhaseResult(
        agent_session_id="session-1",
        attempt_id="attempt-1",
        termination_reason=AgentPhaseTerminationReason.COMPLETED,
    )

    with pytest.raises(DiagnosticCandidateEvidenceFailure) as raised:
        source._finish_candidate(
            request,
            result,
            _agent_phase_evidence(AgentPhaseExitReason.NORMAL),
        )

    assert raised.value.failure_kind is expected_kind
    assert raised.value.candidate_snapshot_failure_reason is (
        DiagnosticCandidateSnapshotFailureReason.SNAPSHOT_CONTRACT_FAILED
        if stage == "snapshot"
        else None
    )
    assert "private" not in str(raised.value)


@pytest.mark.parametrize(
    ("surface", "expected_reason"),
    (
        (
            "pristine",
            DiagnosticCandidateSnapshotFailureReason.PRISTINE_BUNDLE_DIVERGED,
        ),
        (
            "visible",
            DiagnosticCandidateSnapshotFailureReason.PROTECTED_VISIBLE_SURFACE_DIVERGED,
        ),
        (
            "candidate",
            DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED,
        ),
    ),
)
def test_candidate_snapshot_projects_payload_free_surface_divergence_origin(
    tmp_path: Path,
    monkeypatch,
    surface: str,
    expected_reason: DiagnosticCandidateSnapshotFailureReason,
) -> None:
    source = object.__new__(ProductionLearningPositionSource)
    source._owner = SimpleNamespace()
    source._request = SimpleNamespace(
        run_id="run-1",
        task_position=1,
        prior_memory_state_sha256=None,
    )
    source._session = SimpleNamespace(agent_session_id="session-1")
    source._generation = 1
    source._work_root = tmp_path
    source._delta_base_hash = "b" * 64
    source._candidate_snapshots = {}
    source._last_phase_evidence = None
    source._run_plan = SimpleNamespace(
        position=lambda _position: SimpleNamespace(
            evaluation_semantic_commitment=EvaluationSemanticCommitment(
                evaluator_id="evaluator-1",
                evaluator_runtime_sha256="e" * 64,
                evaluator_configuration_sha256="e" * 64,
                invocation_plan_sha256="e" * 64,
                authoritative_guard_assets_sha256="e" * 64,
                evaluation_request_context_sha256="e" * 64,
            )
        )
    )

    def freeze_evaluation_snapshot(*, destination):
        if surface == "candidate":
            raise GuardAssetDivergence.protected_candidate_surface(
                "private candidate path",
                actor=IncidentActor.UNKNOWN,
            )
        if surface == "visible":
            raise GuardAssetDivergence.protected_visible_surface(
                "private visible path",
                actor=IncidentActor.UNKNOWN,
            )
        raise GuardAssetDivergence("private pristine path")

    source._workspace = SimpleNamespace(freeze_evaluation_snapshot=freeze_evaluation_snapshot)
    monkeypatch.setattr(
        learning_source_module,
        "candidate_tree_sha256",
        lambda _snapshot: "a" * 64,
    )
    request = LearningDiagnosticAttemptRequest(
        attempt_id="attempt-1",
        task_position=1,
        attempt_number=1,
        input_feedback=None,
        phase_policy=LearningPhasePolicy(
            effort=LearningPhaseEffort.MEDIUM,
            absolute_timeout_seconds=1800,
            no_progress_timeout_seconds=600,
        ),
    )
    result = AgentPhaseResult(
        agent_session_id="session-1",
        attempt_id="attempt-1",
        termination_reason=AgentPhaseTerminationReason.COMPLETED,
    )

    with pytest.raises(DiagnosticCandidateEvidenceFailure) as raised:
        source._finish_candidate(
            request,
            result,
            _agent_phase_evidence(AgentPhaseExitReason.NORMAL),
        )

    assert raised.value.failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
    assert raised.value.candidate_snapshot_failure_reason is expected_reason
    assert "private" not in str(raised.value)


@pytest.mark.parametrize(
    ("exit_reason", "expected_completion_rejection"),
    (
        (AgentPhaseExitReason.NORMAL, None),
        (
            AgentPhaseExitReason.DEADLINE,
            AgentPhaseCompletionRejectionReason.EXIT_REASON_DEADLINE,
        ),
        (
            AgentPhaseExitReason.EXCEPTION,
            AgentPhaseCompletionRejectionReason.EXIT_REASON_EXCEPTION,
        ),
    ),
)
def test_agent_phase_completion_and_close_are_classified_independently(
    exit_reason: AgentPhaseExitReason,
    expected_completion_rejection: AgentPhaseCompletionRejectionReason | None,
) -> None:
    if exit_reason is AgentPhaseExitReason.DEADLINE:
        evidence = replace(
            _agent_phase_evidence(AgentPhaseExitReason.NORMAL),
            exit_reason=AgentPhaseExitReason.DEADLINE,
            agent_ended_monotonic=11.0,
            close_started_monotonic=11.0,
            close_deadline_monotonic=13.0,
            close_ended_monotonic=12.0,
        )
    else:
        evidence = _agent_phase_evidence(exit_reason)
    assert _closed_agent_phase_rejection_reason(evidence, "attempt-1") is None
    assert (
        _completed_agent_phase_rejection_reason(evidence, "attempt-1")
        is expected_completion_rejection
    )


def _runtime_binding(agent: str, provider: str) -> LearningRuntimeBinding:
    return LearningRuntimeBinding(
        coding_agent_id=agent,
        provider_id=provider,
        profiles=(
            LearningPhaseRuntimeProfile(
                phase=LearningWorkPhase.DIAGNOSTIC,
                requested_model_id="model-1",
                resolved_model_id="model-1",
                reasoning_effort=LearningPhaseEffort.MEDIUM,
                absolute_timeout_seconds=1800,
                no_progress_timeout_seconds=600,
                invocation_profile_sha256="1" * 64,
                live_evidence_sha256="2" * 64,
            ),
            LearningPhaseRuntimeProfile(
                phase=LearningWorkPhase.CAPTURE,
                requested_model_id="model-1",
                resolved_model_id="model-1",
                reasoning_effort=LearningPhaseEffort.LOW,
                absolute_timeout_seconds=90,
                no_progress_timeout_seconds=None,
                invocation_profile_sha256="3" * 64,
                live_evidence_sha256="4" * 64,
            ),
        ),
    )


class _FreshSession(CodingTaskSession):
    def __init__(self, session_id: str) -> None:
        self._session_id = session_id

    @property
    def agent_session_id(self) -> str:
        return self._session_id

    def run_agent_phase(self, request: AgentPhaseRequest, transport) -> AgentPhaseResult:
        del transport
        return AgentPhaseResult(
            agent_session_id=self._session_id,
            attempt_id=request.attempt_id,
            termination_reason=AgentPhaseTerminationReason.COMPLETED,
        )

    def finalize(
        self,
        request: FinalizeCodingTaskSessionRequest,
        transport,
    ) -> CodingTaskSessionSummary:
        del transport
        return CodingTaskSessionSummary(
            agent_session_id=self._session_id,
            coding_task_id=request.coding_task_id,
            finalized=True,
            model_usage=0,
        )


class _FreshSessionAgent(CodingAgent):
    def __init__(self, *, capabilities, setup_renderer) -> None:
        self.session_count = 0
        self._capabilities = capabilities
        self._setup_renderer = setup_renderer

    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        return self._capabilities

    @property
    def setup_renderer(self):
        return self._setup_renderer

    def start_coding_task_session(
        self,
        request: StartCodingTaskSessionRequest,
    ) -> CodingTaskSession:
        del request
        self.session_count += 1
        return _FreshSession(f"learning-source-session-{self.session_count}")


class _DockerCaptureMemoryWritingSession(_FreshSession):
    def run_agent_phase(self, request: AgentPhaseRequest, transport) -> AgentPhaseResult:
        if ":capture" in request.attempt_id:
            marker = hashlib.sha256(request.attempt_id.encode("utf-8")).hexdigest()
            process = transport.execute_agent_process(
                AgentProcessRequest(
                    arguments=(
                        "python",
                        "-c",
                        (
                            "from pathlib import Path; "
                            f"p=Path('ai-wiki/memory/{marker}.md'); "
                            "p.parent.mkdir(parents=True,exist_ok=True); "
                            "p.write_text('payload-free deterministic memory write\\n')"
                        ),
                    ),
                )
            )
            if process.exit_code != 0:
                raise RuntimeError("credential-free capture memory write failed")
        return super().run_agent_phase(request, transport)


class _DockerCaptureMemoryWritingAgent(_FreshSessionAgent):
    def start_coding_task_session(
        self,
        request: StartCodingTaskSessionRequest,
    ) -> CodingTaskSession:
        del request
        self.session_count += 1
        return _DockerCaptureMemoryWritingSession(
            f"learning-docker-close-repro-session-{self.session_count}"
        )


class _ProductionContractTaskEnvironment(FakeCodingTaskEnvironment):
    def __init__(self, *, write_durable_memory_during_capture: bool = False) -> None:
        super().__init__()
        self.last_learning_capture_workspace_evidence = None
        self._write_durable_memory_during_capture = write_durable_memory_during_capture

    def agent_phase(self, request):
        parent = super().agent_phase(request)

        class _PhaseContext:
            def __enter__(inner_self):
                return parent.__enter__()

            def __exit__(inner_self, exc_type, exc_value, traceback):
                result = parent.__exit__(exc_type, exc_value, traceback)
                if getattr(request, "learning_phase", None) is LearningWorkPhase.CAPTURE:
                    if self._write_durable_memory_during_capture:
                        assert self.open_request is not None
                        repository_state = next(
                            binding
                            for binding in self.open_request.memory_mount_bindings
                            if binding.writable and str(binding.relative_target) == "ai-wiki"
                        )
                        memory_directory = repository_state.host_source / "memory"
                        memory_directory.mkdir(parents=True, exist_ok=True)
                        (memory_directory / "deterministic-close-repro.md").write_text(
                            "payload-free deterministic memory write\n",
                            encoding="utf-8",
                        )
                    self.last_learning_capture_workspace_evidence = (
                        LearningCaptureWorkspaceLeaseEvidence(
                            policy_id="candidate-read-only-workspace-lease-v1",
                            diagnostic_container_paused=True,
                            candidate_bind_read_only=True,
                            home_state_shared_tmpfs=True,
                            credential_state_shared_tmpfs=True,
                            memory_bindings_preserved=True,
                            gateway_network_preserved=True,
                            capture_container_removed=True,
                            capture_container_id_sha256="1" * 64,
                            home_state_volume_name_sha256="2" * 64,
                            credential_state_volume_name_sha256="3" * 64,
                        )
                    )
                return result

        return _PhaseContext()

    @property
    def last_destruction_component_evidence(
        self,
    ) -> DockerEnvironmentDestructionComponentEvidence:
        if not self.closed:
            raise RuntimeError("destruction evidence is unavailable before close")
        return DockerEnvironmentDestructionComponentEvidence(
            extra_container_removed=True,
            unresolved_containers_removed=True,
            capture_container_removed=True,
            agent_container_removed=True,
            mediator_container_removed=True,
            hook_dispatch_container_removed=True,
            unresolved_volumes_removed=True,
            socket_volume_removed=True,
            home_state_volume_removed=True,
            credential_state_volume_removed=True,
            credential_source_finalized=True,
            additional_resources_removed=True,
            close_deadline_satisfied=True,
        )


class _ProductionContractEnvironment(ExecutionEnvironment):
    def __init__(
        self,
        *,
        evaluations_pass: bool = True,
        write_durable_memory_during_capture: bool = False,
    ) -> None:
        self.task_environments: list[_ProductionContractTaskEnvironment] = []
        self.evaluation_count = 0
        self._evaluations_pass = evaluations_pass
        self._write_durable_memory_during_capture = write_durable_memory_during_capture

    @property
    def learning_evaluation_quiescent(self) -> bool:
        return True

    def stop_learning_evaluation_containers(self, timeout_seconds: float) -> bool:
        return timeout_seconds > 0

    def open_coding_task_environment(
        self,
        request: OpenCodingTaskEnvironmentRequest,
    ) -> CodingTaskEnvironment:
        environment = _ProductionContractTaskEnvironment(
            write_durable_memory_during_capture=(self._write_durable_memory_during_capture),
        )
        environment.bind_open_request(request)
        self.task_environments.append(environment)
        return environment

    def run_evaluation_phase(
        self,
        request: EvaluationPhaseRequest,
    ) -> EvaluationPhaseExecution:
        self.evaluation_count += 1
        return _evaluation_execution(request, passed=self._evaluations_pass)


@pytest.mark.parametrize("environment_close_fails", (False, True))
@pytest.mark.parametrize("finalization_boundary", ("success", "enter", "exit"))
@pytest.mark.parametrize(
    "active_phase",
    ("diagnostic", "capture_after_diagnostic", "reused_diagnostic_stop"),
)
@pytest.mark.parametrize(
    (
        "cleanup_status",
        "cleanup_attribution",
        "detach_failure_mode",
        "reconcile_raises",
        "expected_cleanup_reasons",
    ),
    (
        (
            MemoryCleanupStatus.CLEANED,
            MemoryCleanupAttribution.HARNESS,
            False,
            False,
            [],
        ),
        (
            MemoryCleanupStatus.CLEANUP_FAILED,
            MemoryCleanupAttribution.HARNESS,
            False,
            False,
            ["reconciliation_harness_failed"],
        ),
        (
            MemoryCleanupStatus.CLEANUP_FAILED,
            MemoryCleanupAttribution.MECHANISM,
            False,
            False,
            ["reconciliation_mechanism_failed"],
        ),
        (
            MemoryCleanupStatus.CLEANUP_FAILED,
            MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
            False,
            False,
            ["reconciliation_protocol_divergence"],
        ),
        (
            MemoryCleanupStatus.CLEANED,
            MemoryCleanupAttribution.HARNESS,
            "always",
            False,
            ["mount_detach_failed"],
        ),
        (
            MemoryCleanupStatus.CLEANED,
            MemoryCleanupAttribution.HARNESS,
            "once",
            False,
            [],
        ),
        (
            MemoryCleanupStatus.CLEANED,
            MemoryCleanupAttribution.HARNESS,
            False,
            True,
            ["reconciliation_unavailable"],
        ),
    ),
)
def test_agent_exception_close_is_distinct_from_unavailable_close_and_cleanup_continues(
    environment_close_fails: bool,
    finalization_boundary: str,
    active_phase: str,
    cleanup_status: MemoryCleanupStatus,
    cleanup_attribution: MemoryCleanupAttribution,
    detach_failure_mode: bool | str,
    reconcile_raises: bool,
    expected_cleanup_reasons: list[str],
) -> None:
    observations = []

    class Owner:
        closed = False

        def _position_closed(self, _source) -> None:
            self.closed = True

    class TaskEnvironment:
        detach_call_count = 0

        @contextmanager
        def finalization_phase(self, _request):
            if finalization_boundary == "enter":
                raise RuntimeError("private finalization enter detail")
            try:
                yield SimpleNamespace(quiesce=lambda: None)
            finally:
                if finalization_boundary == "exit":
                    raise RuntimeError("private finalization exit detail")

        def detach_memory_mount_bindings(self, *, deadline_monotonic: float) -> None:
            assert deadline_monotonic > 0
            self.detach_call_count += 1
            if detach_failure_mode == "always" or (
                detach_failure_mode == "once" and self.detach_call_count == 1
            ):
                raise RuntimeError("private detach failure")

        def close(self):
            if environment_close_fails:
                raise RuntimeError("private environment close failure")
            return SimpleNamespace(
                close_evidence=SimpleNamespace(
                    environment_closed=True,
                    credential_state_destroyed=True,
                    evidence_integrity=True,
                )
            )

        @property
        def last_destruction_component_evidence(self):
            return SimpleNamespace(
                **{
                    name: True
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
                }
            )

    class Clock:
        value = 10.0

        def __call__(self) -> float:
            self.value += 0.1
            return self.value

    def reconcile(*_args, **_kwargs):
        if reconcile_raises:
            raise RuntimeError("private reconciliation failure")
        return SimpleNamespace(
            status=cleanup_status,
            attribution=cleanup_attribution,
            failure_observations=(
                ()
                if cleanup_status is MemoryCleanupStatus.CLEANED
                else (
                    MemoryCleanupFailureObservation(
                        point=MemoryCleanupFailurePoint.BOUNDARY,
                        kind=MemoryCleanupFailureKind.BOUNDARY_EXCEPTION,
                        attribution=cleanup_attribution,
                    ),
                )
            ),
        )

    owner = Owner()
    source = ProductionLearningPositionSource(
        owner=owner,
        request=SimpleNamespace(
            run_id="trace-run",
            task_position=1,
            coding_task_id="trace-task",
        ),
        run_plan=None,
        scenario=None,
        materialized=None,
        agent_runtime=None,
        session=_FreshSession("trace-session"),
        provider_session_generation=1,
        task_environment=TaskEnvironment(),
        execution_environment=None,
        evaluator_catalog=None,
        workspace=SimpleNamespace(verify_ready_for_next_task=lambda: None),
        state_store=None,
        state_scopes=(),
        setup_manager=SimpleNamespace(reconcile=reconcile),
        setup=None,
        setup_context=None,
        policies=_resolved_policies(),
        learning_policies=None,
        pause_signal=threading.Event(),
        work_root=Path("/unused-test-root"),
        lifecycle_observer=lambda position, observation: observations.append(
            (position, observation)
        ),
        monotonic_clock=Clock(),
    )
    source._memory_sha256 = lambda: "a" * 64
    partial_record = _agent_phase_close_partial_record()
    if active_phase == "diagnostic":
        source._active_diagnostic_operation = SimpleNamespace(
            phase_evidence=_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION),
            agent_phase_close_partial_record=partial_record,
        )
    elif active_phase == "capture_after_diagnostic":
        source._last_phase_evidence = _agent_phase_evidence(AgentPhaseExitReason.EXCEPTION)
        source._active_capture_operation = SimpleNamespace(
            phase_evidence=None,
            agent_phase_close_partial_record=partial_record,
        )

    diagnostic_stop_lifecycle = None
    if active_phase == "reused_diagnostic_stop":
        diagnostic_stop_lifecycle = DiagnosticStopLifecycleEvidence(
            steps=(
                DiagnosticControlStepEvidence(
                    step=DiagnosticControlStep.REVOKE,
                    status=DiagnosticControlStepStatus.COMPLETION_UNPROVEN,
                    started_monotonic=1.0,
                    deadline_monotonic=2.0,
                    ended_monotonic=1.1,
                    agent_close_failure=DiagnosticAgentCloseFailureObservation(
                        category=(DiagnosticAgentCloseFailureCategory.OPERATION_FAILED),
                        failed_operation=DiagnosticAgentCloseOperation.USAGE_SEALED,
                        failure_reason=(AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT),
                        completed_operation_count=6,
                    ),
                ),
                DiagnosticControlStepEvidence(
                    step=DiagnosticControlStep.STOP,
                    status=DiagnosticControlStepStatus.COMPLETED,
                    started_monotonic=1.1,
                    deadline_monotonic=2.1,
                    ended_monotonic=1.2,
                ),
                DiagnosticControlStepEvidence(
                    step=DiagnosticControlStep.REAP,
                    status=DiagnosticControlStepStatus.COMPLETED,
                    started_monotonic=1.2,
                    deadline_monotonic=2.2,
                    ended_monotonic=1.3,
                ),
                DiagnosticControlStepEvidence(
                    step=DiagnosticControlStep.DRAIN,
                    status=DiagnosticControlStepStatus.COMPLETED,
                    started_monotonic=1.3,
                    deadline_monotonic=2.3,
                    ended_monotonic=1.4,
                ),
            ),
            evidence_id="diagnostic-stop-lifecycle:trace-run:task-1:attempt-1",
            aggregate_started_monotonic=1.0,
            aggregate_deadline_monotonic=5.0,
        )

    close = source._close_position(diagnostic_stop_lifecycle)

    assert owner.closed is True
    agent_control_proven = active_phase == "diagnostic"
    assert close.agent_phase_close_safe is agent_control_proven
    assert close.agent_phase_close_completed is agent_control_proven
    assert close.agent_write_grant_revoked is agent_control_proven
    stopped_cleanup_proven = active_phase != "capture_after_diagnostic"
    assert close.agent_process_stopped is stopped_cleanup_proven
    assert close.agent_process_reaped is stopped_cleanup_proven
    assert close.agent_streams_drained is stopped_cleanup_proven
    expected_category = (
        None if agent_control_proven else LearningAgentPhaseCloseFailureCategory.OPERATION_FAILED
    )
    expected_operation = (
        None
        if agent_control_proven
        else LearningAgentPhaseCloseOperation.USAGE_SEALED
        if active_phase == "reused_diagnostic_stop"
        else LearningAgentPhaseCloseOperation.GRANT_REVOKE_STARTED
    )
    expected_failure_reason = (
        AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT
        if active_phase == "reused_diagnostic_stop"
        else None
    )
    assert close.agent_phase_close_failure_category is expected_category
    assert close.agent_phase_close_failed_operation is expected_operation
    assert close.agent_phase_close_failure_reason is expected_failure_reason
    close_payload = _close_payload(close)
    assert {
        name: close_payload[name]
        for name in (
            "agent_phase_close_failure_category",
            "agent_phase_close_failed_operation",
            "agent_phase_close_failure_reason",
        )
    } == {
        "agent_phase_close_failure_category": (
            None if agent_control_proven else "operation_failed"
        ),
        "agent_phase_close_failed_operation": (
            None if agent_control_proven else expected_operation.value
        ),
        "agent_phase_close_failure_reason": (
            None if expected_failure_reason is None else expected_failure_reason.value
        ),
    }
    assert (
        close.finalization_failure_reason
        is {
            "success": LearningFinalizationFailureReason.NONE,
            "enter": (LearningFinalizationFailureReason.ENVIRONMENT_PHASE_ENTER_FAILED),
            "exit": LearningFinalizationFailureReason.ENVIRONMENT_PHASE_EXIT_FAILED,
        }[finalization_boundary]
    )
    assert [reason.value for reason in close.memory_cleanup_failure_reasons] == (
        expected_cleanup_reasons
    )
    expected_observations = (
        []
        if cleanup_status is MemoryCleanupStatus.CLEANED or reconcile_raises
        else [
            {
                "point": "boundary",
                "kind": "boundary_exception",
                "attribution": cleanup_attribution.value,
                "occurrence_count": 1,
            }
        ]
    )
    assert close_payload["memory_cleanup_failure_observations"] == expected_observations
    assert close_payload["memory_cleanup_failure_reasons"] == expected_cleanup_reasons
    cleanup_succeeded = not expected_cleanup_reasons
    assert close.remaining_close_safe is (
        not environment_close_fails and finalization_boundary == "success" and cleanup_succeeded
    )
    assert [
        (observation.stage, observation.status)
        for position, observation in observations
        if position == 1
    ] == [
        (LearningLifecycleStage.POSITION_CLOSE, LearningLifecycleStatus.STARTED),
        (
            LearningLifecycleStage.AGENT_PHASE_CLOSE,
            LearningLifecycleStatus.REUSED
            if active_phase == "reused_diagnostic_stop"
            else LearningLifecycleStatus.SUCCEEDED
            if agent_control_proven
            else LearningLifecycleStatus.FAILED,
        ),
        (LearningLifecycleStage.FINALIZATION, LearningLifecycleStatus.STARTED),
        (
            LearningLifecycleStage.FINALIZATION,
            LearningLifecycleStatus.SUCCEEDED
            if finalization_boundary == "success"
            else LearningLifecycleStatus.FAILED,
        ),
        (LearningLifecycleStage.MEMORY_CLEANUP, LearningLifecycleStatus.STARTED),
        (
            LearningLifecycleStage.MEMORY_CLEANUP,
            LearningLifecycleStatus.SUCCEEDED
            if cleanup_succeeded
            else LearningLifecycleStatus.FAILED,
        ),
        (LearningLifecycleStage.ENVIRONMENT_CLOSE, LearningLifecycleStatus.STARTED),
        (
            LearningLifecycleStage.ENVIRONMENT_CLOSE,
            LearningLifecycleStatus.FAILED
            if environment_close_fails
            else LearningLifecycleStatus.SUCCEEDED,
        ),
        (
            LearningLifecycleStage.CREDENTIAL_DESTRUCTION,
            LearningLifecycleStatus.FAILED
            if environment_close_fails
            else LearningLifecycleStatus.SUCCEEDED,
        ),
        (
            LearningLifecycleStage.ISOLATION,
            LearningLifecycleStatus.FAILED
            if environment_close_fails
            else LearningLifecycleStatus.SUCCEEDED,
        ),
        (
            LearningLifecycleStage.POSITION_CLOSE,
            LearningLifecycleStatus.SUCCEEDED
            if agent_control_proven
            and not environment_close_fails
            and finalization_boundary == "success"
            and cleanup_succeeded
            else LearningLifecycleStatus.FAILED,
        ),
    ]
    cleanup_terminal = next(
        observation
        for position, observation in observations
        if position == 1
        and observation.stage is LearningLifecycleStage.MEMORY_CLEANUP
        and observation.status is not LearningLifecycleStatus.STARTED
    )
    assert cleanup_terminal.reason is (
        None
        if cleanup_succeeded
        else LearningPartialSubreason(expected_cleanup_reasons[0])
    )


def _evaluation_execution(
    request: EvaluationPhaseRequest,
    *,
    passed: bool,
) -> EvaluationPhaseExecution:
    invocations = request.invocation_plan.invocations_for(request.phase)
    observations = tuple(
        Observation(
            invocation_id=invocation.invocation_id,
            test_id=invocation.guard_id,
            visibility=invocation.visibility,
            outcome=(ObservationOutcome.PASS if passed else ObservationOutcome.FAIL),
            execution_state=ObservationExecutionState.COMPLETED,
            attribution=EvaluationAttribution.CANDIDATE,
            partition=invocation.partition,
        )
        for invocation in invocations
    )
    phase_instance_id = f"{request.snapshot_id}:evaluation-phase"
    phase = lifecycle_evidence_for_request(
        request,
        evidence_id=f"{phase_instance_id}:evidence",
        phase_instance_id=phase_instance_id,
        policy_field=DeadlinePolicyField.EVALUATION_PHASE,
        started_monotonic=100.0,
        ended_monotonic=100.5,
    )
    invocation_evidence = tuple(
        lifecycle_evidence_for_request(
            request,
            evidence_id=f"{request.snapshot_id}:invocation-{index}:evidence",
            phase_instance_id=f"{request.snapshot_id}:invocation-{index}",
            policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
            started_monotonic=100.0 + index / 100,
            ended_monotonic=100.0 + index / 100 + 0.001,
            parent_phase_instance_id=phase.phase_instance_id,
            parent_deadline_monotonic=phase.deadline_monotonic,
        )
        for index, _ in enumerate(invocations, start=1)
    )
    result = EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id=request.snapshot_id,
                phase=request.phase,
                task_position=request.task_position,
                attempt_number=request.attempt_number,
                observations=observations,
            ),
            correctness=(TaskCorrectnessVerdict.PASS if passed else TaskCorrectnessVerdict.FAIL),
            details=tuple(
                PrivateTestDetail(observation.invocation_id, "", "") for observation in observations
            ),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=phase.evidence_id,
        invocation_evidence_ids=tuple(evidence.evidence_id for evidence in invocation_evidence),
    )
    return EvaluationPhaseExecution(result, phase, invocation_evidence)


def test_concrete_source_runs_every_position_with_fresh_sessions_and_safe_results(
    tmp_path: Path,
) -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-source-contract",
        randomization_seed=731,
    )
    scenario = min(
        expanded.repository_scenarios,
        key=lambda value: len(value.coding_tasks),
    )
    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "claude-code")
    agent = _FreshSessionAgent(
        capabilities=frozen_agent.agent.capabilities,
        setup_renderer=frozen_agent.agent.setup_renderer,
    )
    agent_runtime = FormalAgentRuntime(
        coding_agent_id=frozen_agent.coding_agent_id,
        provider_id=frozen_agent.provider_id,
        model_id=frozen_agent.model_id,
        model_request_parameters=frozen_agent.model_request_parameters,
        agent=agent,
        image=frozen_agent.image,
    )
    evaluator_binding = frozen.execution_environment_runtime.construction_spec.evaluator
    mechanism_factories = {factory.mechanism_id: factory for factory in frozen.memory_mechanisms}
    run_plans = tuple(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id and run.coding_agent_id == "claude-code"
    )
    assert len(run_plans) == 3
    expected_positions = len(scenario.coding_tasks)

    for index, run_plan in enumerate(run_plans, start=1):
        environment = _ProductionContractEnvironment()
        source_factory = ProductionLearningPositionSourceFactory(
            run_plan=run_plan,
            scenario=scenario,
            agent_runtime=agent_runtime,
            memory_mechanism=mechanism_factories[run_plan.mechanism_id].create(),
            execution_environment=environment,
            evaluator_catalog=evaluator_binding.catalog,
            work_root=tmp_path / f"learning-run-{index}",
            policies=resolve_learning_production_policies(expanded),
            learning_policies=resolve_learning_suite_policies(expanded.suite),
            pause_signal=threading.Event(),
        )
        adapters = source_factory.build_adapters()
        result = LearningEvaluationRunner(
            protocol_manifest=protocol,
            run_id=run_plan.run_id,
            session_factory=adapters.session_factory,
            evaluator=adapters.evaluator,
        ).run()

        assert type(result) is LearningSequenceFinished, (
            run_plan.mechanism_id,
            getattr(result, "failure_code", None),
            getattr(result, "active_task_position", None),
        )
        assert len(result.positions) == expected_positions
        assert all(position.verdict.value == "solved" for position in result.positions)
        assert environment.evaluation_count == expected_positions
        assert len(environment.task_environments) == expected_positions
        assert all(item.closed for item in environment.task_environments)
        assert (
            len({position.close_evidence.agent_session_id for position in result.positions})
            == expected_positions
        )
        assert result.formal_score_allowed is False

    assert agent.session_count == expected_positions * 3

    unsolved_plan = next(run for run in run_plans if run.mechanism_id == "none")
    unsolved_environment = _ProductionContractEnvironment(evaluations_pass=False)
    unsolved_source = ProductionLearningPositionSourceFactory(
        run_plan=unsolved_plan,
        scenario=scenario,
        agent_runtime=agent_runtime,
        memory_mechanism=mechanism_factories["none"].create(),
        execution_environment=unsolved_environment,
        evaluator_catalog=evaluator_binding.catalog,
        work_root=tmp_path / "learning-run-unsolved",
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    unsolved_adapters = unsolved_source.build_adapters()
    unsolved_result = LearningEvaluationRunner(
        protocol_manifest=protocol,
        run_id=unsolved_plan.run_id,
        session_factory=unsolved_adapters.session_factory,
        evaluator=unsolved_adapters.evaluator,
    ).run()

    assert type(unsolved_result) is LearningSequenceFinished
    assert len(unsolved_result.positions) == expected_positions
    assert all(position.verdict.value == "unsolved" for position in unsolved_result.positions)
    assert all(len(position.attempts) == 3 for position in unsolved_result.positions)
    assert all(position.capture is not None for position in unsolved_result.positions)
    assert all(
        position.capture is not None and not position.capture.memory_write_observed
        for position in unsolved_result.positions
    )
    assert unsolved_environment.evaluation_count == expected_positions
    assert len(unsolved_environment.task_environments) == expected_positions
    assert all(item.closed for item in unsolved_environment.task_environments)
    assert unsolved_result.formal_score_allowed is False


def test_ai_wiki_capture_memory_write_reconciles_and_closes_credential_free(
    tmp_path: Path,
) -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-ai-wiki-memory-write-close-repro",
        randomization_seed=731,
    )
    scenario = min(
        expanded.repository_scenarios,
        key=lambda value: len(value.coding_tasks),
    )
    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == "claude-code"
        and run.variant_id == "ai-wiki"
    )
    run_plan = replace(run_plan, positions=run_plan.positions[:1])
    protocol = replace(
        protocol,
        runs=tuple(run_plan if item.run_id == run_plan.run_id else item for item in protocol.runs),
    )
    scenario = replace(scenario, coding_tasks=scenario.coding_tasks[:1])

    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "claude-code")
    agent = _FreshSessionAgent(
        capabilities=frozen_agent.agent.capabilities,
        setup_renderer=frozen_agent.agent.setup_renderer,
    )
    agent_runtime = FormalAgentRuntime(
        coding_agent_id=frozen_agent.coding_agent_id,
        provider_id=frozen_agent.provider_id,
        model_id=frozen_agent.model_id,
        model_request_parameters=frozen_agent.model_request_parameters,
        agent=agent,
        image=frozen_agent.image,
    )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )
    environment = _ProductionContractEnvironment(
        evaluations_pass=False,
        write_durable_memory_during_capture=True,
    )
    source_factory = ProductionLearningPositionSourceFactory(
        run_plan=run_plan,
        scenario=scenario,
        agent_runtime=agent_runtime,
        memory_mechanism=mechanism_factory.create(),
        execution_environment=environment,
        evaluator_catalog=(
            frozen.execution_environment_runtime.construction_spec.evaluator.catalog
        ),
        work_root=tmp_path / "learning-ai-wiki-memory-write-close-repro",
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    adapters = source_factory.build_adapters()

    result = LearningEvaluationRunner(
        protocol_manifest=protocol,
        run_id=run_plan.run_id,
        session_factory=adapters.session_factory,
        evaluator=adapters.evaluator,
    ).run()

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
        (
            None
            if getattr(result, "close_evidence", None) is None
            else tuple(
                reason.value for reason in result.close_evidence.memory_cleanup_failure_reasons
            )
        ),
    )
    assert len(result.positions) == 1
    assert result.positions[0].capture is not None
    assert result.positions[0].capture.memory_write_observed is True
    assert result.positions[0].close_evidence.memory_cleanup_completed is True
    assert result.positions[0].close_evidence.isolation_proven is True


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_AI_WIKI_DOCKER_CLOSE_REPRO") != "1",
    reason="real frozen-image AI Wiki close reproduction is opt-in",
)
@pytest.mark.parametrize(
    ("scenario_id", "position_limit"),
    (
        ("featurebench-pandas-large-3", 1),
        ("swe-context-django-16", 13),
    ),
)
def test_frozen_docker_ai_wiki_capture_memory_write_reconciles_and_closes(
    tmp_path: Path,
    scenario_id: str,
    position_limit: int,
) -> None:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is unavailable")
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-ai-wiki-docker-close-repro",
        randomization_seed=731,
    )
    scenario = next(
        value for value in expanded.repository_scenarios if value.scenario_id == scenario_id
    )
    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == "claude-code"
        and run.variant_id == "ai-wiki"
    )
    run_plan = replace(run_plan, positions=run_plan.positions[:position_limit])
    protocol = replace(
        protocol,
        runs=tuple(run_plan if item.run_id == run_plan.run_id else item for item in protocol.runs),
    )
    scenario = replace(
        scenario,
        coding_tasks=scenario.coding_tasks[:position_limit],
    )

    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "claude-code")
    if (
        subprocess.run(
            ("docker", "image", "inspect", frozen_agent.image.image_reference),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        != 0
    ):
        pytest.skip("the exact frozen Agent image is unavailable")

    evaluator_catalog = frozen.execution_environment_runtime.construction_spec.evaluator.catalog

    class _CredentialFreeDockerEnvironment(DockerExecutionEnvironment):
        def run_evaluation_phase(
            self,
            request: EvaluationPhaseRequest,
        ) -> EvaluationPhaseExecution:
            return _evaluation_execution(request, passed=False)

    environment = _CredentialFreeDockerEnvironment(
        agent_image=frozen_agent.image.image_reference,
        evaluator_bindings=tuple(
            RepositoryRevisionEvaluatorBinding(
                repository_revision=revision,
                evaluator_image=route.image.image_reference,
                evaluator=SWEBenchEvaluator(),
                resources=route.resources,
            )
            for route in evaluator_catalog.routes
            for revision in route.repository_revisions
        ),
        production_run_id=(f"learning-ai-wiki-docker-close-repro-{scenario_id}-{position_limit}"),
    )
    agent_runtime = FormalAgentRuntime(
        coding_agent_id=frozen_agent.coding_agent_id,
        provider_id=frozen_agent.provider_id,
        model_id=frozen_agent.model_id,
        model_request_parameters=frozen_agent.model_request_parameters,
        agent=_DockerCaptureMemoryWritingAgent(
            capabilities=frozen_agent.agent.capabilities,
            setup_renderer=frozen_agent.agent.setup_renderer,
        ),
        image=frozen_agent.image,
    )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )
    source_factory = ProductionLearningPositionSourceFactory(
        run_plan=run_plan,
        scenario=scenario,
        agent_runtime=agent_runtime,
        memory_mechanism=mechanism_factory.create(),
        execution_environment=environment,
        evaluator_catalog=evaluator_catalog,
        work_root=(
            tmp_path / f"learning-ai-wiki-docker-close-repro-{scenario_id}-{position_limit}"
        ),
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    adapters = source_factory.build_adapters()

    result = LearningEvaluationRunner(
        protocol_manifest=protocol,
        run_id=run_plan.run_id,
        session_factory=adapters.session_factory,
        evaluator=adapters.evaluator,
    ).run()

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
        (
            None
            if getattr(result, "close_evidence", None) is None
            else tuple(
                reason.value for reason in result.close_evidence.memory_cleanup_failure_reasons
            )
        ),
    )
    assert len(result.positions) == position_limit
    assert all(position.capture is not None for position in result.positions)
    assert all(
        position.capture is not None and position.capture.memory_write_observed
        for position in result.positions
    )
    assert all(position.close_evidence.memory_cleanup_completed for position in result.positions)
    assert all(position.close_evidence.isolation_proven for position in result.positions)


def _run_frozen_reference_learning_scenario(
    tmp_path: Path,
    *,
    scenario_id: str,
    variant_id: str,
    position_limit: int | None = None,
    coding_agent_id: str = "claude-code",
):
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is unavailable")
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-self-improvement-reference-close",
        randomization_seed=731,
    )
    scenario = next(
        value for value in expanded.repository_scenarios if value.scenario_id == scenario_id
    )
    frozen = load_frozen_learning_runtime()
    frozen_agent = next(
        agent for agent in frozen.agents if agent.coding_agent_id == coding_agent_id
    )
    evaluator_catalog = frozen.execution_environment_runtime.construction_spec.evaluator.catalog
    image_references = (
        frozen_agent.image.image_reference,
        *(route.image.image_reference for route in evaluator_catalog.routes),
    )
    if any(
        subprocess.run(
            ("docker", "image", "inspect", reference),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        != 0
        for reference in image_references
    ):
        pytest.skip("frozen Agent or evaluator image is unavailable")

    class SetupAwareReferenceSolutionAgent(ReferenceSolutionAgent):
        @property
        def capabilities(self):
            return frozen_agent.agent.capabilities

        @property
        def setup_renderer(self):
            return frozen_agent.agent.setup_renderer

    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == coding_agent_id
        and run.variant_id == variant_id
    )
    if position_limit is not None:
        if position_limit <= 0 or position_limit > len(run_plan.positions):
            raise ValueError("position_limit must select a non-empty run prefix")
        limited_run_plan = replace(
            run_plan,
            positions=run_plan.positions[:position_limit],
        )
        protocol = replace(
            protocol,
            runs=tuple(
                limited_run_plan if item.run_id == run_plan.run_id else item
                for item in protocol.runs
            ),
        )
        run_plan = limited_run_plan
        scenario = replace(
            scenario,
            coding_tasks=scenario.coding_tasks[:position_limit],
        )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )
    evaluator = SWEBenchEvaluator()
    environment = DockerExecutionEnvironment(
        agent_image=frozen_agent.image.image_reference,
        evaluator_bindings=tuple(
            RepositoryRevisionEvaluatorBinding(
                repository_revision=revision,
                evaluator_image=route.image.image_reference,
                evaluator=evaluator,
                resources=route.resources,
            )
            for route in evaluator_catalog.routes
            for revision in route.repository_revisions
        ),
        production_run_id=(
            f"learning-self-improvement-reference-close-{coding_agent_id}"
        ),
    )
    source_factory = ProductionLearningPositionSourceFactory(
        run_plan=run_plan,
        scenario=scenario,
        agent_runtime=FormalAgentRuntime(
            coding_agent_id=frozen_agent.coding_agent_id,
            provider_id=frozen_agent.provider_id,
            model_id=frozen_agent.model_id,
            model_request_parameters=frozen_agent.model_request_parameters,
            agent=SetupAwareReferenceSolutionAgent(
                scenario.bundle_root / "private/reference_solutions"
            ),
            image=frozen_agent.image,
        ),
        memory_mechanism=mechanism_factory.create(),
        execution_environment=environment,
        evaluator_catalog=evaluator_catalog,
        work_root=tmp_path / "learning-self-improvement-reference-close",
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    adapters = source_factory.build_adapters()

    return LearningEvaluationRunner(
        protocol_manifest=protocol,
        run_id=run_plan.run_id,
        session_factory=adapters.session_factory,
        evaluator=adapters.evaluator,
    ).run()


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_SELF_IMPROVEMENT_REFERENCE_CLOSE") != "1",
    reason="real frozen-image self-improvement close diagnostic is opt-in",
)
def test_frozen_reference_runtime_closes_pandas_self_improvement_positions(
    tmp_path: Path,
) -> None:
    result = _run_frozen_reference_learning_scenario(
        tmp_path,
        scenario_id="featurebench-pandas-large-3",
        variant_id="self-improvement",
    )

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
        (
            None
            if getattr(result, "close_evidence", None) is None
            else [reason.value for reason in result.close_evidence.memory_cleanup_failure_reasons]
        ),
    )
    assert len(result.positions) == 3
    assert all(position.close_evidence.continuation_safe for position in result.positions)


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_SELF_IMPROVEMENT_REFERENCE_CLOSE") != "1",
    reason="real frozen-image self-improvement close diagnostic is opt-in",
)
def test_frozen_codex_reference_runtime_closes_django_self_improvement_prefix(
    tmp_path: Path,
) -> None:
    result = _run_frozen_reference_learning_scenario(
        tmp_path,
        scenario_id="swe-context-django-16",
        variant_id="self-improvement",
        position_limit=5,
        coding_agent_id="codex",
    )

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
        (
            None
            if getattr(result, "close_evidence", None) is None
            else [
                reason.value
                for reason in result.close_evidence.memory_cleanup_failure_reasons
            ]
        ),
    )
    assert len(result.positions) == 5
    assert all(position.close_evidence.continuation_safe for position in result.positions)


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_LEARNING_REFERENCE_DIAGNOSIS") != "1",
    reason="real frozen-image learning reference diagnosis is opt-in",
)
def test_frozen_reference_learning_adapter_completes_django_none(
    tmp_path: Path,
) -> None:
    result = _run_frozen_reference_learning_scenario(
        tmp_path,
        scenario_id="swe-context-django-16",
        variant_id="none",
    )

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
        (
            None
            if getattr(result, "close_evidence", None) is None
            else [reason.value for reason in result.close_evidence.memory_cleanup_failure_reasons]
        ),
    )
    assert len(result.positions) == 16
    assert all(position.verdict.value == "solved" for position in result.positions)
    assert all(position.close_evidence.continuation_safe for position in result.positions)


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_LEARNING_REFERENCE_DIAGNOSIS") != "1",
    reason="real frozen-image learning reference diagnosis is opt-in",
)
def test_frozen_reference_learning_adapter_solves_django_failure_prefix(
    tmp_path: Path,
) -> None:
    result = _run_frozen_reference_learning_scenario(
        tmp_path,
        scenario_id="swe-context-django-16",
        variant_id="none",
        position_limit=2,
    )

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
    )
    assert len(result.positions) == 2, len(result.positions)
    assert all(position.verdict.value == "solved" for position in result.positions), tuple(
        position.verdict.value for position in result.positions
    )
    assert all(position.close_evidence.continuation_safe for position in result.positions)


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_LEARNING_REFERENCE_DIAGNOSIS") != "1",
    reason="real frozen-image learning reference diagnosis is opt-in",
)
def test_frozen_reference_learning_adapter_solves_django_projection_prefix(
    tmp_path: Path,
) -> None:
    result = _run_frozen_reference_learning_scenario(
        tmp_path,
        scenario_id="swe-context-django-16",
        variant_id="none",
        position_limit=1,
    )

    assert type(result) is LearningSequenceFinished
    assert len(result.positions) == 1
    assert result.positions[0].verdict.value == "solved", result.positions[0].verdict.value


@pytest.mark.skipif(
    os.environ.get("AGENT_MEMORY_LAB_RUN_LEARNING_REFERENCE_DIAGNOSIS") != "1",
    reason="real frozen-image learning reference diagnosis is opt-in",
)
def test_frozen_reference_learning_adapter_solves_sympy_lineage_prefix(
    tmp_path: Path,
) -> None:
    result = _run_frozen_reference_learning_scenario(
        tmp_path,
        scenario_id="swe-context-sympy-10",
        variant_id="self-improvement",
        position_limit=6,
    )

    assert type(result) is LearningSequenceFinished, (
        getattr(result, "failure_code", None),
        getattr(result, "active_task_position", None),
    )
    assert len(result.positions) == 6
    assert all(position.verdict.value == "solved" for position in result.positions)
    assert all(position.close_evidence.continuation_safe for position in result.positions)


@pytest.mark.parametrize(
    "close_interruption",
    ("none", "finalization_failure", "cancelled"),
)
def test_pre_agent_position_close_still_destroys_environment_and_credentials(
    tmp_path: Path,
    close_interruption: str,
) -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-pre-agent-close-contract",
        randomization_seed=731,
    )
    scenario = min(
        expanded.repository_scenarios,
        key=lambda value: len(value.coding_tasks),
    )
    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "claude-code")
    agent_runtime = FormalAgentRuntime(
        coding_agent_id=frozen_agent.coding_agent_id,
        provider_id=frozen_agent.provider_id,
        model_id=frozen_agent.model_id,
        model_request_parameters=frozen_agent.model_request_parameters,
        agent=_FreshSessionAgent(
            capabilities=frozen_agent.agent.capabilities,
            setup_renderer=frozen_agent.agent.setup_renderer,
        ),
        image=frozen_agent.image,
    )
    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == "claude-code"
        and run.mechanism_id == "none"
    )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )
    environment = _ProductionContractEnvironment()
    source_factory = ProductionLearningPositionSourceFactory(
        run_plan=run_plan,
        scenario=scenario,
        agent_runtime=agent_runtime,
        memory_mechanism=mechanism_factory.create(),
        execution_environment=environment,
        evaluator_catalog=(
            frozen.execution_environment_runtime.construction_spec.evaluator.catalog
        ),
        work_root=tmp_path / "learning-run-pre-agent-close",
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    position = run_plan.position(1)
    session = source_factory.build_adapters().session_factory.open_position(
        LearningPositionOpenRequest(
            run_id=run_plan.run_id,
            scenario_id=run_plan.scenario_id,
            coding_agent_id=run_plan.coding_agent_id,
            variant_id=run_plan.variant_id,
            mechanism_id=run_plan.mechanism_id,
            coding_task_id=position.coding_task_id,
            task_position=1,
            prior_capture_ids=(),
            prior_memory_state_sha256=None,
        )
    )

    if close_interruption == "finalization_failure":

        def fail_finalization(*_args, **_kwargs):
            raise RuntimeError("private finalization detail")

        session._source._session.finalize = fail_finalization
    elif close_interruption == "cancelled":
        assert session._source._cancel_close() is True

    close = session.close()

    assert type(close.agent_phase_close_timing) is NotRunTiming
    assert close.agent_phase_close_timing.reason_code is NotRunReasonCode.INFRASTRUCTURE_FAILURE
    assert close.agent_phase_close_safe is False
    assert close.finalization_completed is (close_interruption == "none")
    assert (
        close.finalization_failure_reason
        is {
            "none": LearningFinalizationFailureReason.NONE,
            "finalization_failure": (LearningFinalizationFailureReason.SESSION_FINALIZE_FAILED),
            "cancelled": LearningFinalizationFailureReason.CANCELLED,
        }[close_interruption]
    )
    assert close.memory_cleanup_completed is True
    assert close.environment_closed is True
    assert close.credential_state_destroyed is True
    assert close.isolation_proven is True
    assert close.remaining_close_safe is (close_interruption == "none")
    assert environment.task_environments[0].closed is True


def test_production_environment_open_failure_has_typed_public_reason(
    tmp_path: Path,
) -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-environment-open-failure-contract",
        randomization_seed=731,
    )
    scenario = min(
        expanded.repository_scenarios,
        key=lambda value: len(value.coding_tasks),
    )
    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "codex")
    agent_runtime = FormalAgentRuntime(
        coding_agent_id=frozen_agent.coding_agent_id,
        provider_id=frozen_agent.provider_id,
        model_id=frozen_agent.model_id,
        model_request_parameters=frozen_agent.model_request_parameters,
        agent=_FreshSessionAgent(
            capabilities=frozen_agent.agent.capabilities,
            setup_renderer=frozen_agent.agent.setup_renderer,
        ),
        image=frozen_agent.image,
    )
    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == "codex"
        and run.mechanism_id == "none"
    )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )

    class EnvironmentOpenFailure(_ProductionContractEnvironment):
        def open_coding_task_environment(self, request):
            del request
            error = RuntimeError("private environment detail")
            error.safe_reason_code = "credential_source_not_ready"
            raise error

    source_factory = ProductionLearningPositionSourceFactory(
        run_plan=run_plan,
        scenario=scenario,
        agent_runtime=agent_runtime,
        memory_mechanism=mechanism_factory.create(),
        execution_environment=EnvironmentOpenFailure(),
        evaluator_catalog=(
            frozen.execution_environment_runtime.construction_spec.evaluator.catalog
        ),
        work_root=tmp_path / "learning-run-environment-open-failure",
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    adapters = source_factory.build_adapters()

    result = LearningEvaluationRunner(
        protocol_manifest=protocol,
        run_id=run_plan.run_id,
        session_factory=adapters.session_factory,
        evaluator=adapters.evaluator,
    ).run()

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED
    assert result.close_evidence is None
    assert result.active_position_evidence.attempts == ()
    assert (
        result.active_position_evidence.position_environment_open_failure_reason.value
        == "credential_source_not_ready"
    )


def test_production_open_projects_payload_free_stage_and_proves_cleanup(
    tmp_path: Path,
    monkeypatch,
) -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-open-stage-contract",
        randomization_seed=731,
    )
    scenario = min(
        expanded.repository_scenarios,
        key=lambda value: len(value.coding_tasks),
    )
    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "codex")
    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == "codex"
        and run.mechanism_id == "none"
    )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )
    expected = (
        (
            "memory-setup",
            LearningPartialReason.POSITION_MEMORY_SETUP_FAILED,
        ),
        (
            "agent-session-start",
            LearningPartialReason.POSITION_AGENT_SESSION_START_FAILED,
        ),
        (
            "task-entry",
            LearningPartialReason.POSITION_TASK_ENTRY_FAILED,
        ),
    )

    for index, (stage, expected_reason) in enumerate(expected, start=1):
        with monkeypatch.context() as patcher:
            agent = _FreshSessionAgent(
                capabilities=frozen_agent.agent.capabilities,
                setup_renderer=frozen_agent.agent.setup_renderer,
            )
            environment = _ProductionContractEnvironment()
            source_factory = ProductionLearningPositionSourceFactory(
                run_plan=run_plan,
                scenario=scenario,
                agent_runtime=FormalAgentRuntime(
                    coding_agent_id=frozen_agent.coding_agent_id,
                    provider_id=frozen_agent.provider_id,
                    model_id=frozen_agent.model_id,
                    model_request_parameters=frozen_agent.model_request_parameters,
                    agent=agent,
                    image=frozen_agent.image,
                ),
                memory_mechanism=mechanism_factory.create(),
                execution_environment=environment,
                evaluator_catalog=(
                    frozen.execution_environment_runtime.construction_spec.evaluator.catalog
                ),
                work_root=tmp_path / f"learning-run-open-stage-{index}",
                policies=resolve_learning_production_policies(expanded),
                learning_policies=resolve_learning_suite_policies(expanded.suite),
                pause_signal=threading.Event(),
            )

            def fail(*_args, **_kwargs):
                raise RuntimeError("private stage detail")

            if stage == "memory-setup":
                patcher.setattr(
                    type(source_factory._mechanism),
                    "build_coding_task_setup",
                    fail,
                )
            elif stage == "agent-session-start":
                patcher.setattr(agent, "start_coding_task_session", fail)
            else:
                patcher.setattr(
                    source_factory._workspace,
                    "freeze_evaluation_snapshot",
                    fail,
                )

            adapters = source_factory.build_adapters()
            result = LearningEvaluationRunner(
                protocol_manifest=protocol,
                run_id=run_plan.run_id,
                session_factory=adapters.session_factory,
                evaluator=adapters.evaluator,
            ).run()

            assert type(result) is LearningSequencePartial
            assert result.failure_code is expected_reason
            assert result.close_evidence is None
            assert result.active_position_evidence.attempts == ()
            assert all(item.closed for item in environment.task_environments)


def test_production_open_cleanup_failure_overrides_stage_without_payload(
    tmp_path: Path,
    monkeypatch,
) -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-production-open-cleanup-contract",
        randomization_seed=731,
    )
    scenario = min(
        expanded.repository_scenarios,
        key=lambda value: len(value.coding_tasks),
    )
    frozen = load_frozen_learning_runtime()
    frozen_agent = next(agent for agent in frozen.agents if agent.coding_agent_id == "codex")
    agent = _FreshSessionAgent(
        capabilities=frozen_agent.agent.capabilities,
        setup_renderer=frozen_agent.agent.setup_renderer,
    )
    run_plan = next(
        run
        for run in protocol.runs
        if run.scenario_id == scenario.scenario_id
        and run.coding_agent_id == "codex"
        and run.mechanism_id == "none"
    )
    mechanism_factory = next(
        factory
        for factory in frozen.memory_mechanisms
        if factory.mechanism_id == run_plan.mechanism_id
    )
    environment = _ProductionContractEnvironment()
    original_open = environment.open_coding_task_environment

    def open_with_unproven_close(request):
        task_environment = original_open(request)

        def fail_close():
            raise RuntimeError("private cleanup detail")

        monkeypatch.setattr(task_environment, "close", fail_close)
        return task_environment

    monkeypatch.setattr(
        environment,
        "open_coding_task_environment",
        open_with_unproven_close,
    )

    def fail_session_start(*_args, **_kwargs):
        raise RuntimeError("private session detail")

    monkeypatch.setattr(
        agent,
        "start_coding_task_session",
        fail_session_start,
    )
    source_factory = ProductionLearningPositionSourceFactory(
        run_plan=run_plan,
        scenario=scenario,
        agent_runtime=FormalAgentRuntime(
            coding_agent_id=frozen_agent.coding_agent_id,
            provider_id=frozen_agent.provider_id,
            model_id=frozen_agent.model_id,
            model_request_parameters=frozen_agent.model_request_parameters,
            agent=agent,
            image=frozen_agent.image,
        ),
        memory_mechanism=mechanism_factory.create(),
        execution_environment=environment,
        evaluator_catalog=(
            frozen.execution_environment_runtime.construction_spec.evaluator.catalog
        ),
        work_root=tmp_path / "learning-run-open-cleanup-unproven",
        policies=resolve_learning_production_policies(expanded),
        learning_policies=resolve_learning_suite_policies(expanded.suite),
        pause_signal=threading.Event(),
    )
    adapters = source_factory.build_adapters()

    result = LearningEvaluationRunner(
        protocol_manifest=protocol,
        run_id=run_plan.run_id,
        session_factory=adapters.session_factory,
        evaluator=adapters.evaluator,
    ).run()

    assert type(result) is LearningSequencePartial
    assert result.failure_code is LearningPartialReason.POSITION_OPEN_CLEANUP_UNPROVEN
    assert result.close_evidence is None
    assert result.active_position_evidence.attempts == ()
