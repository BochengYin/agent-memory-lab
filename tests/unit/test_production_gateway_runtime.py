from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import FrozenInstanceError, replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway import (
    AgentPhaseCloseDeadlineExceeded,
    FixedWindowRatePolicy,
    GatewayAttemptActivationPoisoned,
    GatewayBootstrapControlError,
    GatewayBootstrapState,
    GatewayControlProtocolError,
    GatewayControlTransportError,
    GatewayControlTransport,
    GatewayProgressKind,
    GatewayDeploymentCleanupEvidence,
    GatewayDeploymentCleanupUnproven,
    GatewayDeploymentCloseError,
    GatewayDeploymentOpenError,
    GatewaySidecarProgram,
    ModelRuntimeDeclaration,
    ModelUsageDelta,
    OAuthBootstrapGatewayPolicy,
    ProductionDeclaredGatewayRuntime,
    RateWindowOrigin,
    attempt_gateway_policy_payload,
    build_declared_gateway_bundle,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.models.execution import AttemptGrantState
from agent_memory_lab.models.experiment import ModelRequestParameter


class FakeClock:
    def __init__(self, value: float = 100.0) -> None:
        self.value = value
        self.queued_values: list[float] = []

    def __call__(self) -> float:
        if self.queued_values:
            return self.queued_values.pop(0)
        return self.value


class FakeGatewayControlRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], float | None]] = []
        self.commands: list[str] = []
        self.events: list[str] = []
        self.mutate_response = None
        self.removed_resources: set[str] = set()
        self.attempt_policy: dict[str, object] | None = None
        self.attempt_policy_sha256: str | None = None
        self.bootstrap_policy_sha256: str | None = None

    def __call__(
        self,
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((arguments, timeout))
        if arguments[1:3] == ("network", "create"):
            network_id = "1" * 64 if "--internal" in arguments else "2" * 64
            return subprocess.CompletedProcess(arguments, 0, network_id + "\n", "")
        if arguments[1] == "create":
            return subprocess.CompletedProcess(arguments, 0, "a" * 64 + "\n", "")
        if arguments[1:3] == ("network", "connect") or arguments[1] == "start":
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[1:4] == ("inspect", "--format", "{{json .Config.Labels}}"):
            if arguments[-1] in self.removed_resources:
                return subprocess.CompletedProcess(
                    arguments,
                    1,
                    "",
                    f"Error: No such object: {arguments[-1]}",
                )
            labels = {
                "agent-memory-lab.resource-role": "declared-gateway",
                "agent-memory-lab.coding-task-id": "task-1",
                "agent-memory-lab.gateway-identity-id": "gateway-task-1",
                "agent-memory-lab.cleanup-identity-id": "cleanup-task-1",
                "agent-memory-lab.production-run": "run-1",
            }
            return subprocess.CompletedProcess(arguments, 0, json.dumps(labels), "")
        if arguments[1:4] == ("network", "inspect", "--format"):
            if arguments[-1] in self.removed_resources:
                return subprocess.CompletedProcess(
                    arguments,
                    1,
                    "",
                    f"Error response from daemon: network {arguments[-1]} not found",
                )
            labels = {
                "agent-memory-lab.resource-role": (
                    "declared-gateway-agent-network"
                    if arguments[-1] == "1" * 64
                    else "declared-gateway-egress-network"
                ),
                "agent-memory-lab.coding-task-id": "task-1",
                "agent-memory-lab.gateway-identity-id": "gateway-task-1",
                "agent-memory-lab.cleanup-identity-id": "cleanup-task-1",
                "agent-memory-lab.production-run": "run-1",
            }
            return subprocess.CompletedProcess(arguments, 0, json.dumps(labels), "")
        if arguments[1] == "inspect" and len(arguments) == 3:
            return subprocess.CompletedProcess(
                arguments,
                1 if arguments[-1] in self.removed_resources else 0,
                "[]\n" if arguments[-1] in self.removed_resources else "",
                (
                    f"Error: No such object: {arguments[-1]}"
                    if arguments[-1] in self.removed_resources
                    else ""
                ),
            )
        if arguments[1:3] == ("network", "inspect") and len(arguments) == 4:
            return subprocess.CompletedProcess(
                arguments,
                1 if arguments[-1] in self.removed_resources else 0,
                "[]\n" if arguments[-1] in self.removed_resources else "",
                (
                    f"Error response from daemon: network {arguments[-1]} not found"
                    if arguments[-1] in self.removed_resources
                    else ""
                ),
            )
        if arguments[1:3] == ("rm", "-f"):
            self.removed_resources.add(arguments[-1])
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:3] == ("network", "rm"):
            self.removed_resources.add(arguments[-1])
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:3] != ("exec", "a" * 64):
            raise AssertionError(arguments)
        request = json.loads(arguments[-1])
        command = request["command"]
        self.commands.append(command)
        self.events.append(command)
        response = self._response(command, request)
        if self.mutate_response is not None:
            self.mutate_response(response)
        return subprocess.CompletedProcess(
            arguments,
            0,
            json.dumps(response, allow_nan=False, separators=(",", ":"), sort_keys=True),
            "",
        )

    def _response(self, command: str, request: dict[str, object]) -> dict[str, object]:
        binding = request.get("binding")
        common = {
            "schema_version": "agent-memory-lab.declared-gateway-control/v2",
            "command": command,
        }
        if command == "ready":
            return {
                **common,
                "coding_task_id": request["coding_task_id"],
                "gateway_identity_id": request["gateway_identity_id"],
                "model_port": 8080,
                "oauth_port": 8082,
                "control_port": 8090,
                "control_bind_host": "127.0.0.1",
                "raw_request_or_response_bodies_persisted": False,
                "raw_authorization_material_persisted": False,
            }
        if command == "bootstrap_open":
            self.bootstrap_policy_sha256 = request["oauth_bootstrap_policy_sha256"]  # type: ignore[assignment]
            return {
                **common,
                "binding": binding,
                "oauth_bootstrap_policy_sha256": request["oauth_bootstrap_policy_sha256"],
                "state": "bootstrap",
                "oauth_surface_available": True,
                "model_surface_available": False,
                "raw_authorization_material_persisted": False,
            }
        if command == "bootstrap_begin_revoke":
            return {
                **common,
                "binding": binding,
                "state": "bootstrap_revoking",
                "oauth_new_requests_rejected": True,
                "model_surface_available": False,
                "oauth_active_request_count_at_revoke": 1,
                "oauth_cancellation_initiated_request_count": 1,
            }
        if command == "bootstrap_cancel_inflight":
            return {
                **common,
                "binding": binding,
                "oauth_cancelled_request_count": 1,
                "cancellation_complete": True,
            }
        if command == "bootstrap_drain_streams":
            return {
                **common,
                "binding": binding,
                "oauth_streams_drained": True,
            }
        if command == "bootstrap_observe_quiescence":
            return {
                **common,
                "binding": binding,
                "oauth_active_request_count": 0,
            }
        if command == "bootstrap_seal":
            assert self.bootstrap_policy_sha256 is not None
            return {
                **common,
                "binding": binding,
                "oauth_bootstrap_policy_sha256": self.bootstrap_policy_sha256,
                "state_transitions": ["bootstrap", "bootstrap_revoking", "none"],
                "oauth_received_request_count": 2,
                "oauth_provider_request_count": 2,
                "oauth_denied_request_count": 0,
                "oauth_request_limit_denied_count": 0,
                "oauth_concurrency_limit_denied_count": 0,
                "oauth_rate_limit_denied_count": 0,
                "maximum_observed_concurrent_oauth_provider_requests": 1,
                "maximum_observed_oauth_provider_requests_in_rate_window": 2,
                "request_limit_verdict": "within_declared_policy",
                "concurrency_limit_verdict": "within_declared_policy",
                "rate_limit_verdict": "within_declared_policy",
                "model_provider_request_count": 0,
                "raw_headers_or_bodies_persisted": False,
                "raw_authorization_material_persisted": False,
            }
        if command == "activate":
            self.attempt_policy = request["attempt_gateway_policy"]  # type: ignore[assignment]
            self.attempt_policy_sha256 = request["attempt_gateway_policy_sha256"]  # type: ignore[assignment]
            return {
                **common,
                "binding": binding,
                "model_runtime": request["model_runtime"],
                "attempt_gateway_policy_sha256": request["attempt_gateway_policy_sha256"],
                "model_grant_state": "active",
                "oauth_grant_state": "active",
                "surfaces_activated_atomically": True,
                "policy_activated_atomically": True,
                "raw_request_or_response_bodies_persisted": False,
                "raw_authorization_material_persisted": False,
            }
        if command == "observe_progress":
            return {
                **common,
                "binding": binding,
                "after_sequence_number": request["after_sequence_number"],
                "latest_sequence_number": 4,
                "history_complete": True,
                "events": [
                    {
                        "sequence_number": 1,
                        "request_sequence_number": 1,
                        "kind": "model_request_admitted",
                    },
                    {
                        "sequence_number": 2,
                        "request_sequence_number": 1,
                        "kind": "model_response_started",
                    },
                    {
                        "sequence_number": 3,
                        "request_sequence_number": 1,
                        "kind": "model_response_activity",
                    },
                    {
                        "sequence_number": 4,
                        "request_sequence_number": 1,
                        "kind": "model_response_completed",
                    },
                ],
                "model_active_request_count": 0,
                "raw_request_or_response_bodies_persisted": False,
                "raw_authorization_material_persisted": False,
            }
        if command == "begin_revoke":
            return {
                **common,
                "binding": binding,
                "model_grant_state": "revoking",
                "oauth_grant_state": "revoking",
                "model_new_requests_rejected": True,
                "oauth_new_requests_rejected": True,
                "surfaces_transitioned_atomically": True,
                "model_active_request_count_at_revoke": 1,
                "oauth_active_request_count_at_revoke": 0,
                "model_cancellation_initiated_request_count": 1,
                "oauth_cancellation_initiated_request_count": 0,
            }
        if command == "cancel_inflight":
            return {
                **common,
                "binding": binding,
                "model_cancelled_inflight_request_count": 1,
                "oauth_cancelled_inflight_request_count": 0,
                "bulk_cancellation_complete": True,
            }
        if command == "drain_streams":
            return {
                **common,
                "binding": binding,
                "model_gateway_streams_drained": True,
                "oauth_gateway_streams_drained": True,
            }
        if command == "observe_quiescence":
            return {
                **common,
                "binding": binding,
                "model_active_request_count": 0,
                "oauth_active_request_count": 0,
            }
        if command == "seal_usage":
            assert self.attempt_policy is not None
            assert self.attempt_policy_sha256 is not None
            return {
                **common,
                "binding": binding,
                "model_runtime": request["model_runtime"],
                "model_runtime_observation": {
                    "schema_version": ("agent-memory-lab.gateway-model-runtime-observation/v3"),
                    "provider": "codex",
                    "model_runtime": request["model_runtime"],
                    "inference_request_count": 1,
                    "request_envelope_observed_count": 1,
                    "response_model_observed_count": 0,
                    "claude_stream_error_response_count": 0,
                    "resolution_source": "request_model_identity",
                    "requested_model_observed_at_gateway": True,
                    "resolved_model_observed_at_gateway": True,
                    "inference_parameter_capture_complete": True,
                    "raw_request_bodies_persisted": False,
                    "local_catalog_fallback_request_count": 0,
                    "local_catalog_fallback_request_counts_before_inference_request": [0],
                },
                "attempt_gateway_policy_evidence": _gateway_policy_evidence_payload(
                    self.attempt_policy,
                    self.attempt_policy_sha256,
                ),
                "model_usage": {
                    "input_tokens": 12,
                    "output_tokens": 3,
                    "cache_read_input_tokens": 2,
                    "cache_creation_input_tokens": 1,
                },
                "model_provider_request_count": 1,
                "oauth_provider_request_count": 1,
                "model_denied_request_count": 2,
                "oauth_denied_request_count": 1,
                "model_cancelled_inflight_request_count": 1,
                "oauth_cancelled_inflight_request_count": 0,
                "late_model_usage_event_count": 1,
                "unknown_late_usage_event_count": 0,
                "model_active_request_count_at_seal": 0,
                "oauth_active_request_count_at_seal": 0,
                "model_streams_drained": True,
                "oauth_streams_drained": True,
                "model_usage_segment_sealed": True,
                "oauth_usage_segment_sealed": True,
                "model_grant_state": "revoked",
                "oauth_grant_state": "revoked",
                "model_grant_state_transitions": ["active", "revoking", "revoked"],
                "oauth_grant_state_transitions": ["active", "revoking", "revoked"],
                "model_usage_event_count": 1,
                "raw_request_or_response_bodies_persisted": False,
                "raw_authorization_material_persisted": False,
            }
        if command == "enter_finalization":
            return {
                **common,
                "coding_task_id": request["coding_task_id"],
                "gateway_identity_id": request["gateway_identity_id"],
                "attempt_grant_created": False,
                "model_gateway_available": False,
                "external_network_available": False,
                "model_usage": {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            }
        raise AssertionError(command)


def model_runtime() -> ModelRuntimeDeclaration:
    return ModelRuntimeDeclaration(
        requested_model_id="gpt-5.4",
        resolved_model_id="gpt-5.4",
        model_request_parameters=(
            ModelRequestParameter("reasoning_effort", "high"),
            ModelRequestParameter("temperature", 0.0),
        ),
    )


def gateway_bundle():
    identity = CodingTaskGatewayIdentity(
        identity_id="gateway-task-1",
        coding_task_id="task-1",
        provider=AgentProvider.CODEX,
    )
    return build_declared_gateway_bundle(
        identity=identity,
        image_ref="localhost/agent-memory-lab-gateway@sha256:" + "b" * 64,
        agent_network_name="aml-agent-task-1",
        egress_network_name="aml-egress-task-1",
        deployment_container_name="aml-gateway-task-1",
        model_network_alias="model-gateway",
        oauth_network_alias="oauth-gateway",
    )


def attempt_gateway_policy():
    return build_subscription_attempt_gateway_policy(
        policy_id="subscription-unlimited-v1",
        gateway_bundle=gateway_bundle(),
        model_max_provider_requests_per_attempt=100,
        model_max_concurrent_provider_requests=10,
        model_max_provider_requests_per_window=100,
        model_rate_window_seconds=60,
        oauth_max_provider_requests_per_attempt=20,
        oauth_max_concurrent_provider_requests=2,
        oauth_max_provider_requests_per_window=20,
        oauth_rate_window_seconds=60,
    )


def oauth_bootstrap_policy() -> OAuthBootstrapGatewayPolicy:
    return OAuthBootstrapGatewayPolicy(
        policy_id="oauth-bootstrap-v1",
        allowed_oauth_routes=gateway_bundle().oauth.allowed_routes,
        max_provider_requests=10,
        max_concurrent_provider_requests=2,
        rate=FixedWindowRatePolicy(
            max_provider_requests=5,
            window_seconds=60,
            window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
        ),
        work_timeout_seconds=300,
        close_timeout_seconds=5,
    )


def _gateway_policy_evidence_payload(
    admitted: dict[str, object],
    policy_sha256: str,
) -> dict[str, object]:
    def route_observations(
        surface: str,
        *,
        provider_count: int,
        denied_count: int,
    ) -> list[dict[str, object]]:
        raw_surface = admitted[surface]
        assert isinstance(raw_surface, dict)
        routes = raw_surface["allowed_routes"]
        assert isinstance(routes, list)
        return [
            {
                "route": route,
                "received_request_count": (
                    provider_count + denied_count if index == len(routes) - 1 else 0
                ),
                "provider_request_count": (provider_count if index == len(routes) - 1 else 0),
                "denied_request_count": denied_count if index == len(routes) - 1 else 0,
            }
            for index, route in enumerate(routes)
        ]

    model_routes = route_observations("model", provider_count=1, denied_count=2)
    oauth_routes = route_observations("oauth", provider_count=1, denied_count=1)
    return {
        "schema_version": "agent-memory-lab.attempt-gateway-evidence/v1",
        "policy_sha256": policy_sha256,
        "model": {
            "surface": "model",
            "declared_routes": model_routes,
            "denials": [
                {
                    "category": "grant_not_active",
                    "declared_route": model_routes[-1]["route"],
                    "response_status_code": 403,
                    "count": 2,
                },
            ],
            "status_counts": [
                {"status_code": 200, "count": 1},
                {"status_code": 403, "count": 2},
            ],
            "requests_without_status_count": 0,
            "received_request_count": 3,
            "provider_request_count": 1,
            "denied_request_count": 2,
            "maximum_observed_concurrent_provider_requests": 1,
            "maximum_observed_provider_requests_in_rate_window": 1,
            "active_request_count_at_seal": 0,
            "provider_429_response_count": 0,
            "latency": {
                "observed_request_count": 3,
                "minimum_milliseconds": 1,
                "maximum_milliseconds": 1,
                "total_milliseconds": 3,
            },
            "request_limit_verdict": "within_declared_policy",
            "concurrency_limit_verdict": "within_declared_policy",
            "rate_limit_verdict": "within_declared_policy",
            "monetary_budget_verdict": "authorized_unlimited",
            "token_budget_verdict": "authorized_unlimited",
            "raw_headers_persisted": False,
            "raw_bodies_persisted": False,
            "raw_authorization_material_persisted": False,
        },
        "oauth": {
            "surface": "oauth",
            "declared_routes": oauth_routes,
            "denials": [
                {
                    "category": "grant_not_active",
                    "declared_route": oauth_routes[-1]["route"],
                    "response_status_code": 403,
                    "count": 1,
                }
            ],
            "status_counts": [
                {"status_code": 200, "count": 1},
                {"status_code": 403, "count": 1},
            ],
            "requests_without_status_count": 0,
            "received_request_count": 2,
            "provider_request_count": 1,
            "denied_request_count": 1,
            "maximum_observed_concurrent_provider_requests": 1,
            "maximum_observed_provider_requests_in_rate_window": 1,
            "active_request_count_at_seal": 0,
            "provider_429_response_count": 0,
            "latency": {
                "observed_request_count": 2,
                "minimum_milliseconds": 1,
                "maximum_milliseconds": 1,
                "total_milliseconds": 2,
            },
            "request_limit_verdict": "within_declared_policy",
            "concurrency_limit_verdict": "within_declared_policy",
            "rate_limit_verdict": "within_declared_policy",
            "monetary_budget_verdict": "authorized_unlimited",
            "token_budget_verdict": "authorized_unlimited",
            "raw_headers_persisted": False,
            "raw_bodies_persisted": False,
            "raw_authorization_material_persisted": False,
        },
    }


def build_runtime(
    runner: FakeGatewayControlRunner,
    clock: FakeClock,
) -> ProductionDeclaredGatewayRuntime:
    return ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=runner,
        monotonic_clock=clock,
        operation_timeout_seconds=5.0,
    )


