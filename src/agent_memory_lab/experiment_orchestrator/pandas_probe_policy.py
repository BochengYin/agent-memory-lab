"""Versioned invocation and model settings for offline minimum-effort probes."""
from dataclasses import fields, replace
import hashlib

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.pandas_probe_network import (
    pandas_gateway_profile, pandas_offline_cli_arguments,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.memory import validate_stable_identifier

PANDAS_PROFILE_ID = "pandas-offline-minimum-v1"
SOL61_MEDIUM_MARKER = "// rsi-explicit-sol61-medium-v1\n"
SOL61_HIGH_MARKER = "// rsi-explicit-sol61-high-v1\n"
SOL61_XHIGH_MARKER = "// rsi-explicit-sol61-xhigh-v1\n"
SOL61_MAX_MARKER = "// rsi-explicit-sol61-max-v1\n"
TERRA_MEDIUM_MARKER = "// rsi-explicit-terra-medium-v1\n"
TERRA_MEDIUM_CLIENT_MARKER = "// aml-codex01591-terra-medium-none-v1\n"
CLAUDE_MINIMUM_ENABLED_THINKING_TOKENS = 1024
ASTRA_HIGH_MARKER = "// pandas-goal-explicit-astra-high-v1\n"
ASTRA_MEDIUM_MARKER = "// pandas-goal-explicit-astra-medium-v2\n"
ASTRA_LOW_MARKER = "// rsi-explicit-astra-low-v1\n"
ASTRA_XHIGH_MARKER = "// rsi-explicit-astra-xhigh-v1\n"
ASTRA_MAX_MARKER = "// rsi-explicit-astra-max-v1\n"
RSI_PINNED_MEDIUM_MARKER = "// rsi-explicit-pinned-codex-medium-v1\n"
CLAUDE_EXPLICIT_MARKER = "// pandas-goal-explicit-claude-adaptive-effort-v1\n"
CLAUDE_EXPLICIT_FROZEN_MODEL_ARGUMENT = "claude-sonnet-4-5"
CLAUDE_EXPLICIT_EFFORTS = ("low", "medium", "high", "max")
_CLAUDE_SPECS_HEAD = (
    "  claude_code: [\n"
    "    {name: 'max_output_tokens', path: ['max_output_tokens'], declarable: false},\n")
_CLAUDE_SPECS_THINKING = (
    "      declarable: true,\n"
    "    },\n"
    "    {name: 'top_k', path: ['top_k'], declarable: true},\n")
_CLAUDE_SPECS_LOOP = (
    "  if (!specs.every(spec => {\n"
    "    const observed = observedParameterAtPath(payload, spec.path);\n"
    "    return observed.valid && validateKnownParameter(\n")
_CLAUDE_ENVELOPE_TAIL = (
    "  if (parameters.has('thinking_budget_tokens')) {\n"
    "    return modelObservationProvider === 'claude_code' &&\n"
    "      exactKeys(payload.thinking, ['budget_tokens', 'type']) &&\n"
    "      thinkingType.present && thinkingType.value === 'enabled';\n"
    "  }\n"
    "  return !thinkingType.present;\n")


def _replace_once(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError("Pandas Claude sidecar source anchor differs")
    return source.replace(before, after, 1)



def terra_medium_profile(profile) -> bool:
    """Recognize only the finite Terra medium opt-in and static LOW pair."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if TERRA_MEDIUM_MARKER not in source and TERRA_MEDIUM_CLIENT_MARKER not in source:
        return False
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    context_spec = "    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n"
    parameters_ok = (len(profile.model_runtime.model_request_parameters) == 2
        and set(parameters) == {"parallel_tool_calls", "reasoning_effort"}
        and context_spec not in source)
    if TERRA_MEDIUM_CLIENT_MARKER in source:
        parameters_ok = (source.count(TERRA_MEDIUM_CLIENT_MARKER) == 1
            and len(profile.model_runtime.model_request_parameters) == 4
            and set(parameters) == {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
            and parameters.get("reasoning_context") == "all_turns"
            and parameters.get("verbosity") == "low" and source.count(context_spec) == 1)
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6.1-terra"
            or profile.model_runtime.resolved_model_id != "gpt-6.1-terra"
            or source.count(TERRA_MEDIUM_MARKER) != 1
            or any(marker in source for marker in (
                SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, SOL61_XHIGH_MARKER, SOL61_MAX_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER, ASTRA_XHIGH_MARKER, ASTRA_MAX_MARKER,
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER,
                "// aml-codex01591-none-v1\n", "// aml-codex01591-high-none-v1\n",
                "// aml-codex01591-xhigh-none-v1\n", "// aml-codex01591-max-none-v1\n",
                "// aml-codex01591-astra-max-none-v1\n",
                "// rsi-explicit-pinned-codex-medium-context01441-v1\n",
                "// rsi-explicit-pinned-codex-high-context01441-v1\n",
                "// rsi-explicit-pinned-codex-xhigh-context01441-v1\n"))
            or len(parameters) != len(profile.model_runtime.model_request_parameters)
            or not parameters_ok or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("medium", "low")):
        raise ValueError("Terra medium profile identity differs")
    return True


def terra_medium_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Derive the exact Terra medium model from the unchanged pinned model."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if (type(profile) is not ProductionGatewayProfile
            or profile.provider is not AgentProvider.CODEX or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"):
        raise ValueError("Terra medium requires the original pinned Codex profile")
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    source = profile.sidecar_program.server_source
    if (len(parameters) != len(profile.model_runtime.model_request_parameters)
            or set(parameters) != {"parallel_tool_calls", "reasoning_effort", "verbosity"}
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("low", "medium", "high")
            or parameters.get("verbosity") != "low"
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, SOL61_XHIGH_MARKER, SOL61_MAX_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER, ASTRA_XHIGH_MARKER, ASTRA_MAX_MARKER,
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER, "// aml-codex01591-",
                "// rsi-explicit-pinned-codex-medium-context01441-v1\n",
                "// rsi-explicit-pinned-codex-high-context01441-v1\n",
                "// rsi-explicit-pinned-codex-xhigh-context01441-v1\n", "function pandasNetworkEnvelopeRejection("))):
        raise ValueError("Terra medium requires the unmodified pinned model parameters and policy")
    source = TERRA_MEDIUM_MARKER + source
    runtime = replace(profile.model_runtime,
        requested_model_id="gpt-6.1-terra", resolved_model_id="gpt-6.1-terra",
        model_request_parameters=tuple(
            ModelRequestParameter(item.name, "medium") if item.name == "reasoning_effort" else item
            for item in profile.model_runtime.model_request_parameters if item.name != "verbosity"))
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def require_terra_medium_phase(profile, learning_phase, probe_effort) -> bool:
    """The derived LOW object is static compatibility, never capture admission."""
    if not terra_medium_profile(profile):
        return False
    if (profile.sidecar_program.server_source.count(TERRA_MEDIUM_CLIENT_MARKER) != 1
            or len(profile.model_runtime.model_request_parameters) != 4
            or {item.name: item.value for item in profile.model_runtime.model_request_parameters}
               != {"parallel_tool_calls": False, "reasoning_context": "all_turns",
                   "reasoning_effort": "medium", "verbosity": "low"}
            or (learning_phase, probe_effort) != (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM)):
        raise ValueError("Terra admits only its NONE diagnostic medium phase")
    return True


def sol61_max_profile(profile) -> bool:
    """Recognize only the finite Sol6.1 max/low capture opt-in."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if SOL61_MAX_MARKER not in source:
        return False
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    parameters_ok = set(parameters) == {"parallel_tool_calls", "reasoning_effort"}
    client_marker = "// aml-codex01591-max-none-v1\n"
    if client_marker in source:
        # Plan HIGH maps to native max; derived LOW has no execution qualification.
        parameters_ok = (source.count(client_marker) == 1
            and len(profile.model_runtime.model_request_parameters) == 4
            and set(parameters) == {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
            and parameters.get("reasoning_context") == "all_turns"
            and parameters.get("verbosity") == "low"
            and source.count("    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n") == 1)
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6.1-sol"
            or profile.model_runtime.resolved_model_id != "gpt-6.1-sol"
            or source.count(SOL61_MAX_MARKER) != 1
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER, SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, SOL61_XHIGH_MARKER,
                "// aml-codex01591-none-v1\n", "// aml-codex01591-high-none-v1\n",
                "// aml-codex01591-xhigh-none-v1\n"))
            or len(parameters) != len(profile.model_runtime.model_request_parameters)
            or not parameters_ok
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("max", "low")):
        raise ValueError("Sol6.1 max profile identity differs")
    return True


