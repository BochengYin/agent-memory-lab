"""Compose the frozen production runtime for exact learning-v1 admission.

This module changes only phase-specific model declarations.  Image admissions,
gateway topology, OAuth materialization, policies, and evaluator routes are
reused from the checked frozen production runtime.
"""

from __future__ import annotations

import hashlib
from dataclasses import fields
from datetime import datetime, timedelta

from agent_memory_lab.cli.build_application import (
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorCatalogBinding,
)
from agent_memory_lab.execution.learning_production_adapters import (
    LEARNING_CAPTURE_OPERATION_ADAPTER_ID,
    LEARNING_CAPTURE_OPERATION_ADAPTER_SHA256,
    LEARNING_CAPTURE_WORKSPACE_ADAPTER_ID,
    LEARNING_CAPTURE_WORKSPACE_ADAPTER_SHA256,
    LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_ID,
    LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_SHA256,
    LEARNING_EVALUATOR_OPERATION_ADAPTER_ID,
    LEARNING_EVALUATOR_OPERATION_ADAPTER_SHA256,
    LEARNING_SESSION_CLOSE_ADAPTER_ID,
    LEARNING_SESSION_CLOSE_ADAPTER_SHA256,
)
from agent_memory_lab.implementations.agents.claude_code.learning_declared_gateway import (
    CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
    CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.model_gateway.attempt_grant import ModelRuntimeDeclaration
from agent_memory_lab.model_gateway.attempt_grant import (
    GatewayModelRuntimeObservationEvidence,
)
from agent_memory_lab.model_gateway.profile import (
    LearningGatewayPhaseProfiles,
    ProductionGatewayProfile,
    production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
)
from agent_memory_lab.models.learning_production import (
    LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
    MAX_LEARNING_RUNTIME_EVIDENCE_VALIDITY,
    LearningFreshRuntimeEvidence,
    LearningCaptureWorkspaceLeaseEvidence,
    LearningProductionAgentAdapterBinding,
    LearningProductionExecutionAdapterBinding,
    LearningProductionEvaluatorAdapterBinding,
    decode_learning_fresh_runtime_evidence,
)
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
)
from agent_memory_lab.models.learning_protocol import (
    LearningPhaseEffort,
    LearningPhasePolicy,
)


def _replace_model_runtime(
    profile: ProductionGatewayProfile,
    model_runtime: ModelRuntimeDeclaration,
) -> ProductionGatewayProfile:
    values = {
        field.name: getattr(profile, field.name)
        for field in fields(ProductionGatewayProfile)
        if field.name != "profile_content_sha256"
    }
    values["model_runtime"] = model_runtime
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)  # type: ignore[arg-type]


def build_learning_gateway_phase_profiles(
    profile: ProductionGatewayProfile,
) -> LearningGatewayPhaseProfiles:
    """Derive diagnostic/low profiles, including exact opt-ins, on frozen topology."""

    if type(profile) is not ProductionGatewayProfile:
        raise TypeError("profile must be a ProductionGatewayProfile")
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import medium_sequence_profile
    if medium_sequence_profile(profile):
        return LearningGatewayPhaseProfiles(diagnostic=profile,capture=profile)
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import low_none_profile
    if low_none_profile(profile):
        # API requires both slots; CAPTURE execution remains explicitly forbidden
        # by the new client runtime and its native-process policy.
        return LearningGatewayPhaseProfiles(diagnostic=profile, capture=profile)
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import terra_medium_profile
    terra_medium_profile(profile)  # Validate finite identity before provider early returns.
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import context01441_profile, high_context01441_profile, xhigh_context01441_profile
    context01441_profile(profile)
    raw_context_high = high_context01441_profile(profile)
    raw_context_xhigh = xhigh_context01441_profile(profile)
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_max_profile, sol61_xhigh_profile, astra_max_profile
    sol61_max = sol61_max_profile(profile)
    sol61_xhigh = sol61_xhigh_profile(profile)
    astra_max = astra_max_profile(profile)
    if profile.coding_agent_id == "claude-code":
        # Frozen Claude Code 2.1.185 maps both admitted effort flags to this
        # exact observed provider parameter set.  The phase distinction is
        # bound by the invocation-profile commitment and injected CLI flag.
        return LearningGatewayPhaseProfiles(
            diagnostic=profile,
            capture=profile,
        )
    if profile.coding_agent_id != "codex":
        raise ValueError("learning-v1 supports only Claude Code and Codex")

    def codex_runtime(effort: str) -> ModelRuntimeDeclaration:
        parameters = tuple(
            ModelRequestParameter(item.name, effort) if item.name == "reasoning_effort" else item
            for item in profile.model_runtime.model_request_parameters
        )
        if not any(item.name == "reasoning_effort" for item in parameters):
            raise ValueError("Codex frozen profile lacks reasoning_effort")
        return ModelRuntimeDeclaration(
            requested_model_id=profile.model_runtime.requested_model_id,
            resolved_model_id=profile.model_runtime.resolved_model_id,
            model_request_parameters=parameters,
        )

    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
        sol61_medium_profile, sol61_high_profile, ASTRA_HIGH_MARKER, astra_xhigh_profile, astra_max_profile,
    )
    sol61_medium_profile(profile)
    sol61_high = sol61_high_profile(profile)
    high_override = (profile.profile_contract_id == "pandas-offline-minimum-v1"
        and profile.model_runtime.requested_model_id == "gpt-6-astra"
        and ASTRA_HIGH_MARKER in profile.sidecar_program.server_source)
    return LearningGatewayPhaseProfiles(
        diagnostic=_replace_model_runtime(profile, codex_runtime(
            "xhigh" if raw_context_xhigh else "max" if sol61_max else "xhigh" if sol61_xhigh else "max" if astra_max else "xhigh" if astra_xhigh_profile(profile)
            else "high" if high_override or sol61_high or raw_context_high else "medium")),
        capture=_replace_model_runtime(profile, codex_runtime("low")),
    )