def complete_oauth_bootstrap(
    runtime: ProductionDeclaredGatewayRuntime,
    runner: FakeGatewayControlRunner,
) -> None:
    command_count = len(runner.commands)
    event_count = len(runner.events)
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")
    runtime.close_oauth_bootstrap()
    del runner.commands[command_count:]
    del runner.events[event_count:]


def sidecar_program() -> GatewaySidecarProgram:
    source = "require('http').createServer(() => {}).listen(8090, '127.0.0.1');"
    return GatewaySidecarProgram(
        node_executable=PurePosixPath("/usr/local/bin/node"),
        server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest(),
    )


def test_runtime_owns_the_exact_shared_deployment_and_bounded_cleanup() -> None:
    runner = FakeGatewayControlRunner()
    runtime = ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=runner,
        monotonic_clock=FakeClock(),
        operation_timeout_seconds=5.0,
    )

    assert runtime.agent_network_name == "aml-agent-task-1"
    assert runtime.container.container_id == "a" * 64
    assert runtime.deployment.agent_network_id == "1" * 64
    assert runtime.deployment.egress_network_id == "2" * 64
    assert runtime.container.production_run_id == "run-1"
    assert runtime.deployment.agent_network.production_run_id == "run-1"
    assert runtime.deployment.egress_network.production_run_id == "run-1"
    resource_creates = tuple(
        call
        for call, _ in runner.calls
        if call[1] == "create" or call[1:3] == ("network", "create")
    )
    assert len(resource_creates) == 3
    assert all("agent-memory-lab.production-run=run-1" in call for call in resource_creates)
    create = next(call for call, _ in runner.calls if call[1] == "create")
    assert "--read-only" in create
    assert create[create.index("--cap-drop") : create.index("--cap-drop") + 2] == (
        "--cap-drop",
        "ALL",
    )
    assert create[create.index("--network") + 1] == "aml-egress-task-1"
    assert "--publish" not in create and "-p" not in create
    assert gateway_bundle().deployment.image_ref in create
    assert sidecar_program().server_source in create
    connect = next(call for call, _ in runner.calls if call[1:3] == ("network", "connect"))
    assert connect == (
        "docker",
        "network",
        "connect",
        "--alias",
        "model-gateway",
        "--alias",
        "oauth-gateway",
        "aml-agent-task-1",
        "a" * 64,
    )
    assert runner.commands == ["ready"]

    runtime.close_deployment(operation_timeout_seconds=5.0)

    assert runtime.deployment_closed is True
    assert runner.removed_resources == {"a" * 64, "1" * 64, "2" * 64}
    with pytest.raises(FrozenInstanceError):
        runtime.deployment.sidecar_source_sha256 = "0" * 64


