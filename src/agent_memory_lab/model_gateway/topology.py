"""Exact provider route declarations for the two production gateway surfaces."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity

_SAFE_RUNTIME_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}\Z")
_DIGEST_PINNED_IMAGE = re.compile(r"[^\s,@]+(?:/[^\s,@]+)*@sha256:[0-9a-f]{64}\Z")
_HTTPS_AUTHORITY = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+" r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?:443\Z"
)


class GatewaySurface(str, Enum):
    MODEL = "model"
    OAUTH = "oauth"


class GatewayRouteMethod(str, Enum):
    CONNECT = "CONNECT"
    GET = "GET"
    POST = "POST"


class GatewayControlTransport(str, Enum):
    """The exact harness-only control path implemented by the production runtime."""

    DOCKER_EXEC_LOOPBACK_HTTP = "docker_exec_loopback_http"


@dataclass(frozen=True)
class AllowedGatewayRoute:
    """One exact method and target; patterns and general proxy routes are forbidden."""

    surface: GatewaySurface
    method: GatewayRouteMethod
    target: str

    def __post_init__(self) -> None:
        if type(self.surface) is not GatewaySurface:
            raise ValueError("surface must be a GatewaySurface")
        if type(self.method) is not GatewayRouteMethod:
            raise ValueError("method must be a GatewayRouteMethod")
        if type(self.target) is not str or not self.target or "\x00" in self.target:
            raise ValueError("route target must be a non-empty string")
        if self.surface is GatewaySurface.OAUTH:
            if self.method is not GatewayRouteMethod.CONNECT:
                raise ValueError("OAuth route must be CONNECT")
            if _HTTPS_AUTHORITY.fullmatch(self.target) is None:
                raise ValueError("OAuth route target must be one exact host:443 authority")
            return
        if self.method is GatewayRouteMethod.CONNECT:
            raise ValueError("model route cannot be CONNECT")
        if (
            not self.target.startswith("/")
            or self.target.startswith("//")
            or any(marker in self.target for marker in ("*", "#", "..", " ", "\t", "\r", "\n"))
        ):
            raise ValueError("model route target must be one exact absolute path")


@dataclass(frozen=True)
class GatewayEndpointSpec:
    surface: GatewaySurface
    network_alias: str
    port: int

    def __post_init__(self) -> None:
        if type(self.surface) is not GatewaySurface:
            raise ValueError("surface must be a GatewaySurface")
        _require_runtime_name("network_alias", self.network_alias)
        if type(self.port) is not int or not 1 <= self.port <= 65_535:
            raise ValueError("port must be an integer from 1 through 65535")

    @property
    def url(self) -> str:
        return f"http://{self.network_alias}:{self.port}"


@dataclass(frozen=True)
class GatewaySurfaceSpec:
    """One independently routed and evidenced surface in a shared deployment."""

    endpoint: GatewayEndpointSpec
    allowed_routes: tuple[AllowedGatewayRoute, ...]
    upstream_authorities: tuple[str, ...]
    evidence_namespace: str
    direct_provider_route_denied: bool = True
    general_proxy_disabled: bool = True

    def __post_init__(self) -> None:
        if type(self.endpoint) is not GatewayEndpointSpec:
            raise ValueError("endpoint must be a GatewayEndpointSpec")
        _require_runtime_name("evidence_namespace", self.evidence_namespace)
        if (
            type(self.allowed_routes) is not tuple
            or not self.allowed_routes
            or any(type(route) is not AllowedGatewayRoute for route in self.allowed_routes)
        ):
            raise ValueError("allowed_routes must contain exact gateway routes")
        if any(route.surface is not self.endpoint.surface for route in self.allowed_routes):
            raise ValueError("allowed route surfaces must match the endpoint")
        route_keys = tuple((route.method.value, route.target) for route in self.allowed_routes)
        if route_keys != tuple(sorted(set(route_keys))):
            raise ValueError("allowed_routes must use canonical unique order")
        if (
            type(self.upstream_authorities) is not tuple
            or not self.upstream_authorities
            or any(
                type(authority) is not str or _HTTPS_AUTHORITY.fullmatch(authority) is None
                for authority in self.upstream_authorities
            )
            or self.upstream_authorities != tuple(sorted(set(self.upstream_authorities)))
        ):
            raise ValueError("upstream_authorities must use canonical exact HTTPS authorities")
        if self.direct_provider_route_denied is not True:
            raise ValueError("Agent direct provider routes must be denied")
        if self.general_proxy_disabled is not True:
            raise ValueError("general-purpose proxying must be disabled")


@dataclass(frozen=True)
class GatewayDeploymentLaunchSpec:
    """One digest-pinned deployment with a single atomic grant control plane."""

    coding_task_identity_id: str
    container_name: str
    image_ref: str
    agent_network_name: str
    egress_network_name: str
    model: GatewaySurfaceSpec
    oauth: GatewaySurfaceSpec
    control_port: int
    control_bind_host: str
    control_transport: GatewayControlTransport
    control_reachable_from_agent_network: bool = False
    read_only_root: bool = True

    def __post_init__(self) -> None:
        _require_runtime_name("coding_task_identity_id", self.coding_task_identity_id)
        for name in ("container_name", "agent_network_name", "egress_network_name"):
            _require_runtime_name(name, getattr(self, name))
        if self.agent_network_name == self.egress_network_name:
            raise ValueError("Agent internal network must be distinct from gateway egress")
        if (
            not isinstance(self.image_ref, str)
            or _DIGEST_PINNED_IMAGE.fullmatch(self.image_ref) is None
        ):
            raise ValueError("image_ref must be one digest-pinned image reference")
        if type(self.model) is not GatewaySurfaceSpec:
            raise ValueError("model must be a GatewaySurfaceSpec")
        if type(self.oauth) is not GatewaySurfaceSpec:
            raise ValueError("oauth must be a GatewaySurfaceSpec")
        if self.model.endpoint.surface is not GatewaySurface.MODEL:
            raise ValueError("model spec must expose the model surface")
        if self.oauth.endpoint.surface is not GatewaySurface.OAUTH:
            raise ValueError("OAuth spec must expose the OAuth surface")
        if self.model.endpoint.network_alias == self.oauth.endpoint.network_alias:
            raise ValueError("model and OAuth gateways require distinct network aliases")
        if self.model.endpoint.port == self.oauth.endpoint.port:
            raise ValueError("model and OAuth gateways require distinct ports")
        if self.model.evidence_namespace == self.oauth.evidence_namespace:
            raise ValueError("model and OAuth gateways require distinct evidence namespaces")
        if type(self.control_port) is not int or not 1 <= self.control_port <= 65_535:
            raise ValueError("control_port must be an integer from 1 through 65535")
        if self.control_port in (self.model.endpoint.port, self.oauth.endpoint.port):
            raise ValueError("grant control requires a port distinct from both surfaces")
        if self.control_bind_host != "127.0.0.1":
            raise ValueError("grant control must bind only to harness loopback")
        if self.control_reachable_from_agent_network is not False:
            raise ValueError("grant control must be unreachable from the Agent network")
        if self.control_transport is not GatewayControlTransport.DOCKER_EXEC_LOOPBACK_HTTP:
            raise ValueError("grant control must use the exact docker-exec loopback transport")
        if self.read_only_root is not True:
            raise ValueError("gateway deployment root must be read-only")


@dataclass(frozen=True)
class DeclaredGatewayBundle:
    """A shared atomic deployment and its two independent gateway surfaces."""

    identity: CodingTaskGatewayIdentity
    deployment: GatewayDeploymentLaunchSpec

    def __post_init__(self) -> None:
        if type(self.identity) is not CodingTaskGatewayIdentity:
            raise ValueError("identity must be a CodingTaskGatewayIdentity")
        if type(self.deployment) is not GatewayDeploymentLaunchSpec:
            raise ValueError("deployment must be a GatewayDeploymentLaunchSpec")
        if self.deployment.coding_task_identity_id != self.identity.identity_id:
            raise ValueError("gateway deployment must match the CodingTask identity")
        (
            expected_model_routes,
            expected_model_upstreams,
            expected_oauth_routes,
            expected_oauth_upstreams,
        ) = _PROVIDER_ROUTES[self.identity.provider]
        actual_model_routes = tuple(
            (route.method, route.target) for route in self.model.allowed_routes
        )
        actual_oauth_routes = tuple(
            (route.method, route.target) for route in self.oauth.allowed_routes
        )
        if actual_model_routes != expected_model_routes:
            raise ValueError("model gateway must use the exact provider model routes")
        if self.model.upstream_authorities != expected_model_upstreams:
            raise ValueError("model gateway must use the exact provider upstream")
        if actual_oauth_routes != expected_oauth_routes:
            raise ValueError("OAuth gateway must use the exact provider OAuth routes")
        if self.oauth.upstream_authorities != expected_oauth_upstreams:
            raise ValueError("OAuth gateway must use the exact provider upstream")

    @property
    def model(self) -> GatewaySurfaceSpec:
        return self.deployment.model

    @property
    def oauth(self) -> GatewaySurfaceSpec:
        return self.deployment.oauth


_PROVIDER_ROUTES: dict[
    AgentProvider,
    tuple[
        tuple[tuple[GatewayRouteMethod, str], ...],
        tuple[str, ...],
        tuple[tuple[GatewayRouteMethod, str], ...],
        tuple[str, ...],
    ],
] = {
    AgentProvider.CLAUDE_CODE: (
        (
            (GatewayRouteMethod.POST, "/v1/messages"),
            (GatewayRouteMethod.POST, "/v1/messages?beta=true"),
        ),
        ("api.anthropic.com:443",),
        ((GatewayRouteMethod.CONNECT, "platform.claude.com:443"),),
        ("platform.claude.com:443",),
    ),
    AgentProvider.CODEX: (
        (
            (
                GatewayRouteMethod.GET,
                "/backend-api/codex/models?client_version=0.144.1",
            ),
            (GatewayRouteMethod.POST, "/backend-api/codex/responses"),
        ),
        ("chatgpt.com:443",),
        ((GatewayRouteMethod.CONNECT, "auth.openai.com:443"),),
        ("auth.openai.com:443",),
    ),
}


def build_declared_gateway_bundle(
    *,
    identity: CodingTaskGatewayIdentity,
    image_ref: str,
    agent_network_name: str,
    egress_network_name: str,
    deployment_container_name: str,
    model_network_alias: str,
    oauth_network_alias: str,
) -> DeclaredGatewayBundle:
    """Build the exact Claude Code or Codex declared-gateway topology."""

    if type(identity) is not CodingTaskGatewayIdentity:
        raise ValueError("identity must be a CodingTaskGatewayIdentity")
    model_routes, model_upstreams, oauth_routes, oauth_upstreams = _PROVIDER_ROUTES[
        identity.provider
    ]
    model = GatewaySurfaceSpec(
        endpoint=GatewayEndpointSpec(GatewaySurface.MODEL, model_network_alias, 8080),
        allowed_routes=tuple(
            AllowedGatewayRoute(GatewaySurface.MODEL, method, target)
            for method, target in model_routes
        ),
        upstream_authorities=model_upstreams,
        evidence_namespace="model",
    )
    oauth = GatewaySurfaceSpec(
        endpoint=GatewayEndpointSpec(GatewaySurface.OAUTH, oauth_network_alias, 8082),
        allowed_routes=tuple(
            AllowedGatewayRoute(GatewaySurface.OAUTH, method, target)
            for method, target in oauth_routes
        ),
        upstream_authorities=oauth_upstreams,
        evidence_namespace="oauth",
    )
    deployment = GatewayDeploymentLaunchSpec(
        coding_task_identity_id=identity.identity_id,
        container_name=deployment_container_name,
        image_ref=image_ref,
        agent_network_name=agent_network_name,
        egress_network_name=egress_network_name,
        model=model,
        oauth=oauth,
        control_port=8090,
        control_bind_host="127.0.0.1",
        control_transport=GatewayControlTransport.DOCKER_EXEC_LOOPBACK_HTTP,
    )
    return DeclaredGatewayBundle(identity=identity, deployment=deployment)


def _require_runtime_name(label: str, value: str) -> None:
    if type(value) is not str or _SAFE_RUNTIME_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} must be one safe lowercase runtime name")