def build_learning_gateway_profile_set(
    construction_spec: ExecutionEnvironmentConstructionSpec,
) -> tuple[LearningGatewayPhaseProfiles, ...]:
    if type(construction_spec) is not ExecutionEnvironmentConstructionSpec:
        raise TypeError("construction_spec must be an exact construction spec")
    profiles = tuple(
        build_learning_gateway_phase_profiles(profile)
        for profile in construction_spec.gateway_profiles
    )
    if tuple(profile.diagnostic.coding_agent_id for profile in profiles) != (
        "claude-code",
        "codex",
    ):
        raise ValueError("learning gateway profiles require canonical Claude/Codex order")
    return profiles


def build_learning_runtime_bindings(
    *,
    fresh_runtime_evidence_bytes: tuple[bytes, ...],
    construction_spec: ExecutionEnvironmentConstructionSpec,
) -> tuple[LearningRuntimeBinding, ...]:
    """Bind canonical evidence order to the frozen image and gateway profiles."""

    if type(fresh_runtime_evidence_bytes) is not tuple:
        raise TypeError("fresh_runtime_evidence_bytes must be a tuple")
    evidence = tuple(
        decode_learning_fresh_runtime_evidence(encoded) for encoded in fresh_runtime_evidence_bytes
    )
    encoded_by_key = {
        (item.coding_agent_id, item.phase): encoded
        for item, encoded in zip(evidence, fresh_runtime_evidence_bytes, strict=True)
    }
    expected_keys = tuple(
        (agent, phase) for agent in ("claude-code", "codex") for phase in LearningWorkPhase
    )
    if tuple((item.coding_agent_id, item.phase) for item in evidence) != expected_keys:
        raise ValueError("fresh runtime evidence must use canonical agent/phase order")
    image_by_agent = {
        binding.coding_agent_id: binding.image.image_content_id.removeprefix("sha256:")
        for binding in construction_spec.agent_images
    }
    profile_by_agent = {
        profile.diagnostic.coding_agent_id: profile
        for profile in build_learning_gateway_profile_set(construction_spec)
    }
    invocation_by_agent = {
        "claude-code": CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
        "codex": CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    }
    bindings: list[LearningRuntimeBinding] = []
    for agent in ("claude-code", "codex"):
        agent_evidence = tuple(item for item in evidence if item.coding_agent_id == agent)
        gateway_profiles = profile_by_agent[agent]
        for item in agent_evidence:
            gateway = gateway_profiles.for_phase(item.phase)
            if (
                item.agent_image_sha256 != image_by_agent[agent]
                or item.model_runtime != gateway.model_runtime
                or item.invocation_profile_sha256 != invocation_by_agent[agent]
                or item.gateway_sidecar_source_sha256
                != PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
            ):
                raise ValueError("fresh runtime evidence differs from frozen learning runtime")
        bindings.append(
            LearningRuntimeBinding(
                coding_agent_id=agent,
                provider_id=agent_evidence[0].provider_id,
                profiles=tuple(
                    LearningPhaseRuntimeProfile(
                        phase=item.phase,
                        requested_model_id=item.requested_model_id,
                        resolved_model_id=item.resolved_model_id,
                        reasoning_effort=item.reasoning_effort,
                        absolute_timeout_seconds=item.absolute_timeout_seconds,
                        no_progress_timeout_seconds=item.no_progress_timeout_seconds,
                        invocation_profile_sha256=item.invocation_profile_sha256,
                        live_evidence_sha256=hashlib.sha256(
                            encoded_by_key[(agent, item.phase)]
                        ).hexdigest(),
                    )
                    for item in agent_evidence
                ),
            )
        )
    return tuple(bindings)


