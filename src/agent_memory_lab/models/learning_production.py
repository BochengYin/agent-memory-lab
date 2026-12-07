"""Safe production commitments for provider-backed learning-v1 admission."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from agent_memory_lab.model_gateway import ModelRuntimeDeclaration
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.execution import (
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.learning_protocol import (
    LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
    LearningPhaseEffort,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy

LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION = 2
MAX_LEARNING_RUNTIME_EVIDENCE_VALIDITY = timedelta(hours=24)
_MAX_EVIDENCE_BYTES = 64 * 1024


@dataclass(frozen=True)
class LearningOpenCodingTaskEnvironmentRequest(OpenCodingTaskEnvironmentRequest):
    """Host-only request that opts one CodingTask into a learning session."""

    learning_session: bool = field(init=False, default=True)


@dataclass(frozen=True)
class ExternallySupervisedOpenAgentPhaseRequest:
    """Learning/probe Agent request whose outer supervisor owns wall-clock liveness."""

    attempt_id: str
    attempt_policy: AttemptPolicy
    phase_deadline_policy: PhaseDeadlinePolicy
    learning_phase: LearningWorkPhase
    pause_signal: object = field(repr=False, compare=False)
    diagnostic_event_sink: object | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    activity_event_sink: object | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    # An explicit diagnostic probe override; absence retains learning-v1's
    # immutable medium diagnostic / low capture contract.
    probe_effort: LearningPhaseEffort | None = None
    externally_supervised: bool = field(init=False, default=True)

    def __post_init__(self) -> None:
        OpenAgentPhaseRequest(
            attempt_id=self.attempt_id,
            attempt_policy=self.attempt_policy,
            phase_deadline_policy=self.phase_deadline_policy,
        )
        if type(self.learning_phase) is not LearningWorkPhase:
            raise ValueError("learning_phase must be a LearningWorkPhase")
        if self.probe_effort is not None and type(self.probe_effort) is not LearningPhaseEffort:
            raise ValueError("probe_effort must be a LearningPhaseEffort or None")
        if not callable(getattr(self.pause_signal, "is_set", None)):
            raise ValueError("pause_signal must expose callable is_set()")
        if self.diagnostic_event_sink is not None and not callable(
            getattr(self.diagnostic_event_sink, "observe_activity", None)
        ):
            raise ValueError(
                "diagnostic_event_sink must expose callable observe_activity()"
            )
        if self.activity_event_sink is not None and not callable(
            getattr(self.activity_event_sink, "observe_activity", None)
        ):
            raise ValueError(
                "activity_event_sink must expose callable observe_activity()"
            )
        if (
            self.diagnostic_event_sink is not None
            and self.activity_event_sink is not None
        ):
            raise ValueError("an Agent phase cannot receive two activity sinks")
        if (
            self.learning_phase is LearningWorkPhase.CAPTURE
            and self.diagnostic_event_sink is not None
        ):
            raise ValueError("capture cannot receive a diagnostic event sink")


@dataclass(frozen=True)
class LearningCaptureWorkspaceLeaseEvidence:
    """Path-free public evidence for one isolated read-only capture container."""

    policy_id: str
    diagnostic_container_paused: bool
    candidate_bind_read_only: bool
    home_state_shared_tmpfs: bool
    credential_state_shared_tmpfs: bool
    memory_bindings_preserved: bool
    gateway_network_preserved: bool
    capture_container_removed: bool
    capture_container_id_sha256: str
    home_state_volume_name_sha256: str
    credential_state_volume_name_sha256: str

    def __post_init__(self) -> None:
        if self.policy_id != LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID:
            raise ValueError("capture workspace lease policy differs from learning-v1")
        for name in (
            "diagnostic_container_paused",
            "candidate_bind_read_only",
            "home_state_shared_tmpfs",
            "credential_state_shared_tmpfs",
            "memory_bindings_preserved",
            "gateway_network_preserved",
            "capture_container_removed",
        ):
            if getattr(self, name) is not True:
                raise ValueError(f"{name} must be proven true")
        for name in (
            "capture_container_id_sha256",
            "home_state_volume_name_sha256",
            "credential_state_volume_name_sha256",
        ):
            value = getattr(self, name)
            if (
                type(value) is not str
                or len(value) != 64
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _utc_seconds(name: str, value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    normalized = value.astimezone(UTC)
    if normalized.microsecond:
        raise ValueError(f"{name} must use whole-second precision")
    return normalized


def _format_utc(value: datetime) -> str:
    return _utc_seconds("UTC timestamp", value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(name: str, value: object) -> datetime:
    if type(value) is not str:
        raise ValueError(f"{name} must be an RFC3339 UTC string")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise ValueError(f"{name} must be an RFC3339 UTC string") from error
    return parsed


@dataclass(frozen=True)
class LearningFreshRuntimeEvidence:
    """Provider-payload-free proof of one exact live phase profile."""

    schema_version: int
    evidence_id: str
    coding_agent_id: str
    provider_id: str
    phase: LearningWorkPhase
    requested_model_id: str
    resolved_model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    reasoning_effort: LearningPhaseEffort
    absolute_timeout_seconds: int
    no_progress_timeout_seconds: int | None
    invocation_profile_sha256: str
    agent_image_sha256: str
    adapter_profile_sha256: str
    gateway_sidecar_source_sha256: str
    provider_session_freshness_proven: bool
    cancellable_operation_proven: bool
    credential_payload_persisted: bool
    provider_payload_persisted: bool
    collected_at_utc: datetime
    expires_at_utc: datetime
    passed: bool

    def __post_init__(self) -> None:
        if self.schema_version != LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION:
            raise ValueError("unsupported fresh runtime evidence schema")
        for name in (
            "evidence_id",
            "coding_agent_id",
            "provider_id",
            "requested_model_id",
            "resolved_model_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.phase) is not LearningWorkPhase:
            raise ValueError("phase must be a LearningWorkPhase")
        if (
            type(self.model_request_parameters) is not tuple
            or not self.model_request_parameters
            or any(
                type(parameter) is not ModelRequestParameter
                for parameter in self.model_request_parameters
            )
        ):
            raise ValueError(
                "model_request_parameters must contain exact ModelRequestParameter values"
            )
        ModelRuntimeDeclaration(
            requested_model_id=self.requested_model_id,
            resolved_model_id=self.resolved_model_id,
            model_request_parameters=self.model_request_parameters,
        )
        if type(self.reasoning_effort) is not LearningPhaseEffort:
            raise ValueError("reasoning_effort must be a LearningPhaseEffort")
        require_positive_integer(
            "absolute_timeout_seconds",
            self.absolute_timeout_seconds,
        )
        if self.no_progress_timeout_seconds is not None:
            require_positive_integer(
                "no_progress_timeout_seconds",
                self.no_progress_timeout_seconds,
            )
            if self.no_progress_timeout_seconds >= self.absolute_timeout_seconds:
                raise ValueError("no-progress timeout must precede the absolute timeout")
        for name in (
            "invocation_profile_sha256",
            "agent_image_sha256",
            "adapter_profile_sha256",
            "gateway_sidecar_source_sha256",
        ):
            require_lowercase_sha256(name, getattr(self, name))
        for name in (
            "provider_session_freshness_proven",
            "cancellable_operation_proven",
            "credential_payload_persisted",
            "provider_payload_persisted",
            "passed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if not self.provider_session_freshness_proven:
            raise ValueError("fresh runtime evidence must prove provider-session freshness")
        if not self.cancellable_operation_proven:
            raise ValueError("fresh runtime evidence must prove a cancellable operation")
        if self.credential_payload_persisted or self.provider_payload_persisted:
            raise ValueError("fresh runtime evidence cannot persist credential/provider payloads")
        if not self.passed:
            raise ValueError("fresh runtime evidence must have a passing verdict")
        collected = _utc_seconds("collected_at_utc", self.collected_at_utc)
        expires = _utc_seconds("expires_at_utc", self.expires_at_utc)
        if not collected < expires:
            raise ValueError("fresh runtime evidence expiry must follow collection")
        if expires - collected > MAX_LEARNING_RUNTIME_EVIDENCE_VALIDITY:
            raise ValueError("fresh runtime evidence validity exceeds 24 hours")

    @property
    def model_runtime(self) -> ModelRuntimeDeclaration:
        return ModelRuntimeDeclaration(
            requested_model_id=self.requested_model_id,
            resolved_model_id=self.resolved_model_id,
            model_request_parameters=self.model_request_parameters,
        )

    def require_current(self, *, now_utc: datetime) -> None:
        now = _utc_seconds("now_utc", now_utc)
        collected = self.collected_at_utc.astimezone(UTC)
        expires = self.expires_at_utc.astimezone(UTC)
        if not collected <= now < expires:
            raise ValueError("fresh runtime evidence is not current")


@dataclass(frozen=True)
class LearningFreshRuntimeEvidenceCommitment:
    evidence: LearningFreshRuntimeEvidence
    source_sha256: str
    source_byte_count: int

    def __post_init__(self) -> None:
        if type(self.evidence) is not LearningFreshRuntimeEvidence:
            raise ValueError("evidence must be LearningFreshRuntimeEvidence")
        require_lowercase_sha256("source_sha256", self.source_sha256)
        require_positive_integer("source_byte_count", self.source_byte_count)
        encoded = encode_learning_fresh_runtime_evidence(self.evidence)
        if (
            len(encoded) != self.source_byte_count
            or hashlib.sha256(encoded).hexdigest() != self.source_sha256
        ):
            raise ValueError("fresh runtime evidence source seal drifted")


@dataclass(frozen=True)
class LearningProductionAgentAdapterBinding:
    coding_agent_id: str
    diagnostic_handle_adapter_id: str
    diagnostic_handle_adapter_sha256: str
    capture_operation_adapter_id: str
    capture_operation_adapter_sha256: str
    capture_workspace_adapter_id: str
    capture_workspace_adapter_sha256: str
    session_close_adapter_id: str
    session_close_adapter_sha256: str

    def __post_init__(self) -> None:
        for name in (
            "coding_agent_id",
            "diagnostic_handle_adapter_id",
            "capture_operation_adapter_id",
            "capture_workspace_adapter_id",
            "session_close_adapter_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        for name in (
            "diagnostic_handle_adapter_sha256",
            "capture_operation_adapter_sha256",
            "capture_workspace_adapter_sha256",
            "session_close_adapter_sha256",
        ):
            require_lowercase_sha256(name, getattr(self, name))


@dataclass(frozen=True)
class LearningProductionEvaluatorAdapterBinding:
    evaluator_adapter_id: str
    evaluator_adapter_sha256: str
    evaluator_catalog_sha256: str
    evaluator_image_sha256s: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator_adapter_id", self.evaluator_adapter_id)
        for name in ("evaluator_adapter_sha256", "evaluator_catalog_sha256"):
            require_lowercase_sha256(name, getattr(self, name))
        if type(self.evaluator_image_sha256s) is not tuple or not self.evaluator_image_sha256s:
            raise ValueError("evaluator_image_sha256s must be a non-empty tuple")
        for digest in self.evaluator_image_sha256s:
            require_lowercase_sha256("evaluator_image_sha256", digest)
        if self.evaluator_image_sha256s != tuple(sorted(set(self.evaluator_image_sha256s))):
            raise ValueError("evaluator image commitments must be unique and sorted")


@dataclass(frozen=True)
class LearningProductionExecutionAdapterBinding:
    """Exact non-provider adapters required to turn admission into execution."""

    position_source_adapter_id: str
    position_source_adapter_sha256: str
    environment_factory_adapter_id: str
    environment_factory_adapter_sha256: str
    gateway_sidecar_source_sha256: str
    dispatcher_adapter_id: str
    dispatcher_adapter_sha256: str
    artifact_writer_adapter_id: str
    artifact_writer_adapter_sha256: str
    transient_cleanup_adapter_id: str
    transient_cleanup_adapter_sha256: str

    def __post_init__(self) -> None:
        for name in (
            "position_source_adapter_id",
            "environment_factory_adapter_id",
            "dispatcher_adapter_id",
            "artifact_writer_adapter_id",
            "transient_cleanup_adapter_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        for name in (
            "position_source_adapter_sha256",
            "environment_factory_adapter_sha256",
            "gateway_sidecar_source_sha256",
            "dispatcher_adapter_sha256",
            "artifact_writer_adapter_sha256",
            "transient_cleanup_adapter_sha256",
        ):
            require_lowercase_sha256(name, getattr(self, name))


def learning_fresh_runtime_evidence_payload(
    evidence: LearningFreshRuntimeEvidence,
) -> dict[str, object]:
    if type(evidence) is not LearningFreshRuntimeEvidence:
        raise TypeError("evidence must be LearningFreshRuntimeEvidence")
    return {
        "schema_version": evidence.schema_version,
        "evidence_id": evidence.evidence_id,
        "coding_agent_id": evidence.coding_agent_id,
        "provider_id": evidence.provider_id,
        "phase": evidence.phase.value,
        "requested_model_id": evidence.requested_model_id,
        "resolved_model_id": evidence.resolved_model_id,
        "model_request_parameters": [
            {"name": parameter.name, "value": parameter.value}
            for parameter in evidence.model_request_parameters
        ],
        "reasoning_effort": evidence.reasoning_effort.value,
        "absolute_timeout_seconds": evidence.absolute_timeout_seconds,
        "no_progress_timeout_seconds": evidence.no_progress_timeout_seconds,
        "invocation_profile_sha256": evidence.invocation_profile_sha256,
        "agent_image_sha256": evidence.agent_image_sha256,
        "adapter_profile_sha256": evidence.adapter_profile_sha256,
        "gateway_sidecar_source_sha256": evidence.gateway_sidecar_source_sha256,
        "provider_session_freshness_proven": evidence.provider_session_freshness_proven,
        "cancellable_operation_proven": evidence.cancellable_operation_proven,
        "credential_payload_persisted": evidence.credential_payload_persisted,
        "provider_payload_persisted": evidence.provider_payload_persisted,
        "collected_at_utc": _format_utc(evidence.collected_at_utc),
        "expires_at_utc": _format_utc(evidence.expires_at_utc),
        "passed": evidence.passed,
    }


def encode_learning_fresh_runtime_evidence(
    evidence: LearningFreshRuntimeEvidence,
) -> bytes:
    return (
        json.dumps(
            learning_fresh_runtime_evidence_payload(evidence),
            sort_keys=True,
            indent=2,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")


def decode_learning_fresh_runtime_evidence(encoded: bytes) -> LearningFreshRuntimeEvidence:
    if type(encoded) is not bytes or not encoded or len(encoded) > _MAX_EVIDENCE_BYTES:
        raise ValueError("fresh runtime evidence bytes are invalid")
    try:
        raw = json.loads(
            encoded.decode("ascii"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_raise(f"non-finite JSON number: {value}")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("fresh runtime evidence JSON is invalid") from error
    if type(raw) is not dict:
        raise ValueError("fresh runtime evidence must be an object")
    expected = {
        "schema_version",
        "evidence_id",
        "coding_agent_id",
        "provider_id",
        "phase",
        "requested_model_id",
        "resolved_model_id",
        "model_request_parameters",
        "reasoning_effort",
        "absolute_timeout_seconds",
        "no_progress_timeout_seconds",
        "invocation_profile_sha256",
        "agent_image_sha256",
        "adapter_profile_sha256",
        "gateway_sidecar_source_sha256",
        "provider_session_freshness_proven",
        "cancellable_operation_proven",
        "credential_payload_persisted",
        "provider_payload_persisted",
        "collected_at_utc",
        "expires_at_utc",
        "passed",
    }
    if set(raw) != expected:
        raise ValueError("fresh runtime evidence fields are invalid")
    try:
        evidence = LearningFreshRuntimeEvidence(
            schema_version=_integer(raw["schema_version"], "schema_version"),
            evidence_id=_string(raw["evidence_id"], "evidence_id"),
            coding_agent_id=_string(raw["coding_agent_id"], "coding_agent_id"),
            provider_id=_string(raw["provider_id"], "provider_id"),
            phase=LearningWorkPhase(_string(raw["phase"], "phase")),
            requested_model_id=_string(
                raw["requested_model_id"],
                "requested_model_id",
            ),
            resolved_model_id=_string(raw["resolved_model_id"], "resolved_model_id"),
            model_request_parameters=_decode_model_request_parameters(
                raw["model_request_parameters"]
            ),
            reasoning_effort=LearningPhaseEffort(
                _string(raw["reasoning_effort"], "reasoning_effort")
            ),
            absolute_timeout_seconds=_integer(
                raw["absolute_timeout_seconds"],
                "absolute_timeout_seconds",
            ),
            no_progress_timeout_seconds=(
                None
                if raw["no_progress_timeout_seconds"] is None
                else _integer(
                    raw["no_progress_timeout_seconds"],
                    "no_progress_timeout_seconds",
                )
            ),
            invocation_profile_sha256=_string(
                raw["invocation_profile_sha256"],
                "invocation_profile_sha256",
            ),
            agent_image_sha256=_string(
                raw["agent_image_sha256"],
                "agent_image_sha256",
            ),
            adapter_profile_sha256=_string(
                raw["adapter_profile_sha256"],
                "adapter_profile_sha256",
            ),
            gateway_sidecar_source_sha256=_string(
                raw["gateway_sidecar_source_sha256"],
                "gateway_sidecar_source_sha256",
            ),
            provider_session_freshness_proven=_boolean(
                raw["provider_session_freshness_proven"],
                "provider_session_freshness_proven",
            ),
            cancellable_operation_proven=_boolean(
                raw["cancellable_operation_proven"],
                "cancellable_operation_proven",
            ),
            credential_payload_persisted=_boolean(
                raw["credential_payload_persisted"],
                "credential_payload_persisted",
            ),
            provider_payload_persisted=_boolean(
                raw["provider_payload_persisted"],
                "provider_payload_persisted",
            ),
            collected_at_utc=_parse_utc("collected_at_utc", raw["collected_at_utc"]),
            expires_at_utc=_parse_utc("expires_at_utc", raw["expires_at_utc"]),
            passed=_boolean(raw["passed"], "passed"),
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"fresh runtime evidence semantics are invalid: {error}") from error
    if encode_learning_fresh_runtime_evidence(evidence) != encoded:
        raise ValueError("fresh runtime evidence bytes are not canonical")
    return evidence


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _raise(message: str) -> None:
    raise ValueError(message)


def _string(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be a string")
    return value


def _integer(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _boolean(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool")
    return value


def _decode_model_request_parameters(value: object) -> tuple[ModelRequestParameter, ...]:
    if type(value) is not list or not value:
        raise ValueError("model_request_parameters must be a non-empty array")
    parameters: list[ModelRequestParameter] = []
    for item in value:
        if type(item) is not dict or set(item) != {"name", "value"}:
            raise ValueError("model request parameter fields are invalid")
        scalar = item["value"]
        if type(scalar) not in (str, int, float, bool):
            raise ValueError("model request parameter value must be a JSON scalar")
        parameters.append(
            ModelRequestParameter(
                name=_string(item["name"], "model request parameter name"),
                value=scalar,
            )
        )
    return tuple(parameters)
