"""Exact two-lane dispatcher for admitted provider-backed learning-v1 runs.

Only allowlisted learning evidence crosses the run boundary.  Candidate trees,
provider payloads, evaluator payloads, credentials, and exception text remain
inside an exact run-owned transient root and are never published.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from typing import Callable

from agent_memory_lab.benchmark_suite.policy_resolution import (
    resolve_learning_suite_policies,
)
from agent_memory_lab.cli.build_application import (
    ExecutionEvaluatorCatalogBinding,
    FormalRuntimeBindings,
)
from agent_memory_lab.execution.environment_cleanup import (
    EnvironmentCleanupCommand,
    execute_environment_cleanup_commands,
)
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    LEARNING_DIAGNOSTIC_SUPERVISION_CHECKPOINT_INTERVAL_SECONDS,
    DiagnosticActivityObservation,
    DiagnosticControlStepEvidence,
)
from agent_memory_lab.execution.learning_lifecycle_trace import (
    LearningLifecycleObservation,
)
from agent_memory_lab.execution.learning_production_source import (
    LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_ID,
    LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_SHA256,
    LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_ID,
    LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_SHA256,
    ProductionLearningPositionSourceFactory,
    remove_learning_transient_tree,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningEvaluationRunner,
    LearningSequenceFinished,
    LearningSequencePartial,
    LearningSequenceResult,
)
from agent_memory_lab.experiment_orchestrator.learning_evidence_encoder import (
    encode_learning_position_result,
    encode_learning_sequence_finished,
    encode_learning_sequence_partial,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_admission import (
    LearningProductionManifest,
    decode_learning_production_manifest,
    require_current_learning_production_admission,
)
from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
    resolve_learning_production_policies,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_learning_gateway_profile_set,
    canonical_learning_agent_adapter_bindings,
    canonical_learning_evaluator_adapter_binding,
)
from agent_memory_lab.experiment_orchestrator.learning_status import (
    build_learning_execution_status,
    build_learning_run_observability_projection,
    encode_learning_execution_status,
    learning_run_observability_payload,
)
from agent_memory_lab.implementations.execution.production_docker import (
    LEARNING_PRODUCTION_ENVIRONMENT_FACTORY_ADAPTER_ID,
    LEARNING_PRODUCTION_ENVIRONMENT_FACTORY_ADAPTER_SHA256,
    LearningRunEnvironmentRequest,
    ProductionDockerExecutionEnvironmentRuntime,
)
from agent_memory_lab.metrics.learning_scoring import (
    LearningExperimentReport,
    LearningMethodPerformance,
    summarize_learning_experiment,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.models.benchmark import ExpandedBenchmarkSuite, LearningBenchmarkSuite
from agent_memory_lab.models.learning_execution import (
    LearningArtifactSeal,
    LearningPartialReason,
    LearningRunObservabilityProjection,
)
from agent_memory_lab.models.learning_production import (
    LearningProductionExecutionAdapterBinding,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)


def _adapter_sha256(adapter_id: str, payload: dict[str, object]) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "adapter_id": adapter_id,
                "schema_version": "agent-memory-lab.learning-production-dispatch/v1",
                **payload,
            },
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("ascii")
    ).hexdigest()


LEARNING_PRODUCTION_DISPATCHER_ADAPTER_ID = "learning-production-two-lane-dispatcher-v8"
LEARNING_PRODUCTION_DISPATCHER_ADAPTER_SHA256 = _adapter_sha256(
    LEARNING_PRODUCTION_DISPATCHER_ADAPTER_ID,
    {
        "authorization": "exact-production-manifest-sha256-per-invocation",
        "artifact_roots": "new-absolute-paths-only",
        "dispatch": "provider-lanes-fifo",
        "global_concurrency": 2,
        "per_lane_concurrency": 1,
        "continuation_safe_partial_pauses_until_publication_then_continues": True,
        "unsafe_partial_closes_admission_without_cancelling_in_flight_runs": True,
        "unsafe_failure_cancels_in_flight_runs": True,
        "ordinary_unsolved_continues": True,
        "partial_reason_projection": ("per-run-allowlisted-learning-partial-reason-and-subreason"),
        "closed_loop_result_states": "exact-payload-free-final-run-state-cover",
    },
)
LEARNING_PRODUCTION_ARTIFACT_WRITER_ADAPTER_ID = "learning-production-safe-artifact-writer-v17"
LEARNING_PRODUCTION_ARTIFACT_WRITER_ADAPTER_SHA256 = _adapter_sha256(
    LEARNING_PRODUCTION_ARTIFACT_WRITER_ADAPTER_ID,
    {
        "publication": "exclusive-root-and-atomic-status-replacement",
        "published_payloads": "allowlisted-learning-evidence-only",
        "run_observability": (
            "payload-free-counts-typed-timing-aggregates-partial-reason-and-subreason"
        ),
        "live_diagnostic_trace": "payload-free-append-fsync-jsonl",
        "live_session_envelope_trace": "payload-free-projection-in-diagnostic-trace",
        "live_diagnostic_control_trace": "payload-free-append-fsync-jsonl",
        "diagnostic_control_agent_close_failure_projection": (
            "typed-category-operation-and-allowlisted-reason-only"
        ),
        "live_capture_trace": "payload-free-append-fsync-jsonl",
        "live_position_lifecycle_trace": (
            "payload-free-append-fsync-jsonl-with-allowlisted-memory-cleanup-reason"
        ),
        "agent_phase_close_failure_projection": (
            "typed-category-operation-and-allowlisted-reason-only"
        ),
        "candidate_snapshot_failure_projection": "allowlisted-source-boundary-reason-only",
        "report_gate": "exact-all-finished-cover-and-no-dispatch-failure",
        "raw_candidate_persisted": False,
        "raw_evaluator_persisted": False,
        "raw_provider_persisted": False,
    },
)


class LearningProductionDispatchFailureReason(StrEnum):
    RUNTIME_BINDING = "runtime_binding"
    ENVIRONMENT_COMPOSITION = "environment_composition"
    RUN_EXECUTION = "run_execution"
    EVIDENCE_PUBLICATION = "evidence_publication"
    EMERGENCY_CLEANUP = "emergency_cleanup"
    TRANSIENT_CLEANUP = "transient_cleanup"
    INTERRUPTED = "interrupted"


class _LearningEnvironmentCompositionFailed(RuntimeError):
    pass


class _LiveTracePublicationFailed(RuntimeError):
    pass


@dataclass(frozen=True)
class LearningProductionDispatchFailure:
    run_id: str | None
    lane_id: str | None
    reason: LearningProductionDispatchFailureReason

    def __post_init__(self) -> None:
        if self.run_id is not None and (type(self.run_id) is not str or not self.run_id):
            raise ValueError("run_id must be non-empty or None")
        if self.lane_id is not None and (type(self.lane_id) is not str or not self.lane_id):
            raise ValueError("lane_id must be non-empty or None")
        if type(self.reason) is not LearningProductionDispatchFailureReason:
            raise ValueError("reason must be a typed dispatch failure")


@dataclass(frozen=True)
class LearningProductionRunPublicState:
    run_id: str
    planned_ordinal: int
    lane_id: str
    planned: bool
    started: bool
    completed: bool
    partial: bool
    not_started: bool
    completed_position_count: int
    solved_position_count: int
    unsolved_position_count: int
    typed_failure_reason: (LearningProductionDispatchFailureReason | LearningPartialReason | None)
    observability: LearningRunObservabilityProjection | None
    result_seal: LearningArtifactSeal | None


@dataclass(frozen=True)
class LearningProductionDispatchResult:
    production_manifest_sha256: str
    artifact_root: Path
    results: tuple[LearningSequenceResult, ...]
    states: tuple[LearningProductionRunPublicState, ...]
    failures: tuple[LearningProductionDispatchFailure, ...]
    report: LearningExperimentReport | None
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        if len(self.production_manifest_sha256) != 64:
            raise ValueError("production_manifest_sha256 must be a SHA-256 digest")
        if type(self.results) is not tuple or any(
            type(item) not in (LearningSequenceFinished, LearningSequencePartial)
            for item in self.results
        ):
            raise ValueError("results must contain exact learning sequence values")
        if type(self.failures) is not tuple or any(
            type(item) is not LearningProductionDispatchFailure for item in self.failures
        ):
            raise ValueError("failures must contain typed dispatch failures")
        if type(self.states) is not tuple or any(
            type(item) is not LearningProductionRunPublicState for item in self.states
        ):
            raise ValueError("states must contain exact payload-free run states")
        if tuple(item.planned_ordinal for item in self.states) != tuple(
            range(1, len(self.states) + 1)
        ):
            raise ValueError("states must retain exact manifest ordinal cover")
        if self.report is not None and type(self.report) is not LearningExperimentReport:
            raise ValueError("report must be an exact non-formal report or None")
        if self.formal_score_allowed is not False:
            raise ValueError("provider-backed learning-v1 cannot authorize a formal score")


def canonical_learning_execution_adapter_binding() -> LearningProductionExecutionAdapterBinding:
    return LearningProductionExecutionAdapterBinding(
        position_source_adapter_id=LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_ID,
        position_source_adapter_sha256=(LEARNING_PRODUCTION_POSITION_SOURCE_ADAPTER_SHA256),
        environment_factory_adapter_id=(LEARNING_PRODUCTION_ENVIRONMENT_FACTORY_ADAPTER_ID),
        environment_factory_adapter_sha256=(LEARNING_PRODUCTION_ENVIRONMENT_FACTORY_ADAPTER_SHA256),
        gateway_sidecar_source_sha256=PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
        dispatcher_adapter_id=LEARNING_PRODUCTION_DISPATCHER_ADAPTER_ID,
        dispatcher_adapter_sha256=LEARNING_PRODUCTION_DISPATCHER_ADAPTER_SHA256,
        artifact_writer_adapter_id=LEARNING_PRODUCTION_ARTIFACT_WRITER_ADAPTER_ID,
        artifact_writer_adapter_sha256=(LEARNING_PRODUCTION_ARTIFACT_WRITER_ADAPTER_SHA256),
        transient_cleanup_adapter_id=(LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_ID),
        transient_cleanup_adapter_sha256=(LEARNING_PRODUCTION_TRANSIENT_CLEANUP_ADAPTER_SHA256),
    )


class _SafeArtifactWriter:
    def __init__(
        self,
        *,
        root: Path,
        production_manifest_bytes: bytes,
        protocol_manifest_bytes: bytes,
    ) -> None:
        if not isinstance(root, Path) or root.exists() or root.is_symlink():
            raise ValueError("artifact root must be a new exact Path")
        root.mkdir(parents=True, exist_ok=False)
        self._root = root
        self._lock = threading.Lock()
        self._exclusive("production-manifest.json", production_manifest_bytes)
        self._exclusive("protocol-manifest.json", protocol_manifest_bytes)

    @property
    def root(self) -> Path:
        return self._root

    def write_result(self, plan, result: LearningSequenceResult) -> LearningArtifactSeal:
        run_root = f"runs/{plan.planned_ordinal:03d}"
        with self._lock:
            for position in (
                result.positions
                if type(result) is LearningSequenceFinished
                else result.completed_positions
            ):
                self._exclusive(
                    f"{run_root}/position-{position.task_position:03d}.json",
                    encode_learning_position_result(position),
                )
            if type(result) is LearningSequenceFinished:
                encoded = encode_learning_sequence_finished(result)
                name = "sequence-finished.json"
            else:
                encoded = encode_learning_sequence_partial(result)
                name = "sequence-partial.json"
            self._exclusive(f"{run_root}/{name}", encoded)
        return LearningArtifactSeal(
            sha256=hashlib.sha256(encoded).hexdigest(),
            byte_count=len(encoded),
        )

    def append_diagnostic_activity(
        self,
        *,
        plan,
        task_position: int,
        attempt_number: int,
        observation: DiagnosticActivityObservation,
    ) -> None:
        if type(observation) is not DiagnosticActivityObservation:
            raise TypeError("diagnostic trace requires exact activity evidence")
        if type(task_position) is not int or task_position <= 0:
            raise ValueError("task_position must be a positive int")
        if type(attempt_number) is not int or attempt_number <= 0:
            raise ValueError("attempt_number must be a positive int")
        encoded = _canonical_jsonl_bytes(
            {
                "schema_version": "agent-memory-lab.learning-diagnostic-live-trace/v1",
                "artifact_kind": "diagnostic_activity",
                "run_id": plan.run_id,
                "task_position": task_position,
                "attempt_number": attempt_number,
                "sequence_number": observation.sequence_number,
                "source_sequence_number": observation.source_sequence_number,
                "observed_monotonic": observation.observed_monotonic,
                "source": observation.source.value,
                "kind": observation.kind.value,
                "trusted_progress_sequence_number": (observation.trusted_progress_sequence_number),
                "formal_score_allowed": False,
            }
        )
        destination = self._destination(
            f"runs/{plan.planned_ordinal:03d}/diagnostic-activity.jsonl"
        )
        with self._lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(destination, flags, 0o600)
            try:
                with os.fdopen(descriptor, "ab", closefd=False) as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                os.close(descriptor)
            self._fsync_directory(destination.parent)

    def append_diagnostic_control(
        self,
        *,
        plan,
        task_position: int,
        attempt_number: int,
        evidence: DiagnosticControlStepEvidence,
    ) -> None:
        if type(evidence) is not DiagnosticControlStepEvidence:
            raise TypeError("diagnostic control trace requires exact step evidence")
        if type(task_position) is not int or task_position <= 0:
            raise ValueError("task_position must be a positive int")
        if type(attempt_number) is not int or attempt_number <= 0:
            raise ValueError("attempt_number must be a positive int")
        payload = {
            "schema_version": ("agent-memory-lab.learning-diagnostic-control-trace/v1"),
            "artifact_kind": "diagnostic_control",
            "run_id": plan.run_id,
            "task_position": task_position,
            "attempt_number": attempt_number,
            "step": evidence.step.value,
            "status": evidence.status.value,
            "started_monotonic": evidence.started_monotonic,
            "deadline_monotonic": evidence.deadline_monotonic,
            "ended_monotonic": evidence.ended_monotonic,
            "formal_score_allowed": False,
        }
        if evidence.agent_close_failure is not None:
            failure = evidence.agent_close_failure
            payload["agent_close_failure"] = {
                "category": failure.category.value,
                "failed_operation": failure.failed_operation.value,
                "failure_reason": (
                    None if failure.failure_reason is None else failure.failure_reason.value
                ),
                "completed_operation_count": failure.completed_operation_count,
            }
        encoded = _canonical_jsonl_bytes(payload)
        destination = self._destination(f"runs/{plan.planned_ordinal:03d}/diagnostic-control.jsonl")
        with self._lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(destination, flags, 0o600)
            try:
                with os.fdopen(descriptor, "ab", closefd=False) as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                os.close(descriptor)
            self._fsync_directory(destination.parent)

    def append_capture_activity(
        self,
        *,
        plan,
        task_position: int,
        observation: DiagnosticActivityObservation,
    ) -> None:
        if type(observation) is not DiagnosticActivityObservation:
            raise TypeError("capture trace requires exact activity evidence")
        if type(task_position) is not int or task_position <= 0:
            raise ValueError("task_position must be a positive int")
        encoded = _canonical_jsonl_bytes(
            {
                "schema_version": "agent-memory-lab.learning-capture-live-trace/v1",
                "artifact_kind": "capture_activity",
                "run_id": plan.run_id,
                "task_position": task_position,
                "sequence_number": observation.sequence_number,
                "source_sequence_number": observation.source_sequence_number,
                "observed_monotonic": observation.observed_monotonic,
                "source": observation.source.value,
                "kind": observation.kind.value,
                "trusted_progress_sequence_number": (observation.trusted_progress_sequence_number),
                "formal_score_allowed": False,
            }
        )
        destination = self._destination(f"runs/{plan.planned_ordinal:03d}/capture-activity.jsonl")
        with self._lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(destination, flags, 0o600)
            try:
                with os.fdopen(descriptor, "ab", closefd=False) as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                os.close(descriptor)
            self._fsync_directory(destination.parent)

    def append_position_lifecycle(
        self,
        *,
        plan,
        task_position: int,
        observation: LearningLifecycleObservation,
    ) -> None:
        if type(observation) is not LearningLifecycleObservation:
            raise TypeError("position lifecycle trace requires exact observation")
        if type(task_position) is not int or task_position <= 0:
            raise ValueError("task_position must be a positive int")
        encoded = _canonical_jsonl_bytes(
            {
                "schema_version": ("agent-memory-lab.learning-position-lifecycle-trace/v2"),
                "artifact_kind": "position_lifecycle",
                "run_id": plan.run_id,
                "task_position": task_position,
                "sequence_number": observation.sequence_number,
                "observed_monotonic": observation.observed_monotonic,
                "stage": observation.stage.value,
                "status": observation.status.value,
                "reason": (
                    None if observation.reason is None else observation.reason.value
                ),
                "formal_score_allowed": False,
            }
        )
        destination = self._destination(f"runs/{plan.planned_ordinal:03d}/position-lifecycle.jsonl")
        with self._lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            descriptor = os.open(destination, flags, 0o600)
            try:
                with os.fdopen(descriptor, "ab", closefd=False) as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                os.close(descriptor)
            self._fsync_directory(destination.parent)

    def publish_learning_status(
        self,
        *,
        protocol_manifest_bytes: bytes,
        results: tuple[LearningSequenceResult, ...],
    ) -> None:
        status = build_learning_execution_status(
            manifest_bytes=protocol_manifest_bytes,
            results=results,
        )
        self._replace("learning-execution-status.json", encode_learning_execution_status(status))

    def publish_dispatch_status(
        self,
        *,
        production_manifest_sha256: str,
        states: tuple[LearningProductionRunPublicState, ...],
        failures: tuple[LearningProductionDispatchFailure, ...],
    ) -> None:
        payload = {
            "schema_version": "agent-memory-lab.learning-production-status/v2",
            "production_manifest_sha256": production_manifest_sha256,
            "runs": [_run_state_payload(item) for item in states],
            "failures": [
                {
                    "run_id": item.run_id,
                    "lane_id": item.lane_id,
                    "reason": item.reason.value,
                }
                for item in failures
            ],
            "formal_score_allowed": False,
        }
        self._replace("dispatch-status.json", _canonical_bytes(payload))

    def publish_report(self, report: LearningExperimentReport) -> None:
        self._exclusive("non-formal-learning-report.json", _encode_report(report))

    def _exclusive(self, relative: str, encoded: bytes) -> None:
        destination = self._destination(relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(destination, flags, 0o600)
        try:
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(descriptor)
        self._fsync_directory(destination.parent)

    def _replace(self, relative: str, encoded: bytes) -> None:
        destination = self._destination(relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(
            f".{destination.name}.tmp-{threading.get_ident()}-{time.monotonic_ns()}"
        )
        self._exclusive(str(temporary.relative_to(self._root)), encoded)
        os.replace(temporary, destination)
        self._fsync_directory(destination.parent)

    def _destination(self, relative: str) -> Path:
        if type(relative) is not str or not relative or relative.startswith("/"):
            raise ValueError("artifact relative path is invalid")
        destination = self._root.joinpath(*relative.split("/"))
        if ".." in destination.relative_to(self._root).parts:
            raise ValueError("artifact path cannot escape its root")
        return destination

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class LearningProductionDispatcher:
    """Execute the exact admitted matrix with one FIFO worker per provider lane."""

    def __init__(
        self,
        *,
        production_manifest_bytes: bytes,
        suite_bytes: bytes,
        expanded_suite: ExpandedBenchmarkSuite,
        runtime: FormalRuntimeBindings,
        artifact_root: Path,
        transient_root: Path,
        authorized_manifest_sha256: str,
        now_utc,
        pause_signal: threading.Event | None = None,
        run_executor: Callable[..., LearningSequenceResult] | None = None,
    ) -> None:
        if type(production_manifest_bytes) is not bytes:
            raise TypeError("production_manifest_bytes must be exact bytes")
        if type(suite_bytes) is not bytes:
            raise TypeError("suite_bytes must be exact bytes")
        observed_sha256 = hashlib.sha256(production_manifest_bytes).hexdigest()
        if type(authorized_manifest_sha256) is not str or not hmac.compare_digest(
            observed_sha256, authorized_manifest_sha256
        ):
            raise ValueError("exact production manifest authorization is absent")
        manifest = decode_learning_production_manifest(production_manifest_bytes)
        require_current_learning_production_admission(manifest, now_utc=now_utc)
        if manifest.execution_adapter != canonical_learning_execution_adapter_binding():
            raise ValueError("production execution adapter binding drifted")
        if (
            type(expanded_suite) is not ExpandedBenchmarkSuite
            or type(expanded_suite.suite) is not LearningBenchmarkSuite
        ):
            raise ValueError("expanded_suite must be the exact learning suite")
        if expanded_suite.is_subset:
            raise ValueError("production dispatch requires the full learning suite")
        if (
            hashlib.sha256(suite_bytes).hexdigest()
            != manifest.protocol_manifest.suite_content_sha256
        ):
            raise ValueError("learning suite bytes drifted from the production manifest")
        expected_scenarios = tuple(
            scenario.scenario_id for scenario in expanded_suite.repository_scenarios
        )
        observed_scenarios = tuple(
            dict.fromkeys(run.scenario_id for run in manifest.protocol_manifest.runs)
        )
        if set(expected_scenarios) != set(observed_scenarios):
            raise ValueError("expanded RepositoryScenario cover drifted from the manifest")
        scenario_by_id = {
            scenario.scenario_id: scenario for scenario in expanded_suite.repository_scenarios
        }
        for run in manifest.protocol_manifest.runs:
            scenario = scenario_by_id[run.scenario_id]
            if tuple(position.coding_task_id for position in run.positions) != tuple(
                task.coding_task_id for task in scenario.coding_tasks
            ):
                raise ValueError("expanded CodingTask cover drifted from the manifest")
        if type(runtime) is not FormalRuntimeBindings:
            raise ValueError("runtime must be exact FormalRuntimeBindings")
        if (
            not isinstance(artifact_root, Path)
            or not isinstance(transient_root, Path)
            or not artifact_root.is_absolute()
            or not transient_root.is_absolute()
        ):
            raise ValueError("artifact and transient roots must be absolute Paths")
        if artifact_root.exists() or transient_root.exists():
            raise ValueError("artifact and transient roots must both be new")
        if artifact_root == transient_root:
            raise ValueError("public artifacts and private transients must be separate")
        self._manifest_bytes = production_manifest_bytes
        self._manifest_sha256 = observed_sha256
        self._manifest = manifest
        self._protocol_bytes = encode_learning_protocol_manifest(manifest.protocol_manifest)
        self._expanded_suite = expanded_suite
        self._runtime = runtime
        self._artifact_root = artifact_root
        self._transient_root = transient_root
        # Admission closure and emergency cancellation have different meanings.
        # A continuation-safe scoreless Partial temporarily gates new starts until
        # cleanup and publication complete. An unsafe Partial closes admission,
        # while an unsafe lifecycle failure (or external stop) may also cancel work
        # already in flight.
        self._admission_closed = threading.Event()
        self._emergency_cancel_signal = pause_signal or threading.Event()
        self._run_executor = run_executor or self._execute_run
        self._validate_runtime_binding()

    def execute(self) -> LearningProductionDispatchResult:
        writer = _SafeArtifactWriter(
            root=self._artifact_root,
            production_manifest_bytes=self._manifest_bytes,
            protocol_manifest_bytes=self._protocol_bytes,
        )
        self._transient_root.mkdir(parents=True, exist_ok=False)
        lock = threading.Lock()
        admission_condition = threading.Condition(lock)
        safe_partial_finalizations = 0
        results: dict[str, LearningSequenceResult] = {}
        seals: dict[str, LearningArtifactSeal] = {}
        started: set[str] = set()
        failures: list[LearningProductionDispatchFailure] = []

        def request_emergency_cancel() -> None:
            self._admission_closed.set()
            self._emergency_cancel_signal.set()

        def snapshot_states() -> tuple[LearningProductionRunPublicState, ...]:
            return tuple(
                _build_run_state(
                    plan=plan,
                    lane_id=_lane_id_for_run(self._manifest, plan.run_id),
                    started=plan.run_id in started,
                    result=results.get(plan.run_id),
                    result_seal=seals.get(plan.run_id),
                    failure=next(
                        (item for item in failures if item.run_id == plan.run_id),
                        None,
                    ),
                )
                for plan in self._manifest.protocol_manifest.runs
            )

        def publish_status() -> None:
            ordered_results = _ordered_results(self._manifest, results)
            writer.publish_learning_status(
                protocol_manifest_bytes=self._protocol_bytes,
                results=ordered_results,
            )
            writer.publish_dispatch_status(
                production_manifest_sha256=self._manifest_sha256,
                states=snapshot_states(),
                failures=tuple(failures),
            )

        with lock:
            publish_status()

        def lane_worker(lane) -> None:
            nonlocal safe_partial_finalizations
            for run_id in lane.ordered_run_ids:
                plan = next(
                    item for item in self._manifest.protocol_manifest.runs if item.run_id == run_id
                )
                with admission_condition:
                    while (
                        safe_partial_finalizations
                        and not self._admission_closed.is_set()
                        and not self._emergency_cancel_signal.is_set()
                    ):
                        admission_condition.wait(timeout=0.1)
                    if self._admission_closed.is_set() or self._emergency_cancel_signal.is_set():
                        return
                    started.add(run_id)
                    publish_status()
                run_root = self._transient_root / f"run-{plan.planned_ordinal:03d}"
                cleanup_commands: list[EnvironmentCleanupCommand] = []
                live_trace_failed = threading.Event()
                continuation_safe_partial = False

                def publish_diagnostic_activity(
                    task_position: int,
                    attempt_number: int,
                    observation: DiagnosticActivityObservation,
                ) -> None:
                    if live_trace_failed.is_set():
                        return
                    try:
                        writer.append_diagnostic_activity(
                            plan=plan,
                            task_position=task_position,
                            attempt_number=attempt_number,
                            observation=observation,
                        )
                    except BaseException:
                        live_trace_failed.set()

                def publish_diagnostic_control(
                    task_position: int,
                    attempt_number: int,
                    evidence: DiagnosticControlStepEvidence,
                ) -> None:
                    if live_trace_failed.is_set():
                        return
                    try:
                        writer.append_diagnostic_control(
                            plan=plan,
                            task_position=task_position,
                            attempt_number=attempt_number,
                            evidence=evidence,
                        )
                    except BaseException:
                        live_trace_failed.set()

                def publish_capture_activity(
                    task_position: int,
                    observation: DiagnosticActivityObservation,
                ) -> None:
                    if live_trace_failed.is_set():
                        return
                    try:
                        writer.append_capture_activity(
                            plan=plan,
                            task_position=task_position,
                            observation=observation,
                        )
                    except BaseException:
                        live_trace_failed.set()

                def publish_position_lifecycle(
                    task_position: int,
                    observation: LearningLifecycleObservation,
                ) -> None:
                    if live_trace_failed.is_set():
                        return
                    try:
                        writer.append_position_lifecycle(
                            plan=plan,
                            task_position=task_position,
                            observation=observation,
                        )
                    except BaseException:
                        live_trace_failed.set()

                try:
                    result = self._run_executor(
                        plan=plan,
                        run_root=run_root,
                        pause_signal=self._emergency_cancel_signal,
                        register_cleanup=cleanup_commands.append,
                        diagnostic_activity_observer=publish_diagnostic_activity,
                        diagnostic_control_observer=publish_diagnostic_control,
                        capture_activity_observer=publish_capture_activity,
                        position_lifecycle_observer=publish_position_lifecycle,
                    )
                    if type(result) not in (
                        LearningSequenceFinished,
                        LearningSequencePartial,
                    ):
                        raise TypeError("run executor returned an invalid result")
                    continuation_safe_partial = (
                        type(result) is LearningSequencePartial
                        and result.close_evidence is not None
                        and result.close_evidence.isolation_continuation_safe
                    )
                    if type(result) is LearningSequencePartial:
                        with admission_condition:
                            if continuation_safe_partial:
                                safe_partial_finalizations += 1
                            else:
                                self._admission_closed.set()
                    if live_trace_failed.is_set():
                        raise _LiveTracePublicationFailed
                except BaseException as error:
                    cleanup_safe = self._emergency_cleanup(tuple(cleanup_commands))
                    transient_safe = self._remove_transient(run_root)
                    if not cleanup_safe:
                        reason = LearningProductionDispatchFailureReason.EMERGENCY_CLEANUP
                    elif not transient_safe:
                        reason = LearningProductionDispatchFailureReason.TRANSIENT_CLEANUP
                    elif type(error) is _LearningEnvironmentCompositionFailed:
                        reason = LearningProductionDispatchFailureReason.ENVIRONMENT_COMPOSITION
                    elif type(error) is _LiveTracePublicationFailed:
                        reason = LearningProductionDispatchFailureReason.EVIDENCE_PUBLICATION
                    else:
                        reason = LearningProductionDispatchFailureReason.RUN_EXECUTION
                    with admission_condition:
                        if continuation_safe_partial:
                            safe_partial_finalizations -= 1
                            admission_condition.notify_all()
                        failures.append(
                            LearningProductionDispatchFailure(
                                run_id=run_id,
                                lane_id=lane.lane_id,
                                reason=reason,
                            )
                        )
                        request_emergency_cancel()
                        publish_status()
                    return
                if type(result) is LearningSequencePartial and not self._emergency_cleanup(
                    tuple(cleanup_commands)
                ):
                    with admission_condition:
                        if continuation_safe_partial:
                            safe_partial_finalizations -= 1
                            admission_condition.notify_all()
                        failures.append(
                            LearningProductionDispatchFailure(
                                run_id=run_id,
                                lane_id=lane.lane_id,
                                reason=(LearningProductionDispatchFailureReason.EMERGENCY_CLEANUP),
                            )
                        )
                        request_emergency_cancel()
                        publish_status()
                    self._remove_transient(run_root)
                    return
                try:
                    seal = writer.write_result(plan, result)
                except BaseException:
                    self._remove_transient(run_root)
                    with admission_condition:
                        if continuation_safe_partial:
                            safe_partial_finalizations -= 1
                            admission_condition.notify_all()
                        failures.append(
                            LearningProductionDispatchFailure(
                                run_id=run_id,
                                lane_id=lane.lane_id,
                                reason=(
                                    LearningProductionDispatchFailureReason.EVIDENCE_PUBLICATION
                                ),
                            )
                        )
                        request_emergency_cancel()
                        publish_status()
                    return
                if not self._remove_transient(run_root):
                    with admission_condition:
                        if continuation_safe_partial:
                            safe_partial_finalizations -= 1
                            admission_condition.notify_all()
                        failures.append(
                            LearningProductionDispatchFailure(
                                run_id=run_id,
                                lane_id=lane.lane_id,
                                reason=(LearningProductionDispatchFailureReason.TRANSIENT_CLEANUP),
                            )
                        )
                        request_emergency_cancel()
                        publish_status()
                    return
                with admission_condition:
                    results[run_id] = result
                    seals[run_id] = seal
                    publish_status()
                    if continuation_safe_partial:
                        safe_partial_finalizations -= 1
                        admission_condition.notify_all()
                if type(result) is LearningSequencePartial and not continuation_safe_partial:
                    return

        try:
            maximum_workers = (
                self._manifest.protocol_manifest.lane_protocol.max_concurrent_benchmark_runs
            )
            with ThreadPoolExecutor(
                max_workers=maximum_workers,
                thread_name_prefix="learning-production-lane",
            ) as pool:
                futures = [
                    pool.submit(lane_worker, lane)
                    for lane in self._manifest.protocol_manifest.lane_protocol.lanes
                ]
                for future in futures:
                    future.result()
        except KeyboardInterrupt:
            request_emergency_cancel()
            with lock:
                failures.append(
                    LearningProductionDispatchFailure(
                        run_id=None,
                        lane_id=None,
                        reason=LearningProductionDispatchFailureReason.INTERRUPTED,
                    )
                )
                publish_status()

        ordered = _ordered_results(self._manifest, results)
        report = None
        if (
            not failures
            and len(ordered) == len(self._manifest.protocol_manifest.runs)
            and all(type(item) is LearningSequenceFinished for item in ordered)
        ):
            report = summarize_learning_experiment(
                self._manifest.protocol_manifest,
                ordered,
            )
            writer.publish_report(report)
        if self._transient_root.exists() and not any(self._transient_root.iterdir()):
            self._transient_root.rmdir()
        return LearningProductionDispatchResult(
            production_manifest_sha256=self._manifest_sha256,
            artifact_root=writer.root,
            results=ordered,
            states=snapshot_states(),
            failures=tuple(failures),
            report=report,
        )

    def _execute_run(
        self,
        *,
        plan,
        run_root: Path,
        pause_signal: threading.Event,
        register_cleanup: Callable[[EnvironmentCleanupCommand], None],
        diagnostic_activity_observer: Callable[[int, int, DiagnosticActivityObservation], None],
        diagnostic_control_observer: Callable[[int, int, DiagnosticControlStepEvidence], None],
        capture_activity_observer: Callable[[int, DiagnosticActivityObservation], None],
        position_lifecycle_observer: Callable[[int, LearningLifecycleObservation], None],
    ) -> LearningSequenceResult:
        scenario = next(
            item
            for item in self._expanded_suite.repository_scenarios
            if item.scenario_id == plan.scenario_id
        )
        agent_runtime = next(
            item for item in self._runtime.agents if item.coding_agent_id == plan.coding_agent_id
        )
        mechanism_factory = next(
            item
            for item in self._runtime.memory_mechanisms
            if item.mechanism_id == plan.mechanism_id
        )
        construction = self._runtime.execution_environment_runtime.construction_spec
        evaluator = construction.evaluator
        if type(evaluator) is not ExecutionEvaluatorCatalogBinding:
            raise ValueError("learning-v1 requires a frozen evaluator catalog")
        profile = next(
            item
            for item in build_learning_gateway_profile_set(construction)
            if item.diagnostic.coding_agent_id == plan.coding_agent_id
        )
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        runtime_factory = self._runtime.execution_environment_runtime
        if type(runtime_factory) is not ProductionDockerExecutionEnvironmentRuntime:
            raise ValueError("learning-v1 requires the production Docker runtime")
        try:
            environment = runtime_factory.create_learning(
                LearningRunEnvironmentRequest(
                    run_id=plan.run_id,
                    coding_agent_id=plan.coding_agent_id,
                    scenario=scenario,
                    agent_image=agent_runtime.image,
                    evaluator_catalog=evaluator.catalog,
                    learning_gateway_profiles=profile,
                    register_secret_values=secret_filter.register_secret_values,
                    register_owned_secret_values=(secret_filter.register_owned_secret_values),
                    secret_registry=(secret_filter.credential_secret_registry_capability()),
                    register_environment_cleanup=register_cleanup,
                )
            )
        except BaseException:
            raise _LearningEnvironmentCompositionFailed from None
        policies = resolve_learning_production_policies(self._expanded_suite)
        source = ProductionLearningPositionSourceFactory(
            run_plan=plan,
            scenario=scenario,
            agent_runtime=agent_runtime,
            memory_mechanism=mechanism_factory.create(),
            execution_environment=environment,
            evaluator_catalog=evaluator.catalog,
            work_root=run_root,
            policies=policies,
            learning_policies=resolve_learning_suite_policies(self._expanded_suite.suite),
            pause_signal=pause_signal,
            lifecycle_observer=position_lifecycle_observer,
            capture_activity_observer=capture_activity_observer,
        )
        adapters = source.build_adapters()
        return LearningEvaluationRunner(
            protocol_manifest=self._manifest.protocol_manifest,
            run_id=plan.run_id,
            session_factory=adapters.session_factory,
            evaluator=adapters.evaluator,
            diagnostic_activity_observer=diagnostic_activity_observer,
            diagnostic_control_observer=diagnostic_control_observer,
            diagnostic_supervision_checkpoint_interval_seconds=(
                LEARNING_DIAGNOSTIC_SUPERVISION_CHECKPOINT_INTERVAL_SECONDS
            ),
        ).run()

    def _emergency_cleanup(
        self,
        commands: tuple[EnvironmentCleanupCommand, ...],
    ) -> bool:
        if not commands:
            return True
        result = execute_environment_cleanup_commands(
            commands,
            resolved_timeout_seconds=(
                self._manifest.protocol_manifest.phase_deadline_policy.environment_close_timeout_seconds
            ),
        )
        return result.continuation_safe

    @staticmethod
    def _remove_transient(run_root: Path) -> bool:
        try:
            remove_learning_transient_tree(run_root)
        except BaseException:
            return False
        return not run_root.exists()

    def _validate_runtime_binding(self) -> None:
        if self._manifest.agent_adapters != canonical_learning_agent_adapter_bindings():
            raise ValueError("learning Agent adapter binding drifted")
        if self._manifest.evaluator_adapter != canonical_learning_evaluator_adapter_binding(
            self._runtime.execution_environment_runtime.construction_spec
        ):
            raise ValueError("learning evaluator adapter binding drifted")
        expected_agents = self._manifest.protocol_manifest.coding_agent_ids
        if tuple(item.coding_agent_id for item in self._runtime.agents) != expected_agents:
            raise ValueError("production runtime CodingAgent cover drifted")
        expected_mechanisms = {run.mechanism_id for run in self._manifest.protocol_manifest.runs}
        if {item.mechanism_id for item in self._runtime.memory_mechanisms} != expected_mechanisms:
            raise ValueError("production runtime mechanism cover drifted")


def _lane_id_for_run(manifest: LearningProductionManifest, run_id: str) -> str:
    return next(
        lane.lane_id
        for lane in manifest.protocol_manifest.lane_protocol.lanes
        if run_id in lane.ordered_run_ids
    )


def _ordered_results(
    manifest: LearningProductionManifest,
    results: dict[str, LearningSequenceResult],
) -> tuple[LearningSequenceResult, ...]:
    return tuple(
        results[plan.run_id] for plan in manifest.protocol_manifest.runs if plan.run_id in results
    )


def _build_run_state(
    *,
    plan,
    lane_id: str,
    started: bool,
    result: LearningSequenceResult | None,
    result_seal: LearningArtifactSeal | None,
    failure: LearningProductionDispatchFailure | None,
) -> LearningProductionRunPublicState:
    positions = ()
    partial = type(result) is LearningSequencePartial
    completed = type(result) is LearningSequenceFinished
    if type(result) is LearningSequenceFinished:
        positions = result.positions
    elif type(result) is LearningSequencePartial:
        positions = result.completed_positions
    solved = sum(position.verdict.value == "solved" for position in positions)
    return LearningProductionRunPublicState(
        run_id=plan.run_id,
        planned_ordinal=plan.planned_ordinal,
        lane_id=lane_id,
        planned=True,
        started=started,
        completed=completed,
        partial=partial,
        not_started=not started,
        completed_position_count=len(positions),
        solved_position_count=solved,
        unsolved_position_count=len(positions) - solved,
        typed_failure_reason=(
            failure.reason
            if failure is not None
            else (result.failure_code if type(result) is LearningSequencePartial else None)
        ),
        observability=(
            None if result is None else build_learning_run_observability_projection(result)
        ),
        result_seal=result_seal,
    )


def _run_state_payload(state: LearningProductionRunPublicState) -> dict[str, object]:
    return {
        "run_id": state.run_id,
        "planned_ordinal": state.planned_ordinal,
        "lane_id": state.lane_id,
        "planned": state.planned,
        "started": state.started,
        "completed": state.completed,
        "partial": state.partial,
        "not_started": state.not_started,
        "completed_position_count": state.completed_position_count,
        "solved_position_count": state.solved_position_count,
        "unsolved_position_count": state.unsolved_position_count,
        "typed_failure_reason": (
            None if state.typed_failure_reason is None else state.typed_failure_reason.value
        ),
        "observability": (
            None
            if state.observability is None
            else learning_run_observability_payload(state.observability)
        ),
        "result_seal": (
            None
            if state.result_seal is None
            else {
                "sha256": state.result_seal.sha256,
                "byte_count": state.result_seal.byte_count,
            }
        ),
    }


def _encode_report(report: LearningExperimentReport) -> bytes:
    return _canonical_bytes(
        {
            "schema_version": "agent-memory-lab.learning-experiment-report/v1",
            "manifest_sha256": report.manifest_sha256,
            "completed_run_count": report.completed_run_count,
            "schedule_scope": report.schedule_scope.value,
            "method_groups": [_method_performance_payload(group) for group in report.method_groups],
            "protocol_complete": report.protocol_complete,
            "formal_score_allowed": False,
        }
    )


def _method_performance_payload(
    group: LearningMethodPerformance,
) -> dict[str, object]:
    return {field.name: getattr(group, field.name) for field in fields(group)}


def _canonical_bytes(payload: dict[str, object]) -> bytes:
    return (
        json.dumps(
            payload,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _canonical_jsonl_bytes(payload: dict[str, object]) -> bytes:
    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
