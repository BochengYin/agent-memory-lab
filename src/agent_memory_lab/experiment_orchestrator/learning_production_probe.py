"""Fresh provider-backed learning phase probe with sanitized retained evidence."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from math import isfinite
from pathlib import Path

from agent_memory_lab.cli.build_application import (
    ExecutionEvaluatorCatalogBinding,
    FormalRuntimeBindings,
)
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    CandidateCompleted,
    DiagnosticExecutionFailed,
    DiagnosticStopBlocked,
    DiagnosticStopped,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationCompleted,
    LearningOperationFailed,
    LearningOperationStopped,
    LearningOperationStopBlocked,
    LearningOperationPhase,
    LearningOperationSupervisor,
)
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningCaptureOperation,
    DockerLearningDiagnosticOperation,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_fresh_learning_runtime_evidence,
    build_learning_gateway_profile_set,
)
from agent_memory_lab.implementations.agents.claude_code.learning_declared_gateway import (
    CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
    CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.implementations.execution.production_docker import (
    ProductionDockerExecutionEnvironment,
)
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
    CodingAgentError,
)
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironmentOpenError,
    ExecutionEnvironmentError,
)
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
    OpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningOpenCodingTaskEnvironmentRequest,
    decode_learning_fresh_runtime_evidence,
    encode_learning_fresh_runtime_evidence,
)
from agent_memory_lab.models.learning_protocol import LearningEvaluationPolicy
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainStore,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from agent_memory_lab.models.run_records import EnvironmentResourceDisposition


class LearningRuntimeProbeFailure(StrEnum):
    COMPOSITION = "composition"
    ENVIRONMENT_OPEN = "environment_open"
    ENVIRONMENT_OPEN_NOT_CREATED = "environment_open_not_created"
    ENVIRONMENT_OPEN_DESTROYED = "environment_open_destroyed"
    ENVIRONMENT_OPEN_DESTRUCTION_UNPROVEN = "environment_open_destruction_unproven"
    ENVIRONMENT_OPEN_ADAPTER = "environment_open_adapter"
    SESSION_START = "session_start"
    DIAGNOSTIC_AGENT_TRANSPORT = "diagnostic_agent_transport"
    DIAGNOSTIC_AGENT_OUTPUT = "diagnostic_agent_output"
    DIAGNOSTIC_SESSION_CONTINUITY = "diagnostic_session_continuity"
    DIAGNOSTIC_ENVIRONMENT = "diagnostic_environment"
    DIAGNOSTIC_ADAPTER = "diagnostic_adapter"
    DIAGNOSTIC_LIVENESS = "diagnostic_liveness"
    DIAGNOSTIC_CLEANUP = "diagnostic_cleanup"
    CAPTURE = "capture"
    CAPTURE_CANCELLATION_COMPLETED_EARLY = "capture_cancellation_completed_early"
    CAPTURE_CANCELLATION_OPERATION_FAILED = "capture_cancellation_operation_failed"
    CAPTURE_CANCELLATION_STOP_BLOCKED = "capture_cancellation_stop_blocked"
    CAPTURE_CANCELLATION_EVIDENCE = "capture_cancellation_evidence"
    SESSION_CONTINUITY = "session_continuity"
    CLOSE = "close"
    CLOSE_CREDENTIAL_SOURCE_UNCERTAIN = "close_credential_source_uncertain"
    CLOSE_CREDENTIAL_SOURCE_NOT_ADMITTED = "close_credential_source_not_admitted"
    CLOSE_CREDENTIAL_SOURCE_DEADLINE = "close_credential_source_deadline"
    CLOSE_CREDENTIAL_SOURCE_PRECONDITION = "close_credential_source_precondition"
    CLOSE_CREDENTIAL_SOURCE_UNEXPECTED = "close_credential_source_unexpected"
    CLOSE_CONTAINER_UNPROVEN = "close_container_unproven"
    CLOSE_SESSION_STATE_UNPROVEN = "close_session_state_unproven"
    CLOSE_CREDENTIAL_SOURCE_UNPROVEN = "close_credential_source_unproven"
    CLOSE_SIDECAR_UNPROVEN = "close_sidecar_unproven"
    CLOSE_GATEWAY_UNPROVEN = "close_gateway_unproven"
    CLOSE_DEADLINE = "close_deadline"
    CLOSE_DESTRUCTION_UNPROVEN = "close_destruction_unproven"
    EVIDENCE = "evidence"


class LearningRuntimeProbeError(RuntimeError):
    def __init__(
        self,
        *,
        coding_agent_id: str,
        failure: LearningRuntimeProbeFailure,
    ) -> None:
        self.coding_agent_id = coding_agent_id
        self.failure = failure
        super().__init__(f"learning runtime probe failed: {coding_agent_id}:{failure.value}")


@dataclass(frozen=True)
class LearningRuntimeProbeResult:
    fresh_runtime_evidence_bytes: tuple[bytes, ...]
    diagnostic_duration_seconds: tuple[tuple[str, float], ...]
    capture_duration_seconds: tuple[tuple[str, float], ...]
    capture_cancellation_evidence_bytes: tuple[bytes, ...] = ()


LEARNING_CAPTURE_CANCELLATION_PROBE_TIMEOUT_SECONDS = 20


@dataclass(frozen=True)
class LearningCaptureCancellationProbeEvidence:
    """Canonical payload-free proof of one real capture deadline stop."""

    schema_version: int
    evidence_id: str
    coding_agent_id: str
    phase: str
    absolute_timeout_seconds: int
    clock_domain_id: str
    duration_seconds: float
    stop_lifecycle_evidence_id: str
    control_step_statuses: tuple[tuple[str, str], ...]
    control_step_durations_seconds: tuple[tuple[str, float], ...]
    activity_observation_count: int
    trusted_progress_count: int
    agent_write_grant_revoked: bool
    agent_process_quiescent: bool
    agent_streams_drained: bool
    credential_payload_persisted: bool
    provider_payload_persisted: bool
    collected_at_utc: datetime
    passed: bool

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("cancellation evidence schema_version must be 1")
        if type(self.evidence_id) is not str or not self.evidence_id:
            raise ValueError("cancellation evidence_id must be non-empty")
        if self.coding_agent_id not in ("claude-code", "codex"):
            raise ValueError("cancellation evidence CodingAgent is unsupported")
        if self.phase != LearningOperationPhase.CAPTURE.value:
            raise ValueError("cancellation evidence must describe capture")
        for name in ("clock_domain_id", "stop_lifecycle_evidence_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be non-empty")
        if type(self.absolute_timeout_seconds) is not int or self.absolute_timeout_seconds <= 0:
            raise ValueError("cancellation absolute timeout must be a positive int")
        if (
            isinstance(self.duration_seconds, bool)
            or not isinstance(self.duration_seconds, (int, float))
            or not isfinite(self.duration_seconds)
            or self.duration_seconds != float(self.absolute_timeout_seconds)
        ):
            raise ValueError("cancellation duration must exactly reach its deadline")
        expected_steps = ("cancel", "stop", "reap", "drain")
        if type(self.control_step_statuses) is not tuple:
            raise ValueError("cancellation control statuses must be a tuple")
        if tuple(step for step, _ in self.control_step_statuses) != expected_steps:
            raise ValueError("cancellation controls must retain canonical order")
        if any(status != "completed" for _, status in self.control_step_statuses):
            raise ValueError("cancellation controls must all complete")
        if type(self.control_step_durations_seconds) is not tuple:
            raise ValueError("cancellation control timings must be a tuple")
        if tuple(step for step, _ in self.control_step_durations_seconds) != expected_steps:
            raise ValueError("cancellation control timings must retain canonical order")
        if any(
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not isfinite(duration)
            or duration < 0
            for _, duration in self.control_step_durations_seconds
        ):
            raise ValueError("cancellation control durations must be finite and non-negative")
        for name in ("activity_observation_count", "trusted_progress_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        for name in (
            "agent_write_grant_revoked",
            "agent_process_quiescent",
            "agent_streams_drained",
            "credential_payload_persisted",
            "provider_payload_persisted",
            "passed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if not (
            self.agent_write_grant_revoked
            and self.agent_process_quiescent
            and self.agent_streams_drained
            and not self.credential_payload_persisted
            and not self.provider_payload_persisted
            and self.passed
        ):
            raise ValueError("cancellation evidence cannot admit an unsafe stop")
        if (
            not isinstance(self.collected_at_utc, datetime)
            or self.collected_at_utc.tzinfo is None
            or self.collected_at_utc.utcoffset() is None
        ):
            raise ValueError("cancellation collected_at_utc must be timezone-aware")


def project_learning_capture_cancellation_probe_evidence(
    *,
    coding_agent_id: str,
    supervision: object,
    operation: object,
    absolute_timeout_seconds: int,
    collected_at_utc: datetime,
) -> LearningCaptureCancellationProbeEvidence:
    """Fail closed unless the deadline and all four real controls were proven."""

    if type(supervision) is not LearningOperationStopped:
        raise ValueError("capture cancellation did not stop safely at its deadline")
    if supervision.phase is not LearningOperationPhase.CAPTURE:
        raise ValueError("capture cancellation supervision phase drifted")
    if supervision.deadline_monotonic - supervision.started_monotonic != float(
        absolute_timeout_seconds
    ):
        raise ValueError("capture cancellation deadline differs from the probe")
    phase_evidence = getattr(operation, "phase_evidence", None)
    if type(phase_evidence) is not AgentPhaseEvidence:
        raise ValueError("capture cancellation lacks terminal Agent phase evidence")
    if (
        phase_evidence.exit_reason is not AgentPhaseExitReason.EXCEPTION
        or phase_evidence.grant_state is not AttemptGrantState.REVOKED
        or not phase_evidence.evidence_segment_sealed
        or not phase_evidence.environment_quiescent
        or phase_evidence.active_request_count_at_seal != 0
        or not phase_evidence.streams_drained
    ):
        raise ValueError("capture cancellation Agent phase close is unproven")
    lifecycle = supervision.lifecycle
    timestamp = collected_at_utc.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return LearningCaptureCancellationProbeEvidence(
        schema_version=1,
        evidence_id=f"capture-cancellation:{coding_agent_id}:{timestamp}",
        coding_agent_id=coding_agent_id,
        phase=LearningOperationPhase.CAPTURE.value,
        absolute_timeout_seconds=absolute_timeout_seconds,
        clock_domain_id=supervision.clock_domain_id,
        duration_seconds=(supervision.deadline_monotonic - supervision.started_monotonic),
        stop_lifecycle_evidence_id=lifecycle.evidence_id,
        control_step_statuses=tuple(
            (item.step.value, item.status.value) for item in lifecycle.steps
        ),
        control_step_durations_seconds=tuple(
            (item.step.value, item.ended_monotonic - item.started_monotonic)
            for item in lifecycle.steps
        ),
        activity_observation_count=len(supervision.activity_observations),
        trusted_progress_count=len(supervision.trusted_progress_events),
        agent_write_grant_revoked=True,
        agent_process_quiescent=True,
        agent_streams_drained=True,
        credential_payload_persisted=False,
        provider_payload_persisted=False,
        collected_at_utc=collected_at_utc.astimezone(UTC),
        passed=True,
    )


def encode_learning_capture_cancellation_probe_evidence(
    evidence: LearningCaptureCancellationProbeEvidence,
) -> bytes:
    if type(evidence) is not LearningCaptureCancellationProbeEvidence:
        raise TypeError("evidence must be LearningCaptureCancellationProbeEvidence")
    payload = {
        "schema_version": evidence.schema_version,
        "evidence_id": evidence.evidence_id,
        "coding_agent_id": evidence.coding_agent_id,
        "phase": evidence.phase,
        "absolute_timeout_seconds": evidence.absolute_timeout_seconds,
        "clock_domain_id": evidence.clock_domain_id,
        "duration_seconds": evidence.duration_seconds,
        "stop_lifecycle_evidence_id": evidence.stop_lifecycle_evidence_id,
        "control_step_statuses": [
            {"step": step, "status": status} for step, status in evidence.control_step_statuses
        ],
        "control_step_durations_seconds": [
            {"step": step, "duration_seconds": duration}
            for step, duration in evidence.control_step_durations_seconds
        ],
        "activity_observation_count": evidence.activity_observation_count,
        "trusted_progress_count": evidence.trusted_progress_count,
        "agent_write_grant_revoked": evidence.agent_write_grant_revoked,
        "agent_process_quiescent": evidence.agent_process_quiescent,
        "agent_streams_drained": evidence.agent_streams_drained,
        "credential_payload_persisted": evidence.credential_payload_persisted,
        "provider_payload_persisted": evidence.provider_payload_persisted,
        "collected_at_utc": evidence.collected_at_utc.astimezone(UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "passed": evidence.passed,
    }
    return (
        json.dumps(
            payload,
            sort_keys=True,
            indent=2,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")


def _diagnostic_failure(error: BaseException | None) -> LearningRuntimeProbeFailure:
    if type(error) is AgentSessionContinuityError:
        return LearningRuntimeProbeFailure.DIAGNOSTIC_SESSION_CONTINUITY
    if type(error) is AgentOutputParserError:
        return LearningRuntimeProbeFailure.DIAGNOSTIC_AGENT_OUTPUT
    if isinstance(error, AgentTransportError):
        return LearningRuntimeProbeFailure.DIAGNOSTIC_AGENT_TRANSPORT
    if isinstance(error, ExecutionEnvironmentError):
        return LearningRuntimeProbeFailure.DIAGNOSTIC_ENVIRONMENT
    if isinstance(error, CodingAgentError):
        return LearningRuntimeProbeFailure.DIAGNOSTIC_AGENT_OUTPUT
    return LearningRuntimeProbeFailure.DIAGNOSTIC_ADAPTER


def _environment_open_failure(error: BaseException) -> LearningRuntimeProbeFailure:
    if type(error) is not CodingTaskEnvironmentOpenError:
        return LearningRuntimeProbeFailure.ENVIRONMENT_OPEN_ADAPTER
    return {
        EnvironmentResourceDisposition.NOT_CREATED: (
            LearningRuntimeProbeFailure.ENVIRONMENT_OPEN_NOT_CREATED
        ),
        EnvironmentResourceDisposition.DESTROYED: (
            LearningRuntimeProbeFailure.ENVIRONMENT_OPEN_DESTROYED
        ),
        EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN: (
            LearningRuntimeProbeFailure.ENVIRONMENT_OPEN_DESTRUCTION_UNPROVEN
        ),
    }[error.resource_disposition]


def _close_failure(task_environment: object) -> LearningRuntimeProbeFailure:
    try:
        components = task_environment.last_destruction_component_evidence
    except BaseException:
        return LearningRuntimeProbeFailure.CLOSE_DESTRUCTION_UNPROVEN
    if not all(
        (
            components.extra_container_removed,
            components.unresolved_containers_removed,
            components.capture_container_removed,
            components.agent_container_removed,
        )
    ):
        return LearningRuntimeProbeFailure.CLOSE_CONTAINER_UNPROVEN
    if not all(
        (
            components.unresolved_volumes_removed,
            components.socket_volume_removed,
            components.home_state_volume_removed,
            components.credential_state_volume_removed,
        )
    ):
        return LearningRuntimeProbeFailure.CLOSE_SESSION_STATE_UNPROVEN
    if not components.credential_source_finalized:
        reason = getattr(
            task_environment,
            "_project_oauth_release_failure_reason",
            None,
        )
        return {
            "credential_state_uncertain": (
                LearningRuntimeProbeFailure.CLOSE_CREDENTIAL_SOURCE_UNCERTAIN
            ),
            "operation_not_admitted": (
                LearningRuntimeProbeFailure.CLOSE_CREDENTIAL_SOURCE_NOT_ADMITTED
            ),
            "release_deadline_exceeded": (
                LearningRuntimeProbeFailure.CLOSE_CREDENTIAL_SOURCE_DEADLINE
            ),
            "destruction_precondition_unproven": (
                LearningRuntimeProbeFailure.CLOSE_CREDENTIAL_SOURCE_PRECONDITION
            ),
            "unexpected_release_failure": (
                LearningRuntimeProbeFailure.CLOSE_CREDENTIAL_SOURCE_UNEXPECTED
            ),
        }.get(
            reason,
            LearningRuntimeProbeFailure.CLOSE_CREDENTIAL_SOURCE_UNPROVEN,
        )
    if not all(
        (
            components.mediator_container_removed,
            components.hook_dispatch_container_removed,
        )
    ):
        return LearningRuntimeProbeFailure.CLOSE_SIDECAR_UNPROVEN
    if not components.additional_resources_removed:
        return LearningRuntimeProbeFailure.CLOSE_GATEWAY_UNPROVEN
    if not components.close_deadline_satisfied:
        return LearningRuntimeProbeFailure.CLOSE_DEADLINE
    return LearningRuntimeProbeFailure.CLOSE_DESTRUCTION_UNPROVEN


@dataclass(frozen=True)
class LearningRuntimeProbeEvidenceSeal:
    relative_path: str
    sha256: str
    byte_count: int


def write_learning_runtime_probe_evidence(
    result: LearningRuntimeProbeResult,
    *,
    output_directory: Path,
) -> tuple[LearningRuntimeProbeEvidenceSeal, ...]:
    """Persist only canonical, provider-payload-free readiness evidence."""

    if type(result) is not LearningRuntimeProbeResult:
        raise TypeError("result must be a LearningRuntimeProbeResult")
    if not isinstance(output_directory, Path) or output_directory.exists():
        raise ValueError("output_directory must be a new Path")
    output_directory.mkdir(parents=True, exist_ok=False)
    seals = []
    for encoded in result.fresh_runtime_evidence_bytes:
        evidence = decode_learning_fresh_runtime_evidence(encoded)
        relative_path = f"{evidence.coding_agent_id}-{evidence.phase.value}.json"
        destination = output_directory / relative_path
        with destination.open("xb") as handle:
            handle.write(encoded)
        seals.append(
            LearningRuntimeProbeEvidenceSeal(
                relative_path=relative_path,
                sha256=hashlib.sha256(encoded).hexdigest(),
                byte_count=len(encoded),
            )
        )
    return tuple(seals)


def _decode_learning_capture_cancellation_probe_evidence(
    payload: object,
) -> LearningCaptureCancellationProbeEvidence:
    expected_fields = {
        "schema_version",
        "evidence_id",
        "coding_agent_id",
        "phase",
        "absolute_timeout_seconds",
        "clock_domain_id",
        "duration_seconds",
        "stop_lifecycle_evidence_id",
        "control_step_statuses",
        "control_step_durations_seconds",
        "activity_observation_count",
        "trusted_progress_count",
        "agent_write_grant_revoked",
        "agent_process_quiescent",
        "agent_streams_drained",
        "credential_payload_persisted",
        "provider_payload_persisted",
        "collected_at_utc",
        "passed",
    }
    try:
        if type(payload) is not dict or set(payload) != expected_fields:
            raise ValueError
        raw_statuses = payload["control_step_statuses"]
        raw_durations = payload["control_step_durations_seconds"]
        if (
            type(raw_statuses) is not list
            or any(
                type(item) is not dict or set(item) != {"step", "status"} for item in raw_statuses
            )
            or type(raw_durations) is not list
            or any(
                type(item) is not dict or set(item) != {"step", "duration_seconds"}
                for item in raw_durations
            )
        ):
            raise ValueError
        collected_at_utc = datetime.strptime(
            payload["collected_at_utc"],
            "%Y-%m-%dT%H:%M:%SZ",
        ).replace(tzinfo=UTC)
        return LearningCaptureCancellationProbeEvidence(
            schema_version=payload["schema_version"],
            evidence_id=payload["evidence_id"],
            coding_agent_id=payload["coding_agent_id"],
            phase=payload["phase"],
            absolute_timeout_seconds=payload["absolute_timeout_seconds"],
            clock_domain_id=payload["clock_domain_id"],
            duration_seconds=payload["duration_seconds"],
            stop_lifecycle_evidence_id=payload["stop_lifecycle_evidence_id"],
            control_step_statuses=tuple((item["step"], item["status"]) for item in raw_statuses),
            control_step_durations_seconds=tuple(
                (item["step"], item["duration_seconds"]) for item in raw_durations
            ),
            activity_observation_count=payload["activity_observation_count"],
            trusted_progress_count=payload["trusted_progress_count"],
            agent_write_grant_revoked=payload["agent_write_grant_revoked"],
            agent_process_quiescent=payload["agent_process_quiescent"],
            agent_streams_drained=payload["agent_streams_drained"],
            credential_payload_persisted=payload["credential_payload_persisted"],
            provider_payload_persisted=payload["provider_payload_persisted"],
            collected_at_utc=collected_at_utc,
            passed=payload["passed"],
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("cancellation evidence semantics are invalid") from None


def write_learning_runtime_cancellation_probe_evidence(
    result: LearningRuntimeProbeResult,
    *,
    output_directory: Path,
) -> tuple[LearningRuntimeProbeEvidenceSeal, ...]:
    """Persist only canonical payload-free capture-cancellation proof."""

    if type(result) is not LearningRuntimeProbeResult:
        raise TypeError("result must be a LearningRuntimeProbeResult")
    if not isinstance(output_directory, Path) or output_directory.exists():
        raise ValueError("output_directory must be a new Path")
    output_directory.mkdir(parents=True, exist_ok=False)
    seals = []
    for encoded in result.capture_cancellation_evidence_bytes:
        if type(encoded) is not bytes or not encoded or len(encoded) > 64 * 1024:
            raise ValueError("cancellation evidence bytes are invalid")
        try:
            payload = json.loads(encoded.decode("ascii"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("cancellation evidence JSON is invalid") from error
        evidence = _decode_learning_capture_cancellation_probe_evidence(payload)
        canonical = (
            json.dumps(
                payload,
                sort_keys=True,
                indent=2,
                ensure_ascii=True,
                allow_nan=False,
            )
            + "\n"
        ).encode("ascii")
        if canonical != encoded:
            raise ValueError("cancellation evidence bytes are not canonical")
        relative_path = f"{evidence.coding_agent_id}-capture-deadline-cancellation.json"
        destination = output_directory / relative_path
        with destination.open("xb") as handle:
            handle.write(encoded)
        seals.append(
            LearningRuntimeProbeEvidenceSeal(
                relative_path=relative_path,
                sha256=hashlib.sha256(encoded).hexdigest(),
                byte_count=len(encoded),
            )
        )
    return tuple(seals)


def run_learning_runtime_probe(
    *,
    runtime: FormalRuntimeBindings,
    policies: ResolvedPolicies,
    learning_policy: LearningEvaluationPolicy,
    work_root: Path,
    collected_at_utc: datetime,
    coding_agent_ids: tuple[str, ...] = ("claude-code", "codex"),
) -> LearningRuntimeProbeResult:
    """Exercise diagnostic then capture for selected canonical Agent lanes."""

    if type(runtime) is not FormalRuntimeBindings:
        raise TypeError("runtime must be FormalRuntimeBindings")
    if type(policies) is not ResolvedPolicies:
        raise TypeError("policies must be ResolvedPolicies")
    if type(learning_policy) is not LearningEvaluationPolicy:
        raise TypeError("learning_policy must be LearningEvaluationPolicy")
    if not isinstance(work_root, Path) or work_root.exists():
        raise ValueError("work_root must be a new Path")
    canonical_agents = ("claude-code", "codex")
    if (
        type(coding_agent_ids) is not tuple
        or not coding_agent_ids
        or any(type(value) is not str for value in coding_agent_ids)
        or tuple(value for value in canonical_agents if value in coding_agent_ids)
        != coding_agent_ids
    ):
        raise ValueError("coding_agent_ids must be a canonical non-empty lane subset")
    construction_spec = runtime.execution_environment_runtime.construction_spec
    evaluator = construction_spec.evaluator
    if type(evaluator) is not ExecutionEvaluatorCatalogBinding:
        raise ValueError("learning runtime probe requires the frozen evaluator catalog")
    phase_profiles = build_learning_gateway_profile_set(construction_spec)
    agent_runtime = {item.coding_agent_id: item for item in runtime.agents}
    agent_images = {item.coding_agent_id: item.image for item in construction_spec.agent_images}
    source = construction_spec.project_oauth_source
    if source is None:
        raise ValueError("learning runtime probe requires the project OAuth source")
    work_root.mkdir(parents=True, exist_ok=False)

    encoded_evidence: list[bytes] = []
    encoded_cancellation_evidence: list[bytes] = []
    diagnostic_durations: list[tuple[str, float]] = []
    capture_durations: list[tuple[str, float]] = []
    for coding_agent_id in canonical_agents:
        if coding_agent_id not in coding_agent_ids:
            continue
        provider_id = agent_runtime[coding_agent_id].provider_id
        candidate = work_root / coding_agent_id
        candidate.mkdir()
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        keychain_store = ProjectOAuthKeychainStore(
            backend=MacOSProjectOAuthKeychainBackend(
                helper_executable=source.helper_executable,
                helper_content_sha256=source.helper_content_sha256,
                lock_root=source.lock_root,
                platform=source.platform,
            )
        )
        profiles = next(
            item for item in phase_profiles if item.diagnostic.coding_agent_id == coding_agent_id
        )

        def build_environment(run_suffix: str) -> ProductionDockerExecutionEnvironment:
            return ProductionDockerExecutionEnvironment(
                run_id=f"learning-runtime-probe-{coding_agent_id}-{run_suffix}",
                agent_image=agent_images[coding_agent_id],
                evaluator=evaluator.evaluator,
                evaluator_catalog_routes=evaluator.catalog.routes,
                learning_gateway_profiles=profiles,
                project_oauth_keychain_store=keychain_store,
                reusable_oauth_transport=SubprocessDockerReusableOAuthTransport(),
                register_secret_values=secret_filter.register_secret_values,
                register_owned_secret_values=(secret_filter.register_owned_secret_values),
                secret_registry=secret_filter.credential_secret_registry_capability(),
            )

        environment = build_environment("completion")
        task_environment = None
        diagnostic_operation = None
        capture_operation = None
        capture_cancellation_operation = None
        diagnostic_result = None
        capture_result = None
        active_failure = LearningRuntimeProbeFailure.ENVIRONMENT_OPEN
        try:
            task_environment = environment.open_coding_task_environment(
                LearningOpenCodingTaskEnvironmentRequest(
                    candidate_source=candidate,
                    task_position=1,
                    policy_resolution_id=(f"learning-runtime-probe-policy-{coding_agent_id}"),
                    policies=policies,
                    coding_task_id=f"learning-runtime-probe-task-{coding_agent_id}",
                )
            )
            active_failure = LearningRuntimeProbeFailure.SESSION_START
            initial_prompt = (
                "Do not inspect or modify files. Reply briefly that the diagnostic "
                "learning runtime is ready."
            )
            session = agent_runtime[coding_agent_id].agent.start_coding_task_session(
                StartCodingTaskSessionRequest(
                    benchmark_run_id=f"learning-runtime-probe-{coding_agent_id}",
                    scenario_id="learning-runtime-probe",
                    coding_task_id=f"learning-runtime-probe-task-{coding_agent_id}",
                    task_position=1,
                    initial_input=initial_prompt,
                    agent_capabilities=agent_runtime[coding_agent_id].agent.capabilities,
                )
            )
            active_failure = LearningRuntimeProbeFailure.DIAGNOSTIC_ADAPTER
            diagnostic_attempt_id = f"learning-runtime-probe-{coding_agent_id}-diagnostic"
            diagnostic_operation = DockerLearningDiagnosticOperation(
                task_environment=task_environment,
                phase_request=ExternallySupervisedOpenAgentPhaseRequest(
                    attempt_id=diagnostic_attempt_id,
                    attempt_policy=policies.attempt_policy,
                    phase_deadline_policy=policies.phase_deadline_policy,
                    learning_phase=LearningWorkPhase.DIAGNOSTIC,
                    pause_signal=threading.Event(),
                ),
                run_candidate=lambda lease: session.run_agent_phase(
                    AgentPhaseRequest(
                        attempt_id=diagnostic_attempt_id,
                        input_text=initial_prompt,
                        attempt_policy=policies.attempt_policy,
                    ),
                    lease,
                ),
            )
            diagnostic_supervision = LearningDiagnosticSupervisor().supervise(
                diagnostic_operation,
                absolute_timeout_seconds=(learning_policy.diagnostic.absolute_timeout_seconds),
                no_progress_timeout_seconds=(
                    learning_policy.diagnostic.no_progress_timeout_seconds
                ),
                control_operation_timeout_seconds=(
                    policies.phase_deadline_policy.agent_phase_close_timeout_seconds / 4
                ),
                stop_lifecycle_evidence_id=(
                    f"learning-runtime-probe-{coding_agent_id}-diagnostic-stop"
                ),
            )
            if type(diagnostic_supervision) is DiagnosticExecutionFailed:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=_diagnostic_failure(diagnostic_operation.error),
                )
            if type(diagnostic_supervision) is DiagnosticStopBlocked:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.DIAGNOSTIC_CLEANUP,
                )
            if type(diagnostic_supervision) is DiagnosticStopped:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.DIAGNOSTIC_LIVENESS,
                )
            if type(diagnostic_supervision) is not CandidateCompleted:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.DIAGNOSTIC_ADAPTER,
                )
            diagnostic_result = diagnostic_supervision.candidate

            active_failure = LearningRuntimeProbeFailure.CAPTURE
            capture_attempt_id = f"learning-runtime-probe-{coding_agent_id}-capture"
            capture_prompt = (
                "Continue the same provider session. Do not inspect or modify files. "
                "Reply briefly that the capture learning runtime is ready."
            )
            capture_operation = DockerLearningCaptureOperation(
                task_environment=task_environment,
                phase_request=ExternallySupervisedOpenAgentPhaseRequest(
                    attempt_id=capture_attempt_id,
                    attempt_policy=policies.attempt_policy,
                    phase_deadline_policy=policies.phase_deadline_policy,
                    learning_phase=LearningWorkPhase.CAPTURE,
                    pause_signal=threading.Event(),
                ),
                run_capture=lambda lease: session.run_agent_phase(
                    AgentPhaseRequest(
                        attempt_id=capture_attempt_id,
                        input_text=capture_prompt,
                        attempt_policy=policies.attempt_policy,
                    ),
                    lease,
                ),
            )
            capture_supervision = LearningOperationSupervisor().supervise(
                capture_operation,
                phase=LearningOperationPhase.CAPTURE,
                absolute_timeout_seconds=(learning_policy.capture.absolute_timeout_seconds),
                control_operation_timeout_seconds=(
                    policies.phase_deadline_policy.agent_phase_close_timeout_seconds / 4
                ),
                stop_lifecycle_evidence_id=(
                    f"learning-runtime-probe-{coding_agent_id}-capture-stop"
                ),
            )
            if type(capture_supervision) is not LearningOperationCompleted:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.CAPTURE,
                )
            capture_result = capture_supervision.value
            active_failure = LearningRuntimeProbeFailure.SESSION_CONTINUITY
            if (
                diagnostic_result.agent_session_id != session.agent_session_id
                or capture_result.agent_session_id != session.agent_session_id
            ):
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.SESSION_CONTINUITY,
                )

        except LearningRuntimeProbeError:
            raise
        except BaseException as error:
            failure = (
                _environment_open_failure(error)
                if active_failure is LearningRuntimeProbeFailure.ENVIRONMENT_OPEN
                else active_failure
            )
            raise LearningRuntimeProbeError(
                coding_agent_id=coding_agent_id,
                failure=failure,
            ) from error
        finally:
            if task_environment is not None:
                try:
                    close = task_environment.close()
                except BaseException as error:
                    raise LearningRuntimeProbeError(
                        coding_agent_id=coding_agent_id,
                        failure=_close_failure(task_environment),
                    ) from error
                if not close.close_evidence.environment_closed:
                    raise LearningRuntimeProbeError(
                        coding_agent_id=coding_agent_id,
                        failure=_close_failure(task_environment),
                    )

        cancellation_candidate = work_root / f"{coding_agent_id}-cancellation"
        cancellation_candidate.mkdir()
        cancellation_environment = build_environment("cancellation")
        cancellation_task_environment = None
        cancellation_diagnostic_operation = None
        active_failure = LearningRuntimeProbeFailure.ENVIRONMENT_OPEN
        try:
            cancellation_task_environment = cancellation_environment.open_coding_task_environment(
                LearningOpenCodingTaskEnvironmentRequest(
                    candidate_source=cancellation_candidate,
                    task_position=1,
                    policy_resolution_id=(
                        f"learning-runtime-probe-cancellation-policy-{coding_agent_id}"
                    ),
                    policies=policies,
                    coding_task_id=(f"learning-runtime-probe-cancellation-task-{coding_agent_id}"),
                )
            )
            active_failure = LearningRuntimeProbeFailure.SESSION_START
            cancellation_initial_prompt = (
                "Do not inspect or modify files. Reply briefly that the cancellation "
                "learning runtime is ready."
            )
            cancellation_session = agent_runtime[coding_agent_id].agent.start_coding_task_session(
                StartCodingTaskSessionRequest(
                    benchmark_run_id=(f"learning-runtime-probe-cancellation-{coding_agent_id}"),
                    scenario_id="learning-runtime-probe-cancellation",
                    coding_task_id=(f"learning-runtime-probe-cancellation-task-{coding_agent_id}"),
                    task_position=1,
                    initial_input=cancellation_initial_prompt,
                    agent_capabilities=(agent_runtime[coding_agent_id].agent.capabilities),
                )
            )
            active_failure = LearningRuntimeProbeFailure.DIAGNOSTIC_ADAPTER
            cancellation_diagnostic_attempt_id = (
                f"learning-runtime-probe-{coding_agent_id}-" "cancellation-diagnostic"
            )
            cancellation_diagnostic_operation = DockerLearningDiagnosticOperation(
                task_environment=cancellation_task_environment,
                phase_request=ExternallySupervisedOpenAgentPhaseRequest(
                    attempt_id=cancellation_diagnostic_attempt_id,
                    attempt_policy=policies.attempt_policy,
                    phase_deadline_policy=policies.phase_deadline_policy,
                    learning_phase=LearningWorkPhase.DIAGNOSTIC,
                    pause_signal=threading.Event(),
                ),
                run_candidate=lambda lease: cancellation_session.run_agent_phase(
                    AgentPhaseRequest(
                        attempt_id=cancellation_diagnostic_attempt_id,
                        input_text=cancellation_initial_prompt,
                        attempt_policy=policies.attempt_policy,
                    ),
                    lease,
                ),
            )
            cancellation_diagnostic = LearningDiagnosticSupervisor().supervise(
                cancellation_diagnostic_operation,
                absolute_timeout_seconds=(learning_policy.diagnostic.absolute_timeout_seconds),
                no_progress_timeout_seconds=(
                    learning_policy.diagnostic.no_progress_timeout_seconds
                ),
                control_operation_timeout_seconds=(
                    policies.phase_deadline_policy.agent_phase_close_timeout_seconds / 4
                ),
                stop_lifecycle_evidence_id=(
                    f"learning-runtime-probe-{coding_agent_id}-" "cancellation-diagnostic-stop"
                ),
            )
            if type(cancellation_diagnostic) is DiagnosticExecutionFailed:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=_diagnostic_failure(cancellation_diagnostic_operation.error),
                )
            if type(cancellation_diagnostic) is DiagnosticStopBlocked:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.DIAGNOSTIC_CLEANUP,
                )
            if type(cancellation_diagnostic) is DiagnosticStopped:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.DIAGNOSTIC_LIVENESS,
                )
            if type(cancellation_diagnostic) is not CandidateCompleted:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=LearningRuntimeProbeFailure.DIAGNOSTIC_ADAPTER,
                )

            active_failure = LearningRuntimeProbeFailure.CAPTURE_CANCELLATION_EVIDENCE
            cancellation_attempt_id = (
                f"learning-runtime-probe-{coding_agent_id}-capture-cancellation"
            )
            cancellation_prompt = (
                "Continue the same provider session. Do not inspect or modify files. "
                "Reply briefly that the deadline-cancellation runtime is ready."
            )

            def run_cancellation_capture(lease: object) -> object:
                result = cancellation_session.run_agent_phase(
                    AgentPhaseRequest(
                        attempt_id=cancellation_attempt_id,
                        input_text=cancellation_prompt,
                        attempt_policy=policies.attempt_policy,
                    ),
                    lease,
                )
                while not capture_cancellation_operation.stop_requested:
                    time.sleep(0.01)
                return result

            capture_cancellation_operation = DockerLearningCaptureOperation(
                task_environment=cancellation_task_environment,
                phase_request=ExternallySupervisedOpenAgentPhaseRequest(
                    attempt_id=cancellation_attempt_id,
                    attempt_policy=policies.attempt_policy,
                    phase_deadline_policy=policies.phase_deadline_policy,
                    learning_phase=LearningWorkPhase.CAPTURE,
                    pause_signal=threading.Event(),
                ),
                run_capture=run_cancellation_capture,
            )
            cancellation_supervision = LearningOperationSupervisor().supervise(
                capture_cancellation_operation,
                phase=LearningOperationPhase.CAPTURE,
                absolute_timeout_seconds=(LEARNING_CAPTURE_CANCELLATION_PROBE_TIMEOUT_SECONDS),
                control_operation_timeout_seconds=(
                    policies.phase_deadline_policy.agent_phase_close_timeout_seconds / 4
                ),
                stop_lifecycle_evidence_id=(
                    f"learning-runtime-probe-{coding_agent_id}-" "capture-cancellation-stop"
                ),
            )
            if type(cancellation_supervision) is LearningOperationCompleted:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=(LearningRuntimeProbeFailure.CAPTURE_CANCELLATION_COMPLETED_EARLY),
                )
            if type(cancellation_supervision) is LearningOperationFailed:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=(LearningRuntimeProbeFailure.CAPTURE_CANCELLATION_OPERATION_FAILED),
                )
            if type(cancellation_supervision) is LearningOperationStopBlocked:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=(LearningRuntimeProbeFailure.CAPTURE_CANCELLATION_STOP_BLOCKED),
                )
            try:
                cancellation_evidence = project_learning_capture_cancellation_probe_evidence(
                    coding_agent_id=coding_agent_id,
                    supervision=cancellation_supervision,
                    operation=capture_cancellation_operation,
                    absolute_timeout_seconds=(LEARNING_CAPTURE_CANCELLATION_PROBE_TIMEOUT_SECONDS),
                    collected_at_utc=collected_at_utc,
                )
            except (TypeError, ValueError) as error:
                raise LearningRuntimeProbeError(
                    coding_agent_id=coding_agent_id,
                    failure=(LearningRuntimeProbeFailure.CAPTURE_CANCELLATION_EVIDENCE),
                ) from error
            encoded_cancellation_evidence.append(
                encode_learning_capture_cancellation_probe_evidence(cancellation_evidence)
            )
        except LearningRuntimeProbeError:
            raise
        except BaseException as error:
            failure = (
                _environment_open_failure(error)
                if active_failure is LearningRuntimeProbeFailure.ENVIRONMENT_OPEN
                else active_failure
            )
            raise LearningRuntimeProbeError(
                coding_agent_id=coding_agent_id,
                failure=failure,
            ) from error
        finally:
            if cancellation_task_environment is not None:
                try:
                    cancellation_close = cancellation_task_environment.close()
                except BaseException as error:
                    raise LearningRuntimeProbeError(
                        coding_agent_id=coding_agent_id,
                        failure=_close_failure(cancellation_task_environment),
                    ) from error
                if not cancellation_close.close_evidence.environment_closed:
                    raise LearningRuntimeProbeError(
                        coding_agent_id=coding_agent_id,
                        failure=_close_failure(cancellation_task_environment),
                    )

        if (
            diagnostic_operation is None
            or capture_operation is None
            or diagnostic_operation.phase_evidence is None
            or capture_operation.phase_evidence is None
            or capture_operation.workspace_evidence is None
            or diagnostic_result is None
            or capture_result is None
        ):
            raise LearningRuntimeProbeError(
                coding_agent_id=coding_agent_id,
                failure=LearningRuntimeProbeFailure.EVIDENCE,
            )
        invocation_sha256 = (
            CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
            if coding_agent_id == "claude-code"
            else CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
        )
        active_failure = LearningRuntimeProbeFailure.EVIDENCE
        try:
            for phase, phase_policy, phase_evidence, workspace in (
                (
                    LearningWorkPhase.DIAGNOSTIC,
                    learning_policy.diagnostic,
                    diagnostic_operation.phase_evidence,
                    None,
                ),
                (
                    LearningWorkPhase.CAPTURE,
                    learning_policy.capture,
                    capture_operation.phase_evidence,
                    capture_operation.workspace_evidence,
                ),
            ):
                encoded_evidence.append(
                    encode_learning_fresh_runtime_evidence(
                        build_fresh_learning_runtime_evidence(
                            evidence_id=(
                                f"fresh-runtime-{coding_agent_id}-{phase.value}-"
                                f"{collected_at_utc.strftime('%Y%m%dT%H%M%SZ')}"
                            ),
                            coding_agent_id=coding_agent_id,
                            provider_id=provider_id,
                            phase=phase,
                            phase_policy=phase_policy,
                            gateway_profile=profiles.for_phase(phase),
                            invocation_profile_sha256=invocation_sha256,
                            agent_image_sha256=agent_images[
                                coding_agent_id
                            ].image_content_id.removeprefix("sha256:"),
                            phase_evidence=phase_evidence,
                            provider_session_continuity_proven=True,
                            capture_workspace_evidence=workspace,
                            cancellation_lifecycle_proven=True,
                            collected_at_utc=collected_at_utc,
                        )
                    )
                )
        except BaseException as error:
            raise LearningRuntimeProbeError(
                coding_agent_id=coding_agent_id,
                failure=LearningRuntimeProbeFailure.EVIDENCE,
            ) from error
        diagnostic_durations.append(
            (
                coding_agent_id,
                diagnostic_operation.phase_evidence.agent_ended_monotonic
                - diagnostic_operation.phase_evidence.agent_started_monotonic,
            )
        )
        capture_durations.append(
            (
                coding_agent_id,
                capture_operation.phase_evidence.agent_ended_monotonic
                - capture_operation.phase_evidence.agent_started_monotonic,
            )
        )

    return LearningRuntimeProbeResult(
        fresh_runtime_evidence_bytes=tuple(encoded_evidence),
        diagnostic_duration_seconds=tuple(diagnostic_durations),
        capture_duration_seconds=tuple(capture_durations),
        capture_cancellation_evidence_bytes=tuple(encoded_cancellation_evidence),
    )