def sol61_max_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Opt into exactly gpt-6.1-sol/max from the original pinned profile."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if (type(profile) is not ProductionGatewayProfile
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"):
        raise ValueError("Sol6.1 max requires the original pinned Codex profile")
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    source = profile.sidecar_program.server_source
    if (len(parameters) != len(profile.model_runtime.model_request_parameters)
            or set(parameters) != {"parallel_tool_calls", "reasoning_effort", "verbosity"}
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("low", "medium", "high")
            or parameters.get("verbosity") != "low"
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER,
                SOL61_MAX_MARKER, SOL61_XHIGH_MARKER, SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, "function pandasNetworkEnvelopeRejection("))):
        raise ValueError("Sol6.1 max requires the unmodified pinned model parameters and policy")
    source = SOL61_MAX_MARKER + source
    runtime = replace(profile.model_runtime,
        requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol",
        model_request_parameters=tuple(
            ModelRequestParameter(item.name, "max") if item.name == "reasoning_effort" else item
            for item in profile.model_runtime.model_request_parameters if item.name != "verbosity"))
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def sol61_xhigh_profile(profile) -> bool:
    """Recognize only the finite Sol6.1 xhigh/low capture opt-in."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if SOL61_XHIGH_MARKER not in source:
        return False
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    parameters_ok = set(parameters) == {"parallel_tool_calls", "reasoning_effort"}
    client_marker = "// aml-codex01591-xhigh-none-v1\n"
    if client_marker in source:
        # Plan HIGH maps to native xhigh; derived LOW has no execution qualification.
        parameters_ok = (source.count(client_marker) == 1
            and len(profile.model_runtime.model_request_parameters) == 4
            and set(parameters) == {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
            and parameters.get("reasoning_context") == "all_turns"
            and parameters.get("verbosity") == "low"
            and source.count("    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n") == 1)
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6.1-sol"
            or profile.model_runtime.resolved_model_id != "gpt-6.1-sol"
            or source.count(SOL61_XHIGH_MARKER) != 1
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER, SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, SOL61_MAX_MARKER,
                "// aml-codex01591-none-v1\n", "// aml-codex01591-high-none-v1\n", "// aml-codex01591-max-none-v1\n"))
            or len(parameters) != len(profile.model_runtime.model_request_parameters)
            or not parameters_ok
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("xhigh", "low")):
        raise ValueError("Sol6.1 xhigh profile identity differs")
    return True


def sol61_xhigh_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Opt into exactly gpt-6.1-sol/xhigh from the original pinned profile."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if (type(profile) is not ProductionGatewayProfile
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"):
        raise ValueError("Sol6.1 xhigh requires the original pinned Codex profile")
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    source = profile.sidecar_program.server_source
    if (len(parameters) != len(profile.model_runtime.model_request_parameters)
            or set(parameters) != {"parallel_tool_calls", "reasoning_effort", "verbosity"}
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("low", "medium", "high")
            or parameters.get("verbosity") != "low"
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER,
                SOL61_XHIGH_MARKER, SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, "function pandasNetworkEnvelopeRejection("))):
        raise ValueError("Sol6.1 xhigh requires the unmodified pinned model parameters and policy")
    source = SOL61_XHIGH_MARKER + source
    runtime = replace(profile.model_runtime,
        requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol",
        model_request_parameters=tuple(
            ModelRequestParameter(item.name, "xhigh") if item.name == "reasoning_effort" else item
            for item in profile.model_runtime.model_request_parameters if item.name != "verbosity"))
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def sol61_high_profile(profile) -> bool:
    """Recognize only the finite Sol6.1 high/low capture opt-in."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if SOL61_HIGH_MARKER not in source:
        return False
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    parameters_ok = set(parameters) == {"parallel_tool_calls", "reasoning_effort"}
    client_marker = "// aml-codex01591-high-none-v1\n"
    if client_marker in source:
        # Distinct finite HIGH client; derived LOW is not qualified for execution.
        parameters_ok = (source.count(client_marker) == 1
            and SOL61_XHIGH_MARKER not in source
            and len(profile.model_runtime.model_request_parameters) == 4
            and set(parameters) == {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
            and parameters.get("reasoning_context") == "all_turns"
            and parameters.get("verbosity") == "low"
            and source.count("    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n") == 1)
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6.1-sol"
            or profile.model_runtime.resolved_model_id != "gpt-6.1-sol"
            or source.count(SOL61_HIGH_MARKER) != 1
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER, SOL61_MEDIUM_MARKER,
                "// aml-codex01591-none-v1\n", "// aml-codex01591-xhigh-none-v1\n",
                SOL61_MAX_MARKER, "// aml-codex01591-max-none-v1\n"))
            or len(parameters) != len(profile.model_runtime.model_request_parameters)
            or not parameters_ok
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("high", "low")):
        raise ValueError("Sol6.1 high profile identity differs")
    return True