def canonical_learning_agent_adapter_bindings() -> (
    tuple[LearningProductionAgentAdapterBinding, ...]
):
    return tuple(
        LearningProductionAgentAdapterBinding(
            coding_agent_id=agent,
            diagnostic_handle_adapter_id=LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_ID,
            diagnostic_handle_adapter_sha256=(LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_SHA256),
            capture_operation_adapter_id=LEARNING_CAPTURE_OPERATION_ADAPTER_ID,
            capture_operation_adapter_sha256=(LEARNING_CAPTURE_OPERATION_ADAPTER_SHA256),
            capture_workspace_adapter_id=LEARNING_CAPTURE_WORKSPACE_ADAPTER_ID,
            capture_workspace_adapter_sha256=(LEARNING_CAPTURE_WORKSPACE_ADAPTER_SHA256),
            session_close_adapter_id=LEARNING_SESSION_CLOSE_ADAPTER_ID,
            session_close_adapter_sha256=LEARNING_SESSION_CLOSE_ADAPTER_SHA256,
        )
        for agent in ("claude-code", "codex")
    )


def canonical_learning_evaluator_adapter_binding(
    construction_spec: ExecutionEnvironmentConstructionSpec,
) -> LearningProductionEvaluatorAdapterBinding:
    evaluator = construction_spec.evaluator
    if type(evaluator) is not ExecutionEvaluatorCatalogBinding:
        raise ValueError("learning-v1 requires the exact long-v1 evaluator catalog")
    images = tuple(
        sorted(
            {
                route.image.image_content_id.removeprefix("sha256:")
                for route in evaluator.catalog.routes
            }
        )
    )
    return LearningProductionEvaluatorAdapterBinding(
        evaluator_adapter_id=LEARNING_EVALUATOR_OPERATION_ADAPTER_ID,
        evaluator_adapter_sha256=LEARNING_EVALUATOR_OPERATION_ADAPTER_SHA256,
        evaluator_catalog_sha256=evaluator.catalog.content_sha256,
        evaluator_image_sha256s=images,
    )


def canonical_learning_execution_adapter_binding() -> LearningProductionExecutionAdapterBinding:
    """Bind the concrete source, frozen environment, dispatcher, and writer."""

    from agent_memory_lab.experiment_orchestrator.learning_production_dispatcher import (
        canonical_learning_execution_adapter_binding as build_binding,
    )

    return build_binding()


