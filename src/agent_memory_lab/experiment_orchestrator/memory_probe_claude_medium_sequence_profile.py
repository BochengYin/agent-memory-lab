"""Independent MED3 identity for a separately qualified multi-repository sequence."""

from dataclasses import fields, replace
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import (MAX_PROVIDER_REQUESTS, CONCURRENCY, RATE_REQUESTS, RATE_WINDOW_SECONDS)
import hashlib

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram


PROFILE_ID = "claude-sonnet5-medium-multirepo-sequence-v1"
CLIENT_MARKER = "// aml-claude-sonnet5-medium-multirepo-sequence-v1\n"
PARAMETERS = {"effort": "medium", "max_tokens": 32000, "thinking_type": "adaptive"}


def _matches(profile, *, expected_requests=MAX_PROVIDER_REQUESTS):
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import claude_explicit_profile

    if not claude_explicit_profile(profile):
        return False
    parameters = {p.name: p.value for p in profile.model_runtime.model_request_parameters}
    model = profile.attempt_gateway_policy.model
    source = profile.sidecar_program.server_source
    return (profile.provider is AgentProvider.CLAUDE_CODE
        and profile.coding_agent_id == "claude-code"
        and profile.profile_contract_id == "pandas-offline-minimum-v1"
        and profile.model_runtime.requested_model_id == profile.model_runtime.resolved_model_id == "claude-sonnet-5"
        and len(profile.model_runtime.model_request_parameters) == 3
        and parameters == PARAMETERS and type(parameters.get("max_tokens")) is int
        and type(model.max_provider_requests_per_attempt) is int and model.max_provider_requests_per_attempt == expected_requests
        and type(model.max_concurrent_provider_requests) is int and model.max_concurrent_provider_requests == CONCURRENCY
        and type(model.rate.max_provider_requests) is int and model.rate.max_provider_requests == RATE_REQUESTS
        and type(model.rate.window_seconds) is int and model.rate.window_seconds == RATE_WINDOW_SECONDS
        and all(marker not in source for marker in (
            "// aml-claude2185-lessons-v1\n", "// aml-claude-sonnet5-low-sequence-v1\n")))


def is_claude_medium_sequence_profile(profile):
    """Absent marker is false; a malformed present MED opt-in fails closed."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if CLIENT_MARKER not in source:
        return False
    if not source.startswith(CLIENT_MARKER) or source.count(CLIENT_MARKER) != 1 or not _matches(profile):
        raise ValueError("Claude medium sequence requires exact marked Sonnet5 MED3 and fixed request controls")
    return True


def mark_medium_sequence_profile(profile):
    """Add a new identity without inheriting any old native or capture proof."""
    if (type(profile) is not ProductionGatewayProfile
            or CLIENT_MARKER in profile.sidecar_program.server_source or not _matches(profile, expected_requests=100)):
        raise ValueError("Claude medium sequence requires an unmarked original Sonnet5 MED3 profile")
    source = CLIENT_MARKER + profile.sidecar_program.server_source
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values["attempt_gateway_policy"] = replace(profile.attempt_gateway_policy, model=replace(
        profile.attempt_gateway_policy.model, max_provider_requests_per_attempt=MAX_PROVIDER_REQUESTS))
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    result = ProductionGatewayProfile(**values)
    is_claude_medium_sequence_profile(result)
    return result
