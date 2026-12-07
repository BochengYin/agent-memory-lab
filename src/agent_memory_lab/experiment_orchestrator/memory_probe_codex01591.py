"""Finite NONE-only Sol, Astra/MAX and Terra/MED bindings for the0.159.1 client.

No hook proof is reused. This is not an RSI source/capture/memory adapter.
"""
from __future__ import annotations

from dataclasses import fields, replace
import hashlib

from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.experiment import ModelRequestParameter

CLIENT_ID = "codex01591-none-v1"
PROFILE_ID = "codex-sol61-medium-cli01591"
CLI_VERSION = "codex-cli 0.159.1"
CLIENT_MARKER = "// aml-codex01591-none-v1\n"
HIGH_CLIENT_ID = "codex01591-high-none-v1"
HIGH_PROFILE_ID = "codex-sol61-high-cli01591"
HIGH_CLIENT_MARKER = "// aml-codex01591-high-none-v1\n"
XHIGH_CLIENT_ID = "codex01591-xhigh-none-v1"
XHIGH_PROFILE_ID = "codex-sol61-xhigh-cli01591"
XHIGH_CLIENT_MARKER = "// aml-codex01591-xhigh-none-v1\n"
MAX_CLIENT_ID = "codex01591-max-none-v1"
MAX_PROFILE_ID = "codex-sol61-max-cli01591"
MAX_CLIENT_MARKER = "// aml-codex01591-max-none-v1\n"
ASTRA_MAX_CLIENT_ID = "codex01591-astra-max-none-v1"
ASTRA_MAX_PROFILE_ID = "codex-astra-max-cli01591"
ASTRA_MAX_CLIENT_MARKER = "// aml-codex01591-astra-max-none-v1\n"
TERRA_MEDIUM_CLIENT_ID = "codex01591-terra-medium-none-v1"
TERRA_MEDIUM_PROFILE_ID = "codex-terra-medium-cli01591"
TERRA_MEDIUM_CLIENT_MARKER = "// aml-codex01591-terra-medium-none-v1\n"
CONTEXT_PARAMETER_SPEC = "    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n"
_CONTEXT_SPEC_ANCHOR = "    {name: 'reasoning_effort', path: ['reasoning', 'effort'], declarable: true},\n"
CLIENT_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "medium"),
    ModelRequestParameter("verbosity", "low"),
)

HIGH_CLIENT_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "high"),
    ModelRequestParameter("verbosity", "low"),
)

XHIGH_CLIENT_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "xhigh"),
    ModelRequestParameter("verbosity", "low"),
)

MAX_CLIENT_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "max"),
    ModelRequestParameter("verbosity", "low"),
)

ASTRA_MAX_CLIENT_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "max"),
    ModelRequestParameter("verbosity", "low"),
)


TERRA_MEDIUM_CLIENT_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "medium"),
    ModelRequestParameter("verbosity", "low"),
)

def none_client_plan_matches(client_id, reader_effort):
    """Only the six separately named client/plan pairs are admitted."""
    return type(client_id) is str and (client_id, reader_effort) in (
        (CLIENT_ID, "medium"), (HIGH_CLIENT_ID, "high"), (XHIGH_CLIENT_ID, "high"), (MAX_CLIENT_ID, "high"),
        (ASTRA_MAX_CLIENT_ID, "high"), (TERRA_MEDIUM_CLIENT_ID, "medium"))


def require_none_client_config(config):
    """Reject any finite client outside its fixed old-task NONE condition."""
    selected = config.get("native_client")
    if "native_client" not in config and config.get("profile_id") not in (PROFILE_ID, HIGH_PROFILE_ID, XHIGH_PROFILE_ID, MAX_PROFILE_ID, ASTRA_MAX_PROFILE_ID, TERRA_MEDIUM_PROFILE_ID):
        if "native_client_solver_lock" in config:
            raise ValueError("a native client solver lock needs its finite client opt-in")
        return
    if (type(selected) is not str or (selected, config.get("profile_id")) not in (
                (CLIENT_ID, PROFILE_ID), (HIGH_CLIENT_ID, HIGH_PROFILE_ID), (XHIGH_CLIENT_ID, XHIGH_PROFILE_ID), (MAX_CLIENT_ID, MAX_PROFILE_ID),
                (ASTRA_MAX_CLIENT_ID, ASTRA_MAX_PROFILE_ID), (TERRA_MEDIUM_CLIENT_ID, TERRA_MEDIUM_PROFILE_ID))
            or (selected == TERRA_MEDIUM_CLIENT_ID and "agent_policy" in config)
            or type(config.get("native_client_solver_lock")) is not dict
            or config.get("source_trace", False) is not False
            or any(key in config for key in ("source_package", "task_environment"))
            or (config.get("source_seconds"), config.get("reader_seconds"), config.get("idle_seconds"),
                config.get("evaluation_seconds"), config.get("source_attempts")) != (900, 900, 800, 120, 2)
            or type(config.get("cells")) is not list or not config["cells"]
            or any(type(row) is not dict for row in config["cells"])
            or any(row.get("role") != "calibration" or row.get("arm") != "none"
                   or row.get("scenario_id") != "swe-context-sympy-10" or row.get("task_id") != "rel-19484"
                   or any(key in row for key in ("memory", "memory_control")) for row in config["cells"])):
        raise ValueError("Codex0.159.1 admits only fixed NONE-only calibration cells")



