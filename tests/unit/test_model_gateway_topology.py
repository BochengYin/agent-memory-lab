from __future__ import annotations

from dataclasses import replace

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway import (
    AllowedGatewayRoute,
    GatewayControlTransport,
    GatewayRouteMethod,
    GatewaySurface,
    build_declared_gateway_bundle,
)


@pytest.mark.parametrize(
    (
        "provider",
        "model_routes",
        "model_upstreams",
        "oauth_routes",
        "oauth_upstreams",
    ),
    (
        (
            AgentProvider.CLAUDE_CODE,
            (
                (GatewayRouteMethod.POST, "/v1/messages"),
                (GatewayRouteMethod.POST, "/v1/messages?beta=true"),
            ),
            ("api.anthropic.com:443",),
            ((GatewayRouteMethod.CONNECT, "platform.claude.com:443"),),
            ("platform.claude.com:443",),
        ),
        (
            AgentProvider.CODEX,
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
    ),
)
def test_provider_bundle_declares_two_distinct_exact_gateway_surfaces(
    provider: AgentProvider,
    model_routes: tuple[tuple[GatewayRouteMethod, str], ...],
    model_upstreams: tuple[str, ...],
    oauth_routes: tuple[tuple[GatewayRouteMethod, str], ...],
    oauth_upstreams: tuple[str, ...],
) -> None:
    identity = CodingTaskGatewayIdentity("gateway-task-1", "task-1", provider)

    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="localhost/agent-memory-lab-gateway@sha256:" + "a" * 64,
        agent_network_name="aml-agent-task-1",
        egress_network_name="aml-egress-task-1",
        deployment_container_name="aml-gateway-task-1",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )

    assert bundle.model.endpoint.surface is GatewaySurface.MODEL
    assert bundle.oauth.endpoint.surface is GatewaySurface.OAUTH
    assert bundle.deployment.container_name == "aml-gateway-task-1"
    assert bundle.deployment.control_port == 8090
    assert bundle.deployment.control_bind_host == "127.0.0.1"
    assert bundle.deployment.control_reachable_from_agent_network is False
    assert bundle.model.endpoint.network_alias != bundle.oauth.endpoint.network_alias
    assert bundle.model.endpoint.url == "http://model-gateway:8080"
    assert bundle.oauth.endpoint.url == "http://oauth-gateway:8082"
    assert (
        tuple((route.method, route.target) for route in bundle.model.allowed_routes) == model_routes
    )
    assert (
        tuple((route.method, route.target) for route in bundle.oauth.allowed_routes) == oauth_routes
    )
    assert bundle.model.upstream_authorities == model_upstreams
    assert bundle.oauth.upstream_authorities == oauth_upstreams
    assert bundle.model.direct_provider_route_denied is True
    assert bundle.oauth.direct_provider_route_denied is True
    assert bundle.model.general_proxy_disabled is True
    assert bundle.oauth.general_proxy_disabled is True
    assert bundle.deployment.control_transport is GatewayControlTransport.DOCKER_EXEC_LOOPBACK_HTTP


def test_oauth_surface_accepts_only_exact_https_connect_authorities() -> None:
    with pytest.raises(ValueError, match="OAuth route must be CONNECT"):
        AllowedGatewayRoute(GatewaySurface.OAUTH, GatewayRouteMethod.POST, "/oauth/token")

    with pytest.raises(ValueError, match="exact host:443"):
        AllowedGatewayRoute(GatewaySurface.OAUTH, GatewayRouteMethod.CONNECT, "*.openai.com:443")

    with pytest.raises(ValueError, match="exact host:443"):
        AllowedGatewayRoute(GatewaySurface.OAUTH, GatewayRouteMethod.CONNECT, "example.com:8443")


def test_model_surface_rejects_connect_and_nonexact_paths() -> None:
    with pytest.raises(ValueError, match="model route cannot be CONNECT"):
        AllowedGatewayRoute(
            GatewaySurface.MODEL,
            GatewayRouteMethod.CONNECT,
            "api.anthropic.com:443",
        )

    with pytest.raises(ValueError, match="exact absolute path"):
        AllowedGatewayRoute(GatewaySurface.MODEL, GatewayRouteMethod.GET, "/v1/*")


def test_bundle_requires_a_digest_pinned_shared_deployment() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    common = dict(
        identity=identity,
        agent_network_name="aml-agent-task-1",
        egress_network_name="aml-egress-task-1",
        deployment_container_name="aml-gateway-task-1",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )

    with pytest.raises(ValueError, match="digest-pinned"):
        build_declared_gateway_bundle(image_ref="gateway:latest", **common)

    bundle = build_declared_gateway_bundle(
        image_ref="gateway@sha256:" + "b" * 64,
        **common,
    )

    assert bundle.model.endpoint.surface is GatewaySurface.MODEL
    assert bundle.oauth.endpoint.surface is GatewaySurface.OAUTH


def test_agent_internal_network_must_be_distinct_from_gateway_egress_network() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )

    with pytest.raises(ValueError, match="distinct from gateway egress"):
        build_declared_gateway_bundle(
            identity=identity,
            image_ref="gateway@sha256:" + "b" * 64,
            agent_network_name="aml-shared-network",
            egress_network_name="aml-shared-network",
            deployment_container_name="aml-gateway-task-1",
            model_network_alias="model-gateway",
            oauth_network_alias="oauth-gateway",
        )


def test_grant_control_plane_is_private_to_the_harness() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="gateway@sha256:" + "b" * 64,
        agent_network_name="aml-agent-task-1",
        egress_network_name="aml-egress-task-1",
        deployment_container_name="aml-gateway-task-1",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )

    with pytest.raises(ValueError, match="harness loopback"):
        replace(bundle.deployment, control_bind_host="0.0.0.0")
    with pytest.raises(ValueError, match="unreachable from the Agent network"):
        replace(bundle.deployment, control_reachable_from_agent_network=True)
    with pytest.raises(ValueError, match="docker-exec loopback"):
        replace(
            bundle.deployment,
            control_transport="unix_socket",
        )


def test_bundle_rejects_routes_that_do_not_match_its_provider() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CLAUDE_CODE,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="gateway@sha256:" + "d" * 64,
        agent_network_name="aml-agent-task-1",
        egress_network_name="aml-egress-task-1",
        deployment_container_name="aml-gateway-task-1",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )
    wrong_model = replace(
        bundle.model,
        allowed_routes=(
            AllowedGatewayRoute(
                GatewaySurface.MODEL,
                GatewayRouteMethod.POST,
                "/v1/not-authorized",
            ),
        ),
    )

    with pytest.raises(ValueError, match="exact provider model routes"):
        type(bundle)(
            identity=identity,
            deployment=replace(bundle.deployment, model=wrong_model),
        )

    expanded_upstreams = replace(
        bundle.model,
        upstream_authorities=("api.anthropic.com:443", "example.com:443"),
    )
    with pytest.raises(ValueError, match="exact provider upstream"):
        type(bundle)(
            identity=identity,
            deployment=replace(bundle.deployment, model=expanded_upstreams),
        )

    expanded_oauth_upstreams = replace(
        bundle.oauth,
        upstream_authorities=("example.com:443", "platform.claude.com:443"),
    )
    with pytest.raises(ValueError, match="exact provider upstream"):
        type(bundle)(
            identity=identity,
            deployment=replace(bundle.deployment, oauth=expanded_oauth_upstreams),
        )