@pytest.mark.parametrize(
    ("mode", "expected_failure_kind"),
    (("exception", "timeout"), ("nonzero", "nonzero_exit")),
)
def test_control_transport_failures_have_a_retryable_typed_boundary(
    mode: str,
    expected_failure_kind: str,
) -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())

    def fail_control(arguments: tuple[str, ...], timeout: float | None):
        if mode == "exception":
            raise subprocess.TimeoutExpired(arguments, timeout=timeout)
        return subprocess.CompletedProcess(arguments, 1, "", "private control detail")

    runtime._command_runner = fail_control

    with pytest.raises(GatewayControlTransportError) as raised:
        runtime._request_control(
            {"schema_version": "test", "command": "read-only-test"},
            timeout=1.0,
        )

    assert raised.value.failure_kind.value == expected_failure_kind
    assert "private" not in str(raised.value)


def test_control_output_failure_has_a_payload_free_protocol_subtype() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())

    runtime._command_runner = lambda arguments, timeout: subprocess.CompletedProcess(
        arguments,
        0,
        "not-json private control output",
        "",
    )

    with pytest.raises(GatewayControlProtocolError) as raised:
        runtime._request_control(
            {"schema_version": "test", "command": "read-only-test"},
            timeout=1.0,
        )

    assert raised.value.failure_kind.value == "control_output_invalid"
    assert "private" not in str(raised.value)


