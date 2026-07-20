"""OAuth-only credential bootstrap grant contracts for a declared gateway."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.model_gateway.policy import (
    FixedWindowRatePolicy,
    LimitEnforcementVerdict,
    RateWindowOrigin,
)
from agent_memory_lab.model_gateway.topology import (
    AllowedGatewayRoute,
    GatewayRouteMethod,
    GatewaySurface,
)
from agent_memory_lab.models.memory import validate_stable_identifier

OAUTH_BOOTSTRAP_POLICY_SCHEMA_VERSION = "agent-memory-lab.oauth-bootstrap-policy/v1"
_MAX_EVIDENCE_REQUEST_COUNT = 1_000_000
_MAX_CANONICAL_BYTES = 64 * 1024
_BOOTSTRAP_CLOSE_OPERATIONS = (
    "bootstrap_begin_revoke",
    "bootstrap_cancel_inflight",
    "bootstrap_drain_streams",
    "bootstrap_observe_quiescence",
    "bootstrap_seal",
)


class GatewayBootstrapState(str, Enum):
    NONE = "none"
    BOOTSTRAP = "bootstrap"
    BOOTSTRAP_REVOKING = "bootstrap_revoking"


@dataclass(frozen=True)
class GatewayBootstrapBinding:
    coding_task_id: str
    gateway_identity_id: str
    bootstrap_id: str

    def __post_init__(self) -> None:
        for name in ("coding_task_id", "gateway_identity_id", "bootstrap_id"):
            validate_stable_identifier(name, getattr(self, name))


@dataclass(frozen=True)
class OAuthBootstrapGatewayPolicy:
    """Exact OAuth routes and finite request controls; the model surface stays absent."""

    policy_id: str
    allowed_oauth_routes: tuple[AllowedGatewayRoute, ...]
    max_provider_requests: int
    max_concurrent_provider_requests: int
    rate: FixedWindowRatePolicy
    work_timeout_seconds: int
    close_timeout_seconds: int
    model_surface_available: bool = False

    def __post_init__(self) -> None:
        validate_stable_identifier("policy_id", self.policy_id)
        if (
            type(self.allowed_oauth_routes) is not tuple
            or not self.allowed_oauth_routes
            or any(type(route) is not AllowedGatewayRoute for route in self.allowed_oauth_routes)
            or any(route.surface is not GatewaySurface.OAUTH for route in self.allowed_oauth_routes)
        ):
            raise ValueError("bootstrap policy must contain exact OAuth routes only")
        keys = tuple((route.method.value, route.target) for route in self.allowed_oauth_routes)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("bootstrap OAuth routes must use canonical unique order")
        if (
            type(self.max_provider_requests) is not int
            or not 1 <= self.max_provider_requests <= 10_000
        ):
            raise ValueError("bootstrap max_provider_requests must be from 1 through 10000")
        if (
            type(self.max_concurrent_provider_requests) is not int
            or not 1 <= self.max_concurrent_provider_requests <= self.max_provider_requests
        ):
            raise ValueError("bootstrap concurrency must fit inside its request limit")
        if type(self.rate) is not FixedWindowRatePolicy:
            raise ValueError("bootstrap rate must be a FixedWindowRatePolicy")
        if self.rate.window_origin is not RateWindowOrigin.BOOTSTRAP_ACTIVATION:
            raise ValueError("bootstrap rate window must be anchored at bootstrap activation")
        if self.rate.max_provider_requests > self.max_provider_requests:
            raise ValueError("bootstrap rate limit cannot exceed its request limit")
        for name in ("work_timeout_seconds", "close_timeout_seconds"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 86_400:
                raise ValueError(f"{name} must be from 1 through 86400")
        if self.model_surface_available is not False:
            raise ValueError("model surface must remain unavailable during OAuth bootstrap")

    @property
    def canonical_bytes(self) -> bytes:
        return json.dumps(
            oauth_bootstrap_policy_payload(self),
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")

    @property
    def canonical_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def from_canonical_bytes(cls, value: bytes) -> OAuthBootstrapGatewayPolicy:
        if type(value) is not bytes or not value or len(value) > _MAX_CANONICAL_BYTES:
            raise ValueError("OAuth bootstrap policy must be non-empty bounded bytes")
        try:
            raw = json.loads(
                value.decode("utf-8"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise ValueError("OAuth bootstrap policy JSON is invalid") from None
        policy = parse_oauth_bootstrap_policy_payload(raw)
        if value != policy.canonical_bytes:
            raise ValueError("OAuth bootstrap policy bytes are not canonical")
        return policy


@dataclass(frozen=True)
class GatewayBootstrapActivatedEvidence:
    binding: GatewayBootstrapBinding
    policy_sha256: str
    state: GatewayBootstrapState
    oauth_surface_available: bool
    model_surface_available: bool
    work_timeout_seconds: int
    work_started_monotonic: float
    work_deadline_monotonic: float
    raw_authorization_material_persisted: bool = False

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        _require_sha256("policy_sha256", self.policy_sha256)
        if self.state is not GatewayBootstrapState.BOOTSTRAP:
            raise ValueError("bootstrap activation must acknowledge BOOTSTRAP")
        if self.oauth_surface_available is not True or self.model_surface_available is not False:
            raise ValueError("bootstrap activation must expose OAuth only")
        _require_exact_clock_interval(
            label="bootstrap work",
            timeout_seconds=self.work_timeout_seconds,
            started_monotonic=self.work_started_monotonic,
            deadline_monotonic=self.work_deadline_monotonic,
        )
        if self.raw_authorization_material_persisted is not False:
            raise ValueError("bootstrap activation cannot persist authorization material")


@dataclass(frozen=True)
class GatewayBootstrapRevocationEvidence:
    binding: GatewayBootstrapBinding
    state: GatewayBootstrapState
    oauth_new_requests_rejected: bool
    model_surface_available: bool
    oauth_active_request_count_at_revoke: int
    oauth_cancellation_initiated_request_count: int

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        if self.state is not GatewayBootstrapState.BOOTSTRAP_REVOKING:
            raise ValueError("bootstrap revocation must acknowledge BOOTSTRAP_REVOKING")
        if (
            self.oauth_new_requests_rejected is not True
            or self.model_surface_available is not False
        ):
            raise ValueError("bootstrap revocation must reject OAuth and keep model unavailable")
        for name in (
            "oauth_active_request_count_at_revoke",
            "oauth_cancellation_initiated_request_count",
        ):
            _require_non_negative(name, getattr(self, name))
        if (
            self.oauth_cancellation_initiated_request_count
            != self.oauth_active_request_count_at_revoke
        ):
            raise ValueError("bootstrap revocation must cancel every active OAuth request")


@dataclass(frozen=True)
class GatewayBootstrapCancellationEvidence:
    binding: GatewayBootstrapBinding
    oauth_cancelled_request_count: int
    cancellation_complete: bool

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        _require_non_negative("oauth_cancelled_request_count", self.oauth_cancelled_request_count)
        if self.cancellation_complete is not True:
            raise ValueError("bootstrap cancellation must complete")


@dataclass(frozen=True)
class GatewayBootstrapDrainEvidence:
    binding: GatewayBootstrapBinding
    oauth_streams_drained: bool

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        if self.oauth_streams_drained is not True:
            raise ValueError("bootstrap OAuth streams must be drained")


@dataclass(frozen=True)
class GatewayBootstrapQuiescenceEvidence:
    binding: GatewayBootstrapBinding
    oauth_active_request_count: int

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        _require_non_negative("oauth_active_request_count", self.oauth_active_request_count)
        if self.oauth_active_request_count != 0:
            raise ValueError("bootstrap cannot seal active OAuth requests")


@dataclass(frozen=True)
class GatewayBootstrapClosePartialEvidence:
    """Validated safe prefix retained when the independent close barrier fails."""

    binding: GatewayBootstrapBinding
    policy_sha256: str
    completed_operations: tuple[str, ...]
    failed_operation: str
    revocation: GatewayBootstrapRevocationEvidence | None
    cancellation: GatewayBootstrapCancellationEvidence | None
    drain: GatewayBootstrapDrainEvidence | None
    quiescence: GatewayBootstrapQuiescenceEvidence | None
    close_timeout_seconds: int
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        _require_sha256("policy_sha256", self.policy_sha256)
        if self.failed_operation not in _BOOTSTRAP_CLOSE_OPERATIONS:
            raise ValueError("failed_operation is not a bootstrap close operation")
        failed_index = _BOOTSTRAP_CLOSE_OPERATIONS.index(self.failed_operation)
        if self.completed_operations != _BOOTSTRAP_CLOSE_OPERATIONS[:failed_index]:
            raise ValueError("completed bootstrap close operations must be one exact safe prefix")
        evidence_by_operation = (
            ("bootstrap_begin_revoke", self.revocation),
            ("bootstrap_cancel_inflight", self.cancellation),
            ("bootstrap_drain_streams", self.drain),
            ("bootstrap_observe_quiescence", self.quiescence),
        )
        for operation, evidence in evidence_by_operation:
            expected = operation in self.completed_operations
            if (evidence is not None) is not expected:
                raise ValueError("partial bootstrap evidence presence must match its safe prefix")
            if evidence is not None and evidence.binding != self.binding:
                raise ValueError("partial bootstrap evidence must share one exact binding")
        if (
            self.revocation is not None
            and self.cancellation is not None
            and self.cancellation.oauth_cancelled_request_count
            != self.revocation.oauth_cancellation_initiated_request_count
        ):
            raise ValueError("partial bootstrap cancellation must match revocation")
        _require_exact_clock_interval(
            label="bootstrap close",
            timeout_seconds=self.close_timeout_seconds,
            started_monotonic=self.close_started_monotonic,
            deadline_monotonic=self.close_deadline_monotonic,
        )
        _require_finite_monotonic("close_ended_monotonic", self.close_ended_monotonic)
        if self.close_ended_monotonic < self.close_started_monotonic:
            raise ValueError("partial bootstrap close clock cannot regress")

    def validate_against(self, policy: OAuthBootstrapGatewayPolicy) -> None:
        if type(policy) is not OAuthBootstrapGatewayPolicy:
            raise ValueError("policy must be OAuthBootstrapGatewayPolicy")
        if self.policy_sha256 != policy.canonical_sha256:
            raise ValueError("partial bootstrap evidence policy hash is stale or mismatched")
        if self.close_timeout_seconds != policy.close_timeout_seconds:
            raise ValueError("partial bootstrap close clock differs from admitted policy")


@dataclass(frozen=True)
class GatewayBootstrapCloseEvidence:
    """Terminal OAuth bootstrap seal under a clock separate from every Attempt clock."""

    binding: GatewayBootstrapBinding
    policy_sha256: str
    state_transitions: tuple[GatewayBootstrapState, ...]
    revocation: GatewayBootstrapRevocationEvidence
    cancellation: GatewayBootstrapCancellationEvidence
    drain: GatewayBootstrapDrainEvidence
    quiescence: GatewayBootstrapQuiescenceEvidence
    oauth_received_request_count: int
    oauth_provider_request_count: int
    oauth_denied_request_count: int
    oauth_request_limit_denied_count: int
    oauth_concurrency_limit_denied_count: int
    oauth_rate_limit_denied_count: int
    maximum_observed_concurrent_oauth_provider_requests: int
    maximum_observed_oauth_provider_requests_in_rate_window: int
    request_limit_verdict: LimitEnforcementVerdict
    concurrency_limit_verdict: LimitEnforcementVerdict
    rate_limit_verdict: LimitEnforcementVerdict
    model_provider_request_count: int
    close_timeout_seconds: int
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float
    raw_headers_or_bodies_persisted: bool = False
    raw_authorization_material_persisted: bool = False

    def __post_init__(self) -> None:
        _require_binding(self.binding)
        _require_sha256("policy_sha256", self.policy_sha256)
        if self.state_transitions != (
            GatewayBootstrapState.BOOTSTRAP,
            GatewayBootstrapState.BOOTSTRAP_REVOKING,
            GatewayBootstrapState.NONE,
        ):
            raise ValueError("bootstrap must transition BOOTSTRAP -> BOOTSTRAP_REVOKING -> NONE")
        for value in (self.revocation, self.cancellation, self.drain, self.quiescence):
            if value.binding != self.binding:
                raise ValueError("bootstrap close evidence must share one exact binding")
        if (
            self.cancellation.oauth_cancelled_request_count
            != self.revocation.oauth_cancellation_initiated_request_count
        ):
            raise ValueError("bootstrap cancellation must match its revocation snapshot")
        for name in (
            "oauth_received_request_count",
            "oauth_provider_request_count",
            "oauth_denied_request_count",
            "oauth_request_limit_denied_count",
            "oauth_concurrency_limit_denied_count",
            "oauth_rate_limit_denied_count",
            "maximum_observed_concurrent_oauth_provider_requests",
            "maximum_observed_oauth_provider_requests_in_rate_window",
            "model_provider_request_count",
        ):
            _require_non_negative(name, getattr(self, name))
        if self.oauth_received_request_count != (
            self.oauth_provider_request_count + self.oauth_denied_request_count
        ):
            raise ValueError("bootstrap requests must be exactly forwarded or denied")
        if (
            self.oauth_request_limit_denied_count
            + self.oauth_concurrency_limit_denied_count
            + self.oauth_rate_limit_denied_count
            > self.oauth_denied_request_count
        ):
            raise ValueError("bootstrap limit-denial counts exceed total denials")
        if (
            self.maximum_observed_concurrent_oauth_provider_requests
            > self.oauth_provider_request_count
            or self.maximum_observed_oauth_provider_requests_in_rate_window
            > self.oauth_provider_request_count
        ):
            raise ValueError("bootstrap observed maxima exceed provider request count")
        for name in (
            "request_limit_verdict",
            "concurrency_limit_verdict",
            "rate_limit_verdict",
        ):
            if type(getattr(self, name)) is not LimitEnforcementVerdict:
                raise ValueError(f"{name} must be a LimitEnforcementVerdict")
        if self.model_provider_request_count != 0:
            raise ValueError("bootstrap cannot forward model requests")
        if type(self.close_timeout_seconds) is not int or self.close_timeout_seconds <= 0:
            raise ValueError("bootstrap close timeout must be a positive integer")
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
                raise ValueError(f"{name} must be finite")
        if not math.isclose(
            self.close_deadline_monotonic - self.close_started_monotonic,
            self.close_timeout_seconds,
        ):
            raise ValueError("bootstrap close deadline must derive from its own clock")
        if (
            not self.close_started_monotonic
            <= self.close_ended_monotonic
            < self.close_deadline_monotonic
        ):
            raise ValueError("bootstrap close must finish within its independent deadline")
        if self.raw_headers_or_bodies_persisted is not False:
            raise ValueError("bootstrap cannot persist raw headers or bodies")
        if self.raw_authorization_material_persisted is not False:
            raise ValueError("bootstrap cannot persist authorization material")

    def validate_against(self, policy: OAuthBootstrapGatewayPolicy) -> None:
        if type(policy) is not OAuthBootstrapGatewayPolicy:
            raise ValueError("policy must be OAuthBootstrapGatewayPolicy")
        if self.policy_sha256 != policy.canonical_sha256:
            raise ValueError("bootstrap evidence policy hash is stale or mismatched")
        if self.close_timeout_seconds != policy.close_timeout_seconds:
            raise ValueError("bootstrap close clock differs from admitted policy")
        for label, observed, limit, denied_count, verdict in (
            (
                "request",
                self.oauth_provider_request_count,
                policy.max_provider_requests,
                self.oauth_request_limit_denied_count,
                self.request_limit_verdict,
            ),
            (
                "concurrency",
                self.maximum_observed_concurrent_oauth_provider_requests,
                policy.max_concurrent_provider_requests,
                self.oauth_concurrency_limit_denied_count,
                self.concurrency_limit_verdict,
            ),
            (
                "rate",
                self.maximum_observed_oauth_provider_requests_in_rate_window,
                policy.rate.max_provider_requests,
                self.oauth_rate_limit_denied_count,
                self.rate_limit_verdict,
            ),
        ):
            exceeds = observed > limit
            if exceeds is not (verdict is LimitEnforcementVerdict.POLICY_VIOLATION):
                raise ValueError(f"bootstrap {label} verdict is inconsistent with observations")
            if verdict is LimitEnforcementVerdict.WITHIN_DECLARED_POLICY and denied_count != 0:
                raise ValueError(f"bootstrap {label} verdict omits limit denials")
            if verdict is LimitEnforcementVerdict.LIMIT_ENFORCED and denied_count == 0:
                raise ValueError(f"bootstrap {label} limit-enforced verdict lacks a denial")
            if verdict is LimitEnforcementVerdict.LIMIT_ENFORCED and observed != limit:
                raise ValueError(
                    f"bootstrap {label} limit was enforced before it reached declared limit"
                )


def oauth_bootstrap_policy_payload(policy: OAuthBootstrapGatewayPolicy) -> dict[str, object]:
    if type(policy) is not OAuthBootstrapGatewayPolicy:
        raise ValueError("policy must be OAuthBootstrapGatewayPolicy")
    return {
        "schema_version": OAUTH_BOOTSTRAP_POLICY_SCHEMA_VERSION,
        "policy_id": policy.policy_id,
        "allowed_oauth_routes": [
            {
                "surface": route.surface.value,
                "method": route.method.value,
                "target": route.target,
            }
            for route in policy.allowed_oauth_routes
        ],
        "max_provider_requests": policy.max_provider_requests,
        "max_concurrent_provider_requests": policy.max_concurrent_provider_requests,
        "rate": {
            "max_provider_requests": policy.rate.max_provider_requests,
            "window_seconds": policy.rate.window_seconds,
            "window_origin": policy.rate.window_origin.value,
        },
        "work_timeout_seconds": policy.work_timeout_seconds,
        "close_timeout_seconds": policy.close_timeout_seconds,
        "model_surface_available": False,
    }


def parse_oauth_bootstrap_policy_payload(value: object) -> OAuthBootstrapGatewayPolicy:
    expected = {
        "schema_version",
        "policy_id",
        "allowed_oauth_routes",
        "max_provider_requests",
        "max_concurrent_provider_requests",
        "rate",
        "work_timeout_seconds",
        "close_timeout_seconds",
        "model_surface_available",
    }
    if type(value) is not dict or set(value) != expected:
        raise ValueError("OAuth bootstrap policy has an unexpected schema")
    if value["schema_version"] != OAUTH_BOOTSTRAP_POLICY_SCHEMA_VERSION:
        raise ValueError("OAuth bootstrap policy schema version is invalid")
    if type(value["allowed_oauth_routes"]) is not list:
        raise ValueError("OAuth bootstrap routes must be a list")
    routes: list[AllowedGatewayRoute] = []
    for item in value["allowed_oauth_routes"]:
        if type(item) is not dict or set(item) != {"surface", "method", "target"}:
            raise ValueError("OAuth bootstrap route has an unexpected schema")
        if item["surface"] != GatewaySurface.OAUTH.value or type(item["target"]) is not str:
            raise ValueError("OAuth bootstrap route is invalid")
        try:
            method = GatewayRouteMethod(item["method"])
        except (TypeError, ValueError):
            raise ValueError("OAuth bootstrap route method is invalid") from None
        routes.append(AllowedGatewayRoute(GatewaySurface.OAUTH, method, item["target"]))
    rate = value["rate"]
    if type(rate) is not dict or set(rate) != {
        "max_provider_requests",
        "window_seconds",
        "window_origin",
    }:
        raise ValueError("OAuth bootstrap rate policy has an unexpected schema")
    try:
        window_origin = RateWindowOrigin(rate["window_origin"])
        return OAuthBootstrapGatewayPolicy(
            policy_id=value["policy_id"],  # type: ignore[arg-type]
            allowed_oauth_routes=tuple(routes),
            max_provider_requests=value["max_provider_requests"],  # type: ignore[arg-type]
            max_concurrent_provider_requests=value[
                "max_concurrent_provider_requests"
            ],  # type: ignore[arg-type]
            rate=FixedWindowRatePolicy(
                max_provider_requests=rate["max_provider_requests"],  # type: ignore[arg-type]
                window_seconds=rate["window_seconds"],  # type: ignore[arg-type]
                window_origin=window_origin,
            ),
            work_timeout_seconds=value["work_timeout_seconds"],  # type: ignore[arg-type]
            close_timeout_seconds=value["close_timeout_seconds"],  # type: ignore[arg-type]
            model_surface_available=value["model_surface_available"],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError):
        raise ValueError("OAuth bootstrap policy is invalid") from None


def _require_binding(value: object) -> None:
    if type(value) is not GatewayBootstrapBinding:
        raise ValueError("binding must be GatewayBootstrapBinding")


def _require_sha256(name: str, value: object) -> None:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256")


def _require_non_negative(name: str, value: object) -> None:
    if type(value) is not int or not 0 <= value <= _MAX_EVIDENCE_REQUEST_COUNT:
        raise ValueError(f"{name} must be a bounded non-negative integer")


def _require_finite_monotonic(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be finite")


def _require_exact_clock_interval(
    *,
    label: str,
    timeout_seconds: object,
    started_monotonic: object,
    deadline_monotonic: object,
) -> None:
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 86_400:
        raise ValueError(f"{label} timeout must be from 1 through 86400")
    _require_finite_monotonic(f"{label} started_monotonic", started_monotonic)
    _require_finite_monotonic(f"{label} deadline_monotonic", deadline_monotonic)
    if not math.isclose(deadline_monotonic - started_monotonic, timeout_seconds):
        raise ValueError(f"{label} deadline must derive from its own clock")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")
