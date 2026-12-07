"""Finite raw0.144.1 context declaration; existing actor and defaults stay intact.

This is a versioned NONE diagnostic contract, not a native-client replacement or
an authorization to run source/capture/memory phases. Request bodies are untouched.
"""
from __future__ import annotations

from dataclasses import fields, replace
import hashlib

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase

XHIGH_PROFILE_ID = "codex-pinned-xhigh-context01441"
XHIGH_MARKER = "// rsi-explicit-pinned-codex-xhigh-context01441-v1\n"
HIGH_PROFILE_ID = "codex-pinned-high-context01441"
HIGH_MARKER = "// rsi-explicit-pinned-codex-high-context01441-v1\n"
PROFILE_ID = "codex-pinned-medium-context01441"
MARKER = "// rsi-explicit-pinned-codex-medium-context01441-v1\n"
RAW_MEDIUM_MARKER = "// rsi-explicit-pinned-codex-medium-v1\n"
CONTEXT_PARAMETER_SPEC = "    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n"
_CONTEXT_ANCHOR = "    {name: 'reasoning_effort', path: ['reasoning', 'effort'], declarable: true},\n"
IMAGE_ID = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
LOCK_SHA256 = "0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e"
CLI_VERSION = "codex-cli 0.144.1"
SOURCE_REVISION = "memory-probe-v1:sha256:6f408b92eb06af04db377a46b6a4d10a88928fd2744fc3916081bdec64ef6a9e"
PROJECTION_SHA256 = "9a3c3db98e65729cb32d5af48d5ccf01d22fcedae38b77548bc9529fa4dd0c8b"
CATALOG_SHA256 = "f8ed19e87173e5a7ff3ac655c1eb26284bcd03870bec8ec0856be55076094853"
EVALUATOR_CONFIGURATION_SHA256 = "168f5a0411cf8ce663b543015f4fceac98c54cbb81978d6da2552285a3a67a70"
RAW_PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_effort", "medium"),
    ModelRequestParameter("verbosity", "low"),
)
PARAMETERS = (
    ModelRequestParameter("parallel_tool_calls", False),
    ModelRequestParameter("reasoning_context", "all_turns"),
    ModelRequestParameter("reasoning_effort", "medium"),
    ModelRequestParameter("verbosity", "low"),
)
LOW_PARAMETERS = tuple(
    ModelRequestParameter(item.name, "low") if item.name == "reasoning_effort" else item
    for item in PARAMETERS
)
RAW_HIGH_PARAMETERS = tuple(
    ModelRequestParameter(item.name, "high") if item.name == "reasoning_effort" else item
    for item in RAW_PARAMETERS
)
HIGH_PARAMETERS = tuple(
    ModelRequestParameter(item.name, "high") if item.name == "reasoning_effort" else item
    for item in PARAMETERS
)
XHIGH_PARAMETERS = tuple(
    ModelRequestParameter(item.name, "xhigh") if item.name == "reasoning_effort" else item
    for item in PARAMETERS
)
_OTHER_MARKER_PREFIXES = (
    "// rsi-explicit-sol61-", "// pandas-goal-explicit-astra-",
    "// rsi-explicit-astra-", "// aml-codex01591-",
    "// pandas-goal-explicit-claude-",
)


def _raw_identity(profile):
    return (type(profile) is ProductionGatewayProfile
        and profile.coding_agent_id == "codex" and profile.provider is AgentProvider.CODEX
        and profile.profile_contract_id == "pandas-offline-minimum-v1"
        and profile.model_runtime.requested_model_id == "gpt-5.6-sol"
        and profile.model_runtime.resolved_model_id == "gpt-5.6-sol"
        and profile.attempt_gateway_policy.model.max_provider_requests_per_attempt == 100
        and profile.attempt_gateway_policy.model.max_concurrent_provider_requests == 4
        and profile.attempt_gateway_policy.canonical_sha256
            == "4d6429f5416b30885489925433baf2af30afd0bdf51e50fc8e0e13f2f3a27546")