@pytest.mark.parametrize(
    ("mutation", "expected_failure_kind"),
    (
        (lambda response: response.update(unexpected=True), "response_schema_invalid"),
        (
            lambda response: response.update(
                raw_request_or_response_bodies_persisted=True
            ),
            "progress_evidence_unsafe",
        ),
        (
            lambda response: response.update(events=[{"private": "payload"}]),
            "progress_evidence_invalid",
        ),
    ),
)
def test_progress_protocol_failures_have_payload_free_subtypes(
    mutation,
    expected_failure_kind: str,
) -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=5.0,
    )
    runner.mutate_response = mutation

    with pytest.raises(GatewayControlProtocolError) as raised:
        runtime.observe_attempt_progress(
            grant_id="grant-1",
            after_sequence_number=0,
            control_timeout_seconds=1.0,
        )

    assert raised.value.failure_kind.value == expected_failure_kind
    assert "private" not in str(raised.value)


def test_open_failure_proves_every_known_partial_resource_absent() -> None:
    runner = FakeGatewayControlRunner()

    def fail_attachment(arguments: tuple[str, ...], timeout: float | None):
        if arguments[1:3] == ("network", "connect"):
            return subprocess.CompletedProcess(arguments, 1, "", "fixture failure")
        return runner(arguments, timeout)

    with pytest.raises(GatewayDeploymentOpenError) as raised:
        ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=gateway_bundle(),
            sidecar_program=sidecar_program(),
            oauth_bootstrap_policy=oauth_bootstrap_policy(),
            cleanup_identity_id="cleanup-task-1",
            production_run_id="run-1",
            command_runner=fail_attachment,
            monotonic_clock=FakeClock(),
            operation_timeout_seconds=5.0,
        )

    assert type(raised.value) is GatewayDeploymentOpenError
    assert runner.removed_resources == {"a" * 64, "1" * 64, "2" * 64}
    assert raised.value.cleanup_evidence == GatewayDeploymentCleanupEvidence(
        cleanup_started_monotonic=100.0,
        cleanup_deadline_monotonic=105.0,
        cleanup_ended_monotonic=100.0,
        known_resources=("a" * 64, "1" * 64, "2" * 64),
        unproven_resources=(),
    )
    assert raised.value.cleanup_evidence.cleanup_completed_within_deadline is True


def test_open_interrupt_still_proves_every_known_partial_resource_absent() -> None:
    runner = FakeGatewayControlRunner()

    def interrupt_attachment(arguments: tuple[str, ...], timeout: float | None):
        if arguments[1:3] == ("network", "connect"):
            raise KeyboardInterrupt
        return runner(arguments, timeout)

    with pytest.raises(GatewayDeploymentOpenError) as raised:
        ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=gateway_bundle(),
            sidecar_program=sidecar_program(),
            oauth_bootstrap_policy=oauth_bootstrap_policy(),
            cleanup_identity_id="cleanup-task-1",
            production_run_id="run-1",
            command_runner=interrupt_attachment,
            monotonic_clock=FakeClock(),
            operation_timeout_seconds=5.0,
        )

    assert type(raised.value) is GatewayDeploymentOpenError
    assert runner.removed_resources == {"a" * 64, "1" * 64, "2" * 64}


def test_ambiguous_create_result_is_typed_as_cleanup_unproven() -> None:
    calls: list[tuple[str, ...]] = []

    def ambiguous_create(arguments: tuple[str, ...], timeout: float | None):
        del timeout
        calls.append(arguments)
        assert arguments[1:3] == ("network", "create")
        return subprocess.CompletedProcess(arguments, 0, "not-an-exact-id\n", "")

    with pytest.raises(GatewayDeploymentCleanupUnproven) as raised:
        ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=gateway_bundle(),
            sidecar_program=sidecar_program(),
            oauth_bootstrap_policy=oauth_bootstrap_policy(),
            cleanup_identity_id="cleanup-task-1",
            production_run_id="run-1",
            command_runner=ambiguous_create,
            monotonic_clock=FakeClock(),
            operation_timeout_seconds=5.0,
        )

    assert raised.value.unproven_resources == ("aml-agent-task-1",)
    assert raised.value.cleanup_evidence is not None
    assert raised.value.cleanup_evidence.known_resources == ("aml-agent-task-1",)
    assert raised.value.cleanup_evidence.unproven_resources == ("aml-agent-task-1",)
    assert raised.value.cleanup_evidence.cleanup_completed_within_deadline is False
    assert not any(call[1:3] == ("network", "rm") for call in calls)