def mark_none_client_profile(profile):
    """Bind the declared finite client parameters without rewriting its request body."""
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile, sol61_high_profile, sol61_xhigh_profile, sol61_max_profile, astra_max_profile, terra_medium_profile
    from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile, production_gateway_profile_content_sha256
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if terra_medium_profile(profile):
        marker, effort, parameters = TERRA_MEDIUM_CLIENT_MARKER, "medium", TERRA_MEDIUM_CLIENT_PARAMETERS
    elif sol61_medium_profile(profile):
        marker, effort, parameters = CLIENT_MARKER, "medium", CLIENT_PARAMETERS
    elif sol61_high_profile(profile):
        marker, effort, parameters = HIGH_CLIENT_MARKER, "high", HIGH_CLIENT_PARAMETERS
    elif sol61_xhigh_profile(profile):
        marker, effort, parameters = XHIGH_CLIENT_MARKER, "xhigh", XHIGH_CLIENT_PARAMETERS
    elif sol61_max_profile(profile):
        marker, effort, parameters = MAX_CLIENT_MARKER, "max", MAX_CLIENT_PARAMETERS
    elif astra_max_profile(profile):
        marker, effort, parameters = ASTRA_MAX_CLIENT_MARKER, "max", ASTRA_MAX_CLIENT_PARAMETERS
    else:
        raise ValueError("new client marker needs an exact diagnostic Sol, AstraMAX or TerraMED profile")
    if (any(value in profile.sidecar_program.server_source for value in (CLIENT_MARKER, HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER))
            or {p.name: p.value for p in profile.model_runtime.model_request_parameters}
               != {"parallel_tool_calls": False, "reasoning_effort": effort}):
        raise ValueError("new client marker needs its exact unmarked diagnostic profile")
    values = {f.name: getattr(profile, f.name) for f in fields(ProductionGatewayProfile)
              if f.name != "profile_content_sha256"}
    source = profile.sidecar_program.server_source
    if source.count(_CONTEXT_SPEC_ANCHOR) != 1 or CONTEXT_PARAMETER_SPEC in source:
        raise ValueError("new client context parameter source anchor differs")
    source = marker + source.replace(
        _CONTEXT_SPEC_ANCHOR, CONTEXT_PARAMETER_SPEC + _CONTEXT_SPEC_ANCHOR, 1)
    values["model_runtime"] = replace(profile.model_runtime,
        model_request_parameters=parameters)
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable,
        server_source=source, server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def bind_none_client_agent(agent_runtime, profile, *, client_id, success_capture, reader_effort):
    """Return a fresh native agent after exact image/version/profile checks."""
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile, sol61_high_profile, sol61_xhigh_profile, sol61_max_profile, astra_max_profile, terra_medium_profile
    if type(client_id) is not str:
        raise ValueError("Codex0.159.1 client identity differs")
    if client_id == CLIENT_ID:
        profile_id, marker, parameters, recognizes = PROFILE_ID, CLIENT_MARKER, CLIENT_PARAMETERS, sol61_medium_profile
        other_markers = (HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER)
    elif client_id == HIGH_CLIENT_ID:
        profile_id, marker, parameters, recognizes = HIGH_PROFILE_ID, HIGH_CLIENT_MARKER, HIGH_CLIENT_PARAMETERS, sol61_high_profile
        other_markers = (CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER)
    elif client_id == XHIGH_CLIENT_ID:
        profile_id, marker, parameters, recognizes = XHIGH_PROFILE_ID, XHIGH_CLIENT_MARKER, XHIGH_CLIENT_PARAMETERS, sol61_xhigh_profile
        other_markers = (CLIENT_MARKER, HIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER)
    elif client_id == MAX_CLIENT_ID:
        profile_id, marker, parameters, recognizes = MAX_PROFILE_ID, MAX_CLIENT_MARKER, MAX_CLIENT_PARAMETERS, sol61_max_profile
        other_markers = (CLIENT_MARKER, HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER)
    elif client_id == ASTRA_MAX_CLIENT_ID:
        profile_id, marker, parameters, recognizes = ASTRA_MAX_PROFILE_ID, ASTRA_MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_PARAMETERS, astra_max_profile
        other_markers = (CLIENT_MARKER, HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_MARKER)
    elif client_id == TERRA_MEDIUM_CLIENT_ID:
        profile_id, marker, parameters, recognizes = TERRA_MEDIUM_PROFILE_ID, TERRA_MEDIUM_CLIENT_MARKER, TERRA_MEDIUM_CLIENT_PARAMETERS, terra_medium_profile
        other_markers = (CLIENT_MARKER, HIGH_CLIENT_MARKER, XHIGH_CLIENT_MARKER, MAX_CLIENT_MARKER, ASTRA_MAX_CLIENT_MARKER)
    else:
        raise ValueError("Codex0.159.1 client identity differs")
    image = agent_runtime.image
    if (not none_client_plan_matches(client_id, reader_effort) or success_capture is not False
            or agent_runtime.coding_agent_id != "codex"
            or agent_runtime.provider_id != "codex" or agent_runtime.model_id != "gpt-5.6-sol"
            or type(image) is not TrustedContainerImageAdmission or image.platform != "linux/arm64"
            or image.image_reference != "agent-memory-lab-codex01591-probe-solver@" + image.image_content_id
            or not recognizes(profile)
            or profile.sidecar_program.server_source.count(marker) != 1
            or any(value in profile.sidecar_program.server_source for value in other_markers)
            or profile.model_runtime.model_request_parameters != parameters
            or tuple((v.cli_id, str(v.executable_path), v.version) for v in image.cli_versions)
               != (("claude", "/usr/local/bin/claude", "2.1.185 (Claude Code)"),
                   ("codex", "/usr/local/bin/codex", CLI_VERSION))):
        raise ValueError("Codex0.159.1 image/profile/client declaration differs")
    # The existing trusted policy changes the one validated native model slot
    # to the exact finite model before spawn. Keep its grammar and sandbox.
    agent = CodexCodingAgent(executable="/usr/local/bin/codex", model="gpt-5.6-sol",
        externally_sandboxed=True, hook_cadence_effect_evidence=None)
    if AgentCapability.HOOKS in agent.capabilities:
        raise ValueError("the new client must not inherit old native hook evidence")
    metadata = {"client_id": client_id, "profile_id": profile_id, "cli_version": CLI_VERSION,
        "image_content_id": image.image_content_id, "platform": image.platform,
        "hook_support": "unsupported_unqualified", "capture_support": "unsupported_unqualified",
        "memory_support": "unsupported_unqualified", "task_prompt_policy": "unchanged_original_solver_suffix",
        "native_model_slot": ("existing_trusted_gpt5.6_slot_to_exact_terra_before_spawn"
            if client_id == TERRA_MEDIUM_CLIENT_ID else "existing_trusted_gpt5.6_slot_to_exact_astra_before_spawn"
            if client_id == ASTRA_MAX_CLIENT_ID else "existing_trusted_gpt5.6_slot_to_exact_sol61_before_spawn")}
    return replace(agent_runtime, agent=agent), metadata


def require_none_client_execution(task, *, source, memory, memory_text, success_capture,
                                  allow_source_memory, delivery):
    """Run before environment or actor activation, including direct callers."""
    if (task.scenario_id != "swe-context-sympy-10" or task.coding_task_id != "rel-19484"
            or source is not False or memory is not None or memory_text is not None
            or success_capture is not False or allow_source_memory is not False):
        raise ValueError("Codex0.159.1 hook, capture and memory execution is unsupported")
    if delivery is not None:
        from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
            ProbeReadTiming, ProbeTimingDelivery,
        )
        if (type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
                or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
            raise ValueError("Codex0.159.1 admits only prompt-neutral task-start NONE counting")