def context01441_profile(profile) -> bool:
    """Reject malformed marked profiles before any provider/contract early exit."""
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    if "// rsi-explicit-pinned-codex-xhigh-context01441-" in source:
        if (not _raw_identity(profile) or source.count(XHIGH_MARKER) != 1
                or source.count("// rsi-explicit-pinned-codex-xhigh-context01441-") != 1
                or RAW_MEDIUM_MARKER in source
                or "// rsi-explicit-pinned-codex-medium-context01441-" in source
                or "// rsi-explicit-pinned-codex-high-context01441-" in source
                or source.count(CONTEXT_PARAMETER_SPEC) != 1 or source.count(_CONTEXT_ANCHOR) != 1
                or any(value in source for value in _OTHER_MARKER_PREFIXES)
                or profile.model_runtime.model_request_parameters not in (XHIGH_PARAMETERS, LOW_PARAMETERS)):
            raise ValueError("raw0.144.1 XHIGH context profile identity differs")
        return True
    if "// rsi-explicit-pinned-codex-high-context01441-" in source:
        if (not _raw_identity(profile) or source.count(HIGH_MARKER) != 1
                or source.count("// rsi-explicit-pinned-codex-high-context01441-") != 1
                or RAW_MEDIUM_MARKER in source
                or "// rsi-explicit-pinned-codex-medium-context01441-" in source
                or source.count(CONTEXT_PARAMETER_SPEC) != 1 or source.count(_CONTEXT_ANCHOR) != 1
                or any(value in source for value in _OTHER_MARKER_PREFIXES)
                or profile.model_runtime.model_request_parameters not in (HIGH_PARAMETERS, LOW_PARAMETERS)):
            raise ValueError("raw0.144.1 HIGH context profile identity differs")
        return True
    raw_context = ((profile.model_runtime.requested_model_id == "gpt-5.6-sol" or RAW_MEDIUM_MARKER in source)
        and (CONTEXT_PARAMETER_SPEC in source or any(
            item.name == "reasoning_context" for item in profile.model_runtime.model_request_parameters)))
    if "// rsi-explicit-pinned-codex-medium-context01441-" not in source and not raw_context:
        return False
    if (not _raw_identity(profile) or source.count(MARKER) != 1
            or source.count("// rsi-explicit-pinned-codex-medium-context01441-") != 1
            or source.count(RAW_MEDIUM_MARKER) != 1
            or source.count(CONTEXT_PARAMETER_SPEC) != 1 or source.count(_CONTEXT_ANCHOR) != 1
            or any(value in source for value in _OTHER_MARKER_PREFIXES)
            or profile.model_runtime.model_request_parameters not in (PARAMETERS, LOW_PARAMETERS)):
        raise ValueError("raw0.144.1 context profile identity differs")
    return True


def xhigh_context01441_profile(profile) -> bool:
    """One distinct XHIGH marker; actual effort is separate from neutral HIGH."""
    return context01441_profile(profile) and profile.sidecar_program.server_source.count(XHIGH_MARKER) == 1


def context01441_diagnostic_parameters(profile):
    if not context01441_profile(profile):
        return None
    return (XHIGH_PARAMETERS if xhigh_context01441_profile(profile)
            else HIGH_PARAMETERS if high_context01441_profile(profile) else PARAMETERS)


def high_context01441_profile(profile) -> bool:
    """One distinct HIGH marker; validate malformed family members first."""
    return context01441_profile(profile) and profile.sidecar_program.server_source.count(HIGH_MARKER) == 1


def context01441_diagnostic_effort(profile):
    if not context01441_profile(profile):
        return None
    return (LearningPhaseEffort.HIGH if xhigh_context01441_profile(profile) or high_context01441_profile(profile)
            else LearningPhaseEffort.MEDIUM)


def mark_xhigh_context01441_profile(profile):
    """Derive XHIGH only from the original raw HIGH, never the MED converter."""
    if (not _raw_identity(profile)
            or profile.model_runtime.model_request_parameters != RAW_HIGH_PARAMETERS):
        raise ValueError("raw0.144.1 XHIGH context requires the original raw HIGH profile")
    source = profile.sidecar_program.server_source
    if (source.count(_CONTEXT_ANCHOR) != 1 or "reasoning_context" in source
            or RAW_MEDIUM_MARKER in source
            or "// rsi-explicit-pinned-codex-medium-context01441-" in source
            or "// rsi-explicit-pinned-codex-high-context01441-" in source
            or "// rsi-explicit-pinned-codex-xhigh-context01441-" in source
            or any(value in source for value in _OTHER_MARKER_PREFIXES)):
        raise ValueError("raw0.144.1 XHIGH context sidecar anchor or marker differs")
    source = XHIGH_MARKER + source.replace(_CONTEXT_ANCHOR, CONTEXT_PARAMETER_SPEC + _CONTEXT_ANCHOR, 1)
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = replace(profile.model_runtime, model_request_parameters=XHIGH_PARAMETERS)
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    derived = ProductionGatewayProfile(**values)
    xhigh_context01441_profile(derived)
    return derived