def test_open_and_close_pass_one_absolute_deadline_as_decreasing_remaining_time() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock()
    observed_timeouts: list[float] = []

    def advancing_runner(arguments: tuple[str, ...], timeout: float | None):
        assert timeout is not None
        observed_timeouts.append(timeout)
        completed = runner(arguments, timeout)
        clock.value += 0.1
        return completed

    runtime = ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=advancing_runner,
        monotonic_clock=clock,
        operation_timeout_seconds=5.0,
    )
    open_timeouts = tuple(observed_timeouts)
    observed_timeouts.clear()
    runtime.close_deployment(operation_timeout_seconds=5.0)
    close_timeouts = tuple(observed_timeouts)

    assert all(
        later < earlier for earlier, later in zip(open_timeouts, open_timeouts[1:], strict=False)
    )
    assert all(
        later < earlier for earlier, later in zip(close_timeouts, close_timeouts[1:], strict=False)
    )


def test_runtime_requires_the_exact_shared_private_gateway_topology() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock()
    runtime = build_runtime(runner, clock)

    assert runtime.gateway_bundle.model.endpoint.url == "http://model-gateway:8080"
    assert runtime.gateway_bundle.oauth.endpoint.url == "http://oauth-gateway:8082"
    assert runtime.gateway_bundle.deployment.control_port == 8090
    assert runtime.gateway_bundle.deployment.control_bind_host == "127.0.0.1"
    assert (
        runtime.gateway_bundle.deployment.control_transport
        is GatewayControlTransport.DOCKER_EXEC_LOOPBACK_HTTP
    )

    wrong = replace(runtime.gateway_bundle.deployment, control_port=8091)
    with pytest.raises(ValueError, match="exact production gateway topology"):
        ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=replace(runtime.gateway_bundle, deployment=wrong),
            sidecar_program=sidecar_program(),
            oauth_bootstrap_policy=oauth_bootstrap_policy(),
            cleanup_identity_id="cleanup-task-other",
            production_run_id="run-1",
            command_runner=runner,
            monotonic_clock=clock,
            operation_timeout_seconds=5.0,
        )


def test_oauth_bootstrap_uses_policy_bound_work_and_close_clocks() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)

    activated = runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")
    clock.value = 125.0
    assert runtime.remaining_oauth_bootstrap_work_seconds() == 275.0
    clock.value = 400.0
    with pytest.raises(TimeoutError, match="work deadline"):
        runtime.remaining_oauth_bootstrap_work_seconds()
    closed = runtime.close_oauth_bootstrap()

    bootstrap_open_call, bootstrap_open_timeout = next(
        (call, timeout)
        for call, timeout in runner.calls
        if call[1:3] == ("exec", "a" * 64) and json.loads(call[-1])["command"] == "bootstrap_open"
    )
    bootstrap_open_request = json.loads(bootstrap_open_call[-1])
    assert bootstrap_open_timeout == 300.0
    assert bootstrap_open_request["oauth_bootstrap_policy"]["work_timeout_seconds"] == 300
    assert bootstrap_open_request["oauth_bootstrap_policy"]["close_timeout_seconds"] == 5
    assert activated.work_started_monotonic == 100.0
    assert activated.work_deadline_monotonic == 400.0
    assert closed.close_started_monotonic == 400.0
    assert closed.close_deadline_monotonic == 405.0
    assert closed.close_timeout_seconds == 5
    assert runner.commands == [
        "ready",
        "bootstrap_open",
        "bootstrap_begin_revoke",
        "bootstrap_cancel_inflight",
        "bootstrap_drain_streams",
        "bootstrap_observe_quiescence",
        "bootstrap_seal",
    ]


def test_oauth_bootstrap_open_rejects_a_valid_response_returned_at_work_deadline() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    observed_deadlines: list[float] = []

    def absolute_runner(
        arguments: tuple[str, ...],
        absolute_deadline_monotonic: float,
    ) -> subprocess.CompletedProcess[str]:
        request = json.loads(arguments[-1])
        assert request["command"] == "bootstrap_open"
        observed_deadlines.append(absolute_deadline_monotonic)
        completed = runner(arguments, absolute_deadline_monotonic - clock.value)
        clock.value = absolute_deadline_monotonic
        return completed

    runtime = ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=runner,
        absolute_deadline_command_runner=absolute_runner,
        monotonic_clock=clock,
        operation_timeout_seconds=5.0,
    )

    with pytest.raises(GatewayBootstrapControlError, match="activation is indeterminate"):
        runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")

    assert observed_deadlines == [400.0]
    assert runtime.state_snapshot.bootstrap_state is GatewayBootstrapState.NONE
    assert runtime.poisoned is True


def test_oauth_bootstrap_close_is_bounded_by_its_parent_deadline() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    enforce_parent_deadline = False
    close_timeouts: list[float] = []

    def advancing_runner(
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal enforce_parent_deadline
        if enforce_parent_deadline:
            assert timeout is not None
            assert timeout <= 101.0 - clock.value
            close_timeouts.append(timeout)
            completed = runner(arguments, timeout)
            clock.value += 0.4
            return completed
        return runner(arguments, timeout)

    runtime = ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=advancing_runner,
        monotonic_clock=clock,
        operation_timeout_seconds=5.0,
    )
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")
    enforce_parent_deadline = True

    with pytest.raises(GatewayBootstrapControlError) as raised:
        runtime.close_oauth_bootstrap(
            parent_deadline_monotonic=101.0,
        )

    assert close_timeouts
    assert clock.value == pytest.approx(101.2)
    partial = raised.value.partial_evidence
    assert partial is not None
    assert partial.completed_operations == (
        "bootstrap_begin_revoke",
        "bootstrap_cancel_inflight",
    )
    assert partial.failed_operation == "bootstrap_drain_streams"
    assert partial.close_timeout_seconds == 5
    assert partial.close_deadline_monotonic == 105.0
    assert runtime.state_snapshot.bootstrap_state is GatewayBootstrapState.BOOTSTRAP_REVOKING
    assert runtime.poisoned is True


@pytest.mark.parametrize(
    ("late_operation", "completed_prefix"),
    (
        ("bootstrap_begin_revoke", ()),
        ("bootstrap_cancel_inflight", ("bootstrap_begin_revoke",)),
        (
            "bootstrap_drain_streams",
            ("bootstrap_begin_revoke", "bootstrap_cancel_inflight"),
        ),
        (
            "bootstrap_observe_quiescence",
            (
                "bootstrap_begin_revoke",
                "bootstrap_cancel_inflight",
                "bootstrap_drain_streams",
            ),
        ),
        (
            "bootstrap_seal",
            (
                "bootstrap_begin_revoke",
                "bootstrap_cancel_inflight",
                "bootstrap_drain_streams",
                "bootstrap_observe_quiescence",
            ),
        ),
    ),
)
def test_late_bootstrap_close_success_fails_the_operation_that_returned_late(
    late_operation: str,
    completed_prefix: tuple[str, ...],
) -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)

    def late_runner(
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        completed = runner(arguments, timeout)
        if (
            arguments[1:3] == ("exec", "a" * 64)
            and json.loads(arguments[-1])["command"] == late_operation
        ):
            clock.value = 105.0
        return completed

    runtime = ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=late_runner,
        monotonic_clock=clock,
        operation_timeout_seconds=5.0,
    )
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")

    with pytest.raises(GatewayBootstrapControlError) as raised:
        runtime.close_oauth_bootstrap()

    partial = raised.value.partial_evidence
    assert partial is not None
    assert partial.completed_operations == completed_prefix
    assert partial.failed_operation == late_operation