def sol61_high_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Opt into exactly gpt-6.1-sol/high from the original pinned profile."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if (type(profile) is not ProductionGatewayProfile
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"):
        raise ValueError("Sol6.1 high requires the original pinned Codex profile")
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    source = profile.sidecar_program.server_source
    if (len(parameters) != len(profile.model_runtime.model_request_parameters)
            or set(parameters) != {"parallel_tool_calls", "reasoning_effort", "verbosity"}
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("low", "medium", "high")
            or parameters.get("verbosity") != "low"
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER,
                SOL61_HIGH_MARKER, SOL61_MEDIUM_MARKER, "function pandasNetworkEnvelopeRejection("))):
        raise ValueError("Sol6.1 high requires the unmodified pinned model parameters and policy")
    source = SOL61_HIGH_MARKER + source
    runtime = replace(profile.model_runtime,
        requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol",
        model_request_parameters=tuple(
            ModelRequestParameter(item.name, "high") if item.name == "reasoning_effort" else item
            for item in profile.model_runtime.model_request_parameters if item.name != "verbosity"))
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def sol61_medium_profile(profile) -> bool:
    """Recognize only the finite Sol6.1 medium/low capture opt-in."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if SOL61_MEDIUM_MARKER not in source:
        return False
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    parameters_ok = set(parameters) == {"parallel_tool_calls", "reasoning_effort"}
    client_marker = "// aml-codex01591-none-v1\n"
    if client_marker in source:
        # Only this finite native client declares persisted reasoning and verbosity.
        # Phase construction derives a low profile, but execution remains NONE-only.
        parameters_ok = (source.count(client_marker) == 1
            and "// rsi-explicit-sol61-xhigh-v1\n" not in source
            and len(profile.model_runtime.model_request_parameters) == 4
            and set(parameters) == {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
            and parameters.get("reasoning_context") == "all_turns"
            and parameters.get("verbosity") == "low"
            and source.count("    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n") == 1)
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6.1-sol"
            or profile.model_runtime.resolved_model_id != "gpt-6.1-sol"
            or source.count(SOL61_MEDIUM_MARKER) != 1
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER, SOL61_HIGH_MARKER,
                "// aml-codex01591-high-none-v1\n", "// aml-codex01591-xhigh-none-v1\n",
                SOL61_MAX_MARKER, "// aml-codex01591-max-none-v1\n"))
            or not parameters_ok
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("medium", "low")):
        raise ValueError("Sol6.1 medium profile identity differs")
    return True


def sol61_medium_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Opt into exactly gpt-6.1-sol/medium from the original pinned profile."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if (type(profile) is not ProductionGatewayProfile
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"):
        raise ValueError("Sol6.1 medium requires the original pinned Codex profile")
    parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
    source = profile.sidecar_program.server_source
    if (set(parameters) != {"parallel_tool_calls", "reasoning_effort", "verbosity"}
            or parameters.get("parallel_tool_calls") is not False
            or parameters.get("reasoning_effort") not in ("low", "medium", "high")
            or parameters.get("verbosity") != "low"
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, "// rsi-explicit-astra-max-v1\n",
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER,
                SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, "function pandasNetworkEnvelopeRejection("))):
        raise ValueError("Sol6.1 medium requires the unmodified pinned model parameters and policy")
    source = SOL61_MEDIUM_MARKER + source
    runtime = replace(profile.model_runtime,
        requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol",
        model_request_parameters=tuple(
            ModelRequestParameter(item.name, "medium") if item.name == "reasoning_effort" else item
            for item in profile.model_runtime.model_request_parameters if item.name != "verbosity"))
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def astra_xhigh_profile(profile) -> bool:
    """Recognize only the finite, hash-bound Astra/xhigh opt-in."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if ASTRA_XHIGH_MARKER not in source:
        return False
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6-astra"
            or profile.model_runtime.resolved_model_id != "gpt-6-astra"
            or source.count(ASTRA_XHIGH_MARKER) != 1
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER, ASTRA_MAX_MARKER,
                RSI_PINNED_MEDIUM_MARKER))):
        raise ValueError("Astra xhigh profile identity differs")
    return True


