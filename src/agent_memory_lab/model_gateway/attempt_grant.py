"""Per-Attempt model/OAuth authorization and usage attribution."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway.policy import (
    AttemptGatewayPolicy,
    AttemptGatewayPolicyEvidence,
    GatewayDenialCategory,
)
from agent_memory_lab.model_gateway.topology import DeclaredGatewayBundle, GatewaySurface
from agent_memory_lab.models.execution import AttemptGrantState
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.memory import validate_stable_identifier

GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION = (
    "agent-memory-lab.gateway-model-runtime-observation/v3"
)
_MAX_MODEL_RUNTIME_OBSERVATION_CANONICAL_BYTES = 64 * 1024


class AttemptGrantError(RuntimeError):
    """Base class for fail-closed AttemptGrant lifecycle errors."""


class UnknownAttemptGrant(AttemptGrantError):
    """Usage or control input named no exact grant owned by this task."""


class AttemptGrantNotActive(AttemptGrantError):
    """An operation required ACTIVE state or an empty task grant slot."""


class AttemptGrantTransitionError(AttemptGrantError):
    """The caller attempted a transition outside the fixed state machine."""


class GatewayRequestNotFound(AttemptGrantError):
    """A request or model-usage event lacked an exact request identity."""


class AttemptGrantNotQuiescent(AttemptGrantError):
    """The gateway/process barrier cannot yet seal this Attempt."""


class AttemptGrantUsageSealMismatch(AttemptGrantError):
    """The sidecar usage seal did not match the exact closing grant."""


class AttemptGrantRevocationEvidenceMismatch(AttemptGrantError):
    """The gateway sidecars did not prove the closing grant is REVOKING."""


class AttemptGrantActivationFailed(AttemptGrantError):
    """The shared sidecar did not acknowledge the exact grant as ACTIVE."""


class FinalizationGatewayIsolationFailed(AttemptGrantError):
    """The runtime did not prove network-free, zero-usage finalization."""


class GatewayRequestState(str, Enum):
    OPEN = "open"
    CANCELLATION_REQUESTED = "cancellation_requested"
    CLOSED = "closed"


class _GatewayLedgerAuthority(str, Enum):
    """The one component allowed to make request and usage claims for a grant."""

    IN_MEMORY_TEST_RELAY = "in_memory_test_relay"
    SIDECAR_TERMINAL_SEAL = "sidecar_terminal_seal"


@dataclass(frozen=True)
class GatewayAttemptBinding:
    """Replay-resistant identity shared by every gateway control observation."""

    coding_task_id: str
    gateway_identity_id: str
    attempt_id: str
    grant_id: str

    def __post_init__(self) -> None:
        for name in (
            "coding_task_id",
            "gateway_identity_id",
            "attempt_id",
            "grant_id",
        ):
            validate_stable_identifier(name, getattr(self, name))


@dataclass(frozen=True)
class GatewayGrantActivationRequest:
    """Exact shared-sidecar state the harness must activate before Agent resume."""

    binding: GatewayAttemptBinding
    model_runtime: ModelRuntimeDeclaration
    attempt_gateway_policy: AttemptGatewayPolicy

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if type(self.attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")


@dataclass(frozen=True)
class GatewayGrantActivatedEvidence:
    """Authoritative acknowledgement that both surfaces are atomically ACTIVE."""

    binding: GatewayAttemptBinding
    model_runtime: ModelRuntimeDeclaration
    attempt_gateway_policy_sha256: str
    model_grant_state: AttemptGrantState
    oauth_grant_state: AttemptGrantState
    surfaces_activated_atomically: bool
    policy_activated_atomically: bool

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if (
            type(self.attempt_gateway_policy_sha256) is not str
            or len(self.attempt_gateway_policy_sha256) != 64
            or any(
                character not in "0123456789abcdef"
                for character in self.attempt_gateway_policy_sha256
            )
        ):
            raise ValueError("attempt_gateway_policy_sha256 must be a lowercase SHA-256")
        if self.model_grant_state is not AttemptGrantState.ACTIVE:
            raise ValueError("model gateway must acknowledge ACTIVE")
        if self.oauth_grant_state is not AttemptGrantState.ACTIVE:
            raise ValueError("OAuth gateway must acknowledge ACTIVE")
        if self.surfaces_activated_atomically is not True:
            raise ValueError("gateway surfaces must activate atomically")
        if self.policy_activated_atomically is not True:
            raise ValueError("gateway policy must activate atomically with both surfaces")


@dataclass(frozen=True)
class ModelRuntimeDeclaration:
    """The admitted requested/resolved model and canonical inference scalars."""

    requested_model_id: str
    resolved_model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("requested_model_id", self.requested_model_id)
        validate_stable_identifier("resolved_model_id", self.resolved_model_id)
        if type(self.model_request_parameters) is not tuple or any(
            type(parameter) is not ModelRequestParameter
            for parameter in self.model_request_parameters
        ):
            raise ValueError("model_request_parameters must contain ModelRequestParameter values")
        parameter_names = tuple(parameter.name for parameter in self.model_request_parameters)
        if parameter_names != tuple(sorted(set(parameter_names))):
            raise ValueError("model_request_parameters must use canonical unique order")


class ModelResolutionObservationSource(str, Enum):
    """How the gateway observed the resolved model identity."""

    NOT_OBSERVED = "not_observed"
    REQUEST_MODEL_IDENTITY = "request_model_identity"
    RESPONSE_ENVELOPE = "response_envelope"


@dataclass(frozen=True)
class GatewayModelRuntimeObservationEvidence:
    """Normalized request-envelope evidence with no raw provider body.

    Catalog counts contain one item per provider-admitted inference request,
    ordered by the request's arrival at the gateway.
    """

    provider: AgentProvider
    model_runtime: ModelRuntimeDeclaration
    inference_request_count: int
    request_envelope_observed_count: int
    response_model_observed_count: int
    resolution_source: ModelResolutionObservationSource
    requested_model_observed_at_gateway: bool
    resolved_model_observed_at_gateway: bool
    inference_parameter_capture_complete: bool
    raw_request_bodies_persisted: bool
    local_catalog_fallback_request_count: int = 0
    local_catalog_fallback_request_counts_before_inference_request: tuple[int, ...] = ()
    claude_stream_error_response_count: int = 0

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        for name in (
            "inference_request_count",
            "request_envelope_observed_count",
            "response_model_observed_count",
            "local_catalog_fallback_request_count",
            "claude_stream_error_response_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if type(self.resolution_source) is not ModelResolutionObservationSource:
            raise ValueError("resolution_source must be a ModelResolutionObservationSource")
        for name in (
            "requested_model_observed_at_gateway",
            "resolved_model_observed_at_gateway",
            "inference_parameter_capture_complete",
            "raw_request_bodies_persisted",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.raw_request_bodies_persisted is not False:
            raise ValueError("raw model request bodies cannot enter observation evidence")
        if (
            type(self.local_catalog_fallback_request_counts_before_inference_request) is not tuple
            or len(self.local_catalog_fallback_request_counts_before_inference_request)
            != self.inference_request_count
            or any(
                type(count) is not int or count < 0
                for count in (self.local_catalog_fallback_request_counts_before_inference_request)
            )
            or sum(self.local_catalog_fallback_request_counts_before_inference_request)
            > self.local_catalog_fallback_request_count
        ):
            raise ValueError(
                "catalog fallback counts before inference must align with "
                "the observed inference requests"
            )
        if self.provider is not AgentProvider.CODEX and (
            self.local_catalog_fallback_request_count != 0
            or any(self.local_catalog_fallback_request_counts_before_inference_request)
        ):
            raise ValueError("local catalog fallback evidence is Codex-only")
        if (
            self.provider is not AgentProvider.CLAUDE_CODE
            and self.claude_stream_error_response_count != 0
        ):
            raise ValueError("stream-error response evidence is Claude-only")
        if (
            self.request_envelope_observed_count > self.inference_request_count
            or self.response_model_observed_count > self.inference_request_count
            or self.claude_stream_error_response_count > self.inference_request_count
            or self.response_model_observed_count
            + self.claude_stream_error_response_count
            > self.inference_request_count
        ):
            raise ValueError("observed envelope counts cannot exceed inference requests")
        if self.inference_request_count == 0:
            if (
                self.request_envelope_observed_count != 0
                or self.response_model_observed_count != 0
                or self.claude_stream_error_response_count != 0
                or self.resolution_source is not ModelResolutionObservationSource.NOT_OBSERVED
                or self.requested_model_observed_at_gateway is not False
                or self.resolved_model_observed_at_gateway is not False
                or self.inference_parameter_capture_complete is not False
            ):
                raise ValueError("zero inference requests require exact not-observed evidence")
            return
        if self.request_envelope_observed_count != self.inference_request_count:
            raise ValueError("every inference request envelope must be observed")
        if (
            self.requested_model_observed_at_gateway is not True
            or self.inference_parameter_capture_complete is not True
        ):
            raise ValueError("nonzero inference evidence requires complete request observation")
        if self.provider is AgentProvider.CODEX:
            if (
                self.resolution_source
                is not ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY
                or self.resolved_model_observed_at_gateway is not True
                or self.model_runtime.requested_model_id != self.model_runtime.resolved_model_id
            ):
                raise ValueError("Codex resolves the exact outbound request model identity")
            return
        if self.response_model_observed_count == 0:
            if (
                self.resolution_source is not ModelResolutionObservationSource.NOT_OBSERVED
                or self.resolved_model_observed_at_gateway is not False
            ):
                raise ValueError("Claude without a response model must remain not observed")
            return
        if (
            self.resolution_source is not ModelResolutionObservationSource.RESPONSE_ENVELOPE
            or self.resolved_model_observed_at_gateway is not True
        ):
            raise ValueError("Claude resolved model identity must use response evidence")

    @property
    def canonical_bytes(self) -> bytes:
        return _model_runtime_observation_canonical_bytes(
            gateway_model_runtime_observation_payload(self)
        )

    @property
    def canonical_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def from_canonical_bytes(
        cls,
        value: bytes,
    ) -> GatewayModelRuntimeObservationEvidence:
        raw = _strict_model_runtime_observation_canonical_json(value)
        evidence = parse_gateway_model_runtime_observation_payload(raw)
        if value != evidence.canonical_bytes:
            raise ValueError("model runtime observation bytes are not canonical")
        return evidence


def gateway_model_runtime_observation_payload(
    evidence: GatewayModelRuntimeObservationEvidence,
) -> dict[str, object]:
    """Return a fresh secret-free canonical projection of one observation."""

    if type(evidence) is not GatewayModelRuntimeObservationEvidence:
        raise ValueError("evidence must be GatewayModelRuntimeObservationEvidence")
    return {
        "schema_version": GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION,
        "provider": evidence.provider.value,
        "model_runtime": _model_runtime_observation_runtime_payload(evidence.model_runtime),
        "inference_request_count": evidence.inference_request_count,
        "request_envelope_observed_count": (evidence.request_envelope_observed_count),
        "response_model_observed_count": evidence.response_model_observed_count,
        "claude_stream_error_response_count": (
            evidence.claude_stream_error_response_count
        ),
        "resolution_source": evidence.resolution_source.value,
        "requested_model_observed_at_gateway": (evidence.requested_model_observed_at_gateway),
        "resolved_model_observed_at_gateway": (evidence.resolved_model_observed_at_gateway),
        "inference_parameter_capture_complete": (evidence.inference_parameter_capture_complete),
        "raw_request_bodies_persisted": evidence.raw_request_bodies_persisted,
        "local_catalog_fallback_request_count": (evidence.local_catalog_fallback_request_count),
        "local_catalog_fallback_request_counts_before_inference_request": list(
            evidence.local_catalog_fallback_request_counts_before_inference_request
        ),
    }


def parse_gateway_model_runtime_observation_payload(
    value: object,
) -> GatewayModelRuntimeObservationEvidence:
    """Strictly rebuild one canonical model-runtime observation payload."""

    expected_keys = {
        "schema_version",
        "provider",
        "model_runtime",
        "inference_request_count",
        "request_envelope_observed_count",
        "response_model_observed_count",
        "claude_stream_error_response_count",
        "resolution_source",
        "requested_model_observed_at_gateway",
        "resolved_model_observed_at_gateway",
        "inference_parameter_capture_complete",
        "raw_request_bodies_persisted",
        "local_catalog_fallback_request_count",
        "local_catalog_fallback_request_counts_before_inference_request",
    }
    if (
        type(value) is not dict
        or set(value) != expected_keys
        or value["schema_version"] != GATEWAY_MODEL_RUNTIME_OBSERVATION_SCHEMA_VERSION
    ):
        raise ValueError("model runtime observation payload is invalid")
    try:
        return GatewayModelRuntimeObservationEvidence(
            provider=AgentProvider(value["provider"]),
            model_runtime=_parse_model_runtime_observation_runtime(value["model_runtime"]),
            inference_request_count=value["inference_request_count"],
            request_envelope_observed_count=value["request_envelope_observed_count"],
            response_model_observed_count=value["response_model_observed_count"],
            claude_stream_error_response_count=value[
                "claude_stream_error_response_count"
            ],
            resolution_source=ModelResolutionObservationSource(value["resolution_source"]),
            requested_model_observed_at_gateway=value["requested_model_observed_at_gateway"],
            resolved_model_observed_at_gateway=value["resolved_model_observed_at_gateway"],
            inference_parameter_capture_complete=value["inference_parameter_capture_complete"],
            raw_request_bodies_persisted=value["raw_request_bodies_persisted"],
            local_catalog_fallback_request_count=value["local_catalog_fallback_request_count"],
            local_catalog_fallback_request_counts_before_inference_request=(
                tuple(value["local_catalog_fallback_request_counts_before_inference_request"])
                if type(value["local_catalog_fallback_request_counts_before_inference_request"])
                is list
                else value["local_catalog_fallback_request_counts_before_inference_request"]
            ),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("model runtime observation payload is invalid") from None


def _model_runtime_observation_runtime_payload(
    runtime: ModelRuntimeDeclaration,
) -> dict[str, object]:
    return {
        "requested_model_id": runtime.requested_model_id,
        "resolved_model_id": runtime.resolved_model_id,
        "model_request_parameters": [
            {
                "name": parameter.name,
                "value_type": _model_runtime_parameter_value_type(parameter.value),
                "value": _model_runtime_parameter_wire_value(parameter.value),
            }
            for parameter in runtime.model_request_parameters
        ],
    }


def _parse_model_runtime_observation_runtime(
    value: object,
) -> ModelRuntimeDeclaration:
    if type(value) is not dict or set(value) != {
        "requested_model_id",
        "resolved_model_id",
        "model_request_parameters",
    }:
        raise ValueError("model runtime declaration payload is invalid")
    raw_parameters = value["model_request_parameters"]
    if type(raw_parameters) is not list:
        raise ValueError("model runtime parameter payload must be a list")
    parameters: list[ModelRequestParameter] = []
    for raw_parameter in raw_parameters:
        if type(raw_parameter) is not dict or set(raw_parameter) != {
            "name",
            "value_type",
            "value",
        }:
            raise ValueError("model runtime parameter payload is invalid")
        parameters.append(
            ModelRequestParameter(
                raw_parameter["name"],
                _parse_model_runtime_parameter_wire_value(
                    raw_parameter["value_type"],
                    raw_parameter["value"],
                ),
            )
        )
    return ModelRuntimeDeclaration(
        requested_model_id=value["requested_model_id"],
        resolved_model_id=value["resolved_model_id"],
        model_request_parameters=tuple(parameters),
    )


def _model_runtime_parameter_value_type(value: object) -> str:
    if type(value) is str:
        return "string"
    if type(value) is bool:
        return "boolean"
    if type(value) is int:
        return "integer"
    if type(value) is float:
        return "float"
    raise ValueError("model runtime parameter has an unsupported scalar type")


def _model_runtime_parameter_wire_value(value: object) -> object:
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return value.hex()
    return value


def _parse_model_runtime_parameter_wire_value(
    value_type: object,
    value: object,
) -> str | int | float | bool:
    if value_type == "string" and type(value) is str:
        return value
    if value_type == "boolean" and type(value) is bool:
        return value
    if value_type == "integer" and type(value) is str:
        try:
            parsed_integer = int(value, 10)
        except ValueError:
            pass
        else:
            if str(parsed_integer) == value:
                return parsed_integer
    if value_type == "float" and type(value) is str:
        try:
            parsed_float = float.fromhex(value)
        except ValueError:
            pass
        else:
            if math.isfinite(parsed_float) and parsed_float.hex() == value:
                return parsed_float
    raise ValueError("model runtime parameter scalar encoding is invalid")


def _model_runtime_observation_canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _strict_model_runtime_observation_canonical_json(
    value: bytes,
) -> object:
    if (
        type(value) is not bytes
        or not value
        or len(value) > _MAX_MODEL_RUNTIME_OBSERVATION_CANONICAL_BYTES
    ):
        raise ValueError("model runtime observation canonical JSON must be bounded bytes")
    try:
        return json.loads(
            value.decode("utf-8"),
            object_pairs_hook=_unique_model_runtime_observation_json_object,
            parse_constant=_reject_model_runtime_observation_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ValueError("model runtime observation canonical JSON is invalid") from None


def _unique_model_runtime_observation_json_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_model_runtime_observation_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


@dataclass(frozen=True)
class ModelUsageDelta:
    """One secret-free model usage observation attributed by exact grant/request."""

    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def __post_init__(self) -> None:
        for name in (
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    @classmethod
    def zero(cls) -> ModelUsageDelta:
        return cls(0, 0)

    def plus(self, other: ModelUsageDelta) -> ModelUsageDelta:
        if type(other) is not ModelUsageDelta:
            raise ValueError("usage must be a ModelUsageDelta")
        return ModelUsageDelta(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=(self.cache_read_input_tokens + other.cache_read_input_tokens),
            cache_creation_input_tokens=(
                self.cache_creation_input_tokens + other.cache_creation_input_tokens
            ),
        )


@dataclass(frozen=True)
class GatewayUsageSealEvidence:
    """Secret-safe sidecar seal for exact routes, model runtime, and usage."""

    binding: GatewayAttemptBinding
    model_runtime: ModelRuntimeDeclaration
    model_runtime_observation: GatewayModelRuntimeObservationEvidence
    attempt_gateway_policy_evidence: AttemptGatewayPolicyEvidence
    model_usage: ModelUsageDelta
    model_provider_request_count: int
    oauth_provider_request_count: int
    model_denied_request_count: int
    oauth_denied_request_count: int
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int
    late_model_usage_event_count: int
    unknown_late_usage_event_count: int
    model_active_request_count_at_seal: int
    oauth_active_request_count_at_seal: int
    model_streams_drained: bool
    oauth_streams_drained: bool
    model_usage_segment_sealed: bool
    oauth_usage_segment_sealed: bool
    model_grant_state: AttemptGrantState
    oauth_grant_state: AttemptGrantState
    model_grant_state_transitions: tuple[AttemptGrantState, ...]
    oauth_grant_state_transitions: tuple[AttemptGrantState, ...]
    model_usage_event_count: int
    raw_request_or_response_bodies_persisted: bool
    raw_authorization_material_persisted: bool

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if (
            type(self.model_runtime_observation) is not GatewayModelRuntimeObservationEvidence
            or self.model_runtime_observation.model_runtime != self.model_runtime
        ):
            raise ValueError("model_runtime_observation must match the sealed model runtime")
        if type(self.attempt_gateway_policy_evidence) is not AttemptGatewayPolicyEvidence:
            raise ValueError("attempt_gateway_policy_evidence must be AttemptGatewayPolicyEvidence")
        if type(self.model_usage) is not ModelUsageDelta:
            raise ValueError("model_usage must be a ModelUsageDelta")
        for name in (
            "model_provider_request_count",
            "oauth_provider_request_count",
            "model_denied_request_count",
            "oauth_denied_request_count",
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
            "late_model_usage_event_count",
            "unknown_late_usage_event_count",
            "model_active_request_count_at_seal",
            "oauth_active_request_count_at_seal",
            "model_usage_event_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.unknown_late_usage_event_count != 0:
            raise ValueError("unknown late usage cannot enter a usage seal")
        if self.late_model_usage_event_count > self.model_usage_event_count:
            raise ValueError("late model usage cannot exceed total model usage events")
        if (
            self.model_active_request_count_at_seal != 0
            or self.oauth_active_request_count_at_seal != 0
        ):
            raise ValueError("gateway usage cannot seal active requests")
        for name in (
            "model_streams_drained",
            "oauth_streams_drained",
            "model_usage_segment_sealed",
            "oauth_usage_segment_sealed",
        ):
            if getattr(self, name) is not True:
                raise ValueError(f"{name} must be proven before usage seal")
        expected_transitions = (
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        )
        if (
            self.model_grant_state is not AttemptGrantState.REVOKED
            or self.oauth_grant_state is not AttemptGrantState.REVOKED
            or self.model_grant_state_transitions != expected_transitions
            or self.oauth_grant_state_transitions != expected_transitions
        ):
            raise ValueError("gateway terminal seal requires exact REVOKED transitions")
        if self.raw_request_or_response_bodies_persisted is not False:
            raise ValueError("raw provider bodies cannot enter the usage seal")
        if self.raw_authorization_material_persisted is not False:
            raise ValueError("authorization material cannot enter the usage seal")
        policy_evidence = self.attempt_gateway_policy_evidence
        if not policy_evidence.policy_compliant:
            raise ValueError("terminal usage seal requires policy-compliant gateway evidence")
        local_catalog_fallback_denial_count = sum(
            denial.count
            for denial in policy_evidence.model.denials
            if denial.category is GatewayDenialCategory.LOCAL_CATALOG_FALLBACK
        )
        if (
            self.model_runtime_observation.local_catalog_fallback_request_count
            != local_catalog_fallback_denial_count
        ):
            raise ValueError(
                "model runtime catalog fallback observation must match " "gateway policy denials"
            )
        if self.model_runtime_observation.provider is AgentProvider.CLAUDE_CODE:
            successful_provider_response_count = sum(
                status.count
                for status in policy_evidence.model.status_counts
                if 200 <= status.status_code < 300
            )
            if (
                self.model_runtime_observation.response_model_observed_count
                + self.model_runtime_observation.claude_stream_error_response_count
                != successful_provider_response_count
            ):
                raise ValueError(
                    "Claude response model or stream-error observations must match "
                    "successful provider responses"
                )
        if (
            self.model_runtime_observation.inference_request_count
            != self.model_provider_request_count
            or policy_evidence.model.provider_request_count != self.model_provider_request_count
            or policy_evidence.oauth.provider_request_count != self.oauth_provider_request_count
            or policy_evidence.model.denied_request_count != self.model_denied_request_count
            or policy_evidence.oauth.denied_request_count != self.oauth_denied_request_count
            or policy_evidence.model.active_request_count_at_seal
            != self.model_active_request_count_at_seal
            or policy_evidence.oauth.active_request_count_at_seal
            != self.oauth_active_request_count_at_seal
        ):
            raise ValueError("gateway policy evidence must match terminal request counts")


@dataclass(frozen=True)
class GatewayRevocationStartedEvidence:
    """Atomic model/OAuth sidecar acknowledgement that new requests are rejected."""

    binding: GatewayAttemptBinding
    model_grant_state: AttemptGrantState
    oauth_grant_state: AttemptGrantState
    model_new_requests_rejected: bool
    oauth_new_requests_rejected: bool
    surfaces_transitioned_atomically: bool
    model_active_request_count_at_revoke: int
    oauth_active_request_count_at_revoke: int
    model_cancellation_initiated_request_count: int
    oauth_cancellation_initiated_request_count: int

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if self.model_grant_state is not AttemptGrantState.REVOKING:
            raise ValueError("model gateway must acknowledge REVOKING")
        if self.oauth_grant_state is not AttemptGrantState.REVOKING:
            raise ValueError("OAuth gateway must acknowledge REVOKING")
        if self.model_new_requests_rejected is not True:
            raise ValueError("model gateway must reject new requests")
        if self.oauth_new_requests_rejected is not True:
            raise ValueError("OAuth gateway must reject new requests")
        if self.surfaces_transitioned_atomically is not True:
            raise ValueError("gateway surfaces must transition atomically")
        for name in (
            "model_active_request_count_at_revoke",
            "oauth_active_request_count_at_revoke",
            "model_cancellation_initiated_request_count",
            "oauth_cancellation_initiated_request_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            self.model_cancellation_initiated_request_count
            != self.model_active_request_count_at_revoke
            or self.oauth_cancellation_initiated_request_count
            != self.oauth_active_request_count_at_revoke
        ):
            raise ValueError("revocation must initiate cancellation for every active request")


@dataclass(frozen=True)
class GatewayCancellationEvidence:
    """Exact-grant bulk cancellation acknowledgement from the shared sidecar."""

    binding: GatewayAttemptBinding
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int
    bulk_cancellation_complete: bool

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        for name in (
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.bulk_cancellation_complete is not True:
            raise ValueError("bulk cancellation must complete before stream drain")


@dataclass(frozen=True)
class GatewayQuiescenceObservation:
    """Sidecar-observed active counts for the two declared surfaces."""

    binding: GatewayAttemptBinding
    model_active_request_count: int
    oauth_active_request_count: int

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        for name in ("model_active_request_count", "oauth_active_request_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    @property
    def total_active_request_count(self) -> int:
        return self.model_active_request_count + self.oauth_active_request_count


@dataclass(frozen=True)
class ProcessQuiescenceObservation:
    """Exact-bound process observer count for the closing Agent phase."""

    binding: GatewayAttemptBinding
    active_process_count: int

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if type(self.active_process_count) is not int or self.active_process_count < 0:
            raise ValueError("active_process_count must be a non-negative integer")


@dataclass(frozen=True)
class CloseStreamDrainEvidence:
    """Exact drain verdicts required before usage can seal."""

    binding: GatewayAttemptBinding
    agent_process_streams_drained: bool
    model_gateway_streams_drained: bool
    oauth_gateway_streams_drained: bool

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        for name in (
            "agent_process_streams_drained",
            "model_gateway_streams_drained",
            "oauth_gateway_streams_drained",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")

    @property
    def all_streams_drained(self) -> bool:
        return (
            self.agent_process_streams_drained
            and self.model_gateway_streams_drained
            and self.oauth_gateway_streams_drained
        )


@dataclass(frozen=True)
class AttemptGrantEvidence:
    """Persistable terminal evidence with no credential or raw-provider fields."""

    coding_task_id: str
    gateway_identity_id: str
    attempt_id: str
    grant_id: str
    grant_state: AttemptGrantState
    grant_state_transitions: tuple[AttemptGrantState, ...]
    gateway_activation: GatewayGrantActivatedEvidence
    gateway_revocation_started: GatewayRevocationStartedEvidence
    gateway_cancellation: GatewayCancellationEvidence
    model_runtime: ModelRuntimeDeclaration
    model_runtime_observation: GatewayModelRuntimeObservationEvidence
    attempt_gateway_policy: AttemptGatewayPolicy
    gateway_policy_evidence: AttemptGatewayPolicyEvidence
    model_usage: ModelUsageDelta
    model_request_count: int
    oauth_request_count: int
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int
    late_model_usage_event_count: int
    model_usage_event_count: int
    unknown_late_usage_event_count: int
    model_gateway_active_request_count_at_seal: int
    oauth_gateway_active_request_count_at_seal: int
    process_active_count_at_seal: int
    stream_drain: CloseStreamDrainEvidence
    gateway_usage_seal: GatewayUsageSealEvidence
    raw_provider_output_persisted: bool = False

    def __post_init__(self) -> None:
        for name in (
            "coding_task_id",
            "gateway_identity_id",
            "attempt_id",
            "grant_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        expected_binding = GatewayAttemptBinding(
            coding_task_id=self.coding_task_id,
            gateway_identity_id=self.gateway_identity_id,
            attempt_id=self.attempt_id,
            grant_id=self.grant_id,
        )
        if self.grant_state is not AttemptGrantState.REVOKED:
            raise ValueError("terminal AttemptGrant evidence requires REVOKED state")
        if self.grant_state_transitions != (
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        ):
            raise ValueError("AttemptGrant must follow ACTIVE -> REVOKING -> REVOKED")
        if type(self.gateway_activation) is not GatewayGrantActivatedEvidence:
            raise ValueError("gateway_activation must be GatewayGrantActivatedEvidence")
        if (
            self.gateway_activation.binding != expected_binding
            or self.gateway_activation.model_runtime != self.model_runtime
        ):
            raise ValueError("gateway activation must match AttemptGrant evidence")
        if type(self.gateway_revocation_started) is not GatewayRevocationStartedEvidence:
            raise ValueError("gateway_revocation_started must be GatewayRevocationStartedEvidence")
        if self.gateway_revocation_started.binding != expected_binding:
            raise ValueError("gateway revocation evidence must match AttemptGrant evidence")
        if type(self.gateway_cancellation) is not GatewayCancellationEvidence:
            raise ValueError("gateway_cancellation must be GatewayCancellationEvidence")
        if self.gateway_cancellation.binding != expected_binding:
            raise ValueError("gateway cancellation evidence must match AttemptGrant evidence")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if (
            type(self.model_runtime_observation) is not GatewayModelRuntimeObservationEvidence
            or self.model_runtime_observation.model_runtime != self.model_runtime
            or self.model_runtime_observation.inference_request_count != self.model_request_count
        ):
            raise ValueError("model runtime observation must match AttemptGrant evidence")
        if type(self.attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")
        if type(self.gateway_policy_evidence) is not AttemptGatewayPolicyEvidence:
            raise ValueError("gateway_policy_evidence must be AttemptGatewayPolicyEvidence")
        self.gateway_policy_evidence.validate_against(self.attempt_gateway_policy)
        if self.gateway_activation.attempt_gateway_policy_sha256 != (
            self.attempt_gateway_policy.canonical_sha256
        ):
            raise ValueError("gateway activation must bind the exact Attempt gateway policy")
        if type(self.model_usage) is not ModelUsageDelta:
            raise ValueError("model_usage must be a ModelUsageDelta")
        for name in (
            "model_request_count",
            "oauth_request_count",
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
            "late_model_usage_event_count",
            "model_usage_event_count",
            "unknown_late_usage_event_count",
            "model_gateway_active_request_count_at_seal",
            "oauth_gateway_active_request_count_at_seal",
            "process_active_count_at_seal",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.unknown_late_usage_event_count != 0:
            raise ValueError("unknown late usage cannot be sealed")
        if self.late_model_usage_event_count > self.model_usage_event_count:
            raise ValueError("late model usage cannot exceed total model usage events")
        if (
            self.model_gateway_active_request_count_at_seal != 0
            or self.oauth_gateway_active_request_count_at_seal != 0
            or self.process_active_count_at_seal != 0
        ):
            raise ValueError("AttemptGrant evidence cannot seal active requests")
        if type(self.stream_drain) is not CloseStreamDrainEvidence:
            raise ValueError("stream_drain must be CloseStreamDrainEvidence")
        if self.stream_drain.binding != expected_binding:
            raise ValueError("stream drain must match AttemptGrant evidence")
        if not self.stream_drain.all_streams_drained:
            raise ValueError("AttemptGrant evidence requires drained, sealed usage")
        if type(self.gateway_usage_seal) is not GatewayUsageSealEvidence:
            raise ValueError("gateway_usage_seal must be GatewayUsageSealEvidence")
        if (
            self.gateway_usage_seal.binding != expected_binding
            or self.gateway_usage_seal.model_runtime != self.model_runtime
            or self.gateway_usage_seal.model_runtime_observation != self.model_runtime_observation
            or self.gateway_usage_seal.model_usage != self.model_usage
            or self.gateway_usage_seal.model_provider_request_count != self.model_request_count
            or self.gateway_usage_seal.oauth_provider_request_count != self.oauth_request_count
            or self.gateway_usage_seal.model_cancelled_inflight_request_count
            != self.model_cancelled_inflight_request_count
            or self.gateway_usage_seal.oauth_cancelled_inflight_request_count
            != self.oauth_cancelled_inflight_request_count
            or self.gateway_usage_seal.late_model_usage_event_count
            != self.late_model_usage_event_count
            or self.gateway_usage_seal.model_usage_event_count != self.model_usage_event_count
            or self.gateway_usage_seal.model_active_request_count_at_seal
            != self.model_gateway_active_request_count_at_seal
            or self.gateway_usage_seal.oauth_active_request_count_at_seal
            != self.oauth_gateway_active_request_count_at_seal
            or self.gateway_usage_seal.attempt_gateway_policy_evidence
            != self.gateway_policy_evidence
        ):
            raise ValueError("gateway usage seal must exactly match AttemptGrant evidence")
        if (
            self.gateway_cancellation.model_cancelled_inflight_request_count
            != self.model_cancelled_inflight_request_count
            or self.gateway_cancellation.oauth_cancelled_inflight_request_count
            != self.oauth_cancelled_inflight_request_count
        ):
            raise ValueError("gateway cancellation must exactly match AttemptGrant evidence")
        if self.raw_provider_output_persisted is not False:
            raise ValueError("raw provider output cannot enter AttemptGrant evidence")

    @property
    def binding(self) -> GatewayAttemptBinding:
        return GatewayAttemptBinding(
            coding_task_id=self.coding_task_id,
            gateway_identity_id=self.gateway_identity_id,
            attempt_id=self.attempt_id,
            grant_id=self.grant_id,
        )

    @property
    def request_count(self) -> int:
        return self.model_request_count + self.oauth_request_count

    @property
    def cancelled_inflight_request_count(self) -> int:
        return (
            self.model_cancelled_inflight_request_count
            + self.oauth_cancelled_inflight_request_count
        )

    @property
    def gateway_active_request_count_at_seal(self) -> int:
        return (
            self.model_gateway_active_request_count_at_seal
            + self.oauth_gateway_active_request_count_at_seal
        )

    @property
    def streams_drained(self) -> bool:
        return self.stream_drain.all_streams_drained

    @property
    def usage_segment_sealed(self) -> bool:
        return True


@dataclass
class _GatewayRequest:
    surface: GatewaySurface
    state: GatewayRequestState = GatewayRequestState.OPEN


class AttemptGrant:
    """One thread-safe grant whose identity never changes during revocation."""

    def __init__(
        self,
        *,
        identity: CodingTaskGatewayIdentity,
        attempt_id: str,
        grant_id: str,
        model_runtime: ModelRuntimeDeclaration,
        attempt_gateway_policy: AttemptGatewayPolicy,
        gateway_activation: GatewayGrantActivatedEvidence,
        ledger_authority: _GatewayLedgerAuthority,
    ) -> None:
        if type(identity) is not CodingTaskGatewayIdentity:
            raise ValueError("identity must be a CodingTaskGatewayIdentity")
        validate_stable_identifier("attempt_id", attempt_id)
        validate_stable_identifier("grant_id", grant_id)
        if type(model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if type(attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")
        if type(gateway_activation) is not GatewayGrantActivatedEvidence:
            raise ValueError("gateway_activation must be GatewayGrantActivatedEvidence")
        if type(ledger_authority) is not _GatewayLedgerAuthority:
            raise ValueError("ledger_authority must be an internal gateway authority")
        self._identity = identity
        self._attempt_id = attempt_id
        self._grant_id = grant_id
        self._model_runtime = model_runtime
        self._attempt_gateway_policy = attempt_gateway_policy
        self._binding = GatewayAttemptBinding(
            coding_task_id=identity.coding_task_id,
            gateway_identity_id=identity.identity_id,
            attempt_id=attempt_id,
            grant_id=grant_id,
        )
        if (
            gateway_activation.binding != self._binding
            or gateway_activation.model_runtime != model_runtime
            or gateway_activation.attempt_gateway_policy_sha256
            != attempt_gateway_policy.canonical_sha256
        ):
            raise AttemptGrantActivationFailed(
                "gateway activation acknowledgement does not match the requested grant"
            )
        self._gateway_activation = gateway_activation
        self._ledger_authority = ledger_authority
        self._state = AttemptGrantState.ACTIVE
        self._transitions = [AttemptGrantState.ACTIVE]
        self._requests: dict[str, _GatewayRequest] = {}
        self._model_usage = ModelUsageDelta.zero()
        self._late_model_usage_event_count = 0
        self._cancelled_inflight_request_count = {
            GatewaySurface.MODEL: 0,
            GatewaySurface.OAUTH: 0,
        }
        self._active_request_count_at_revoke = {
            GatewaySurface.MODEL: 0,
            GatewaySurface.OAUTH: 0,
        }
        self._evidence: AttemptGrantEvidence | None = None
        self._lock = threading.RLock()

    @property
    def identity(self) -> CodingTaskGatewayIdentity:
        return self._identity

    @property
    def binding(self) -> GatewayAttemptBinding:
        return self._binding

    @property
    def attempt_id(self) -> str:
        return self._attempt_id

    @property
    def grant_id(self) -> str:
        return self._grant_id

    @property
    def state(self) -> AttemptGrantState:
        with self._lock:
            return self._state

    @property
    def model_usage(self) -> ModelUsageDelta:
        with self._lock:
            return self._model_usage

    @property
    def model_runtime(self) -> ModelRuntimeDeclaration:
        return self._model_runtime

    @property
    def attempt_gateway_policy(self) -> AttemptGatewayPolicy:
        return self._attempt_gateway_policy

    @property
    def active_request_count(self) -> int:
        with self._lock:
            return self._active_request_count_locked()

    @property
    def evidence(self) -> AttemptGrantEvidence:
        with self._lock:
            if self._evidence is None:
                raise AttemptGrantTransitionError(
                    "AttemptGrant evidence is unavailable before REVOKED"
                )
            return self._evidence

    def begin_request(self, surface: GatewaySurface, request_id: str) -> None:
        if type(surface) is not GatewaySurface:
            raise ValueError("surface must be a GatewaySurface")
        validate_stable_identifier("request_id", request_id)
        with self._lock:
            if self._ledger_authority is _GatewayLedgerAuthority.SIDECAR_TERMINAL_SEAL:
                raise AttemptGrantNotActive(
                    "sidecar ledger is authoritative; host request mirroring is forbidden"
                )
            if self._state is not AttemptGrantState.ACTIVE:
                raise AttemptGrantNotActive(
                    f"AttemptGrant is {self._state.name}; new requests require ACTIVE"
                )
            if request_id in self._requests:
                raise AttemptGrantError("gateway request identity must be unique")
            self._requests[request_id] = _GatewayRequest(surface=surface)

    def record_model_usage(
        self,
        request_id: str,
        usage: ModelUsageDelta,
    ) -> None:
        validate_stable_identifier("request_id", request_id)
        if type(usage) is not ModelUsageDelta:
            raise ValueError("usage must be a ModelUsageDelta")
        with self._lock:
            if self._ledger_authority is _GatewayLedgerAuthority.SIDECAR_TERMINAL_SEAL:
                raise AttemptGrantNotActive(
                    "sidecar ledger is authoritative; host usage mirroring is forbidden"
                )
            request = self._requests.get(request_id)
            if request is None:
                raise GatewayRequestNotFound("unknown request for exact AttemptGrant")
            if request.surface is not GatewaySurface.MODEL:
                raise GatewayRequestNotFound("usage requires an exact model request")
            if self._state is AttemptGrantState.REVOKED:
                raise AttemptGrantTransitionError("model usage cannot arrive after REVOKED")
            self._model_usage = self._model_usage.plus(usage)
            if self._state is AttemptGrantState.REVOKING:
                self._late_model_usage_event_count += 1

    def begin_revoke(self) -> tuple[str, ...]:
        """Atomically reject new requests before any external stop operation."""

        with self._lock:
            if self._state is not AttemptGrantState.ACTIVE:
                raise AttemptGrantTransitionError(f"cannot begin revoke from {self._state.name}")
            self._state = AttemptGrantState.REVOKING
            self._transitions.append(AttemptGrantState.REVOKING)
            self._active_request_count_at_revoke = {
                surface: sum(
                    request.surface is surface and request.state is not GatewayRequestState.CLOSED
                    for request in self._requests.values()
                )
                for surface in GatewaySurface
            }
            return tuple(
                sorted(
                    request_id
                    for request_id, request in self._requests.items()
                    if request.state is not GatewayRequestState.CLOSED
                )
            )

    def request_cancellation(self, request_id: str) -> None:
        validate_stable_identifier("request_id", request_id)
        with self._lock:
            if self._state is not AttemptGrantState.REVOKING:
                raise AttemptGrantTransitionError("in-flight cancellation requires REVOKING")
            request = self._requests.get(request_id)
            if request is None:
                raise GatewayRequestNotFound("unknown request for cancellation")
            if request.state is GatewayRequestState.CLOSED:
                raise GatewayRequestNotFound("gateway request is already closed")
            if request.state is GatewayRequestState.OPEN:
                request.state = GatewayRequestState.CANCELLATION_REQUESTED
                self._cancelled_inflight_request_count[request.surface] += 1

    def close_request(self, request_id: str) -> None:
        validate_stable_identifier("request_id", request_id)
        with self._lock:
            request = self._requests.get(request_id)
            if request is None:
                raise GatewayRequestNotFound("unknown request cannot be closed")
            if request.state is GatewayRequestState.CLOSED:
                raise GatewayRequestNotFound("gateway request is already closed")
            request.state = GatewayRequestState.CLOSED

    def _seal(
        self,
        *,
        gateway_quiescence: GatewayQuiescenceObservation,
        process_quiescence: ProcessQuiescenceObservation,
        stream_drain: CloseStreamDrainEvidence,
        gateway_revocation_started: GatewayRevocationStartedEvidence,
        gateway_cancellation: GatewayCancellationEvidence,
        usage_seal: GatewayUsageSealEvidence,
    ) -> AttemptGrantEvidence:
        if type(gateway_quiescence) is not GatewayQuiescenceObservation:
            raise ValueError("gateway_quiescence must be GatewayQuiescenceObservation")
        if type(process_quiescence) is not ProcessQuiescenceObservation:
            raise ValueError("process_quiescence must be a ProcessQuiescenceObservation")
        if type(stream_drain) is not CloseStreamDrainEvidence:
            raise ValueError("stream_drain must be CloseStreamDrainEvidence")
        if type(gateway_revocation_started) is not GatewayRevocationStartedEvidence:
            raise ValueError("gateway_revocation_started must be GatewayRevocationStartedEvidence")
        if type(gateway_cancellation) is not GatewayCancellationEvidence:
            raise ValueError("gateway_cancellation must be GatewayCancellationEvidence")
        if type(usage_seal) is not GatewayUsageSealEvidence:
            raise ValueError("usage_seal must be GatewayUsageSealEvidence")
        with self._lock:
            if self._state is not AttemptGrantState.REVOKING:
                raise AttemptGrantTransitionError("AttemptGrant can seal only from REVOKING")
            self._validate_gateway_revocation_started(gateway_revocation_started)
            if gateway_cancellation.binding != self._binding:
                raise AttemptGrantUsageSealMismatch(
                    "gateway cancellation does not match the closing AttemptGrant"
                )
            if gateway_quiescence.binding != self._binding:
                raise AttemptGrantUsageSealMismatch(
                    "gateway quiescence does not match the closing AttemptGrant"
                )
            if process_quiescence.binding != self._binding:
                raise AttemptGrantUsageSealMismatch(
                    "process quiescence does not match the closing AttemptGrant"
                )
            if stream_drain.binding != self._binding:
                raise AttemptGrantUsageSealMismatch(
                    "stream drain does not match the closing AttemptGrant"
                )
            try:
                usage_seal.attempt_gateway_policy_evidence.validate_against(
                    self._attempt_gateway_policy
                )
            except ValueError:
                raise AttemptGrantUsageSealMismatch(
                    "gateway policy evidence does not match the closing AttemptGrant"
                ) from None
            gateway_active_count = self._active_request_count_locked()
            if gateway_active_count != 0:
                raise AttemptGrantNotQuiescent(
                    "gateway active request count must be zero before seal"
                )
            if gateway_quiescence.total_active_request_count != 0:
                raise AttemptGrantNotQuiescent(
                    "observed gateway active request count must be zero before seal"
                )
            if process_quiescence.active_process_count != 0:
                raise AttemptGrantNotQuiescent("process active count must be zero before seal")
            if not stream_drain.all_streams_drained:
                raise AttemptGrantNotQuiescent("streams are not drained; AttemptGrant cannot seal")
            if (
                gateway_cancellation.model_cancelled_inflight_request_count
                != gateway_revocation_started.model_cancellation_initiated_request_count
                or gateway_cancellation.oauth_cancelled_inflight_request_count
                != gateway_revocation_started.oauth_cancellation_initiated_request_count
            ):
                raise AttemptGrantUsageSealMismatch(
                    "gateway cancellation does not match the revocation snapshot"
                )
            if self._ledger_authority is _GatewayLedgerAuthority.IN_MEMORY_TEST_RELAY:
                model_request_count = sum(
                    request.surface is GatewaySurface.MODEL for request in self._requests.values()
                )
                oauth_request_count = sum(
                    request.surface is GatewaySurface.OAUTH for request in self._requests.values()
                )
                model_usage = self._model_usage
                late_model_usage_event_count = self._late_model_usage_event_count
                model_cancelled_count = self._cancelled_inflight_request_count[GatewaySurface.MODEL]
                oauth_cancelled_count = self._cancelled_inflight_request_count[GatewaySurface.OAUTH]
            else:
                if self._requests or self._model_usage != ModelUsageDelta.zero():
                    raise AttemptGrantUsageSealMismatch(
                        "sidecar-authoritative grant cannot contain a host request ledger"
                    )
                model_request_count = usage_seal.model_provider_request_count
                oauth_request_count = usage_seal.oauth_provider_request_count
                model_usage = usage_seal.model_usage
                late_model_usage_event_count = usage_seal.late_model_usage_event_count
                model_cancelled_count = gateway_cancellation.model_cancelled_inflight_request_count
                oauth_cancelled_count = gateway_cancellation.oauth_cancelled_inflight_request_count
            if (
                usage_seal.binding != self._binding
                or usage_seal.model_runtime != self._model_runtime
                or usage_seal.model_runtime_observation.provider is not self._identity.provider
                or usage_seal.model_runtime_observation.model_runtime != self._model_runtime
                or usage_seal.model_runtime_observation.inference_request_count
                != model_request_count
                or usage_seal.model_usage != model_usage
                or usage_seal.model_provider_request_count != model_request_count
                or usage_seal.oauth_provider_request_count != oauth_request_count
                or usage_seal.model_cancelled_inflight_request_count != model_cancelled_count
                or usage_seal.oauth_cancelled_inflight_request_count != oauth_cancelled_count
                or usage_seal.late_model_usage_event_count != late_model_usage_event_count
                or usage_seal.model_active_request_count_at_seal
                != gateway_quiescence.model_active_request_count
                or usage_seal.oauth_active_request_count_at_seal
                != gateway_quiescence.oauth_active_request_count
                or usage_seal.model_streams_drained != stream_drain.model_gateway_streams_drained
                or usage_seal.oauth_streams_drained != stream_drain.oauth_gateway_streams_drained
            ):
                raise AttemptGrantUsageSealMismatch(
                    "gateway usage seal does not match the closing AttemptGrant"
                )
            transitions = (*self._transitions, AttemptGrantState.REVOKED)
            evidence = AttemptGrantEvidence(
                coding_task_id=self._identity.coding_task_id,
                gateway_identity_id=self._identity.identity_id,
                attempt_id=self._attempt_id,
                grant_id=self._grant_id,
                grant_state=AttemptGrantState.REVOKED,
                grant_state_transitions=transitions,
                gateway_activation=self._gateway_activation,
                gateway_revocation_started=gateway_revocation_started,
                gateway_cancellation=gateway_cancellation,
                model_runtime=self._model_runtime,
                model_runtime_observation=usage_seal.model_runtime_observation,
                attempt_gateway_policy=self._attempt_gateway_policy,
                gateway_policy_evidence=usage_seal.attempt_gateway_policy_evidence,
                model_usage=model_usage,
                model_request_count=model_request_count,
                oauth_request_count=oauth_request_count,
                model_cancelled_inflight_request_count=model_cancelled_count,
                oauth_cancelled_inflight_request_count=oauth_cancelled_count,
                late_model_usage_event_count=late_model_usage_event_count,
                model_usage_event_count=usage_seal.model_usage_event_count,
                unknown_late_usage_event_count=0,
                model_gateway_active_request_count_at_seal=(
                    gateway_quiescence.model_active_request_count
                ),
                oauth_gateway_active_request_count_at_seal=(
                    gateway_quiescence.oauth_active_request_count
                ),
                process_active_count_at_seal=process_quiescence.active_process_count,
                stream_drain=stream_drain,
                gateway_usage_seal=usage_seal,
            )
            self._state = AttemptGrantState.REVOKED
            self._transitions.append(AttemptGrantState.REVOKED)
            self._model_usage = model_usage
            self._late_model_usage_event_count = late_model_usage_event_count
            self._evidence = evidence
            return evidence

    def _validate_gateway_revocation_started(
        self,
        evidence: GatewayRevocationStartedEvidence,
    ) -> None:
        if type(evidence) is not GatewayRevocationStartedEvidence:
            raise AttemptGrantRevocationEvidenceMismatch(
                "gateway revocation evidence has the wrong type"
            )
        if evidence.binding != self._binding:
            raise AttemptGrantRevocationEvidenceMismatch(
                "gateway revocation evidence does not match the closing AttemptGrant"
            )
        if self._ledger_authority is _GatewayLedgerAuthority.IN_MEMORY_TEST_RELAY and (
            evidence.model_active_request_count_at_revoke
            != self._active_request_count_at_revoke[GatewaySurface.MODEL]
            or evidence.oauth_active_request_count_at_revoke
            != self._active_request_count_at_revoke[GatewaySurface.OAUTH]
        ):
            raise AttemptGrantRevocationEvidenceMismatch(
                "gateway revocation snapshot does not match the host event ledger"
            )

    def _active_request_count_locked(self) -> int:
        return sum(
            request.state is not GatewayRequestState.CLOSED for request in self._requests.values()
        )


@dataclass(frozen=True)
class FinalizationGatewayIsolationRequest:
    """Task-bound request to disable and observe finalization network isolation."""

    coding_task_id: str
    gateway_identity_id: str

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier("gateway_identity_id", self.gateway_identity_id)


@dataclass(frozen=True)
class FinalizationGatewayIsolationEvidence:
    """Authoritative runtime observation required before finalization begins."""

    coding_task_id: str
    gateway_identity_id: str
    attempt_grant_created: bool
    model_gateway_available: bool
    external_network_available: bool
    model_usage: ModelUsageDelta

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier("gateway_identity_id", self.gateway_identity_id)
        if self.attempt_grant_created is not False:
            raise ValueError("finalization cannot create an AttemptGrant")
        if self.model_gateway_available is not False:
            raise ValueError("model gateway must be unavailable in finalization")
        if self.external_network_available is not False:
            raise ValueError("external network must be unavailable in finalization")
        if self.model_usage != ModelUsageDelta.zero():
            raise ValueError("finalization model usage must be zero")


class AttemptGrantRegistry:
    """Own all grants for one stable CodingTask gateway identity."""

    def __init__(
        self,
        *,
        identity: CodingTaskGatewayIdentity,
        gateway_bundle: DeclaredGatewayBundle,
    ) -> None:
        if type(identity) is not CodingTaskGatewayIdentity:
            raise ValueError("identity must be a CodingTaskGatewayIdentity")
        if type(gateway_bundle) is not DeclaredGatewayBundle:
            raise ValueError("gateway_bundle must be a DeclaredGatewayBundle")
        if gateway_bundle.identity != identity:
            raise ValueError("gateway bundle must match the stable task identity")
        self._identity = identity
        self._gateway_bundle = gateway_bundle
        self._ledger_authority = _GatewayLedgerAuthority.SIDECAR_TERMINAL_SEAL
        self._grants: dict[str, AttemptGrant] = {}
        self._attempt_ids: set[str] = set()
        self._current_grant_id: str | None = None
        self._finalization_entered = False
        self._lock = threading.RLock()

    @property
    def identity(self) -> CodingTaskGatewayIdentity:
        return self._identity

    @property
    def gateway_bundle(self) -> DeclaredGatewayBundle:
        return self._gateway_bundle

    @classmethod
    def _for_in_memory_contract_tests(
        cls,
        *,
        identity: CodingTaskGatewayIdentity,
        gateway_bundle: DeclaredGatewayBundle,
    ) -> AttemptGrantRegistry:
        """Build the non-production relay used only by focused state-machine tests."""

        registry = cls(identity=identity, gateway_bundle=gateway_bundle)
        registry._ledger_authority = _GatewayLedgerAuthority.IN_MEMORY_TEST_RELAY
        return registry

    @property
    def current_grant(self) -> AttemptGrant | None:
        with self._lock:
            if self._current_grant_id is None:
                return None
            return self._grants[self._current_grant_id]

    def activate(
        self,
        *,
        attempt_id: str,
        grant_id: str,
        model_runtime: ModelRuntimeDeclaration,
        attempt_gateway_policy: AttemptGatewayPolicy,
        activate_gateway: Callable[[GatewayGrantActivationRequest], GatewayGrantActivatedEvidence],
    ) -> AttemptGrant:
        validate_stable_identifier("attempt_id", attempt_id)
        validate_stable_identifier("grant_id", grant_id)
        if type(model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if type(attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")
        if (
            attempt_gateway_policy.model.allowed_routes != self._gateway_bundle.model.allowed_routes
            or attempt_gateway_policy.oauth.allowed_routes
            != self._gateway_bundle.oauth.allowed_routes
        ):
            raise ValueError("Attempt gateway policy must match the exact declared routes")
        if not callable(activate_gateway):
            raise ValueError("activate_gateway must be callable")
        with self._lock:
            if self._finalization_entered:
                raise AttemptGrantNotActive("finalization forbids every subsequent AttemptGrant")
            if self._current_grant_id is not None:
                state = self._grants[self._current_grant_id].state
                raise AttemptGrantNotActive(
                    f"current AttemptGrant is {state.name}; it must be REVOKED"
                )
            if grant_id in self._grants:
                raise AttemptGrantError("grant_id must be unique within a CodingTask")
            if attempt_id in self._attempt_ids:
                raise AttemptGrantError("attempt_id must be unique within a CodingTask")
            activation_request = GatewayGrantActivationRequest(
                binding=GatewayAttemptBinding(
                    coding_task_id=self._identity.coding_task_id,
                    gateway_identity_id=self._identity.identity_id,
                    attempt_id=attempt_id,
                    grant_id=grant_id,
                ),
                model_runtime=model_runtime,
                attempt_gateway_policy=attempt_gateway_policy,
            )
            try:
                gateway_activation = activate_gateway(activation_request)
            except Exception:
                raise AttemptGrantActivationFailed("shared gateway activation failed") from None
            if (
                type(gateway_activation) is not GatewayGrantActivatedEvidence
                or gateway_activation.binding != activation_request.binding
                or gateway_activation.model_runtime != model_runtime
                or gateway_activation.attempt_gateway_policy_sha256
                != attempt_gateway_policy.canonical_sha256
            ):
                raise AttemptGrantActivationFailed(
                    "shared gateway activation acknowledgement did not match the request"
                )
            grant = AttemptGrant(
                identity=self._identity,
                attempt_id=attempt_id,
                grant_id=grant_id,
                model_runtime=model_runtime,
                attempt_gateway_policy=attempt_gateway_policy,
                gateway_activation=gateway_activation,
                ledger_authority=self._ledger_authority,
            )
            self._grants[grant_id] = grant
            self._attempt_ids.add(attempt_id)
            self._current_grant_id = grant_id
            return grant

    def require_grant(self, grant_id: str) -> AttemptGrant:
        validate_stable_identifier("grant_id", grant_id)
        with self._lock:
            try:
                return self._grants[grant_id]
            except KeyError:
                raise UnknownAttemptGrant("unknown grant identity") from None

    def record_model_usage(
        self,
        *,
        grant_id: str,
        request_id: str,
        usage: ModelUsageDelta,
    ) -> None:
        """Attribute by exact grant; never fall back to the current grant."""

        self.require_grant(grant_id).record_model_usage(request_id, usage)

    def seal_revocation(
        self,
        *,
        grant_id: str,
        gateway_quiescence: GatewayQuiescenceObservation,
        process_quiescence: ProcessQuiescenceObservation,
        stream_drain: CloseStreamDrainEvidence,
        gateway_revocation_started: GatewayRevocationStartedEvidence,
        gateway_cancellation: GatewayCancellationEvidence,
        usage_seal: GatewayUsageSealEvidence,
    ) -> AttemptGrantEvidence:
        with self._lock:
            grant = self.require_grant(grant_id)
            if self._current_grant_id != grant_id:
                raise AttemptGrantTransitionError(
                    "only the current AttemptGrant can complete revocation"
                )
            evidence = grant._seal(
                gateway_quiescence=gateway_quiescence,
                process_quiescence=process_quiescence,
                stream_drain=stream_drain,
                gateway_revocation_started=gateway_revocation_started,
                gateway_cancellation=gateway_cancellation,
                usage_seal=usage_seal,
            )
            self._current_grant_id = None
            return evidence

    def enter_finalization(
        self,
        *,
        observe_gateway_isolation: Callable[
            [FinalizationGatewayIsolationRequest], FinalizationGatewayIsolationEvidence
        ],
    ) -> FinalizationGatewayIsolationEvidence:
        if not callable(observe_gateway_isolation):
            raise ValueError("observe_gateway_isolation must be callable")
        with self._lock:
            if self._current_grant_id is not None:
                state = self._grants[self._current_grant_id].state
                raise AttemptGrantNotActive(
                    f"finalization requires no grant; current grant is {state.name}"
                )
            if self._finalization_entered:
                raise AttemptGrantTransitionError("finalization was already entered")
            request = FinalizationGatewayIsolationRequest(
                coding_task_id=self._identity.coding_task_id,
                gateway_identity_id=self._identity.identity_id,
            )
            try:
                evidence = observe_gateway_isolation(request)
            except Exception:
                raise FinalizationGatewayIsolationFailed(
                    "finalization gateway isolation observation failed"
                ) from None
            if (
                type(evidence) is not FinalizationGatewayIsolationEvidence
                or evidence.coding_task_id != request.coding_task_id
                or evidence.gateway_identity_id != request.gateway_identity_id
            ):
                raise FinalizationGatewayIsolationFailed(
                    "finalization gateway isolation evidence did not match the CodingTask"
                )
            self._finalization_entered = True
            return evidence


@dataclass(frozen=True)
class AgentPhaseClockEvidence:
    binding: GatewayAttemptBinding
    resolved_timeout_seconds: int
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    deadline_reached: bool

    def __post_init__(self) -> None:
        if type(self.binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if (
            type(self.resolved_timeout_seconds) is not int
            or not 1 <= self.resolved_timeout_seconds <= 7200
        ):
            raise ValueError("Agent phase timeout must be between 1 and 7200 seconds")
        for name in (
            "started_monotonic",
            "deadline_monotonic",
            "ended_monotonic",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if not math.isclose(
            self.deadline_monotonic - self.started_monotonic,
            self.resolved_timeout_seconds,
        ):
            raise ValueError("Agent deadline must derive from its own start clock")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("Agent phase clock moved backwards")
        if type(self.deadline_reached) is not bool:
            raise ValueError("deadline_reached must be a bool")
        if self.deadline_reached is not (self.ended_monotonic >= self.deadline_monotonic):
            raise ValueError("deadline_reached must match the Agent clock")

    @property
    def attempt_id(self) -> str:
        return self.binding.attempt_id

    @property
    def grant_id(self) -> str:
        return self.binding.grant_id


class AgentPhaseClock:
    """One Agent-work clock, stopped before the close clock can start."""

    def __init__(
        self,
        *,
        binding: GatewayAttemptBinding,
        timeout_seconds: int,
        monotonic_clock: Callable[[], float],
    ) -> None:
        if type(binding) is not GatewayAttemptBinding:
            raise ValueError("binding must be a GatewayAttemptBinding")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 7200:
            raise ValueError("Agent phase timeout must be between 1 and 7200 seconds")
        if not callable(monotonic_clock):
            raise ValueError("monotonic_clock must be callable")
        self._binding = binding
        self._timeout_seconds = timeout_seconds
        self._clock = monotonic_clock
        self._started = _read_clock(monotonic_clock)
        self._deadline = self._started + timeout_seconds
        self._evidence: AgentPhaseClockEvidence | None = None

    @classmethod
    def start(
        cls,
        *,
        binding: GatewayAttemptBinding,
        timeout_seconds: int,
        monotonic_clock: Callable[[], float],
    ) -> AgentPhaseClock:
        return cls(
            binding=binding,
            timeout_seconds=timeout_seconds,
            monotonic_clock=monotonic_clock,
        )

    def stop(
        self,
        *,
        ended_monotonic: float | None = None,
    ) -> AgentPhaseClockEvidence:
        if self._evidence is not None:
            raise AttemptGrantTransitionError("Agent phase clock is already stopped")
        ended = _read_clock(self._clock) if ended_monotonic is None else ended_monotonic
        if (
            isinstance(ended, bool)
            or not isinstance(ended, (int, float))
            or not math.isfinite(ended)
        ):
            raise ValueError("ended_monotonic must be a finite number")
        if ended < self._started:
            raise RuntimeError("monotonic clock moved backwards")
        self._evidence = AgentPhaseClockEvidence(
            binding=self._binding,
            resolved_timeout_seconds=self._timeout_seconds,
            started_monotonic=self._started,
            deadline_monotonic=self._deadline,
            ended_monotonic=ended,
            deadline_reached=ended >= self._deadline,
        )
        return self._evidence

    @property
    def started_monotonic(self) -> float:
        return self._started

    @property
    def deadline_monotonic(self) -> float:
        return self._deadline


class AgentPhaseCloseDeadlineExceeded(AttemptGrantError):
    """The independent close clock expired while the grant stayed REVOKING."""

    def __init__(
        self,
        *,
        attempt_id: str,
        grant_id: str,
        grant_state: AttemptGrantState,
        close_started_monotonic: float,
        close_deadline_monotonic: float,
        partial_evidence: AgentPhaseClosePartialEvidence | None = None,
    ) -> None:
        validate_stable_identifier("attempt_id", attempt_id)
        validate_stable_identifier("grant_id", grant_id)
        if type(grant_state) is not AttemptGrantState:
            raise ValueError("grant_state must be an AttemptGrantState")
        for name, value in (
            ("close_started_monotonic", close_started_monotonic),
            ("close_deadline_monotonic", close_deadline_monotonic),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if close_deadline_monotonic <= close_started_monotonic:
            raise ValueError("close deadline must follow close start")
        self.attempt_id = attempt_id
        self.grant_id = grant_id
        self.grant_state = grant_state
        self.close_started_monotonic = close_started_monotonic
        self.close_deadline_monotonic = close_deadline_monotonic
        if (
            partial_evidence is not None
            and type(partial_evidence) is not AgentPhaseClosePartialEvidence
        ):
            raise ValueError("partial_evidence must be AgentPhaseClosePartialEvidence")
        self.partial_evidence = partial_evidence
        super().__init__("agent-phase close barrier deadline exceeded")


class AgentPhaseCloseFailureReason(str, Enum):
    """Allowlisted, provider-data-free reason retained for a close rejection."""

    ACTIVE_AGENT_CONTAINER_UNAVAILABLE = "active_agent_container_unavailable"
    AGENT_PROCESS_COUNT_OBSERVATION_FAILED = (
        "agent_process_count_observation_failed"
    )
    AGENT_PROCESS_STOP_FAILED = "agent_process_stop_failed"
    CREDENTIAL_ROTATION_REGISTRATION_FAILED = (
        "credential_rotation_registration_failed"
    )
    TOOL_MEDIATOR_QUIESCENCE_FAILED = "tool_mediator_quiescence_failed"
    HOOK_DISPATCH_QUIESCENCE_FAILED = "hook_dispatch_quiescence_failed"
    CANCELLATION_INCOMPLETE = "cancellation_incomplete"
    STREAM_DRAIN_UNPROVEN = "stream_drain_unproven"
    QUIESCENCE_UNPROVEN = "quiescence_unproven"
    ACTIVE_REQUESTS_PRESENT = "active_requests_present"
    USAGE_SEGMENT_ALREADY_SEALED = "usage_segment_already_sealed"
    USAGE_ATTRIBUTION_POISONED = "usage_attribution_poisoned"
    UNKNOWN_LATE_USAGE = "unknown_late_usage"
    MODEL_OBSERVATION_POISONED = "model_observation_poisoned"
    MODEL_OBSERVATION_INEXACT = "model_observation_inexact"
    MODEL_OBSERVATION_CATALOG_ACCOUNTING_INEXACT = (
        "model_observation_catalog_accounting_inexact"
    )
    MODEL_OBSERVATION_UNEXPECTED_CATALOG_FALLBACK = (
        "model_observation_unexpected_catalog_fallback"
    )
    MODEL_OBSERVATION_ZERO_INFERENCE_INEXACT = (
        "model_observation_zero_inference_inexact"
    )
    MODEL_OBSERVATION_REQUEST_ENVELOPE_COUNT_INEXACT = (
        "model_observation_request_envelope_count_inexact"
    )
    MODEL_OBSERVATION_REQUESTED_MODEL_COUNT_INEXACT = (
        "model_observation_requested_model_count_inexact"
    )
    MODEL_OBSERVATION_PARAMETER_COUNT_INEXACT = (
        "model_observation_parameter_count_inexact"
    )
    MODEL_OBSERVATION_CLAUDE_RESPONSE_COUNT_INEXACT = (
        "model_observation_claude_response_count_inexact"
    )
    MODEL_OBSERVATION_CODEX_IDENTITY_INEXACT = (
        "model_observation_codex_identity_inexact"
    )
    MODEL_OBSERVATION_CODEX_RESPONSE_COUNT_INEXACT = (
        "model_observation_codex_response_count_inexact"
    )
    # Historical aggregate retained for decoding already-sealed evidence.
    RESPONSE_EVENT_MALFORMED = "response_event_malformed"
    RESPONSE_EVENT_JSON_MALFORMED = "response_event_json_malformed"
    RESPONSE_ERROR_ENVELOPE_INEXACT = "response_error_envelope_inexact"
    RESPONSE_UTF8_MALFORMED = "response_utf8_malformed"
    RESPONSE_EVENT_AFTER_ERROR_INEXACT = "response_event_after_error_inexact"
    RESPONSE_MESSAGE_START_DUPLICATE = "response_message_start_duplicate"
    RESPONSE_MESSAGE_START_ENVELOPE_INEXACT = (
        "response_message_start_envelope_inexact"
    )
    RESPONSE_MODEL_IDENTITY_INEXACT = "response_model_identity_inexact"
    RESPONSE_MODEL_MISSING = "response_model_missing"
    RESPONSE_EVENT_OVERSIZED = "response_event_oversized"
    RESPONSE_MODEL_INEXACT = "response_model_inexact"
    RESPONSE_STREAM_INCOMPLETE = "response_stream_incomplete"


class AgentPhaseCloseDiagnosedFailure(AttemptGrantError):
    """Internal signal carrying only one allowlisted safe reason code."""

    def __init__(self, reason: AgentPhaseCloseFailureReason) -> None:
        if type(reason) is not AgentPhaseCloseFailureReason:
            raise ValueError("reason must be an AgentPhaseCloseFailureReason")
        self.reason = reason
        super().__init__(f"agent-phase close rejected: {reason.value}")


class AgentPhaseCloseOperationFailed(AttemptGrantError):
    """One named close operation returned an invalid fail-closed result."""

    def __init__(
        self,
        operation: str,
        *,
        partial_evidence: AgentPhaseClosePartialEvidence | None = None,
    ) -> None:
        validate_stable_identifier("operation", operation)
        if (
            partial_evidence is not None
            and type(partial_evidence) is not AgentPhaseClosePartialEvidence
        ):
            raise ValueError("partial_evidence must be AgentPhaseClosePartialEvidence")
        self.operation = operation
        self.partial_evidence = partial_evidence
        super().__init__(f"agent-phase close operation failed: {operation}")


@dataclass(frozen=True)
class AgentPhaseClosePartialEvidence:
    """Immutable safe-prefix evidence retained when the close barrier cannot seal."""

    agent_phase: AgentPhaseClockEvidence
    resolved_close_timeout_seconds: int
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float
    grant_state: AttemptGrantState
    operations: tuple[str, ...]
    failed_operation: str
    failure_reason: AgentPhaseCloseFailureReason | None = None
    gateway_revocation_started: GatewayRevocationStartedEvidence | None = None
    stopped_process_count: int | None = None
    gateway_cancellation: GatewayCancellationEvidence | None = None
    stream_drain: CloseStreamDrainEvidence | None = None
    process_quiescence: ProcessQuiescenceObservation | None = None
    gateway_quiescence: GatewayQuiescenceObservation | None = None
    usage_seal: GatewayUsageSealEvidence | None = None

    def __post_init__(self) -> None:
        if type(self.agent_phase) is not AgentPhaseClockEvidence:
            raise ValueError("agent_phase must be AgentPhaseClockEvidence")
        if (
            type(self.resolved_close_timeout_seconds) is not int
            or self.resolved_close_timeout_seconds <= 0
        ):
            raise ValueError("close timeout must be a positive integer")
        for name in (
            "close_started_monotonic",
            "close_deadline_monotonic",
            "close_ended_monotonic",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if not math.isclose(
            self.close_deadline_monotonic - self.close_started_monotonic,
            self.resolved_close_timeout_seconds,
        ):
            raise ValueError("partial close evidence must retain the independent close clock")
        if self.close_ended_monotonic < self.close_started_monotonic:
            raise ValueError("partial close evidence clock moved backwards")
        if self.grant_state is not AttemptGrantState.REVOKING:
            raise ValueError("partial close evidence requires the grant to remain REVOKING")
        full_prefix = (
            "grant_revoke_started",
            "agent_processes_stopped",
            "inflight_requests_cancelled",
            "streams_drained",
            "quiescence_observed",
            "before_usage_seal_completed",
            "usage_sealed",
        )
        if self.operations != full_prefix[: len(self.operations)]:
            raise ValueError("partial close operations must be an exact safe prefix")
        validate_stable_identifier("failed_operation", self.failed_operation)
        if self.failure_reason is not None:
            if type(self.failure_reason) is not AgentPhaseCloseFailureReason:
                raise ValueError("failure_reason must be allowlisted or None")
            if self.failed_operation != "usage_sealed":
                raise ValueError("a safe failure reason is valid only for usage_sealed")
        expected_fields = (
            ("grant_revoke_started", "gateway_revocation_started"),
            ("agent_processes_stopped", "stopped_process_count"),
            ("inflight_requests_cancelled", "gateway_cancellation"),
            ("streams_drained", "stream_drain"),
        )
        for operation, field in expected_fields:
            if (operation in self.operations) is not (getattr(self, field) is not None):
                raise ValueError(f"{field} must exactly match the completed safe prefix")
        quiescence_complete = "quiescence_observed" in self.operations
        if quiescence_complete and (
            self.process_quiescence is None or self.gateway_quiescence is None
        ):
            raise ValueError("completed quiescence requires both observer fields")
        if not quiescence_complete and (
            self.process_quiescence is not None or self.gateway_quiescence is not None
        ):
            if self.failed_operation != "quiescence_observed":
                raise ValueError("partial quiescence is valid only at the quiescence failure")
            if self.gateway_quiescence is not None and self.process_quiescence is None:
                raise ValueError("gateway quiescence cannot precede process quiescence")
        if ("usage_sealed" in self.operations) is not (self.usage_seal is not None):
            raise ValueError("usage_seal must exactly match the completed safe prefix")
        for field in (
            "gateway_revocation_started",
            "gateway_cancellation",
            "stream_drain",
            "process_quiescence",
            "gateway_quiescence",
            "usage_seal",
        ):
            evidence = getattr(self, field)
            if evidence is not None and evidence.binding != self.agent_phase.binding:
                raise ValueError(f"{field} must match the closing Attempt binding")
        if self.stopped_process_count is not None and (
            type(self.stopped_process_count) is not int or self.stopped_process_count < 0
        ):
            raise ValueError("stopped_process_count must be a non-negative integer")


@dataclass(frozen=True)
class AgentPhaseCloseEvidence:
    agent_phase: AgentPhaseClockEvidence
    resolved_close_timeout_seconds: int
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float
    operations: tuple[str, ...]
    stopped_process_count: int
    grant_evidence: AttemptGrantEvidence

    def __post_init__(self) -> None:
        if type(self.agent_phase) is not AgentPhaseClockEvidence:
            raise ValueError("agent_phase must be AgentPhaseClockEvidence")
        if (
            type(self.resolved_close_timeout_seconds) is not int
            or self.resolved_close_timeout_seconds <= 0
        ):
            raise ValueError("close timeout must be a positive integer")
        for name in (
            "close_started_monotonic",
            "close_deadline_monotonic",
            "close_ended_monotonic",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        expected_close_start = (
            self.agent_phase.deadline_monotonic
            if self.agent_phase.deadline_reached
            else self.agent_phase.ended_monotonic
        )
        if not math.isclose(self.close_started_monotonic, expected_close_start):
            raise ValueError("close clock must be anchored atomically at Agent exit")
        if not math.isclose(
            self.close_deadline_monotonic - self.close_started_monotonic,
            self.resolved_close_timeout_seconds,
        ):
            raise ValueError("close deadline must derive from its independent start clock")
        if not (
            self.close_started_monotonic
            <= self.close_ended_monotonic
            < self.close_deadline_monotonic
        ):
            raise ValueError("successful close must finish inside its own deadline")
        if self.operations != (
            "grant_revoke_started",
            "agent_processes_stopped",
            "inflight_requests_cancelled",
            "streams_drained",
            "quiescence_observed",
            "before_usage_seal_completed",
            "usage_sealed",
            "grant_revoked",
        ):
            raise ValueError("close barrier operations are out of order")
        if type(self.stopped_process_count) is not int or self.stopped_process_count < 0:
            raise ValueError("stopped_process_count must be a non-negative integer")
        if type(self.grant_evidence) is not AttemptGrantEvidence:
            raise ValueError("grant_evidence must be AttemptGrantEvidence")
        if self.agent_phase.binding != self.grant_evidence.binding:
            raise ValueError(
                "Agent clock and terminal evidence require the same gateway Attempt binding"
            )


@dataclass
class _AgentPhaseCloseCapture:
    operations: list[str]
    gateway_revocation_started: GatewayRevocationStartedEvidence | None = None
    stopped_process_count: int | None = None
    gateway_cancellation: GatewayCancellationEvidence | None = None
    stream_drain: CloseStreamDrainEvidence | None = None
    process_quiescence: ProcessQuiescenceObservation | None = None
    gateway_quiescence: GatewayQuiescenceObservation | None = None
    usage_seal: GatewayUsageSealEvidence | None = None


class AgentPhaseCloseBarrier:
    """Run the fixed fail-closed barrier under its own monotonic clock."""

    def __init__(self, *, monotonic_clock: Callable[[], float]) -> None:
        if not callable(monotonic_clock):
            raise ValueError("monotonic_clock must be callable")
        self._clock = monotonic_clock

    def close(
        self,
        *,
        registry: AttemptGrantRegistry,
        grant_id: str,
        agent_phase: AgentPhaseClockEvidence,
        close_timeout_seconds: int,
        close_started_monotonic: float | None = None,
        begin_gateway_revocation: Callable[[str, float], GatewayRevocationStartedEvidence],
        stop_processes: Callable[[float], int],
        await_inflight_cancellation: Callable[[str, float], GatewayCancellationEvidence],
        drain_streams: Callable[[float], CloseStreamDrainEvidence],
        observe_process_quiescence: Callable[[float], ProcessQuiescenceObservation],
        observe_gateway_quiescence: Callable[[float], GatewayQuiescenceObservation],
        before_usage_seal: Callable[[float], bool],
        seal_usage_segment: Callable[[str, float], GatewayUsageSealEvidence],
    ) -> AgentPhaseCloseEvidence:
        if type(registry) is not AttemptGrantRegistry:
            raise ValueError("registry must be an AttemptGrantRegistry")
        if type(agent_phase) is not AgentPhaseClockEvidence:
            raise ValueError("agent_phase must be AgentPhaseClockEvidence")
        if type(close_timeout_seconds) is not int or close_timeout_seconds <= 0:
            raise ValueError("close_timeout_seconds must be a positive integer")
        for name, operation in (
            ("begin_gateway_revocation", begin_gateway_revocation),
            ("stop_processes", stop_processes),
            ("await_inflight_cancellation", await_inflight_cancellation),
            ("drain_streams", drain_streams),
            ("observe_process_quiescence", observe_process_quiescence),
            ("observe_gateway_quiescence", observe_gateway_quiescence),
            ("before_usage_seal", before_usage_seal),
            ("seal_usage_segment", seal_usage_segment),
        ):
            if not callable(operation):
                raise ValueError(f"{name} must be callable")
        grant = registry.require_grant(grant_id)
        if agent_phase.binding != grant.binding:
            raise ValueError("Agent phase clock must belong to the same AttemptGrant")
        close_started = (
            _read_clock(self._clock) if close_started_monotonic is None else close_started_monotonic
        )
        if (
            isinstance(close_started, bool)
            or not isinstance(close_started, (int, float))
            or not math.isfinite(close_started)
        ):
            raise ValueError("close_started_monotonic must be finite")
        expected_close_start = (
            agent_phase.deadline_monotonic
            if agent_phase.deadline_reached
            else agent_phase.ended_monotonic
        )
        if not math.isclose(close_started, expected_close_start):
            raise RuntimeError("close clock was not anchored atomically at Agent exit")
        close_deadline = close_started + close_timeout_seconds

        grant.begin_revoke()
        capture = _AgentPhaseCloseCapture(operations=[])

        def partial(
            failed_operation: str,
            ended: float,
            failure_reason: AgentPhaseCloseFailureReason | None = None,
        ) -> AgentPhaseClosePartialEvidence:
            return AgentPhaseClosePartialEvidence(
                agent_phase=agent_phase,
                resolved_close_timeout_seconds=close_timeout_seconds,
                close_started_monotonic=close_started,
                close_deadline_monotonic=close_deadline,
                close_ended_monotonic=ended,
                grant_state=grant.state,
                operations=tuple(capture.operations),
                failed_operation=failed_operation,
                failure_reason=failure_reason,
                gateway_revocation_started=capture.gateway_revocation_started,
                stopped_process_count=capture.stopped_process_count,
                gateway_cancellation=capture.gateway_cancellation,
                stream_drain=capture.stream_drain,
                process_quiescence=capture.process_quiescence,
                gateway_quiescence=capture.gateway_quiescence,
                usage_seal=capture.usage_seal,
            )

        def fail(
            operation: str,
            failure_reason: AgentPhaseCloseFailureReason | None = None,
        ) -> None:
            ended = _read_clock(self._clock)
            if ended >= close_deadline:
                raise AgentPhaseCloseDeadlineExceeded(
                    attempt_id=grant.attempt_id,
                    grant_id=grant.grant_id,
                    grant_state=grant.state,
                    close_started_monotonic=close_started,
                    close_deadline_monotonic=close_deadline,
                    partial_evidence=partial(operation, ended, failure_reason),
                )
            raise AgentPhaseCloseOperationFailed(
                operation,
                partial_evidence=partial(operation, ended, failure_reason),
            )

        def ensure(operation: str) -> float:
            current = _read_clock(self._clock)
            if current < close_started:
                fail(operation)
            if current >= close_deadline:
                raise AgentPhaseCloseDeadlineExceeded(
                    attempt_id=grant.attempt_id,
                    grant_id=grant.grant_id,
                    grant_state=grant.state,
                    close_started_monotonic=close_started,
                    close_deadline_monotonic=close_deadline,
                    partial_evidence=partial(operation, current),
                )
            return current

        def remaining(operation: str) -> float:
            return close_deadline - ensure(operation)

        def call(operation: str, callback: Callable[..., object], *args: object) -> object:
            try:
                return callback(*args)
            except AgentPhaseCloseDiagnosedFailure as error:
                fail(operation, error.reason)
            except BaseException:
                fail(operation)

        gateway_revocation_started = call(
            "grant_revoke_started",
            begin_gateway_revocation,
            grant_id,
            remaining("grant_revoke_started"),
        )
        if type(gateway_revocation_started) is not GatewayRevocationStartedEvidence:
            fail("grant_revoke_started")
        try:
            grant._validate_gateway_revocation_started(gateway_revocation_started)
        except AttemptGrantError:
            fail("grant_revoke_started")
        capture.gateway_revocation_started = gateway_revocation_started
        capture.operations.append("grant_revoke_started")
        ensure("grant_revoke_started")
        stopped_count = call(
            "agent_processes_stopped",
            stop_processes,
            remaining("agent_processes_stopped"),
        )
        if type(stopped_count) is not int or stopped_count < 0:
            fail("agent_processes_stopped")
        capture.stopped_process_count = stopped_count
        capture.operations.append("agent_processes_stopped")
        ensure("agent_processes_stopped")

        gateway_cancellation = call(
            "inflight_requests_cancelled",
            await_inflight_cancellation,
            grant_id,
            remaining("inflight_requests_cancelled"),
        )
        if type(gateway_cancellation) is not GatewayCancellationEvidence:
            fail("inflight_requests_cancelled")
        if gateway_cancellation.binding != grant.binding:
            fail("inflight_requests_cancelled")
        capture.gateway_cancellation = gateway_cancellation
        capture.operations.append("inflight_requests_cancelled")
        ensure("inflight_requests_cancelled")

        stream_drain = call(
            "streams_drained",
            drain_streams,
            remaining("streams_drained"),
        )
        if type(stream_drain) is not CloseStreamDrainEvidence:
            fail("streams_drained")
        if stream_drain.binding != grant.binding or not stream_drain.all_streams_drained:
            fail("streams_drained")
        capture.stream_drain = stream_drain
        capture.operations.append("streams_drained")
        ensure("streams_drained")

        process_quiescence = call(
            "quiescence_observed",
            observe_process_quiescence,
            remaining("quiescence_observed"),
        )
        if (
            type(process_quiescence) is not ProcessQuiescenceObservation
            or process_quiescence.binding != grant.binding
        ):
            fail("quiescence_observed")
        capture.process_quiescence = process_quiescence
        ensure("quiescence_observed")
        gateway_quiescence = call(
            "quiescence_observed",
            observe_gateway_quiescence,
            remaining("quiescence_observed"),
        )
        if type(gateway_quiescence) is not GatewayQuiescenceObservation:
            fail("quiescence_observed")
        if gateway_quiescence.binding != grant.binding:
            fail("quiescence_observed")
        capture.gateway_quiescence = gateway_quiescence
        capture.operations.append("quiescence_observed")
        ensure("quiescence_observed")

        before_seal_completed = call(
            "before_usage_seal_completed",
            before_usage_seal,
            remaining("before_usage_seal_completed"),
        )
        if before_seal_completed is not True:
            fail("before_usage_seal_completed")
        capture.operations.append("before_usage_seal_completed")
        ensure("before_usage_seal_completed")

        usage_seal = call(
            "usage_sealed",
            seal_usage_segment,
            grant_id,
            remaining("usage_sealed"),
        )
        if type(usage_seal) is not GatewayUsageSealEvidence:
            fail("usage_sealed")
        if usage_seal.binding != grant.binding:
            fail("usage_sealed")
        capture.usage_seal = usage_seal
        capture.operations.append("usage_sealed")
        ensure("usage_sealed")

        # Reserve the authoritative end read before the deterministic in-memory
        # transition, matching the project's durable deadline-seal pattern.
        close_ended = ensure("grant_revoked")
        try:
            grant_evidence = registry.seal_revocation(
                grant_id=grant_id,
                gateway_quiescence=gateway_quiescence,
                process_quiescence=process_quiescence,
                stream_drain=stream_drain,
                gateway_revocation_started=gateway_revocation_started,
                gateway_cancellation=gateway_cancellation,
                usage_seal=usage_seal,
            )
        except AttemptGrantError:
            fail("grant_revoked")
        operations = (*capture.operations, "grant_revoked")
        return AgentPhaseCloseEvidence(
            agent_phase=agent_phase,
            resolved_close_timeout_seconds=close_timeout_seconds,
            close_started_monotonic=close_started,
            close_deadline_monotonic=close_deadline,
            close_ended_monotonic=close_ended,
            operations=operations,
            stopped_process_count=stopped_count,
            grant_evidence=grant_evidence,
        )


def _read_clock(clock: Callable[[], float]) -> float:
    value = clock()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("monotonic clock must return a finite number")
    return float(value)