def test_bootstrap_close_passes_one_fixed_deadline_to_deadline_aware_command_runner() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    close_deadlines: list[float] = []

    def absolute_runner(
        arguments: tuple[str, ...],
        absolute_deadline_monotonic: float,
    ) -> subprocess.CompletedProcess[str]:
        close_deadlines.append(absolute_deadline_monotonic)
        return runner(arguments, absolute_deadline_monotonic - clock.value)

    runtime = ProductionDeclaredGatewayRuntime.open_deployment(
        gateway_bundle=gateway_bundle(),
        sidecar_program=sidecar_program(),
        oauth_bootstrap_policy=oauth_bootstrap_policy(),
        cleanup_identity_id="cleanup-task-1",
        production_run_id="run-1",
        command_runner=runner,
        absolute_deadline_command_runner=absolute_runner,
        monotonic_clock=clock,
        operation_timeout_seconds=5.0,
    )
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")

    runtime.close_oauth_bootstrap()

    assert close_deadlines == [400.0, *([105.0] * 5)]


def test_expired_parent_deadline_starts_revocation_without_control_io() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")
    command_count = len(runner.commands)

    with pytest.raises(GatewayBootstrapControlError) as raised:
        runtime.close_oauth_bootstrap(parent_deadline_monotonic=100.0)

    assert len(runner.commands) == command_count
    partial = raised.value.partial_evidence
    assert partial is not None
    assert partial.completed_operations == ()
    assert partial.failed_operation == "bootstrap_begin_revoke"
    assert partial.close_timeout_seconds == 5
    assert partial.close_deadline_monotonic == 105.0
    assert runtime.state_snapshot.bootstrap_state is GatewayBootstrapState.BOOTSTRAP_REVOKING
    assert runtime.poisoned is True


@pytest.mark.parametrize("invalid_parent", (True, 0.0, float("nan"), float("inf")))
def test_invalid_parent_deadline_does_not_poison_bootstrap(
    invalid_parent: object,
) -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock(100.0))
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")

    with pytest.raises(ValueError, match="parent_deadline_monotonic"):
        runtime.close_oauth_bootstrap(  # type: ignore[arg-type]
            parent_deadline_monotonic=invalid_parent,
        )

    assert runtime.poisoned is False
    closed = runtime.close_oauth_bootstrap(parent_deadline_monotonic=104.0)
    assert closed.close_deadline_monotonic == 105.0


def test_oauth_bootstrap_close_error_retains_its_validated_safe_prefix() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock(100.0))
    runtime.open_oauth_bootstrap(bootstrap_id="bootstrap-1")

    def add_unexpected_field(response: dict[str, object]) -> None:
        if response["command"] == "bootstrap_drain_streams":
            response["unexpected"] = True

    runner.mutate_response = add_unexpected_field

    with pytest.raises(GatewayBootstrapControlError) as raised:
        runtime.close_oauth_bootstrap()

    partial = raised.value.partial_evidence
    assert partial is not None
    assert partial.completed_operations == (
        "bootstrap_begin_revoke",
        "bootstrap_cancel_inflight",
    )
    assert partial.failed_operation == "bootstrap_drain_streams"
    assert partial.close_deadline_monotonic == 105.0
    assert runtime.poisoned is True


def test_activation_is_exactly_bound_and_starts_the_agent_clock_after_typed_ack() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)

    activated = runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=7.0,
    )

    activate_call, activate_timeout = next(
        (call, timeout)
        for call, timeout in runner.calls
        if call[1:3] == ("exec", "a" * 64) and json.loads(call[-1])["command"] == "activate"
    )
    request = json.loads(activate_call[-1])
    assert activate_call[3] == "/usr/local/bin/node"
    assert request == {
        "agent_phase_timeout_seconds": 7200,
        "binding": {
            "attempt_id": "attempt-1",
            "coding_task_id": "task-1",
            "gateway_identity_id": "gateway-task-1",
            "grant_id": "grant-1",
        },
        "command": "activate",
        "attempt_gateway_policy": attempt_gateway_policy_payload(attempt_gateway_policy()),
        "attempt_gateway_policy_sha256": attempt_gateway_policy().canonical_sha256,
        "model_runtime": {
            "model_request_parameters": [
                {"name": "reasoning_effort", "value": "high", "value_type": "string"},
                {"name": "temperature", "value": "0x0.0p+0", "value_type": "float"},
            ],
            "requested_model_id": "gpt-5.4",
            "resolved_model_id": "gpt-5.4",
        },
        "schema_version": "agent-memory-lab.declared-gateway-control/v2",
    }
    assert activate_timeout == 7.0
    assert activated.grant.state is AttemptGrantState.ACTIVE
    assert activated.agent_deadline_monotonic == 7300.0
    assert not hasattr(activated.grant, "begin_revoke")


def test_model_parameter_wire_encoding_is_lossless_across_json_runtimes() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    complete_oauth_bootstrap(runtime, runner)
    declared = ModelRuntimeDeclaration(
        requested_model_id="fixture-model",
        resolved_model_id="fixture-model",
        model_request_parameters=(
            ModelRequestParameter("enabled", True),
            ModelRequestParameter("large_integer", 2**80),
            ModelRequestParameter("negative_zero", -0.0),
            ModelRequestParameter("profile", "exact"),
        ),
    )

    activated = runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=declared,
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=30,
        control_timeout_seconds=5.0,
    )
    activate_call = next(
        call
        for call, _ in runner.calls
        if call[1:3] == ("exec", "a" * 64) and json.loads(call[-1])["command"] == "activate"
    )

    assert json.loads(activate_call[-1])["model_runtime"]["model_request_parameters"] == [
        {"name": "enabled", "value": True, "value_type": "boolean"},
        {"name": "large_integer", "value": str(2**80), "value_type": "integer"},
        {"name": "negative_zero", "value": "-0x0.0p+0", "value_type": "float"},
        {"name": "profile", "value": "exact", "value_type": "string"},
    ]
    assert activated.grant.model_runtime == declared


def test_active_attempt_progress_is_observed_as_payload_free_ordered_events() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=5.0,
    )

    snapshot = runtime.observe_attempt_progress(
        grant_id="grant-1",
        after_sequence_number=0,
        control_timeout_seconds=2.0,
    )

    assert tuple(item.kind for item in snapshot.events) == (
        GatewayProgressKind.MODEL_REQUEST_ADMITTED,
        GatewayProgressKind.MODEL_RESPONSE_STARTED,
        GatewayProgressKind.MODEL_RESPONSE_ACTIVITY,
        GatewayProgressKind.MODEL_RESPONSE_COMPLETED,
    )
    assert tuple(item.sequence_number for item in snapshot.events) == (1, 2, 3, 4)
    assert snapshot.latest_sequence_number == 4
    assert snapshot.history_complete is True
    assert snapshot.model_active_request_count == 0
    call = next(
        call
        for call, _ in runner.calls
        if call[1:3] == ("exec", "a" * 64)
        and json.loads(call[-1])["command"] == "observe_progress"
    )
    assert json.loads(call[-1])["after_sequence_number"] == 0


