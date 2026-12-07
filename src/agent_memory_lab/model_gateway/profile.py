"""Exact immutable construction profile for a production declared gateway."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    CredentialBootstrapMethod,
)
from agent_memory_lab.execution.container_image_admission import (
    TrustedContainerImageAdmission,
)
from agent_memory_lab.model_gateway.attempt_grant import ModelRuntimeDeclaration
from agent_memory_lab.model_gateway.bootstrap import OAuthBootstrapGatewayPolicy
from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.experiment import RuntimeContractPin
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class ProductionGatewayProfile:
    """All secret-free values admitted for one provider's shared gateway."""

    coding_agent_id: str
    provider: AgentProvider
    gateway_image: TrustedContainerImageAdmission
    sidecar_program: GatewaySidecarProgram
    model_runtime: ModelRuntimeDeclaration
    attempt_gateway_policy: AttemptGatewayPolicy
    oauth_bootstrap_gateway_policy: OAuthBootstrapGatewayPolicy
    model_gateway_contract: RuntimeContractPin
    oauth_gateway_contract: RuntimeContractPin
    credential_materialization_profile: RuntimeContractPin
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    profile_contract_id: str
    profile_content_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_agent_id", self.coding_agent_id)
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if type(self.gateway_image) is not TrustedContainerImageAdmission:
            raise ValueError("gateway_image must be a TrustedContainerImageAdmission")
        if type(self.sidecar_program) is not GatewaySidecarProgram:
            raise ValueError("sidecar_program must be a GatewaySidecarProgram")
        if type(self.model_runtime) is not ModelRuntimeDeclaration:
            raise ValueError("model_runtime must be a ModelRuntimeDeclaration")
        if type(self.attempt_gateway_policy) is not AttemptGatewayPolicy:
            raise ValueError("attempt_gateway_policy must be an AttemptGatewayPolicy")
        if type(self.oauth_bootstrap_gateway_policy) is not OAuthBootstrapGatewayPolicy:
            raise ValueError(
                "oauth_bootstrap_gateway_policy must be an OAuthBootstrapGatewayPolicy"
            )
        for name in (
            "model_gateway_contract",
            "oauth_gateway_contract",
            "credential_materialization_profile",
        ):
            if type(getattr(self, name)) is not RuntimeContractPin:
                raise ValueError(f"{name} must be a RuntimeContractPin")
        if (
            type(self.requested_scopes) is not tuple
            or not self.requested_scopes
            or any(type(value) is not str or not value for value in self.requested_scopes)
            or self.requested_scopes != tuple(sorted(set(self.requested_scopes)))
        ):
            raise ValueError("requested_scopes must use canonical unique order")
        if type(self.bootstrap_method) is not CredentialBootstrapMethod:
            raise ValueError("bootstrap_method must be a CredentialBootstrapMethod")
        validate_stable_identifier("profile_contract_id", self.profile_contract_id)
        if self.profile_content_sha256 != self.expected_content_sha256():
            raise ValueError("gateway profile content hash differs from exact profile values")

    def expected_content_sha256(self) -> str:
        identity = CodingTaskGatewayIdentity(
            identity_id="profile-gateway",
            coding_task_id="profile-task",
            provider=self.provider,
        )
        bundle = build_declared_gateway_bundle(
            identity=identity,
            image_ref=self.gateway_image.image_reference,
            agent_network_name="profile-agent-network",
            egress_network_name="profile-egress-network",
            deployment_container_name="profile-gateway-container",
            model_network_alias="model",
            oauth_network_alias="oauth",
        )
        if (
            self.attempt_gateway_policy.model.allowed_routes != bundle.model.allowed_routes
            or self.attempt_gateway_policy.oauth.allowed_routes != bundle.oauth.allowed_routes
            or self.oauth_bootstrap_gateway_policy.allowed_oauth_routes
            != bundle.oauth.allowed_routes
        ):
            raise ValueError(
                "Attempt gateway policy routes differ from the declared gateway topology"
            )
        payload = {
            "coding_agent_id": self.coding_agent_id,
            "provider": self.provider.value,
            "gateway_image_reference": self.gateway_image.image_reference,
            "gateway_image_content_id": self.gateway_image.image_content_id,
            "node_executable": str(self.sidecar_program.node_executable),
            "sidecar_source_sha256": self.sidecar_program.server_source_sha256,
            "model_runtime": {
                "requested_model_id": self.model_runtime.requested_model_id,
                "resolved_model_id": self.model_runtime.resolved_model_id,
                "parameters": [
                    (value.name, value.value)
                    for value in self.model_runtime.model_request_parameters
                ],
            },
            "attempt_gateway_policy_sha256": (self.attempt_gateway_policy.canonical_sha256),
            "oauth_bootstrap_gateway_policy_sha256": (
                self.oauth_bootstrap_gateway_policy.canonical_sha256
            ),
            "model_routes": [
                (value.method.value, value.target) for value in bundle.model.allowed_routes
            ],
            "model_upstreams": bundle.model.upstream_authorities,
            "oauth_routes": [
                (value.method.value, value.target) for value in bundle.oauth.allowed_routes
            ],
            "oauth_upstreams": bundle.oauth.upstream_authorities,
            "model_gateway_contract": (
                self.model_gateway_contract.contract_id,
                self.model_gateway_contract.content_sha256,
            ),
            "oauth_gateway_contract": (
                self.oauth_gateway_contract.contract_id,
                self.oauth_gateway_contract.content_sha256,
            ),
            "credential_materialization_profile": (
                self.credential_materialization_profile.contract_id,
                self.credential_materialization_profile.content_sha256,
            ),
            "requested_scopes": self.requested_scopes,
            "bootstrap_method": self.bootstrap_method.value,
            "profile_contract_id": self.profile_contract_id,
        }
        return hashlib.sha256(
            json.dumps(
                payload,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()


def production_gateway_profile_content_sha256(**values: object) -> str:
    """Compute a profile digest while still requiring one exact typed profile."""

    provisional = object.__new__(ProductionGatewayProfile)
    for name, value in values.items():
        object.__setattr__(provisional, name, value)
    return provisional.expected_content_sha256()


@dataclass(frozen=True)
class LearningGatewayPhaseProfiles:
    """One static gateway topology with exact diagnostic/capture model profiles."""

    diagnostic: ProductionGatewayProfile
    capture: ProductionGatewayProfile

    def __post_init__(self) -> None:
        if (
            type(self.diagnostic) is not ProductionGatewayProfile
            or type(self.capture) is not ProductionGatewayProfile
        ):
            raise ValueError("learning phase profiles must be production gateway profiles")
        from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import terra_medium_profile
        terra_medium_profile(self.diagnostic)
        terra_medium_profile(self.capture)  # Static LOW compatibility is not execution admission.
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import context01441_profile, high_context01441_profile, xhigh_context01441_profile
        context01441_profile(self.diagnostic)
        raw_context_high = high_context01441_profile(self.diagnostic)
        raw_context_xhigh = xhigh_context01441_profile(self.diagnostic)
        context01441_profile(self.capture)
        static_fields = (
            "coding_agent_id",
            "provider",
            "gateway_image",
            "sidecar_program",
            "attempt_gateway_policy",
            "oauth_bootstrap_gateway_policy",
            "model_gateway_contract",
            "oauth_gateway_contract",
            "credential_materialization_profile",
            "requested_scopes",
            "bootstrap_method",
            "profile_contract_id",
        )
        if any(
            getattr(self.diagnostic, name) != getattr(self.capture, name)
            for name in static_fields
        ):
            raise ValueError("learning phase profiles must share one static gateway topology")
        if (
            self.diagnostic.model_runtime.requested_model_id
            != self.capture.model_runtime.requested_model_id
            or self.diagnostic.model_runtime.resolved_model_id
            != self.capture.model_runtime.resolved_model_id
        ):
            raise ValueError("learning phases must resolve the same model identity")
        from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_max_profile, sol61_xhigh_profile, astra_max_profile
        sol61_max = sol61_max_profile(self.diagnostic)
        sol61_max_profile(self.capture)
        sol61_xhigh = sol61_xhigh_profile(self.diagnostic)
        sol61_xhigh_profile(self.capture)
        astra_max = astra_max_profile(self.diagnostic)
        astra_max_profile(self.capture)
        if self.diagnostic.provider is AgentProvider.CODEX:
            from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import (BASE_MARKER as SEQUENCE_BASE,CLIENT_MARKER as SEQUENCE_CLIENT,medium_sequence_profile)
            if any(marker in value.sidecar_program.server_source for value in (self.diagnostic,self.capture) for marker in (SEQUENCE_BASE,SEQUENCE_CLIENT)):
                if not (medium_sequence_profile(self.diagnostic) and medium_sequence_profile(self.capture)
                        and self.diagnostic.model_runtime.model_request_parameters==self.capture.model_runtime.model_request_parameters):
                    raise ValueError("Codex MED sequence requires its exact marked MED4/MED4 pair")
                return
            from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import (
                BASE_MARKER, CLIENT_MARKER, low_none_profile,
            )
            low_marked = any(
                marker in profile.sidecar_program.server_source
                for profile in (self.diagnostic, self.capture)
                for marker in (BASE_MARKER, CLIENT_MARKER)
            )
            if low_marked:
                # This exact client declares diagnostic LOW4. Both structural
                # slots share that same validated profile; the client and native
                # process guards still reject actual CAPTURE execution.
                if not (low_none_profile(self.diagnostic) and low_none_profile(self.capture)
                        and self.diagnostic.model_runtime.model_request_parameters
                        == self.capture.model_runtime.model_request_parameters):
                    raise ValueError("Codex LOW diagnostic pair requires its exact marked profiles")
                return
            diagnostic = {
                item.name: item.value
                for item in self.diagnostic.model_runtime.model_request_parameters
            }
            capture = {
                item.name: item.value
                for item in self.capture.model_runtime.model_request_parameters
            }
            # Exact Pandas opt-ins admit high/xhigh/max; frozen learning-v1 stays medium.
            from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
                sol61_medium_profile, sol61_high_profile, ASTRA_HIGH_MARKER, astra_xhigh_profile, astra_max_profile,
            )
            sol61_medium_profile(self.diagnostic)
            sol61_medium_profile(self.capture)
            sol61_high = sol61_high_profile(self.diagnostic)
            sol61_high_profile(self.capture)
            high_override = (
                self.diagnostic.profile_contract_id == "pandas-offline-minimum-v1"
                and self.diagnostic.model_runtime.requested_model_id == "gpt-6-astra"
                and self.diagnostic.model_runtime.resolved_model_id == "gpt-6-astra"
                and ASTRA_HIGH_MARKER in self.diagnostic.sidecar_program.server_source
            )
            if (
                diagnostic.get("reasoning_effort") != (
                    "xhigh" if raw_context_xhigh else "max" if sol61_max else "xhigh" if sol61_xhigh
                    else "max" if astra_max
                    else "xhigh" if astra_xhigh_profile(self.diagnostic)
                    else "high" if high_override or sol61_high or raw_context_high else "medium")
                or capture.get("reasoning_effort") != "low"
                or {key: value for key, value in diagnostic.items() if key != "reasoning_effort"}
                != {key: value for key, value in capture.items() if key != "reasoning_effort"}
            ):
                raise ValueError("Codex learning phase profiles must bind admitted diagnostic and low capture effort")
        else:
            diagnostic_parameters = self.diagnostic.model_runtime.model_request_parameters
            capture_parameters = self.capture.model_runtime.model_request_parameters
            if not diagnostic_parameters or diagnostic_parameters != capture_parameters:
                raise ValueError(
                    "Claude learning phases must bind the same observed model parameters"
                )

    def for_phase(self, phase: LearningWorkPhase) -> ProductionGatewayProfile:
        if type(phase) is not LearningWorkPhase:
            raise ValueError("phase must be a LearningWorkPhase")
        return self.diagnostic if phase is LearningWorkPhase.DIAGNOSTIC else self.capture
