"""Credential-free immutable execution-environment declarations for formal tests."""

from dataclasses import dataclass
from typing import ClassVar

from agent_memory_lab.cli.build_application import ExecutionEnvironmentConstructionSpec
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator.execute_run import FormalRunEnvironmentRequest
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironment
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
)
from tests.support.credential_free_trace import CredentialFreeTraceEnvironment


def runtime_contract_pin(contract_id: str, character: str) -> RuntimeContractPin:
    return RuntimeContractPin(
        contract_id=contract_id,
        content_sha256=character * 64,
    )


def formal_environment_runtime_declaration(
    *,
    configuration_character: str = "3",
    agent_network_mode: ExecutionNetworkMode = (
        ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY
    ),
) -> ExecutionEnvironmentRuntimeDeclaration:
    return ExecutionEnvironmentRuntimeDeclaration(
        implementation_id="docker-declared-gateways",
        implementation_version="0.1.0",
        configuration_sha256=configuration_character * 64,
        agent_network_mode=agent_network_mode,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=(runtime_contract_pin("openai-model-gateway-v1", "4"),),
        oauth_gateway_contracts=(runtime_contract_pin("openai-oauth-gateway-v1", "5"),),
        gateway_profile_contracts=(
            runtime_contract_pin("openai-declared-gateway-profile-v1", "b"),
        ),
        attempt_gateway_policy_contracts=(
            runtime_contract_pin("openai-subscription-attempt-policy-v1", "c"),
        ),
        oauth_bootstrap_gateway_policy_contracts=(
            runtime_contract_pin("openai-oauth-bootstrap-policy-v1", "d"),
        ),
        credential_materialization_profiles=(runtime_contract_pin("official-oauth-tmpfs-v1", "6"),),
        mount_profile=runtime_contract_pin("formal-mounts-v1", "7"),
        hook_relay_profile=RuntimeContractPin(
            contract_id=HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            content_sha256=HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        ),
        tool_mediator_profile=RuntimeContractPin(
            contract_id=HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
            content_sha256=HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
        ),
        cleanup_profile=runtime_contract_pin("bounded-cleanup-v1", "a"),
    )


@dataclass(frozen=True)
class CredentialFreeFormalEnvironmentRuntime:
    """Immutable adapter used by formal composition tests."""

    implementation_id: ClassVar[str] = "docker-declared-gateways"
    implementation_version: ClassVar[str] = "0.1.0"
    construction_spec: ExecutionEnvironmentConstructionSpec

    @property
    def declaration(self) -> ExecutionEnvironmentRuntimeDeclaration:
        return self.construction_spec.declaration

    def preflight_before_artifact_creation(self) -> None:
        """Credential-free test runtimes have no host source to preflight."""

    def create(self, request: FormalRunEnvironmentRequest) -> ExecutionEnvironment:
        agent_image = next(
            binding.image
            for binding in self.construction_spec.agent_images
            if binding.coding_agent_id == request.scheduled_run.coding_agent_id
        )
        if request.agent_image != agent_image:
            raise ValueError("request agent image differs from construction spec")
        if request.evaluator_image != self.construction_spec.evaluator.image:
            raise ValueError("request evaluator image differs from construction spec")
        return CredentialFreeTraceEnvironment()