def test_close_uses_an_independent_clock_and_revokes_before_process_stop() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=5.0,
    )
    clock.value = 101.0

    def stop_processes(remaining: float) -> int:
        runner.events.append("stop_processes")
        assert 0 < remaining <= 7.0
        return 2

    def drain_agent_streams(remaining: float) -> bool:
        runner.events.append("drain_agent_streams")
        assert 0 < remaining <= 7.0
        return True

    def observe_processes(remaining: float) -> int:
        runner.events.append("observe_processes")
        assert 0 < remaining <= 7.0
        return 0

    def before_usage_seal(remaining: float) -> bool:
        runner.events.append("before_usage_seal")
        assert 0 < remaining <= 7.0
        return True

    close = runtime.close_attempt(
        grant_id="grant-1",
        close_timeout_seconds=7,
        stop_agent_processes=stop_processes,
        drain_agent_process_streams=drain_agent_streams,
        observe_agent_process_count=observe_processes,
        before_usage_seal=before_usage_seal,
    )

    assert runner.events == [
        "ready",
        "activate",
        "begin_revoke",
        "stop_processes",
        "cancel_inflight",
        "drain_agent_streams",
        "drain_streams",
        "observe_processes",
        "observe_quiescence",
        "before_usage_seal",
        "seal_usage",
    ]
    assert close.close_started_monotonic == 101.0
    assert close.close_deadline_monotonic == 108.0
    assert close.agent_phase.deadline_monotonic == 7300.0
    assert close.grant_evidence.grant_state is AttemptGrantState.REVOKED
    assert close.grant_evidence.model_usage == ModelUsageDelta(12, 3, 2, 1)
    assert close.grant_evidence.late_model_usage_event_count == 1


def test_close_deadline_is_anchored_to_agent_exit_and_gap_poisons_deployment() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=5.0,
    )
    clock.queued_values = [101.0, 10_000.0]

    with pytest.raises(AgentPhaseCloseDeadlineExceeded):
        runtime.close_attempt(
            grant_id="grant-1",
            close_timeout_seconds=7,
            stop_agent_processes=lambda _remaining: 0,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )

    assert runtime.poisoned is True
    assert runtime.state_snapshot.current_grant_state is AttemptGrantState.REVOKING


def test_close_uses_the_authoritative_environment_exit_without_resampling_after_revoke() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=7200,
        control_timeout_seconds=5.0,
    )
    clock.value = 200.0

    with pytest.raises(AgentPhaseCloseDeadlineExceeded) as raised:
        runtime.close_attempt(
            grant_id="grant-1",
            agent_ended_monotonic=101.0,
            close_timeout_seconds=7,
            stop_agent_processes=lambda _remaining: 0,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )

    partial = raised.value.partial_evidence
    assert partial is not None
    assert partial.agent_phase.ended_monotonic == 101.0
    assert partial.close_started_monotonic == 101.0
    assert partial.close_deadline_monotonic == 108.0
    assert partial.grant_state is AttemptGrantState.REVOKING
    assert partial.operations == ()
    assert runtime.state_snapshot.current_grant_state is AttemptGrantState.REVOKING


def test_small_agent_deadline_overrun_consumes_close_budget_but_can_still_seal() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=30,
        control_timeout_seconds=5.0,
    )
    clock.value = 130.1

    closed = runtime.close_attempt(
        grant_id="grant-1",
        close_timeout_seconds=7,
        stop_agent_processes=lambda _remaining: 0,
        drain_agent_process_streams=lambda _remaining: True,
        observe_agent_process_count=lambda _remaining: 0,
        before_usage_seal=lambda _remaining: True,
    )

    assert closed.agent_phase.deadline_reached is True
    assert closed.agent_phase.ended_monotonic == pytest.approx(130.1)
    assert closed.close_started_monotonic == 130.0
    assert closed.close_deadline_monotonic == 137.0


def test_agent_overrun_that_consumes_close_timeout_poisons_and_requires_teardown() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=30,
        control_timeout_seconds=5.0,
    )
    clock.value = 137.0

    with pytest.raises(AgentPhaseCloseDeadlineExceeded):
        runtime.close_attempt(
            grant_id="grant-1",
            close_timeout_seconds=7,
            stop_agent_processes=lambda _remaining: 0,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )

    assert runtime.poisoned is True
    assert runtime.state_snapshot.current_grant_state is AttemptGrantState.REVOKING


@pytest.mark.parametrize(
    ("ended", "expected_error"),
    ((float("nan"), ValueError), (99.0, RuntimeError)),
)
def test_agent_clock_stop_failure_poisons_and_requires_task_teardown(
    ended: float,
    expected_error: type[Exception],
) -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runtime.activate_attempt(
        attempt_id="attempt-1",
        grant_id="grant-1",
        model_runtime=model_runtime(),
        attempt_gateway_policy=attempt_gateway_policy(),
        agent_phase_timeout_seconds=30,
        control_timeout_seconds=5.0,
    )
    clock.value = ended

    with pytest.raises(expected_error):
        runtime.close_attempt(
            grant_id="grant-1",
            close_timeout_seconds=7,
            stop_agent_processes=lambda _remaining: 0,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )

    assert runtime.poisoned is True
    assert runtime.state_snapshot.current_grant_state is AttemptGrantState.REVOKING


@pytest.mark.parametrize(
    "mutation",
    (
        lambda response: response.update(raw_provider_response_body="secret"),
        lambda response: response["binding"].update(grant_id="grant-other"),
        lambda response: response.update(model_grant_state="revoking"),
        lambda response: response.update(raw_authorization_material_persisted=True),
    ),
)
def test_activation_failure_poisons_runtime_and_best_effort_rejects_the_exact_binding(
    mutation,
) -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    complete_oauth_bootstrap(runtime, runner)
    runner.mutate_response = mutation

    with pytest.raises(GatewayAttemptActivationPoisoned):
        runtime.activate_attempt(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=model_runtime(),
            attempt_gateway_policy=attempt_gateway_policy(),
            agent_phase_timeout_seconds=7200,
            control_timeout_seconds=5.0,
        )

    assert runtime.poisoned is True
    assert runtime.state_snapshot.current_grant_id is None
    assert runner.commands == ["ready", "activate", "begin_revoke"]
    with pytest.raises(GatewayAttemptActivationPoisoned, match="teardown"):
        runtime.activate_attempt(
            attempt_id="attempt-2",
            grant_id="grant-2",
            model_runtime=model_runtime(),
            attempt_gateway_policy=attempt_gateway_policy(),
            agent_phase_timeout_seconds=7200,
            control_timeout_seconds=5.0,
        )