def build_fresh_learning_runtime_evidence(
    *,
    evidence_id: str,
    coding_agent_id: str,
    provider_id: str,
    phase: LearningWorkPhase,
    phase_policy: LearningPhasePolicy,
    gateway_profile: ProductionGatewayProfile,
    invocation_profile_sha256: str,
    agent_image_sha256: str,
    phase_evidence: AgentPhaseEvidence,
    provider_session_continuity_proven: bool,
    capture_workspace_evidence: LearningCaptureWorkspaceLeaseEvidence | None,
    cancellation_lifecycle_proven: bool,
    collected_at_utc: datetime,
    validity: timedelta = MAX_LEARNING_RUNTIME_EVIDENCE_VALIDITY,
) -> LearningFreshRuntimeEvidence:
    """Project one live phase into provider-payload-free admission evidence."""

    if type(phase) is not LearningWorkPhase:
        raise TypeError("phase must be a LearningWorkPhase")
    if type(phase_policy) is not LearningPhasePolicy:
        raise TypeError("phase_policy must be a LearningPhasePolicy")
    if type(gateway_profile) is not ProductionGatewayProfile:
        raise TypeError("gateway_profile must be a ProductionGatewayProfile")
    if type(phase_evidence) is not AgentPhaseEvidence:
        raise TypeError("phase_evidence must be AgentPhaseEvidence")
    if provider_session_continuity_proven is not True:
        raise ValueError("live phase did not prove provider-session continuity")
    if cancellation_lifecycle_proven is not True:
        raise ValueError("live phase did not prove deadline cancellation")
    gateway = phase_evidence.authoritative_gateway_close
    if gateway is None:
        raise ValueError("live phase lacks authoritative gateway close evidence")
    observation = GatewayModelRuntimeObservationEvidence.from_canonical_bytes(
        gateway.model_runtime_observation_canonical_json.encode("utf-8")
    )
    if (
        gateway_profile.coding_agent_id != coding_agent_id
        or observation.model_runtime != gateway_profile.model_runtime
        or gateway.model_request_count <= 0
        or not observation.requested_model_observed_at_gateway
        or not observation.resolved_model_observed_at_gateway
        or not observation.inference_parameter_capture_complete
        or observation.raw_request_bodies_persisted
        or phase_evidence.exit_reason is not AgentPhaseExitReason.NORMAL
        or phase_evidence.grant_state is not AttemptGrantState.REVOKED
        or phase_evidence.grant_state_transitions
        != (
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        )
        or not phase_evidence.evidence_segment_sealed
        or not phase_evidence.transcript_segment_sealed
        or not phase_evidence.usage_segment_sealed
        or not phase_evidence.streams_drained
        or not phase_evidence.environment_quiescent
        or phase_evidence.active_request_count_at_seal != 0
        or phase_evidence.gateway_active_request_count_at_seal != 0
        or gateway.raw_provider_output_persisted
    ):
        raise ValueError("live phase close or model-runtime evidence is unproven")

    expected_effort = (
        LearningPhaseEffort.MEDIUM
        if phase is LearningWorkPhase.DIAGNOSTIC
        else LearningPhaseEffort.LOW
    )
    if phase_policy.effort is not expected_effort:
        raise ValueError("phase effort differs from learning-v1")
    process_arguments = tuple(entry.arguments for entry in phase_evidence.process_transcript)
    if coding_agent_id == "claude-code":
        effort_observed = any(
            "--effort" in arguments
            and arguments[arguments.index("--effort") + 1] == expected_effort.value
            for arguments in process_arguments
            if "--effort" in arguments and arguments.index("--effort") + 1 < len(arguments)
        )
        adapter_sha256 = (
            LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_SHA256
            if phase is LearningWorkPhase.DIAGNOSTIC
            else LEARNING_CAPTURE_OPERATION_ADAPTER_SHA256
        )
    elif coding_agent_id == "codex":
        effort_argument = f'model_reasoning_effort="{expected_effort.value}"'
        effort_observed = any(effort_argument in arguments for arguments in process_arguments)
        adapter_sha256 = (
            LEARNING_DIAGNOSTIC_HANDLE_ADAPTER_SHA256
            if phase is LearningWorkPhase.DIAGNOSTIC
            else LEARNING_CAPTURE_OPERATION_ADAPTER_SHA256
        )
    else:
        raise ValueError("unsupported learning CodingAgent")
    if not effort_observed:
        raise ValueError("phase-specific invocation effort was not observed")
    if phase is LearningWorkPhase.CAPTURE:
        if type(capture_workspace_evidence) is not LearningCaptureWorkspaceLeaseEvidence:
            raise ValueError("capture lacks workspace-isolation evidence")
    elif capture_workspace_evidence is not None:
        raise ValueError("diagnostic evidence cannot include a capture workspace lease")

    return LearningFreshRuntimeEvidence(
        schema_version=LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
        evidence_id=evidence_id,
        coding_agent_id=coding_agent_id,
        provider_id=provider_id,
        phase=phase,
        requested_model_id=gateway_profile.model_runtime.requested_model_id,
        resolved_model_id=gateway_profile.model_runtime.resolved_model_id,
        model_request_parameters=(gateway_profile.model_runtime.model_request_parameters),
        reasoning_effort=expected_effort,
        absolute_timeout_seconds=phase_policy.absolute_timeout_seconds,
        no_progress_timeout_seconds=phase_policy.no_progress_timeout_seconds,
        invocation_profile_sha256=invocation_profile_sha256,
        agent_image_sha256=agent_image_sha256,
        adapter_profile_sha256=adapter_sha256,
        gateway_sidecar_source_sha256=PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
        provider_session_freshness_proven=True,
        cancellable_operation_proven=True,
        credential_payload_persisted=False,
        provider_payload_persisted=False,
        collected_at_utc=collected_at_utc,
        expires_at_utc=collected_at_utc + validity,
        passed=True,
    )
