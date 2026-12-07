"""Finite, explicit model/effort profiles for independently sealed RSI probes.

These factories derive diagnostic profiles from the frozen runtime. They do not
change production defaults or claim that expected parameters were observed.
Claude's plan tier is an adapter opt-in; its provider effort is a separate value.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_learning_gateway_phase_profiles,
)
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    astra_medium_runtime_profile,
    claude_explicit_effort_runtime_profile,
    pandas_runtime_profile,
    rsi_pinned_medium_runtime_profile, sol61_medium_runtime_profile, sol61_high_runtime_profile,
    sol61_xhigh_runtime_profile, sol61_max_runtime_profile, terra_medium_runtime_profile,
)
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase


@dataclass(frozen=True)
class RsiProfileSpec:
    profile_id: str
    agent_id: str
    model_id: str
    provider_effort: str
    plan_diagnostic_effort: str
    inline_capture_supported: bool


_SPECS = (
    RsiProfileSpec("codex-pinned-low", "codex", "gpt-5.6-sol", "low", "low", True),
    RsiProfileSpec("codex-pinned-medium", "codex", "gpt-5.6-sol", "medium", "medium", True),
    RsiProfileSpec("codex-pinned-medium-context01441", "codex", "gpt-5.6-sol", "medium", "medium", False),
    RsiProfileSpec("codex-pinned-high-context01441", "codex", "gpt-5.6-sol", "high", "high", False),
    RsiProfileSpec("codex-pinned-xhigh-context01441", "codex", "gpt-5.6-sol", "xhigh", "high", False),
    RsiProfileSpec("codex-astra-low", "codex", "gpt-6-astra", "low", "low", True),
    RsiProfileSpec("codex-astra-medium", "codex", "gpt-6-astra", "medium", "medium", True),
    RsiProfileSpec("codex-astra-high", "codex", "gpt-6-astra", "high", "high", True),
    RsiProfileSpec("codex-astra-xhigh", "codex", "gpt-6-astra", "xhigh", "high", True),
    RsiProfileSpec("codex-astra-max", "codex", "gpt-6-astra", "max", "high", True),
    RsiProfileSpec("codex-sol61-medium", "codex", "gpt-6.1-sol", "medium", "medium", True),
    RsiProfileSpec("codex-sol61-high", "codex", "gpt-6.1-sol", "high", "high", True),
    RsiProfileSpec("codex-sol61-xhigh", "codex", "gpt-6.1-sol", "xhigh", "high", True),
    RsiProfileSpec("codex-sol61-medium-memory-v2", "codex", "gpt-6.1-sol", "medium", "medium", True),
    RsiProfileSpec("codex-sol61-medium-multirepo-sequence-v1", "codex", "gpt-6.1-sol", "medium", "medium", True),
    RsiProfileSpec("codex-sol61-low-cli01591", "codex", "gpt-6.1-sol", "low", "low", False),
    RsiProfileSpec("codex-sol61-medium-cli01591", "codex", "gpt-6.1-sol", "medium", "medium", False),
    RsiProfileSpec("codex-sol61-high-cli01591", "codex", "gpt-6.1-sol", "high", "high", False),
    RsiProfileSpec("codex-sol61-xhigh-cli01591", "codex", "gpt-6.1-sol", "xhigh", "high", False),
    RsiProfileSpec("codex-sol61-max-cli01591", "codex", "gpt-6.1-sol", "max", "high", False),
    RsiProfileSpec("codex-astra-max-cli01591", "codex", "gpt-6-astra", "max", "high", False),
    RsiProfileSpec("codex-terra-medium-cli01591", "codex", "gpt-6.1-terra", "medium", "medium", False),
    *(RsiProfileSpec(f"claude-sonnet5-{effort}", "claude-code", "claude-sonnet-5",
                     effort, "high", False)
      for effort in ("low", "medium", "high", "max")),
    RsiProfileSpec("claude-sonnet5-low-lessons-v1", "claude-code", "claude-sonnet-5", "low", "high", False),
    RsiProfileSpec("claude-sonnet5-low-sequence-v1", "claude-code", "claude-sonnet-5", "low", "high", True),
    RsiProfileSpec("claude-sonnet5-medium-multirepo-sequence-v1", "claude-code", "claude-sonnet-5", "medium", "high", True),
)


def available_profile_ids() -> tuple[str, ...]:
    return tuple(spec.profile_id for spec in _SPECS)


def get_profile_spec(profile_id: str) -> RsiProfileSpec:
    for spec in _SPECS:
        if profile_id == spec.profile_id:
            return spec
    raise ValueError("unsupported RSI model/effort profile")


def _runtime_metadata(profile: ProductionGatewayProfile) -> dict:
    return {
        "requested_model_id": profile.model_runtime.requested_model_id,
        "resolved_model_id": profile.model_runtime.resolved_model_id,
        "parameters": {item.name: item.value
                       for item in profile.model_runtime.model_request_parameters},
    }


@dataclass(frozen=True)
class ResolvedRsiProfile:
    spec: RsiProfileSpec
    gateway_profile: ProductionGatewayProfile
    role: str
    inline_capture: bool

    @property
    def plan_diagnostic_effort(self) -> str:
        return self.spec.plan_diagnostic_effort

    @property
    def agent_id(self) -> str:
        return self.spec.agent_id

    def diagnostic_profile(self) -> ProductionGatewayProfile:
        phases = build_learning_gateway_phase_profiles(self.gateway_profile)
        if self.spec.profile_id == "codex-sol61-low-cli01591":
            return phases.diagnostic  # New diagnostic identity; never inherit capture qualification.
        # The probe lease selects the low profile for a Codex low diagnostic.
        if self.agent_id == "codex" and self.plan_diagnostic_effort == "low":
            return phases.capture
        return phases.diagnostic

    def metadata(self) -> dict:
        profile = self.gateway_profile
        model_policy = profile.attempt_gateway_policy.model
        capture = (build_learning_gateway_phase_profiles(profile).capture
                   if self.spec.inline_capture_supported else None)
        result = {
            "schema": "rsi-memory-v1.model-effort-profile/v1",
            "profile_id": self.spec.profile_id,
            "agent_id": self.agent_id,
            "role": self.role,
            "plan_diagnostic_effort": self.plan_diagnostic_effort,
            "expected_provider_effort": self.spec.provider_effort,
            "expected_diagnostic_wire": _runtime_metadata(self.diagnostic_profile()),
            "wire_observation_status": "not_observed",
            "wire_observation_requirement": "Use per-phase authoritative gateway close evidence; configuration is not an observation.",
            "plan_tier_interpretation": (
                "high opts into the exact raw GPT-5.6 xhigh adapter; actual effort is the separately declared provider value"
                if self.spec.profile_id == "codex-pinned-xhigh-context01441" else
                "high opts into the adaptive Claude adapter; actual effort is the separately declared provider value"
                if self.agent_id == "claude-code" else
                "high opts into the exact Astra max adapter; actual effort is the separately declared provider value"
                if self.spec.profile_id in ("codex-astra-max", "codex-astra-max-cli01591") else
                "high opts into the exact Sol6.1 max adapter; actual effort is the separately declared provider value"
                if self.spec.profile_id == "codex-sol61-max-cli01591" else
                "high opts into the exact Sol6.1 xhigh adapter; actual effort is the separately declared provider value"
                if self.spec.profile_id in ("codex-sol61-xhigh", "codex-sol61-xhigh-cli01591") else
                "high opts into the exact Astra xhigh adapter; actual effort is the separately declared provider value"
                if self.spec.profile_id == "codex-astra-xhigh" else
                "matches the requested provider reasoning effort"),
            "inline_capture_supported": self.spec.inline_capture_supported,
            "inline_capture_requested": self.inline_capture,
            "expected_capture_wire": _runtime_metadata(capture) if capture is not None else None,
            "capture_plan_effort": ("medium" if self.spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1" else "low") if capture is not None else None,
            "writer_execution": "A separate writer uses a diagnostic session with its own resolved profile and inline capture disabled.",
            "offline_policy": "local-tools-only-no-remote-input",
            "profile_contract_id": profile.profile_contract_id,
            "profile_content_sha256": profile.profile_content_sha256,
            "sidecar_source_sha256": profile.sidecar_program.server_source_sha256,
            "attempt_request_limit": model_policy.max_provider_requests_per_attempt,
            "attempt_concurrency_limit": model_policy.max_concurrent_provider_requests,
            "attempt_rate_limit": {
                "requests": model_policy.rate.max_provider_requests,
                "window_seconds": model_policy.rate.window_seconds,
            },
            "budget_scope": "Unchanged per-attempt limits; this factory adds no cumulative position budget.",
        }
        if self.spec.profile_id in ("codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591"):
            result["native_client_requirement"] = "codex-cli 0.159.1"
            result["hook_memory_capture_support"] = "unsupported_unqualified; NONE-only diagnostic profile"
        if self.spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1":
            result["native_client_requirement"]="codex-cli 0.159.1"
            result["native_client_id"]="codex01591-medium-sequence-v1"
            result["capture_scope"]="new MED4 readonly90 success capture; qualification required"
        if self.spec.profile_id == "codex-sol61-medium-memory-v2":
            result["native_client_requirement"] = "codex-cli 0.159.1"
            result["hook_memory_capture_support"] = (
                "new development condition; task-start gateway memory and successful-source "
                "read-only capture require separate qualification; no native hook proof inherited")
            result["budget_scope"] = (
                "Unchanged per-attempt MED/900 solver limits; successful source capture is a "
                "separate LOW/90 phase, not included in the solver900 seconds.")
        if self.spec.profile_id == "claude-sonnet5-low-lessons-v1":
            result["native_client_requirement"] = "claude-cli 2.1.185 (Claude Code)"
            result["hook_memory_capture_support"] = (
                "new reader-only condition; paired native input and Messages observation "
                "require separate qualification; no native hook or capture proof inherited")
            result["writer_execution"] = "unsupported_reader_only; no source, writer or capture dispatch"
        if self.spec.profile_id == "claude-sonnet5-low-sequence-v1":
            result["hook_memory_capture_support"] = (
                "new ordered-memory identity; native input, successful-source read-only capture "
                "and memory delivery require separate qualification; no old proof inherited")
            result["writer_execution"] = "Successful sources may capture in a separate LOW/90 read-only phase."
            result["budget_scope"] = "Solver900 excludes the separately accounted LOW/90 successful-source capture."
        if self.spec.profile_id == "claude-sonnet5-medium-multirepo-sequence-v1":
            result["hook_memory_capture_support"] = (
                "new multi-repository MED3 identity; native input, successful-source read-only capture "
                "and memory delivery require separate qualification; no old proof inherited")
            result["writer_execution"] = (
                "Successful sources may capture in a separate actual-MEDIUM/90 read-only phase; "
                "the neutral capture plan tier is low.")
            result["budget_scope"] = "Solver900 excludes the separately accounted actual-MEDIUM/90 successful-source capture."
        if self.spec.profile_id in ("codex-pinned-medium-context01441", "codex-pinned-high-context01441", "codex-pinned-xhigh-context01441"):
            result["native_client_requirement"] = "codex-cli 0.144.1"
            result["hook_memory_capture_support"] = "NONE-only; existing frozen actor retained, no source/capture dispatch"
            result["parameter_compatibility"] = "versioned observed reasoning.context declaration; request body unchanged"
        return result


def build_rsi_profile(
    frozen_profile: ProductionGatewayProfile,
    profile_id: str,
    *,
    role: str = "reader",
    inline_capture: bool = False,
) -> ResolvedRsiProfile:
    """Resolve one finite profile; reject unsupported capture before execution.

    Pass ``resolution.gateway_profile`` from a backend profile transform, use
    ``resolution.plan_diagnostic_effort`` for the corresponding source/reader
    plan field, and retain ``resolution.metadata()`` in the frozen stage plan.
    A Claude source can solve with capture disabled, then use a separate writer.
    """
    if type(frozen_profile) is not ProductionGatewayProfile:
        raise TypeError("RSI profiles require an exact frozen gateway profile")
    spec = get_profile_spec(profile_id)
    if spec.profile_id == "claude-sonnet5-low-lessons-v1" and (role != "reader" or inline_capture):
        raise ValueError("Claude lessons profile supports only capture-free diagnostic readers")
    if role not in ("reader", "source", "writer"):
        raise ValueError("RSI profile role must be reader, source or writer")
    if spec.profile_id in ("codex-sol61-low-cli01591", "codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591") and (role != "reader" or inline_capture):
        raise ValueError("Codex0.159.1 profile supports only NONE-only diagnostic readers")
    if spec.profile_id in ("codex-pinned-medium-context01441", "codex-pinned-high-context01441", "codex-pinned-xhigh-context01441") and (role != "reader" or inline_capture):
        raise ValueError("raw0.144.1 context supports only NONE-only diagnostic readers")
    if type(inline_capture) is not bool:
        raise TypeError("inline_capture must be a bool")
    if inline_capture and role != "source":
        raise ValueError("only a source run may request inline capture")
    if inline_capture and not spec.inline_capture_supported:
        raise ValueError("adaptive Claude inline capture is unsupported; disable capture and use a separate diagnostic writer")
    expected_provider = (AgentProvider.CODEX if spec.agent_id == "codex"
                         else AgentProvider.CLAUDE_CODE)
    if frozen_profile.provider is not expected_provider or frozen_profile.coding_agent_id != spec.agent_id:
        raise ValueError("RSI profile does not match the frozen provider")
    frozen_model = ("gpt-5.6-sol" if spec.agent_id == "codex" else "claude-sonnet-4-5")
    if frozen_profile.model_runtime.requested_model_id != frozen_model:
        raise ValueError("RSI profile requires the pinned original model before transformation")
    if spec.profile_id == "codex-terra-medium-cli01591":
        profile = terra_medium_runtime_profile(frozen_profile)
    elif spec.model_id == "gpt-6-astra":
        profile = astra_medium_runtime_profile(frozen_profile, effort=spec.provider_effort)
    elif spec.profile_id == "codex-sol61-low-cli01591":
        profile = sol61_medium_runtime_profile(frozen_profile)  # Exact finite constructor input; relabeled only by the new builder below.
    elif spec.profile_id in ("codex-sol61-medium", "codex-sol61-medium-cli01591", "codex-sol61-medium-memory-v2", "codex-sol61-medium-multirepo-sequence-v1"):
        profile = sol61_medium_runtime_profile(frozen_profile)
    elif spec.profile_id in ("codex-sol61-high", "codex-sol61-high-cli01591"):
        profile = sol61_high_runtime_profile(frozen_profile)
    elif spec.profile_id in ("codex-sol61-xhigh", "codex-sol61-xhigh-cli01591"):
        profile = sol61_xhigh_runtime_profile(frozen_profile)
    elif spec.profile_id == "codex-sol61-max-cli01591":
        profile = sol61_max_runtime_profile(frozen_profile)
    elif spec.agent_id == "claude-code":
        profile = claude_explicit_effort_runtime_profile(
            frozen_profile, model=spec.model_id, effort=spec.provider_effort)
    elif spec.profile_id in ("codex-pinned-high-context01441", "codex-pinned-xhigh-context01441"):
        profile = frozen_profile  # Original HIGH; never apply the MED conversion/marker.
    elif spec.profile_id in ("codex-pinned-medium", "codex-pinned-medium-context01441"):
        profile = rsi_pinned_medium_runtime_profile(frozen_profile)
    else:
        profile = frozen_profile
    profile = pandas_runtime_profile(profile)
    if spec.profile_id == "codex-sol61-low-cli01591":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import mark_low_none_profile
        profile = mark_low_none_profile(profile)
    if spec.profile_id == "claude-sonnet5-low-lessons-v1":
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import mark_lesson_client_profile
        profile = mark_lesson_client_profile(profile)
    if spec.profile_id == "claude-sonnet5-low-sequence-v1":
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_profile import mark_sequence_profile
        profile = mark_sequence_profile(profile)
    if spec.profile_id == "claude-sonnet5-medium-multirepo-sequence-v1":
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_profile import mark_medium_sequence_profile
        profile = mark_medium_sequence_profile(profile)
    if spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import mark_medium_sequence_profile
        profile = mark_medium_sequence_profile(profile)
    if spec.profile_id == "codex-sol61-medium-memory-v2":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_memory import mark_memory_client_profile
        profile = mark_memory_client_profile(profile)
    if spec.profile_id == "codex-pinned-medium-context01441":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import mark_context01441_profile
        profile = mark_context01441_profile(profile)
    if spec.profile_id == "codex-pinned-high-context01441":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import mark_high_context01441_profile
        profile = mark_high_context01441_profile(profile)
    if spec.profile_id == "codex-pinned-xhigh-context01441":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import mark_xhigh_context01441_profile
        profile = mark_xhigh_context01441_profile(profile)
    if spec.profile_id in ("codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591"):
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import mark_none_client_profile
        profile = mark_none_client_profile(profile)
    resolution = ResolvedRsiProfile(spec, profile, role, inline_capture)
    # Validate the same role/effort boundary used by the production phase lease.
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
    from agent_memory_lab.models.agent import AgentProcessRequest
    arguments = (("codex", "exec", "--model", frozen_model, "--", "RSI profile validation")
                 if spec.agent_id == "codex" else
                 ("claude", "--effort", spec.plan_diagnostic_effort,
                  "--print", "--model", frozen_model, "--", "RSI profile validation"))
    if spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import SDK_PREFIX
        arguments = (*SDK_PREFIX, "--", "RSI profile validation")
    if spec.profile_id == "codex-sol61-low-cli01591":
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import SDK_PREFIX
        arguments = (*SDK_PREFIX, "--", "RSI profile validation")
    if spec.agent_id == "codex":
        from agent_memory_lab.implementations.agents.codex.declared_gateway import (
            validate_codex_declared_gateway_process_arguments,
        )
        from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
            build_codex_probe_gateway_global_arguments,
        )
        validate_codex_declared_gateway_process_arguments(arguments)
        gateway = build_codex_probe_gateway_global_arguments(
            "model", LearningPhaseEffort(spec.plan_diagnostic_effort))
        diagnostic_arguments = (arguments[0], *gateway, *arguments[1:])
    else:
        diagnostic_arguments = arguments
    apply_pandas_process_policy(
        AgentProcessRequest(diagnostic_arguments), resolution.diagnostic_profile(),
        LearningPhaseEffort(spec.plan_diagnostic_effort), LearningWorkPhase.DIAGNOSTIC)
    if inline_capture:
        capture = build_learning_gateway_phase_profiles(profile).capture
        if spec.agent_id == "codex":
            capture_effort = LearningPhaseEffort.MEDIUM if spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1" else LearningPhaseEffort.LOW
            gateway = build_codex_probe_gateway_global_arguments("model", capture_effort)
            capture_arguments = (arguments[0], *gateway, *arguments[1:])
            if spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import expected_gateway_arguments
                capture_arguments=expected_gateway_arguments("RSI profile validation",capture_thread_id="profile-validation-thread")
        else:
            capture_arguments = ("claude", "--effort", "low", "--print", "--model",
                                 frozen_model, "--", "RSI profile validation")
        apply_pandas_process_policy(
            AgentProcessRequest(capture_arguments), capture, (LearningPhaseEffort.MEDIUM if spec.profile_id == "codex-sol61-medium-multirepo-sequence-v1" else LearningPhaseEffort.LOW),
            LearningWorkPhase.CAPTURE)
    return resolution