def test_agent_clock_start_failure_poisons_active_grant_and_requires_teardown() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock()
    runtime = build_runtime(runner, clock)
    complete_oauth_bootstrap(runtime, runner)
    runner.mutate_response = lambda _response: setattr(clock, "value", float("nan"))

    with pytest.raises(GatewayAttemptActivationPoisoned, match="teardown"):
        runtime.activate_attempt(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=model_runtime(),
            attempt_gateway_policy=attempt_gateway_policy(),
            agent_phase_timeout_seconds=7200,
            control_timeout_seconds=5.0,
        )

    assert runtime.poisoned is True
    assert runtime.state_snapshot.current_grant_id == "grant-1"
    assert runtime.state_snapshot.current_grant_state is AttemptGrantState.REVOKING
    assert runner.commands == ["ready", "activate"]


def test_finalization_has_no_grant_or_network_and_cleanup_uses_exact_identity() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())

    isolation = runtime.enter_finalization(control_timeout_seconds=5.0)
    runtime.close_deployment(operation_timeout_seconds=5.0)

    assert isolation.model_usage == ModelUsageDelta.zero()
    assert runner.commands == ["ready", "enter_finalization"]
    assert ("docker", "rm", "-f", "a" * 64) in tuple(call for call, _ in runner.calls)


def test_cleanup_refuses_a_container_whose_owner_labels_do_not_match() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())

    original_call = runner.__call__

    def wrong_labels(arguments: tuple[str, ...], timeout: float | None):
        if arguments[1] == "inspect":
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(
                    {
                        "agent-memory-lab.resource-role": "declared-gateway",
                        "agent-memory-lab.coding-task-id": "task-other",
                        "agent-memory-lab.gateway-identity-id": "gateway-task-1",
                        "agent-memory-lab.cleanup-identity-id": "cleanup-task-1",
                    }
                ),
                "",
            )
        return original_call(arguments, timeout)

    runtime._command_runner = wrong_labels

    with pytest.raises(GatewayDeploymentCloseError, match="cleanup identity"):
        runtime.close_deployment(operation_timeout_seconds=5.0)


def test_cleanup_refuses_an_exact_resource_from_a_different_production_run() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    original_call = runner.__call__

    def wrong_run(arguments: tuple[str, ...], timeout: float | None):
        if arguments[1:4] == ("inspect", "--format", "{{json .Config.Labels}}"):
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(
                    {
                        "agent-memory-lab.resource-role": "declared-gateway",
                        "agent-memory-lab.coding-task-id": "task-1",
                        "agent-memory-lab.gateway-identity-id": "gateway-task-1",
                        "agent-memory-lab.cleanup-identity-id": "cleanup-task-1",
                        "agent-memory-lab.production-run": "run-other",
                    }
                ),
                "",
            )
        return original_call(arguments, timeout)

    runtime._command_runner = wrong_run

    with pytest.raises(GatewayDeploymentCloseError, match="cleanup identity"):
        runtime.close_deployment(operation_timeout_seconds=5.0)
    assert ("docker", "rm", "-f", "a" * 64) not in tuple(call for call, _ in runner.calls)


def test_cleanup_does_not_misread_a_daemon_failure_as_absence() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    original_call = runner.__call__

    def daemon_failure(arguments: tuple[str, ...], timeout: float | None):
        if (
            arguments[1:4] == ("inspect", "--format", "{{json .Config.Labels}}")
            and arguments[-1] in runner.removed_resources
        ):
            return subprocess.CompletedProcess(arguments, 1, "", "daemon unavailable")
        return original_call(arguments, timeout)

    runtime._command_runner = daemon_failure

    with pytest.raises(GatewayDeploymentCloseError, match="removal evidence"):
        runtime.close_deployment(operation_timeout_seconds=5.0)

    assert runtime.deployment_closed is False


def test_open_failure_gets_an_independent_cleanup_clock_after_setup_deadline_expires() -> None:
    runner = FakeGatewayControlRunner()
    clock = FakeClock(100.0)
    cleanup_timeouts: list[float] = []

    def expire_after_start(arguments: tuple[str, ...], timeout: float | None):
        completed = runner(arguments, timeout)
        if arguments[1] == "start":
            clock.value = 110.0
        elif arguments[1:3] in {("rm", "-f"), ("network", "rm")} or (
            arguments[1] == "inspect" or arguments[1:3] == ("network", "inspect")
        ):
            assert timeout is not None
            cleanup_timeouts.append(timeout)
        return completed

    with pytest.raises(GatewayDeploymentOpenError):
        ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=gateway_bundle(),
            sidecar_program=sidecar_program(),
            oauth_bootstrap_policy=oauth_bootstrap_policy(),
            cleanup_identity_id="cleanup-task-1",
            production_run_id="run-1",
            command_runner=expire_after_start,
            monotonic_clock=clock,
            operation_timeout_seconds=5.0,
            cleanup_timeout_seconds=7.0,
        )

    assert runner.removed_resources == {"a" * 64, "1" * 64, "2" * 64}
    assert cleanup_timeouts
    assert all(timeout == 7.0 for timeout in cleanup_timeouts)


def test_close_isolates_resource_failures_and_best_effort_removes_the_rest() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    original_call = runner.__call__

    def container_inspect_timeout(arguments: tuple[str, ...], timeout: float | None):
        if arguments[1:4] == ("inspect", "--format", "{{json .Config.Labels}}"):
            raise subprocess.TimeoutExpired(arguments, timeout or 0.0)
        return original_call(arguments, timeout)

    runtime._command_runner = container_inspect_timeout

    with pytest.raises(GatewayDeploymentCloseError) as raised:
        runtime.close_deployment(operation_timeout_seconds=5.0)

    assert raised.value.unproven_resources == ("container",)
    assert "1" * 64 in runner.removed_resources
    assert "2" * 64 in runner.removed_resources
    assert "a" * 64 not in runner.removed_resources


def test_control_response_rejects_duplicate_json_keys_and_poisons_activation() -> None:
    runner = FakeGatewayControlRunner()
    runtime = build_runtime(runner, FakeClock())
    complete_oauth_bootstrap(runtime, runner)
    original_call = runner.__call__

    def duplicate_key(arguments: tuple[str, ...], timeout: float | None):
        if arguments[1:3] == ("exec", "a" * 64):
            request = json.loads(arguments[-1])
            if request["command"] == "activate":
                response = runner._response("activate", request)
                encoded = json.dumps(response, separators=(",", ":"), sort_keys=True)
                encoded = encoded.replace(
                    '"command":"activate"',
                    '"command":"activate","command":"activate"',
                    1,
                )
                return subprocess.CompletedProcess(arguments, 0, encoded, "")
        return original_call(arguments, timeout)

    runtime._command_runner = duplicate_key

    with pytest.raises(GatewayAttemptActivationPoisoned):
        runtime.activate_attempt(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=model_runtime(),
            attempt_gateway_policy=attempt_gateway_policy(),
            agent_phase_timeout_seconds=7200,
            control_timeout_seconds=5.0,
        )

    assert runtime.poisoned is True