def mark_high_context01441_profile(profile):
    """Derive HIGH only from the original raw HIGH, never the MED converter."""
    if (not _raw_identity(profile)
            or profile.model_runtime.model_request_parameters != RAW_HIGH_PARAMETERS):
        raise ValueError("raw0.144.1 HIGH context requires the original raw HIGH profile")
    source = profile.sidecar_program.server_source
    if (source.count(_CONTEXT_ANCHOR) != 1 or "reasoning_context" in source
            or RAW_MEDIUM_MARKER in source
            or "// rsi-explicit-pinned-codex-medium-context01441-" in source
            or "// rsi-explicit-pinned-codex-high-context01441-" in source
            or any(value in source for value in _OTHER_MARKER_PREFIXES)):
        raise ValueError("raw0.144.1 HIGH context sidecar anchor or marker differs")
    source = HIGH_MARKER + source.replace(_CONTEXT_ANCHOR, CONTEXT_PARAMETER_SPEC + _CONTEXT_ANCHOR, 1)
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = replace(profile.model_runtime, model_request_parameters=HIGH_PARAMETERS)
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    derived = ProductionGatewayProfile(**values)
    high_context01441_profile(derived)
    return derived


def mark_context01441_profile(profile):
    """Derive exact4 only from the original rawMED offline profile."""
    if (not _raw_identity(profile)
            or profile.model_runtime.model_request_parameters != RAW_PARAMETERS):
        raise ValueError("raw0.144.1 context requires the original rawMED profile")
    source = profile.sidecar_program.server_source
    if (source.count(RAW_MEDIUM_MARKER) != 1 or source.count(_CONTEXT_ANCHOR) != 1
            or "reasoning_context" in source
            or "// rsi-explicit-pinned-codex-medium-context01441-" in source
            or any(value in source for value in _OTHER_MARKER_PREFIXES)):
        raise ValueError("raw0.144.1 context sidecar anchor or marker differs")
    source = MARKER + source.replace(_CONTEXT_ANCHOR, CONTEXT_PARAMETER_SPEC + _CONTEXT_ANCHOR, 1)
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["model_runtime"] = replace(profile.model_runtime, model_request_parameters=PARAMETERS)
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    derived = ProductionGatewayProfile(**values)
    context01441_profile(derived)
    return derived


def require_context01441_phase(profile, learning_phase, probe_effort):
    if not context01441_profile(profile):
        return False
    if type(learning_phase) is not LearningWorkPhase or type(probe_effort) is not LearningPhaseEffort:
        raise ValueError("raw0.144.1 context phase types differ")
    diagnostic_effort = context01441_diagnostic_effort(profile)
    diagnostic_parameters = context01441_diagnostic_parameters(profile)
    expected = {(LearningWorkPhase.DIAGNOSTIC, diagnostic_effort): diagnostic_parameters,
                (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW): LOW_PARAMETERS}
    if (learning_phase, probe_effort) not in expected or profile.model_runtime.model_request_parameters != expected[(learning_phase, probe_effort)]:
        raise ValueError("raw0.144.1 context admits only diagnostic " + diagnostic_effort.value + " or static capture low")
    return True


def require_context01441_process(request, profile, probe_effort, learning_phase):
    if not require_context01441_phase(profile, learning_phase, probe_effort):
        return
    arguments = request.arguments
    if "--" not in arguments:
        raise ValueError("raw0.144.1 context requires the public prompt delimiter")
    head = arguments[:arguments.index("--")]
    model_slots = [i for i, value in enumerate(head) if value == "--model"]
    effort_slots = [i for i, value in enumerate(head) if "model_reasoning_effort" in value]
    if (len(model_slots) != 1 or model_slots[0] + 1 >= len(head)
            or head[model_slots[0] + 1] != "gpt-5.6-sol"
            or any(value.startswith(("--model=", "-m")) for value in head)
            or len(effort_slots) != 1 or effort_slots[0] == 0
            or head[effort_slots[0] - 1] != "--config"
            or head[effort_slots[0]] != f'model_reasoning_effort="{probe_effort.value}"'):
        raise ValueError("raw0.144.1 context requires unique original model and effort slots")


def require_context01441_config(config):
    if config.get("profile_id") not in (PROFILE_ID, HIGH_PROFILE_ID, XHIGH_PROFILE_ID):
        return
    numbers = {"source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
               "evaluation_seconds": 120, "source_attempts": 2}
    if (any(type(config.get(key)) is not int or config[key] != value for key, value in numbers.items())
            or config.get("source_trace", False) is not False
            or any(key in config for key in ("source_package", "task_environment", "agent_policy",
                "native_client", "native_client_solver_lock", "declared_edges"))
            or type(config.get("cells")) is not list or not config["cells"]
            or any(type(row) is not dict or row.get("role") != "calibration" or row.get("arm") != "none"
                or row.get("scenario_id") != "swe-context-sympy-10" or row.get("task_id") != "rel-19484"
                or any(key in row for key in ("memory", "memory_control")) for row in config["cells"])):
        raise ValueError("raw0.144.1 context requires fixed NONE-only calibration cells")
    from agent_memory_lab.experiment_orchestrator.memory_probe_environment import DEFAULT_PROBE_SOLVER_LOCK
    if hashlib.sha256(DEFAULT_PROBE_SOLVER_LOCK.read_bytes()).hexdigest() != LOCK_SHA256:
        raise ValueError("raw0.144.1 context default solver lock differs")