def astra_max_profile(profile) -> bool:
    """Recognize only the finite, hash-bound Astra/max opt-in."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    client_marker = "// aml-codex01591-astra-max-none-v1\n"
    if ASTRA_MAX_MARKER not in source and client_marker not in source:
        return False
    if client_marker in source:
        parameters = {item.name: item.value for item in profile.model_runtime.model_request_parameters}
        if (source.count(client_marker) != 1
                or len(profile.model_runtime.model_request_parameters) != 4
                or set(parameters) != {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
                or parameters.get("parallel_tool_calls") is not False
                or parameters.get("reasoning_context") != "all_turns"
                or parameters.get("reasoning_effort") not in ("max", "low")
                or parameters.get("verbosity") != "low"
                or source.count("    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n") != 1):
            raise ValueError("Astra max profile identity differs")
    if (profile.profile_contract_id != PANDAS_PROFILE_ID
            or profile.provider is not AgentProvider.CODEX
            or profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-6-astra"
            or profile.model_runtime.resolved_model_id != "gpt-6-astra"
            or source.count(ASTRA_MAX_MARKER) != 1
            or any(marker in source for marker in (
                TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER,
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER, ASTRA_XHIGH_MARKER,
                RSI_PINNED_MEDIUM_MARKER, CLAUDE_EXPLICIT_MARKER,
                SOL61_MEDIUM_MARKER, SOL61_HIGH_MARKER, SOL61_XHIGH_MARKER, SOL61_MAX_MARKER,
                "// aml-codex01591-none-v1\n", "// aml-codex01591-high-none-v1\n",
                "// aml-codex01591-xhigh-none-v1\n", "// aml-codex01591-max-none-v1\n"))):
        raise ValueError("Astra max profile identity differs")
    return True


def claude_explicit_profile(profile) -> bool:
    """The exact hash-bound Claude calibration: adaptive thinking plus a declared CLI effort."""
    return (type(profile) is ProductionGatewayProfile
        and profile.provider is AgentProvider.CLAUDE_CODE
        and profile.sidecar_program.server_source.count(CLAUDE_EXPLICIT_MARKER) == 1
        and {p.name for p in profile.model_runtime.model_request_parameters}
        == {"effort", "max_tokens", "thinking_type"})


def claude_explicit_effort_runtime_profile(profile: ProductionGatewayProfile, *, model: str,
                                           effort: str) -> ProductionGatewayProfile:
    """Explicit Claude calibration override; ordinary probes retain the minimum fixed budget.

    The frozen Claude profile pins a fixed-thinking model. Newer Claude models
    send adaptive thinking plus an output effort, which the frozen sidecar
    rejects. This transform declares both as verified wire parameters: every
    request must carry exactly the declared model, effort and thinking type.
    Request controls and routes stay frozen. Apply it before the network, goal
    budget and resource policies.
    """
    from agent_memory_lab.model_gateway.attempt_grant import ModelRuntimeDeclaration
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if type(profile) is not ProductionGatewayProfile or profile.provider is not AgentProvider.CLAUDE_CODE:
        raise ValueError("Claude explicit calibration requires Claude Code")
    if effort not in CLAUDE_EXPLICIT_EFFORTS:
        raise ValueError("Claude explicit effort must be low, medium, high or max")
    validate_stable_identifier("model", model)
    parameters = {p.name: p.value for p in profile.model_runtime.model_request_parameters}
    if set(parameters) != {"max_tokens", "thinking_budget_tokens"} or type(parameters["max_tokens"]) is not int:
        raise ValueError("Claude explicit calibration requires the pinned fixed-thinking profile")
    source = profile.sidecar_program.server_source
    if CLAUDE_EXPLICIT_MARKER in source or "function pandasNetworkEnvelopeRejection(" in source:
        raise ValueError("Claude explicit calibration must precede the other Pandas policies")
    source = _replace_once(source, _CLAUDE_SPECS_HEAD,
        "  claude_code: [\n"
        "    {name: 'effort', path: ['output_config', 'effort'], declarable: true},\n"
        "    {name: 'max_output_tokens', path: ['max_output_tokens'], declarable: false},\n")
    source = _replace_once(source, _CLAUDE_SPECS_THINKING,
        "      declarable: true,\n"
        "    },\n"
        "    {name: 'thinking_type', path: ['thinking', 'type'], declarable: true},\n"
        "    {name: 'top_k', path: ['top_k'], declarable: true},\n")
    source = _replace_once(source, _CLAUDE_SPECS_LOOP,
        "  if (!specs.every(spec => {\n"
        "    const observed = observedParameterAtPath(payload, spec.path);\n"
        "    if (spec.name === 'thinking_type' && !parameters.has('thinking_type')) {\n"
        "      // Undeclared: the fixed-budget branch below still requires type enabled.\n"
        "      return observed.valid;\n"
        "    }\n"
        "    return observed.valid && validateKnownParameter(\n")
    source = _replace_once(source, _CLAUDE_ENVELOPE_TAIL,
        "  if (parameters.has('thinking_budget_tokens')) {\n"
        "    return modelObservationProvider === 'claude_code' &&\n"
        "      exactKeys(payload.thinking, ['budget_tokens', 'type']) &&\n"
        "      thinkingType.present && thinkingType.value === 'enabled';\n"
        "  }\n"
        "  if (parameters.has('thinking_type')) {\n"
        "    // Adaptive thinking carries no budget; the declared type was matched above.\n"
        "    return modelObservationProvider === 'claude_code' &&\n"
        "      exactKeys(payload.thinking, ['type']) && thinkingType.present;\n"
        "  }\n"
        "  return !thinkingType.present;\n")
    source = CLAUDE_EXPLICIT_MARKER + source
    runtime = ModelRuntimeDeclaration(requested_model_id=model, resolved_model_id=model,
        model_request_parameters=(ModelRequestParameter("effort", effort),
                                  ModelRequestParameter("max_tokens", parameters["max_tokens"]),
                                  ModelRequestParameter("thinking_type", "adaptive")))
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def astra_medium_runtime_profile(profile: ProductionGatewayProfile, *, effort: str = "medium") -> ProductionGatewayProfile:
    """Explicit Astra override; retain the historical function name and default."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if type(profile) is not ProductionGatewayProfile or profile.provider is not AgentProvider.CODEX:
        raise ValueError("Astra calibration requires Codex")
    if any(marker in profile.sidecar_program.server_source for marker in (TERRA_MEDIUM_MARKER, TERRA_MEDIUM_CLIENT_MARKER)):
        raise ValueError("Astra calibration rejects a Terra opt-in")
    if effort not in ("low", "medium", "high", "xhigh", "max"):
        raise ValueError("Astra calibration effort must be low, medium, high, xhigh or max")
    if effort in ("xhigh", "max") and (
            profile.coding_agent_id != "codex"
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"
            or not any(p.name == "reasoning_effort" and p.value in ("low", "medium", "high")
                       for p in profile.model_runtime.model_request_parameters)
            or any(marker in profile.sidecar_program.server_source for marker in (
                ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER,
                ASTRA_XHIGH_MARKER, ASTRA_MAX_MARKER, RSI_PINNED_MEDIUM_MARKER,
                "function pandasNetworkEnvelopeRejection("))):
        raise ValueError(f"Astra {effort} requires the original pinned Codex profile before other policies")
    marker = {"low": ASTRA_LOW_MARKER, "medium": ASTRA_MEDIUM_MARKER,
              "high": ASTRA_HIGH_MARKER, "xhigh": ASTRA_XHIGH_MARKER, "max": ASTRA_MAX_MARKER}[effort]
    source = marker + profile.sidecar_program.server_source
    runtime = replace(profile.model_runtime, requested_model_id="gpt-6-astra",
        resolved_model_id="gpt-6-astra", model_request_parameters=tuple(
            ModelRequestParameter(p.name, effort) if p.name == "reasoning_effort" else p
            for p in profile.model_runtime.model_request_parameters if p.name != "verbosity"))
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def rsi_pinned_medium_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Opt in to a same-model medium diagnostic; existing probes keep their policy."""
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if (type(profile) is not ProductionGatewayProfile
            or profile.provider is not AgentProvider.CODEX
            or profile.model_runtime.requested_model_id != "gpt-5.6-sol"
            or profile.model_runtime.resolved_model_id != "gpt-5.6-sol"
            or {p.name: p.value for p in profile.model_runtime.model_request_parameters}.get(
                "reasoning_effort") not in ("low", "medium", "high")):
        raise ValueError("RSI pinned medium requires the original pinned Codex reasoning profile")
    source = profile.sidecar_program.server_source
    if (TERRA_MEDIUM_MARKER in source or TERRA_MEDIUM_CLIENT_MARKER in source
            or RSI_PINNED_MEDIUM_MARKER in source
            or "function pandasNetworkEnvelopeRejection(" in source):
        raise ValueError("RSI pinned medium must precede the other probe policies")
    source = RSI_PINNED_MEDIUM_MARKER + source
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = replace(profile.model_runtime, model_request_parameters=tuple(
        ModelRequestParameter(p.name, "medium") if p.name == "reasoning_effort" else p
        for p in profile.model_runtime.model_request_parameters))
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def pandas_runtime_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    profile = pandas_gateway_profile(profile)
    if profile.provider is AgentProvider.CODEX:
        return profile  # The existing probe phase selection binds actual low.
    if claude_explicit_profile(profile):
        return profile  # Explicit hash-bound calibration; the process policy verifies its wire.
    parameters = profile.model_runtime.model_request_parameters
    if not any(p.name == "thinking_budget_tokens" for p in parameters):
        raise ValueError("Pandas Claude profile requires the pinned fixed-thinking model")
    runtime = replace(profile.model_runtime, model_request_parameters=tuple(
        ModelRequestParameter(p.name, CLAUDE_MINIMUM_ENABLED_THINKING_TOKENS)
        if p.name == "thinking_budget_tokens" else p for p in parameters))
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = runtime
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def apply_pandas_process_policy(request: AgentProcessRequest, profile,
                                probe_effort, learning_phase) -> AgentProcessRequest:
    """Called only after normal provider argv validation, by the trusted lease."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import apply_medium_sequence_process_policy
    sequence_result=apply_medium_sequence_process_policy(request,profile,probe_effort,learning_phase)
    if sequence_result is not None:
        return sequence_result
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import apply_low_none_process_policy
    low_result = apply_low_none_process_policy(request, profile, probe_effort, learning_phase)
    if low_result is not None:
        return low_result  # finite new marker only; all old predicate bodies unchanged
    terra_profile = require_terra_medium_phase(profile, learning_phase, probe_effort)
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import require_context01441_process, high_context01441_profile, xhigh_context01441_profile
    require_context01441_process(request, profile, probe_effort, learning_phase)
    raw_context_high = high_context01441_profile(profile)
    raw_context_xhigh = xhigh_context01441_profile(profile)
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_profile import is_claude_sequence_profile
    claude_sequence = is_claude_sequence_profile(profile)
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_profile import is_claude_medium_sequence_profile
    claude_medium_sequence = is_claude_medium_sequence_profile(profile)
    if claude_sequence and (learning_phase, probe_effort) not in (
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH),
            (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW)):
        raise ValueError("Claude sequence admits only diagnostic high or capture low")
    if claude_medium_sequence and (learning_phase, probe_effort) not in (
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH),
            (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW)):
        raise ValueError("Claude medium sequence admits only neutral diagnostic high or capture low")
    # Validate a marked opt-in before any legacy/provider/contract early return.
    sol61_max = sol61_max_profile(profile)
    sol61_xhigh = sol61_xhigh_profile(profile)
    max_profile = astra_max_profile(profile)
    if getattr(profile, "profile_contract_id", None) != PANDAS_PROFILE_ID:
        return request
    effort = probe_effort or (LearningPhaseEffort.LOW
        if learning_phase is LearningWorkPhase.CAPTURE else None)
    sol61_high = sol61_high_profile(profile)
    sol61_medium = sol61_medium_profile(profile)
    sol61_profile = sol61_max or sol61_xhigh or sol61_high or sol61_medium
    sol61_effort = LearningPhaseEffort.HIGH if sol61_max or sol61_high or sol61_xhigh else LearningPhaseEffort.MEDIUM
    if sol61_profile and (learning_phase, probe_effort) not in (
            (LearningWorkPhase.DIAGNOSTIC, sol61_effort),
            (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW)):
        raise ValueError(f"Sol6.1 admits only diagnostic {sol61_effort.value} or capture low")
    sol61_override = sol61_profile and learning_phase is LearningWorkPhase.DIAGNOSTIC
    xhigh_profile = astra_xhigh_profile(profile)
    extended_profile = xhigh_profile or max_profile
    extended_effort = "max" if max_profile else "xhigh"
    if extended_profile and (learning_phase, probe_effort) not in (
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH),
            (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW)):
        raise ValueError(f"Astra {extended_effort} admits only diagnostic high or capture low")
    astra_profile = extended_profile or (type(profile) is ProductionGatewayProfile
        and profile.provider is AgentProvider.CODEX
        and any(marker in profile.sidecar_program.server_source
                for marker in (ASTRA_LOW_MARKER, ASTRA_MEDIUM_MARKER, ASTRA_HIGH_MARKER))
        and profile.model_runtime.requested_model_id == "gpt-6-astra"
        and profile.model_runtime.resolved_model_id == "gpt-6-astra")
    astra_effort = ("max" if max_profile else "xhigh" if xhigh_profile
                    else "high" if astra_profile and ASTRA_HIGH_MARKER in profile.sidecar_program.server_source
                    else "low" if astra_profile and ASTRA_LOW_MARKER in profile.sidecar_program.server_source
                    else "medium")
    astra_override = (astra_profile and learning_phase is LearningWorkPhase.DIAGNOSTIC
        and effort is (LearningPhaseEffort.HIGH if extended_profile else LearningPhaseEffort(astra_effort)))
    pinned_override = (type(profile) is ProductionGatewayProfile
        and profile.provider is AgentProvider.CODEX
        and profile.sidecar_program.server_source.count(RSI_PINNED_MEDIUM_MARKER) == 1
        and profile.model_runtime.requested_model_id == "gpt-5.6-sol"
        and profile.model_runtime.resolved_model_id == "gpt-5.6-sol"
        and learning_phase is LearningWorkPhase.DIAGNOSTIC
        and effort is LearningPhaseEffort.MEDIUM)
    raw_context_high_override = (raw_context_high and learning_phase is LearningWorkPhase.DIAGNOSTIC
        and effort is LearningPhaseEffort.HIGH)
    raw_context_xhigh_override = (raw_context_xhigh and learning_phase is LearningWorkPhase.DIAGNOSTIC
        and effort is LearningPhaseEffort.HIGH)
    claude_explicit = claude_explicit_profile(profile)
    # The plan's provider-neutral tier has no max; high is the trusted opt-in
    # for the exact CLI effort declared in the hash-bound profile.
    claude_override = (claude_explicit and (
        (learning_phase is LearningWorkPhase.DIAGNOSTIC and effort is LearningPhaseEffort.HIGH)
        or ((claude_sequence or claude_medium_sequence)
            and learning_phase is LearningWorkPhase.CAPTURE and effort is LearningPhaseEffort.LOW)))
    if effort is not LearningPhaseEffort.LOW and not astra_override and not claude_override and not pinned_override and not sol61_override and not raw_context_high_override and not raw_context_xhigh_override and not terra_profile:
        raise ValueError("Pandas experiments require explicit minimum effort")
    parameters = {p.name: p.value for p in profile.model_runtime.model_request_parameters}
    additions = ()
    if profile.provider is AgentProvider.CODEX:
        expected_effort = ("medium" if terra_profile else astra_effort if astra_override else "max" if sol61_override and sol61_max
                           else "xhigh" if sol61_override and sol61_xhigh
                           else sol61_effort.value if sol61_override
                           else "xhigh" if raw_context_xhigh_override else "high" if raw_context_high_override else "medium" if pinned_override else "low")
        if parameters.get("reasoning_effort") != expected_effort:
            raise ValueError("Pandas Codex wire effort must be low")
    elif claude_explicit:
        if not claude_override:
            raise ValueError("Claude explicit calibration admits only the diagnostic high phase")
        if parameters.get("thinking_type") != "adaptive" or parameters.get("effort") not in CLAUDE_EXPLICIT_EFFORTS:
            raise ValueError("Pandas Claude explicit wire parameters differ")
        if any(name == "MAX_THINKING_TOKENS" for name, _ in request.environment):
            raise ValueError("Agent supplied a thinking-budget override")
    else:
        if parameters.get("thinking_budget_tokens") != CLAUDE_MINIMUM_ENABLED_THINKING_TOKENS:
            raise ValueError("Pandas Claude wire thinking budget differs")
        if any(name == "MAX_THINKING_TOKENS" for name, _ in request.environment):
            raise ValueError("Agent supplied a thinking-budget override")
        additions = (("MAX_THINKING_TOKENS", str(CLAUDE_MINIMUM_ENABLED_THINKING_TOKENS)),)
    arguments = request.arguments
    if raw_context_xhigh_override:
        # The shared guard above proved one original HIGH slot, model and phase.
        # Never admit already-xhigh agent input or apply this rewrite twice.
        before_prompt = arguments.index("--")
        slot = arguments.index('model_reasoning_effort="high"', 0, before_prompt)
        arguments = (*arguments[:slot], 'model_reasoning_effort="xhigh"', *arguments[slot + 1:])
    if terra_profile:
        # The original validator admits only the frozen model; this finite
        # opt-in changes that unique slot without changing effort or input.
        before_prompt = arguments.index("--") if "--" in arguments else len(arguments)
        head = list(arguments[:before_prompt])
        effort_slots = [i for i, value in enumerate(head) if "model_reasoning_effort" in value]
        model_slots = [i for i, value in enumerate(head) if value == "--model"]
        if (len(effort_slots) != 1 or effort_slots[0] == 0
                or head[effort_slots[0] - 1] != "--config"
                or head[effort_slots[0]] != 'model_reasoning_effort="medium"'
                or any(value.startswith(("--model=", "-m")) for value in head)
                or len(model_slots) != 1 or model_slots[0] + 1 >= before_prompt
                or head[model_slots[0] + 1] != "gpt-5.6-sol"):
            raise ValueError("Terra requires the unique original medium effort and model slots")
        head[model_slots[0] + 1] = "gpt-6.1-terra"
        arguments = (head[0], "--config", "model_supports_reasoning_summaries=true",
            "--config", 'model_reasoning_summary="none"', *head[1:], *arguments[before_prompt:])
    if astra_profile or sol61_profile:
        # The normal frozen validator runs first and admits only its original
        # model. Change that one validated slot at this trusted opt-in boundary.
        before_prompt = arguments.index("--") if "--" in arguments else len(arguments)
        if sol61_profile:
            head = list(arguments[:before_prompt])
            effort_slots = [i for i, value in enumerate(head) if "model_reasoning_effort" in value]
            if (len(effort_slots) != 1 or effort_slots[0] == 0
                    or head[effort_slots[0] - 1] != "--config"
                    or head[effort_slots[0]] != f'model_reasoning_effort="{effort.value}"'
                    or any(value.startswith(("--model=", "-m")) for value in head)):
                raise ValueError("Sol6.1 requires the unique validated native effort slot")
            if (sol61_max or sol61_xhigh) and learning_phase is LearningWorkPhase.DIAGNOSTIC:
                head[effort_slots[0]] = ('model_reasoning_effort="max"' if sol61_max
                                         else 'model_reasoning_effort="xhigh"')
                arguments = (*head, *arguments[before_prompt:])
        if extended_profile:
            head = list(arguments[:before_prompt])
            effort_slots = [i for i, value in enumerate(head) if "model_reasoning_effort" in value]
            if (len(effort_slots) != 1 or effort_slots[0] == 0
                    or head[effort_slots[0] - 1] != "--config"
                    or head[effort_slots[0]] != f'model_reasoning_effort="{effort.value}"'
                    or any(value.startswith(("--model=", "-m")) for value in head)):
                raise ValueError(f"Astra {extended_effort} requires the unique validated probe effort slot")
            head[effort_slots[0]] = f'model_reasoning_effort="{expected_effort}"'
            arguments = (*head, *arguments[before_prompt:])
        slots = [i for i, value in enumerate(arguments[:before_prompt]) if value == "--model"]
        if (len(slots) != 1 or slots[0] + 1 >= before_prompt
                or arguments[slots[0] + 1] != "gpt-5.6-sol"):
            raise ValueError("Astra override requires the validated original model slot")
        position = slots[0] + 1
        arguments = (*arguments[:position], "gpt-6.1-sol" if sol61_profile else "gpt-6-astra", *arguments[position + 1:])
        # The pinned CLI predates Astra metadata. Explicitly enable reasoning;
        # offline native-CLI preflight checks the selected effort on the wire. Do not
        # claim a verbosity parameter this CLI does not emit for fallback models.
        arguments = (arguments[0], "--config", "model_supports_reasoning_summaries=true",
            "--config", 'model_reasoning_summary="none"', *arguments[1:])
    if claude_explicit:
        # The frozen agent and lease already validated argv with the original
        # model and the probe tier. Change exactly those two slots here.
        before_prompt = arguments.index("--") if "--" in arguments else len(arguments)
        head = list(arguments[:before_prompt])
        if any(value.startswith(("--model=", "--effort=")) for value in head):
            raise ValueError("Claude override rejects joined model or effort options")
        model_slots = [i for i, value in enumerate(head) if value == "--model"]
        if (len(model_slots) != 1 or model_slots[0] + 1 >= len(head)
                or head[model_slots[0] + 1] != CLAUDE_EXPLICIT_FROZEN_MODEL_ARGUMENT):
            raise ValueError("Claude override requires the validated original model slot")
        head[model_slots[0] + 1] = profile.model_runtime.requested_model_id
        effort_slots = [i for i, value in enumerate(head) if value == "--effort"]
        if (len(effort_slots) != 1 or effort_slots[0] + 1 >= len(head)
                or head[effort_slots[0] + 1] != effort.value):
            raise ValueError("Claude override requires the validated probe effort slot")
        head[effort_slots[0] + 1] = parameters["effort"]
        arguments = (*head, *arguments[before_prompt:])
    result = replace(request,
        arguments=(arguments[0], *pandas_offline_cli_arguments(profile.coding_agent_id),
                   *arguments[1:]),
        environment=(*request.environment, *additions))
    from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import (
        apply_goal_resource_policy, has_goal_resource_policy,
    )
    return apply_goal_resource_policy(result) if has_goal_resource_policy(profile) else result
