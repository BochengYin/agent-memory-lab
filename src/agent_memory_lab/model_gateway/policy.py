"""Canonical per-Attempt gateway policy and secret-free enforcement evidence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.model_gateway.topology import (
    AllowedGatewayRoute,
    DeclaredGatewayBundle,
    GatewayRouteMethod,
    GatewaySurface,
)
from agent_memory_lab.models.memory import validate_stable_identifier

ATTEMPT_GATEWAY_POLICY_SCHEMA_VERSION = "agent-memory-lab.attempt-gateway-policy/v1"
ATTEMPT_GATEWAY_EVIDENCE_SCHEMA_VERSION = "agent-memory-lab.attempt-gateway-evidence/v1"

_MAX_CANONICAL_BYTES = 64 * 1024
_MAX_PROVIDER_REQUESTS_PER_ATTEMPT = 1_000_000
_MAX_RATE_WINDOW_SECONDS = 86_400
_MAX_EVIDENCE_REQUEST_COUNT = 10_000_000
_MAX_REQUEST_LATENCY_MILLISECONDS = 86_400_000


class AttemptBudgetAuthorization(str, Enum):
    """The only budget authorization currently approved for production OAuth use."""

    OAUTH_SUBSCRIPTION_UNLIMITED = "oauth_subscription_unlimited"


class RateWindowOrigin(str, Enum):
    """The precise boundary used to start fixed request-rate windows."""

    ATTEMPT_ACTIVATION = "attempt_activation"
    BOOTSTRAP_ACTIVATION = "bootstrap_activation"


class GatewayDenialCategory(str, Enum):
    """Sanitized, closed denial vocabulary; no provider body is retained."""

    ROUTE_NOT_DECLARED = "route_not_declared"
    GRANT_NOT_ACTIVE = "grant_not_active"
    LOCAL_CATALOG_FALLBACK = "local_catalog_fallback"
    ATTEMPT_REQUEST_LIMIT = "attempt_request_limit"
    CONCURRENCY_LIMIT = "concurrency_limit"
    RATE_LIMIT = "rate_limit"
    MODEL_RUNTIME_MISMATCH = "model_runtime_mismatch"
    MONETARY_BUDGET_POLICY = "monetary_budget_policy"
    TOKEN_BUDGET_POLICY = "token_budget_policy"


class LimitEnforcementVerdict(str, Enum):
    WITHIN_DECLARED_POLICY = "within_declared_policy"
    LIMIT_ENFORCED = "limit_enforced"
    POLICY_VIOLATION = "policy_violation"


class UnlimitedBudgetVerdict(str, Enum):
    AUTHORIZED_UNLIMITED = "authorized_unlimited"
    POLICY_VIOLATION = "policy_violation"


@dataclass(frozen=True)
class SubscriptionUnlimitedBudgetPolicy:
    """Explicit unlimited token/money policy for a user-approved OAuth subscription."""

    authorization: AttemptBudgetAuthorization
    monetary_limit_microusd: None = None
    token_limit: None = None

    def __post_init__(self) -> None:
        if self.authorization is not AttemptBudgetAuthorization.OAUTH_SUBSCRIPTION_UNLIMITED:
            raise ValueError("budget authorization must be OAuth subscription unlimited")
        if self.monetary_limit_microusd is not None or self.token_limit is not None:
            raise ValueError("subscription-unlimited policy cannot contain a finite budget")


@dataclass(frozen=True)
class FixedWindowRatePolicy:
    """One non-sliding rate rule anchored at Attempt activation."""

    max_provider_requests: int
    window_seconds: int
    window_origin: RateWindowOrigin = RateWindowOrigin.ATTEMPT_ACTIVATION

    def __post_init__(self) -> None:
        _require_bounded_positive_count(
            "max_provider_requests",
            self.max_provider_requests,
            _MAX_PROVIDER_REQUESTS_PER_ATTEMPT,
        )
        _require_bounded_positive_count(
            "window_seconds",
            self.window_seconds,
            _MAX_RATE_WINDOW_SECONDS,
        )
        if type(self.window_origin) is not RateWindowOrigin:
            raise ValueError("rate window origin must be a RateWindowOrigin")


@dataclass(frozen=True)
class GatewaySurfacePolicy:
    """Exact routes and request controls for one independently declared surface."""

    surface: GatewaySurface
    allowed_routes: tuple[AllowedGatewayRoute, ...]
    max_provider_requests_per_attempt: int
    max_concurrent_provider_requests: int
    rate: FixedWindowRatePolicy

    def __post_init__(self) -> None:
        if type(self.surface) is not GatewaySurface:
            raise ValueError("surface must be a GatewaySurface")
        if (
            type(self.allowed_routes) is not tuple
            or not self.allowed_routes
            or any(type(route) is not AllowedGatewayRoute for route in self.allowed_routes)
        ):
            raise ValueError("allowed_routes must contain exact AllowedGatewayRoute values")
        if any(route.surface is not self.surface for route in self.allowed_routes):
            raise ValueError("allowed routes must belong to the policy surface")
        route_keys = tuple(_route_key(route) for route in self.allowed_routes)
        if route_keys != tuple(sorted(set(route_keys))):
            raise ValueError("allowed_routes must use canonical unique order")
        _require_bounded_positive_count(
            "max_provider_requests_per_attempt",
            self.max_provider_requests_per_attempt,
            _MAX_PROVIDER_REQUESTS_PER_ATTEMPT,
        )
        _require_bounded_positive_count(
            "max_concurrent_provider_requests",
            self.max_concurrent_provider_requests,
            self.max_provider_requests_per_attempt,
        )
        if type(self.rate) is not FixedWindowRatePolicy:
            raise ValueError("rate must be a FixedWindowRatePolicy")
        if self.rate.window_origin is not RateWindowOrigin.ATTEMPT_ACTIVATION:
            raise ValueError("Attempt rate window must be anchored at Attempt activation")
        if self.rate.max_provider_requests > self.max_provider_requests_per_attempt:
            raise ValueError("rate-window requests cannot exceed the Attempt request limit")


@dataclass(frozen=True)
class AttemptGatewayPolicy:
    """One immutable policy atomically activated for an exact Attempt."""

    policy_id: str
    budget: SubscriptionUnlimitedBudgetPolicy
    model: GatewaySurfacePolicy
    oauth: GatewaySurfacePolicy

    def __post_init__(self) -> None:
        validate_stable_identifier("policy_id", self.policy_id)
        if type(self.budget) is not SubscriptionUnlimitedBudgetPolicy:
            raise ValueError("budget must be a SubscriptionUnlimitedBudgetPolicy")
        if (
            type(self.model) is not GatewaySurfacePolicy
            or self.model.surface is not GatewaySurface.MODEL
        ):
            raise ValueError("model must be the model surface policy")
        if (
            type(self.oauth) is not GatewaySurfacePolicy
            or self.oauth.surface is not GatewaySurface.OAUTH
        ):
            raise ValueError("oauth must be the OAuth surface policy")

    @property
    def canonical_bytes(self) -> bytes:
        return _canonical_bytes(_attempt_policy_payload(self))

    @property
    def canonical_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def from_canonical_bytes(cls, value: bytes) -> AttemptGatewayPolicy:
        raw = _strict_canonical_json(value)
        policy = parse_attempt_gateway_policy_payload(raw)
        if value != policy.canonical_bytes:
            raise ValueError("Attempt gateway policy bytes are not canonical")
        return policy


def build_subscription_attempt_gateway_policy(
    *,
    policy_id: str,
    gateway_bundle: DeclaredGatewayBundle,
    model_max_provider_requests_per_attempt: int,
    model_max_concurrent_provider_requests: int,
    model_max_provider_requests_per_window: int,
    model_rate_window_seconds: int,
    oauth_max_provider_requests_per_attempt: int,
    oauth_max_concurrent_provider_requests: int,
    oauth_max_provider_requests_per_window: int,
    oauth_rate_window_seconds: int,
) -> AttemptGatewayPolicy:
    """Bind exact declared routes to finite request controls and unlimited subscription budget."""

    if type(gateway_bundle) is not DeclaredGatewayBundle:
        raise ValueError("gateway_bundle must be a DeclaredGatewayBundle")
    return AttemptGatewayPolicy(
        policy_id=policy_id,
        budget=SubscriptionUnlimitedBudgetPolicy(
            AttemptBudgetAuthorization.OAUTH_SUBSCRIPTION_UNLIMITED
        ),
        model=GatewaySurfacePolicy(
            surface=GatewaySurface.MODEL,
            allowed_routes=gateway_bundle.model.allowed_routes,
            max_provider_requests_per_attempt=model_max_provider_requests_per_attempt,
            max_concurrent_provider_requests=model_max_concurrent_provider_requests,
            rate=FixedWindowRatePolicy(
                max_provider_requests=model_max_provider_requests_per_window,
                window_seconds=model_rate_window_seconds,
            ),
        ),
        oauth=GatewaySurfacePolicy(
            surface=GatewaySurface.OAUTH,
            allowed_routes=gateway_bundle.oauth.allowed_routes,
            max_provider_requests_per_attempt=oauth_max_provider_requests_per_attempt,
            max_concurrent_provider_requests=oauth_max_concurrent_provider_requests,
            rate=FixedWindowRatePolicy(
                max_provider_requests=oauth_max_provider_requests_per_window,
                window_seconds=oauth_rate_window_seconds,
            ),
        ),
    )


@dataclass(frozen=True)
class HttpStatusCount:
    status_code: int
    count: int

    def __post_init__(self) -> None:
        if type(self.status_code) is not int or not 100 <= self.status_code <= 599:
            raise ValueError("status_code must be an HTTP status from 100 through 599")
        _require_bounded_non_negative_count("count", self.count, _MAX_EVIDENCE_REQUEST_COUNT)


@dataclass(frozen=True)
class BoundedLatencySummary:
    """Integer latency aggregate; raw timing events and provider bodies are excluded."""

    observed_request_count: int
    minimum_milliseconds: int
    maximum_milliseconds: int
    total_milliseconds: int

    def __post_init__(self) -> None:
        _require_bounded_non_negative_count(
            "observed_request_count",
            self.observed_request_count,
            _MAX_EVIDENCE_REQUEST_COUNT,
        )
        for name in ("minimum_milliseconds", "maximum_milliseconds"):
            _require_bounded_non_negative_count(
                name,
                getattr(self, name),
                _MAX_REQUEST_LATENCY_MILLISECONDS,
            )
        _require_bounded_non_negative_count(
            "total_milliseconds",
            self.total_milliseconds,
            _MAX_EVIDENCE_REQUEST_COUNT * _MAX_REQUEST_LATENCY_MILLISECONDS,
        )
        if self.observed_request_count == 0:
            if any((self.minimum_milliseconds, self.maximum_milliseconds, self.total_milliseconds)):
                raise ValueError("an empty latency summary must contain only zero values")
            return
        if not (
            self.minimum_milliseconds
            <= self.maximum_milliseconds
            <= self.total_milliseconds
            <= self.observed_request_count * self.maximum_milliseconds
        ):
            raise ValueError("latency summary bounds are inconsistent")
        if self.total_milliseconds < self.observed_request_count * self.minimum_milliseconds:
            raise ValueError("latency total is below the declared minimum")


@dataclass(frozen=True)
class DeclaredRouteObservation:
    route: AllowedGatewayRoute
    received_request_count: int
    provider_request_count: int
    denied_request_count: int

    def __post_init__(self) -> None:
        if type(self.route) is not AllowedGatewayRoute:
            raise ValueError("route must be an AllowedGatewayRoute")
        for name in (
            "received_request_count",
            "provider_request_count",
            "denied_request_count",
        ):
            _require_bounded_non_negative_count(
                name,
                getattr(self, name),
                _MAX_EVIDENCE_REQUEST_COUNT,
            )
        if self.provider_request_count + self.denied_request_count != self.received_request_count:
            raise ValueError("route requests must be exactly provider-forwarded or denied")


@dataclass(frozen=True)
class GatewayDenialEvidence:
    """Grouped denial with only a closed category, optional declared route, and status."""

    category: GatewayDenialCategory
    declared_route: AllowedGatewayRoute | None
    response_status_code: int
    count: int

    def __post_init__(self) -> None:
        if type(self.category) is not GatewayDenialCategory:
            raise ValueError("category must be a GatewayDenialCategory")
        if self.category is GatewayDenialCategory.ROUTE_NOT_DECLARED:
            if self.declared_route is not None:
                raise ValueError("undeclared-route denial cannot retain an untrusted route")
        elif type(self.declared_route) is not AllowedGatewayRoute:
            raise ValueError("declared-route denials require the exact declared route")
        if self.category is GatewayDenialCategory.LOCAL_CATALOG_FALLBACK and (
            type(self.declared_route) is not AllowedGatewayRoute
            or self.declared_route.surface is not GatewaySurface.MODEL
            or self.declared_route.method is not GatewayRouteMethod.GET
            or self.response_status_code != 404
        ):
            raise ValueError("local catalog fallback must be a declared model GET 404")
        if (
            type(self.response_status_code) is not int
            or not 400 <= self.response_status_code <= 599
        ):
            raise ValueError("denial response status must be from 400 through 599")
        _require_bounded_positive_count("count", self.count, _MAX_EVIDENCE_REQUEST_COUNT)


@dataclass(frozen=True)
class GatewaySurfacePolicyEvidence:
    """Secret-free request, route, status, latency, and enforcement evidence."""

    surface: GatewaySurface
    declared_routes: tuple[DeclaredRouteObservation, ...]
    denials: tuple[GatewayDenialEvidence, ...]
    status_counts: tuple[HttpStatusCount, ...]
    requests_without_status_count: int
    received_request_count: int
    provider_request_count: int
    denied_request_count: int
    maximum_observed_concurrent_provider_requests: int
    maximum_observed_provider_requests_in_rate_window: int
    active_request_count_at_seal: int
    provider_429_response_count: int
    latency: BoundedLatencySummary
    request_limit_verdict: LimitEnforcementVerdict
    concurrency_limit_verdict: LimitEnforcementVerdict
    rate_limit_verdict: LimitEnforcementVerdict
    monetary_budget_verdict: UnlimitedBudgetVerdict
    token_budget_verdict: UnlimitedBudgetVerdict
    raw_headers_persisted: bool = False
    raw_bodies_persisted: bool = False
    raw_authorization_material_persisted: bool = False

    def __post_init__(self) -> None:
        if type(self.surface) is not GatewaySurface:
            raise ValueError("surface must be a GatewaySurface")
        if type(self.declared_routes) is not tuple or any(
            type(item) is not DeclaredRouteObservation for item in self.declared_routes
        ):
            raise ValueError("declared_routes must contain DeclaredRouteObservation values")
        route_keys = tuple(_route_key(item.route) for item in self.declared_routes)
        if route_keys != tuple(sorted(set(route_keys))) or any(
            item.route.surface is not self.surface for item in self.declared_routes
        ):
            raise ValueError("declared route observations must use canonical surface order")
        if type(self.denials) is not tuple or any(
            type(item) is not GatewayDenialEvidence for item in self.denials
        ):
            raise ValueError("denials must contain GatewayDenialEvidence values")
        denial_keys = tuple(_denial_key(item) for item in self.denials)
        if denial_keys != tuple(sorted(set(denial_keys))):
            raise ValueError("denials must use canonical unique order")
        if any(
            item.declared_route is not None and item.declared_route.surface is not self.surface
            for item in self.denials
        ):
            raise ValueError("denial route must belong to the evidence surface")
        if type(self.status_counts) is not tuple or any(
            type(item) is not HttpStatusCount for item in self.status_counts
        ):
            raise ValueError("status_counts must contain HttpStatusCount values")
        status_codes = tuple(item.status_code for item in self.status_counts)
        if status_codes != tuple(sorted(set(status_codes))) or any(
            item.count == 0 for item in self.status_counts
        ):
            raise ValueError("status counts must use canonical unique positive order")
        for name in (
            "requests_without_status_count",
            "received_request_count",
            "provider_request_count",
            "denied_request_count",
            "maximum_observed_concurrent_provider_requests",
            "maximum_observed_provider_requests_in_rate_window",
            "active_request_count_at_seal",
            "provider_429_response_count",
        ):
            _require_bounded_non_negative_count(
                name,
                getattr(self, name),
                _MAX_EVIDENCE_REQUEST_COUNT,
            )
        if type(self.latency) is not BoundedLatencySummary:
            raise ValueError("latency must be a BoundedLatencySummary")
        for name, enum_type in (
            ("request_limit_verdict", LimitEnforcementVerdict),
            ("concurrency_limit_verdict", LimitEnforcementVerdict),
            ("rate_limit_verdict", LimitEnforcementVerdict),
            ("monetary_budget_verdict", UnlimitedBudgetVerdict),
            ("token_budget_verdict", UnlimitedBudgetVerdict),
        ):
            if type(getattr(self, name)) is not enum_type:
                raise ValueError(f"{name} has the wrong verdict type")
        for name in (
            "raw_headers_persisted",
            "raw_bodies_persisted",
            "raw_authorization_material_persisted",
        ):
            if getattr(self, name) is not False:
                raise ValueError(f"{name} must remain false")
        self._validate_aggregates()

    def _validate_aggregates(self) -> None:
        route_by_key = {_route_key(item.route): item for item in self.declared_routes}
        undeclared_denied = sum(
            item.count
            for item in self.denials
            if item.category is GatewayDenialCategory.ROUTE_NOT_DECLARED
        )
        declared_received = sum(item.received_request_count for item in self.declared_routes)
        if declared_received + undeclared_denied != self.received_request_count:
            raise ValueError("surface received requests do not match exact route observations")
        if sum(item.provider_request_count for item in self.declared_routes) != (
            self.provider_request_count
        ):
            raise ValueError("surface provider requests do not match exact route observations")
        if sum(item.denied_request_count for item in self.declared_routes) + undeclared_denied != (
            self.denied_request_count
        ):
            raise ValueError("surface denied requests do not match exact route observations")
        if sum(item.count for item in self.denials) != self.denied_request_count:
            raise ValueError("denial metadata does not match the denied request count")
        for key, route in route_by_key.items():
            classified = sum(
                denial.count
                for denial in self.denials
                if denial.declared_route is not None and _route_key(denial.declared_route) == key
            )
            if classified != route.denied_request_count:
                raise ValueError("declared-route denial metadata is incomplete")
        status_total = sum(item.count for item in self.status_counts)
        if status_total + self.requests_without_status_count != self.received_request_count:
            raise ValueError("status counts must account for every received request")
        status_by_code = {item.status_code: item.count for item in self.status_counts}
        for status_code in {item.response_status_code for item in self.denials}:
            denied_at_status = sum(
                item.count for item in self.denials if item.response_status_code == status_code
            )
            if status_by_code.get(status_code, 0) < denied_at_status:
                raise ValueError("status counts omit classified denials")
        if self.provider_429_response_count > min(
            self.provider_request_count,
            status_by_code.get(429, 0),
        ):
            raise ValueError("provider 429 count exceeds provider/status observations")
        if self.latency.observed_request_count != self.received_request_count:
            raise ValueError("latency summary must account for every received request")
        if (
            self.maximum_observed_concurrent_provider_requests > self.provider_request_count
            or self.maximum_observed_provider_requests_in_rate_window > self.provider_request_count
        ):
            raise ValueError("observed provider maxima cannot exceed provider request count")
        if self.active_request_count_at_seal != 0:
            raise ValueError("terminal surface evidence cannot seal active requests")
        for category, verdict in (
            (
                GatewayDenialCategory.ATTEMPT_REQUEST_LIMIT,
                self.request_limit_verdict,
            ),
            (GatewayDenialCategory.CONCURRENCY_LIMIT, self.concurrency_limit_verdict),
            (GatewayDenialCategory.RATE_LIMIT, self.rate_limit_verdict),
        ):
            denial_count = sum(item.count for item in self.denials if item.category is category)
            if verdict is LimitEnforcementVerdict.WITHIN_DECLARED_POLICY and denial_count != 0:
                raise ValueError("limit verdict omits matching limit denials")
            if verdict is LimitEnforcementVerdict.LIMIT_ENFORCED and denial_count == 0:
                raise ValueError("limit-enforced verdict requires matching limit denials")
        for category, verdict in (
            (
                GatewayDenialCategory.MONETARY_BUDGET_POLICY,
                self.monetary_budget_verdict,
            ),
            (GatewayDenialCategory.TOKEN_BUDGET_POLICY, self.token_budget_verdict),
        ):
            denial_count = sum(item.count for item in self.denials if item.category is category)
            if verdict is UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED and denial_count != 0:
                raise ValueError("authorized-unlimited verdict conflicts with budget denials")
            if verdict is UnlimitedBudgetVerdict.POLICY_VIOLATION and denial_count == 0:
                raise ValueError("budget violation verdict requires matching budget denials")


@dataclass(frozen=True)
class AttemptGatewayPolicyEvidence:
    """Exact per-Attempt policy projection sealed by the authoritative sidecar ledger."""

    policy_sha256: str
    model: GatewaySurfacePolicyEvidence
    oauth: GatewaySurfacePolicyEvidence

    def __post_init__(self) -> None:
        if (
            type(self.policy_sha256) is not str
            or len(self.policy_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.policy_sha256)
        ):
            raise ValueError("policy_sha256 must be a lowercase SHA-256")
        if (
            type(self.model) is not GatewaySurfacePolicyEvidence
            or self.model.surface is not GatewaySurface.MODEL
        ):
            raise ValueError("model must contain model-surface evidence")
        if (
            type(self.oauth) is not GatewaySurfacePolicyEvidence
            or self.oauth.surface is not GatewaySurface.OAUTH
        ):
            raise ValueError("oauth must contain OAuth-surface evidence")

    def validate_against(self, policy: AttemptGatewayPolicy) -> None:
        if type(policy) is not AttemptGatewayPolicy:
            raise ValueError("policy must be an AttemptGatewayPolicy")
        if self.policy_sha256 != policy.canonical_sha256:
            raise ValueError("gateway evidence policy hash does not match the activated policy")
        for evidence, declared in ((self.model, policy.model), (self.oauth, policy.oauth)):
            if tuple(item.route for item in evidence.declared_routes) != declared.allowed_routes:
                raise ValueError("gateway evidence routes do not match the activated policy")
            _validate_limit_dimension(
                "Attempt request",
                evidence.provider_request_count,
                declared.max_provider_requests_per_attempt,
                evidence.request_limit_verdict,
            )
            _validate_limit_dimension(
                "concurrency",
                evidence.maximum_observed_concurrent_provider_requests,
                declared.max_concurrent_provider_requests,
                evidence.concurrency_limit_verdict,
            )
            _validate_limit_dimension(
                "rate window",
                evidence.maximum_observed_provider_requests_in_rate_window,
                declared.rate.max_provider_requests,
                evidence.rate_limit_verdict,
            )

    @property
    def policy_compliant(self) -> bool:
        return all(
            evidence.request_limit_verdict is not LimitEnforcementVerdict.POLICY_VIOLATION
            and evidence.concurrency_limit_verdict is not LimitEnforcementVerdict.POLICY_VIOLATION
            and evidence.rate_limit_verdict is not LimitEnforcementVerdict.POLICY_VIOLATION
            and evidence.monetary_budget_verdict is UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED
            and evidence.token_budget_verdict is UnlimitedBudgetVerdict.AUTHORIZED_UNLIMITED
            and evidence.active_request_count_at_seal == 0
            for evidence in (self.model, self.oauth)
        )

    def canonical_bytes(self, *, policy: AttemptGatewayPolicy) -> bytes:
        self.validate_against(policy)
        return _canonical_bytes(_attempt_evidence_payload(self))

    def canonical_sha256(self, *, policy: AttemptGatewayPolicy) -> str:
        return hashlib.sha256(self.canonical_bytes(policy=policy)).hexdigest()

    @classmethod
    def from_canonical_bytes(
        cls,
        value: bytes,
        *,
        policy: AttemptGatewayPolicy,
    ) -> AttemptGatewayPolicyEvidence:
        raw = _strict_canonical_json(value)
        evidence = parse_attempt_gateway_policy_evidence_payload(raw, policy=policy)
        if value != evidence.canonical_bytes(policy=policy):
            raise ValueError("Attempt gateway evidence bytes are not canonical")
        return evidence


def attempt_gateway_policy_payload(policy: AttemptGatewayPolicy) -> dict[str, object]:
    """Return a fresh JSON-compatible canonical projection."""

    if type(policy) is not AttemptGatewayPolicy:
        raise ValueError("policy must be an AttemptGatewayPolicy")
    return _attempt_policy_payload(policy)


def parse_attempt_gateway_policy_payload(value: object) -> AttemptGatewayPolicy:
    raw = _require_object(
        value,
        {"schema_version", "policy_id", "budget", "model", "oauth"},
        "Attempt gateway policy",
    )
    if raw["schema_version"] != ATTEMPT_GATEWAY_POLICY_SCHEMA_VERSION:
        raise ValueError("Attempt gateway policy schema version is invalid")
    return AttemptGatewayPolicy(
        policy_id=_require_string(raw["policy_id"], "policy_id"),
        budget=_parse_budget(raw["budget"]),
        model=_parse_surface_policy(raw["model"], GatewaySurface.MODEL),
        oauth=_parse_surface_policy(raw["oauth"], GatewaySurface.OAUTH),
    )


def attempt_gateway_policy_evidence_payload(
    evidence: AttemptGatewayPolicyEvidence,
    *,
    policy: AttemptGatewayPolicy,
) -> dict[str, object]:
    if type(evidence) is not AttemptGatewayPolicyEvidence:
        raise ValueError("evidence must be AttemptGatewayPolicyEvidence")
    evidence.validate_against(policy)
    return _attempt_evidence_payload(evidence)


def parse_attempt_gateway_policy_evidence_payload(
    value: object,
    *,
    policy: AttemptGatewayPolicy,
) -> AttemptGatewayPolicyEvidence:
    if type(policy) is not AttemptGatewayPolicy:
        raise ValueError("policy must be an AttemptGatewayPolicy")
    raw = _require_object(
        value,
        {"schema_version", "policy_sha256", "model", "oauth"},
        "Attempt gateway evidence",
    )
    if raw["schema_version"] != ATTEMPT_GATEWAY_EVIDENCE_SCHEMA_VERSION:
        raise ValueError("Attempt gateway evidence schema version is invalid")
    evidence = AttemptGatewayPolicyEvidence(
        policy_sha256=_require_string(raw["policy_sha256"], "policy_sha256"),
        model=_parse_surface_evidence(raw["model"], GatewaySurface.MODEL),
        oauth=_parse_surface_evidence(raw["oauth"], GatewaySurface.OAUTH),
    )
    evidence.validate_against(policy)
    return evidence


def _attempt_policy_payload(policy: AttemptGatewayPolicy) -> dict[str, object]:
    return {
        "schema_version": ATTEMPT_GATEWAY_POLICY_SCHEMA_VERSION,
        "policy_id": policy.policy_id,
        "budget": {
            "authorization": policy.budget.authorization.value,
            "monetary_limit_microusd": None,
            "token_limit": None,
        },
        "model": _surface_policy_payload(policy.model),
        "oauth": _surface_policy_payload(policy.oauth),
    }


def _surface_policy_payload(policy: GatewaySurfacePolicy) -> dict[str, object]:
    return {
        "surface": policy.surface.value,
        "allowed_routes": [_route_payload(route) for route in policy.allowed_routes],
        "max_provider_requests_per_attempt": policy.max_provider_requests_per_attempt,
        "max_concurrent_provider_requests": policy.max_concurrent_provider_requests,
        "rate": {
            "max_provider_requests": policy.rate.max_provider_requests,
            "window_seconds": policy.rate.window_seconds,
            "window_origin": policy.rate.window_origin.value,
        },
    }


def _attempt_evidence_payload(evidence: AttemptGatewayPolicyEvidence) -> dict[str, object]:
    return {
        "schema_version": ATTEMPT_GATEWAY_EVIDENCE_SCHEMA_VERSION,
        "policy_sha256": evidence.policy_sha256,
        "model": _surface_evidence_payload(evidence.model),
        "oauth": _surface_evidence_payload(evidence.oauth),
    }


def _surface_evidence_payload(evidence: GatewaySurfacePolicyEvidence) -> dict[str, object]:
    return {
        "surface": evidence.surface.value,
        "declared_routes": [
            {
                "route": _route_payload(item.route),
                "received_request_count": item.received_request_count,
                "provider_request_count": item.provider_request_count,
                "denied_request_count": item.denied_request_count,
            }
            for item in evidence.declared_routes
        ],
        "denials": [
            {
                "category": item.category.value,
                "declared_route": (
                    None if item.declared_route is None else _route_payload(item.declared_route)
                ),
                "response_status_code": item.response_status_code,
                "count": item.count,
            }
            for item in evidence.denials
        ],
        "status_counts": [
            {"status_code": item.status_code, "count": item.count}
            for item in evidence.status_counts
        ],
        "requests_without_status_count": evidence.requests_without_status_count,
        "received_request_count": evidence.received_request_count,
        "provider_request_count": evidence.provider_request_count,
        "denied_request_count": evidence.denied_request_count,
        "maximum_observed_concurrent_provider_requests": (
            evidence.maximum_observed_concurrent_provider_requests
        ),
        "maximum_observed_provider_requests_in_rate_window": (
            evidence.maximum_observed_provider_requests_in_rate_window
        ),
        "active_request_count_at_seal": evidence.active_request_count_at_seal,
        "provider_429_response_count": evidence.provider_429_response_count,
        "latency": {
            "observed_request_count": evidence.latency.observed_request_count,
            "minimum_milliseconds": evidence.latency.minimum_milliseconds,
            "maximum_milliseconds": evidence.latency.maximum_milliseconds,
            "total_milliseconds": evidence.latency.total_milliseconds,
        },
        "request_limit_verdict": evidence.request_limit_verdict.value,
        "concurrency_limit_verdict": evidence.concurrency_limit_verdict.value,
        "rate_limit_verdict": evidence.rate_limit_verdict.value,
        "monetary_budget_verdict": evidence.monetary_budget_verdict.value,
        "token_budget_verdict": evidence.token_budget_verdict.value,
        "raw_headers_persisted": False,
        "raw_bodies_persisted": False,
        "raw_authorization_material_persisted": False,
    }


def _parse_budget(value: object) -> SubscriptionUnlimitedBudgetPolicy:
    raw = _require_object(
        value,
        {"authorization", "monetary_limit_microusd", "token_limit"},
        "budget",
    )
    try:
        authorization = AttemptBudgetAuthorization(raw["authorization"])
    except (TypeError, ValueError):
        raise ValueError("budget authorization is invalid") from None
    return SubscriptionUnlimitedBudgetPolicy(
        authorization=authorization,
        monetary_limit_microusd=raw["monetary_limit_microusd"],  # type: ignore[arg-type]
        token_limit=raw["token_limit"],  # type: ignore[arg-type]
    )


def _parse_surface_policy(value: object, expected: GatewaySurface) -> GatewaySurfacePolicy:
    raw = _require_object(
        value,
        {
            "surface",
            "allowed_routes",
            "max_provider_requests_per_attempt",
            "max_concurrent_provider_requests",
            "rate",
        },
        "surface policy",
    )
    if raw["surface"] != expected.value:
        raise ValueError("surface policy has the wrong surface")
    rate_raw = _require_object(
        raw["rate"],
        {"max_provider_requests", "window_seconds", "window_origin"},
        "rate policy",
    )
    routes = _require_list(raw["allowed_routes"], "allowed_routes")
    try:
        rate_origin = RateWindowOrigin(rate_raw["window_origin"])
    except (TypeError, ValueError):
        raise ValueError("rate window origin is invalid") from None
    return GatewaySurfacePolicy(
        surface=expected,
        allowed_routes=tuple(_parse_route(item, expected) for item in routes),
        max_provider_requests_per_attempt=raw["max_provider_requests_per_attempt"],  # type: ignore[arg-type]
        max_concurrent_provider_requests=raw["max_concurrent_provider_requests"],  # type: ignore[arg-type]
        rate=FixedWindowRatePolicy(
            max_provider_requests=rate_raw["max_provider_requests"],  # type: ignore[arg-type]
            window_seconds=rate_raw["window_seconds"],  # type: ignore[arg-type]
            window_origin=rate_origin,
        ),
    )


def _parse_surface_evidence(
    value: object,
    expected: GatewaySurface,
) -> GatewaySurfacePolicyEvidence:
    raw = _require_object(
        value,
        {
            "surface",
            "declared_routes",
            "denials",
            "status_counts",
            "requests_without_status_count",
            "received_request_count",
            "provider_request_count",
            "denied_request_count",
            "maximum_observed_concurrent_provider_requests",
            "maximum_observed_provider_requests_in_rate_window",
            "active_request_count_at_seal",
            "provider_429_response_count",
            "latency",
            "request_limit_verdict",
            "concurrency_limit_verdict",
            "rate_limit_verdict",
            "monetary_budget_verdict",
            "token_budget_verdict",
            "raw_headers_persisted",
            "raw_bodies_persisted",
            "raw_authorization_material_persisted",
        },
        "surface evidence",
    )
    if raw["surface"] != expected.value:
        raise ValueError("surface evidence has the wrong surface")
    route_values = _require_list(raw["declared_routes"], "declared_routes")
    denial_values = _require_list(raw["denials"], "denials")
    status_values = _require_list(raw["status_counts"], "status_counts")
    latency_raw = _require_object(
        raw["latency"],
        {
            "observed_request_count",
            "minimum_milliseconds",
            "maximum_milliseconds",
            "total_milliseconds",
        },
        "latency",
    )
    try:
        return GatewaySurfacePolicyEvidence(
            surface=expected,
            declared_routes=tuple(
                _parse_route_observation(item, expected) for item in route_values
            ),
            denials=tuple(_parse_denial(item, expected) for item in denial_values),
            status_counts=tuple(_parse_status_count(item) for item in status_values),
            requests_without_status_count=raw["requests_without_status_count"],  # type: ignore[arg-type]
            received_request_count=raw["received_request_count"],  # type: ignore[arg-type]
            provider_request_count=raw["provider_request_count"],  # type: ignore[arg-type]
            denied_request_count=raw["denied_request_count"],  # type: ignore[arg-type]
            maximum_observed_concurrent_provider_requests=raw[
                "maximum_observed_concurrent_provider_requests"
            ],  # type: ignore[arg-type]
            maximum_observed_provider_requests_in_rate_window=raw[
                "maximum_observed_provider_requests_in_rate_window"
            ],  # type: ignore[arg-type]
            active_request_count_at_seal=raw["active_request_count_at_seal"],  # type: ignore[arg-type]
            provider_429_response_count=raw["provider_429_response_count"],  # type: ignore[arg-type]
            latency=BoundedLatencySummary(
                observed_request_count=latency_raw["observed_request_count"],  # type: ignore[arg-type]
                minimum_milliseconds=latency_raw["minimum_milliseconds"],  # type: ignore[arg-type]
                maximum_milliseconds=latency_raw["maximum_milliseconds"],  # type: ignore[arg-type]
                total_milliseconds=latency_raw["total_milliseconds"],  # type: ignore[arg-type]
            ),
            request_limit_verdict=LimitEnforcementVerdict(raw["request_limit_verdict"]),
            concurrency_limit_verdict=LimitEnforcementVerdict(raw["concurrency_limit_verdict"]),
            rate_limit_verdict=LimitEnforcementVerdict(raw["rate_limit_verdict"]),
            monetary_budget_verdict=UnlimitedBudgetVerdict(raw["monetary_budget_verdict"]),
            token_budget_verdict=UnlimitedBudgetVerdict(raw["token_budget_verdict"]),
            raw_headers_persisted=raw["raw_headers_persisted"],  # type: ignore[arg-type]
            raw_bodies_persisted=raw["raw_bodies_persisted"],  # type: ignore[arg-type]
            raw_authorization_material_persisted=raw[
                "raw_authorization_material_persisted"
            ],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError):
        raise ValueError("surface gateway evidence is invalid") from None


def _parse_route_observation(value: object, surface: GatewaySurface) -> DeclaredRouteObservation:
    raw = _require_object(
        value,
        {"route", "received_request_count", "provider_request_count", "denied_request_count"},
        "route observation",
    )
    return DeclaredRouteObservation(
        route=_parse_route(raw["route"], surface),
        received_request_count=raw["received_request_count"],  # type: ignore[arg-type]
        provider_request_count=raw["provider_request_count"],  # type: ignore[arg-type]
        denied_request_count=raw["denied_request_count"],  # type: ignore[arg-type]
    )


def _parse_denial(value: object, surface: GatewaySurface) -> GatewayDenialEvidence:
    raw = _require_object(
        value,
        {"category", "declared_route", "response_status_code", "count"},
        "denial evidence",
    )
    try:
        category = GatewayDenialCategory(raw["category"])
    except (TypeError, ValueError):
        raise ValueError("denial category is invalid") from None
    route = None if raw["declared_route"] is None else _parse_route(raw["declared_route"], surface)
    return GatewayDenialEvidence(
        category=category,
        declared_route=route,
        response_status_code=raw["response_status_code"],  # type: ignore[arg-type]
        count=raw["count"],  # type: ignore[arg-type]
    )


def _parse_status_count(value: object) -> HttpStatusCount:
    raw = _require_object(value, {"status_code", "count"}, "status count")
    return HttpStatusCount(
        status_code=raw["status_code"],  # type: ignore[arg-type]
        count=raw["count"],  # type: ignore[arg-type]
    )


def _route_payload(route: AllowedGatewayRoute) -> dict[str, str]:
    return {"surface": route.surface.value, "method": route.method.value, "target": route.target}


def _parse_route(value: object, expected_surface: GatewaySurface) -> AllowedGatewayRoute:
    raw = _require_object(value, {"surface", "method", "target"}, "gateway route")
    if raw["surface"] != expected_surface.value:
        raise ValueError("gateway route has the wrong surface")
    try:
        method = GatewayRouteMethod(raw["method"])
    except (TypeError, ValueError):
        raise ValueError("gateway route method is invalid") from None
    return AllowedGatewayRoute(
        surface=expected_surface,
        method=method,
        target=_require_string(raw["target"], "gateway route target"),
    )


def _route_key(route: AllowedGatewayRoute) -> tuple[str, str]:
    return route.method.value, route.target


def _denial_key(evidence: GatewayDenialEvidence) -> tuple[str, str, str, int]:
    route = evidence.declared_route
    return (
        evidence.category.value,
        "" if route is None else route.method.value,
        "" if route is None else route.target,
        evidence.response_status_code,
    )


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _strict_canonical_json(value: bytes) -> object:
    if type(value) is not bytes or not value or len(value) > _MAX_CANONICAL_BYTES:
        raise ValueError("canonical JSON must be non-empty bounded bytes")
    try:
        return json.loads(
            value.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ValueError("canonical JSON is invalid") from None


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _require_object(
    value: object,
    keys: set[str],
    label: str,
) -> dict[str, object]:
    if type(value) is not dict or set(value) != keys or any(type(key) is not str for key in value):
        raise ValueError(f"{label} has an unexpected schema")
    return value


def _require_list(value: object, label: str) -> list[object]:
    if type(value) is not list:
        raise ValueError(f"{label} must be a list")
    return value


def _require_string(value: object, label: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{label} must be a string")
    return value


def _require_bounded_positive_count(name: str, value: int, maximum: int) -> None:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 1 through {maximum}")


def _require_bounded_non_negative_count(name: str, value: int, maximum: int) -> None:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 0 through {maximum}")


def _validate_limit_dimension(
    label: str,
    observed: int,
    declared_limit: int,
    verdict: LimitEnforcementVerdict,
) -> None:
    exceeds_limit = observed > declared_limit
    if exceeds_limit is not (verdict is LimitEnforcementVerdict.POLICY_VIOLATION):
        raise ValueError(f"{label} evidence and violation verdict are inconsistent")
    if verdict is LimitEnforcementVerdict.LIMIT_ENFORCED and observed != declared_limit:
        raise ValueError(f"{label} limit was enforced before it reached declared limit")