def require_context01441_runtime(profile, agent_runtime, *, plan, success_capture,
                                diagnostic_idle_seconds=None, native_client_id=None):
    if not context01441_profile(profile):
        return
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    from agent_memory_lab.models.hook_dispatch import HookCadenceEffectEvidence
    image, agent = agent_runtime.image, agent_runtime.agent
    hook = getattr(agent, "_hook_cadence_effect_evidence", None)
    expected_effort = context01441_diagnostic_effort(profile)
    expected_parameters = context01441_diagnostic_parameters(profile)
    if (profile.model_runtime.model_request_parameters != expected_parameters
            or plan.agent_id != "codex" or plan.reader_effort != expected_effort.value
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.source_max_attempts,
                plan.evaluation_timeout_seconds) != (900, 900, 2, 120)
            or (diagnostic_idle_seconds is not None and diagnostic_idle_seconds != 800)
            or success_capture is not False or native_client_id is not None
            or agent_runtime.coding_agent_id != "codex" or agent_runtime.provider_id != "codex"
            or agent_runtime.model_id != "gpt-5.6-sol"
            or type(image) is not TrustedContainerImageAdmission or image.image_content_id != IMAGE_ID
            or image.image_reference != "agent-memory-lab-memory-probe-solver@" + IMAGE_ID
            or image.platform != "linux/arm64"
            or tuple((v.cli_id, str(v.executable_path), v.version) for v in image.cli_versions)
               != (("claude", "/usr/local/bin/claude", "2.1.185 (Claude Code)"),
                   ("codex", "/usr/local/bin/codex", CLI_VERSION))
            or type(agent) is not CodexCodingAgent or agent._executable != "/usr/local/bin/codex"
            or agent._model != "gpt-5.6-sol" or agent._externally_sandboxed is not True
            or type(hook) is not HookCadenceEffectEvidence or hook.evidence_id != "codex-live-hooks-v1"
            or hook.provider_id != "codex" or hook.native_hook_contract_version != "codex-cli-0.144.1-hooks"
            or hook.content_sha256 != "dd23c130a743ecc4baf7f4c9879cd66369c009078bc9ffa32a72d75cb408cbba"):
        raise ValueError("raw0.144.1 context image, frozen actor or NONE plan differs")


def require_context01441_execution(profile, *, task, source, memory, memory_text,
        success_capture, allow_source_memory, delivery, native_client_id, agent_wrapper, public_solver_hint):
    if not context01441_profile(profile):
        return
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
    if (type(task) is not ProbeTask or task.scenario_id != "swe-context-sympy-10" or task.coding_task_id != "rel-19484"
            or source is not False or memory is not None or memory_text is not None
            or success_capture is not False or allow_source_memory is not False
            or native_client_id is not None or public_solver_hint is not None
            or getattr(agent_wrapper, "agent_policy_id", None) is not None):
        raise ValueError("raw0.144.1 context source, memory, policy or task execution is unsupported")
    if delivery is not None:
        from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeTimingDelivery, ProbeReadTiming
        if (type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
                or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
            raise ValueError("raw0.144.1 context admits only prompt-neutral task-start NONE")


def require_context01441_provenance(profile, scenario, catalog):
    if not context01441_profile(profile):
        return
    from agent_memory_lab.models.benchmark import RepositoryScenario
    from agent_memory_lab.experiment_orchestrator.formal_admission import FormalEvaluatorCatalog
    from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import probe_task_content_sha256
    # The existing opaque projection digest commits original guards/selectors and
    # invocation semantics; no selector/guard body is exposed by this check.
    if (type(scenario) is not RepositoryScenario or type(catalog) is not FormalEvaluatorCatalog
            or scenario.scenario_id != "memory-probe-v1-swe-context-sympy-10-rel-19484"
            or scenario.source_revision != SOURCE_REVISION or len(scenario.coding_tasks) != 1
            or scenario.coding_tasks[0].coding_task_id != "rel-19484"
            or probe_task_content_sha256(scenario) != PROJECTION_SHA256
            or catalog.content_sha256 != CATALOG_SHA256 or catalog.evaluator_id != "swebench"
            or catalog.configuration_sha256 != EVALUATOR_CONFIGURATION_SHA256):
        raise ValueError("raw0.144.1 context original task projection or evaluator commitment differs")
