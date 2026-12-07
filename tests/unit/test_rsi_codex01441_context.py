"""Versioned raw0.144.1 contract boundaries; no native/provider qualification."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath
import subprocess
import textwrap
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.container_image_admission import ContainerCliVersion
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01441_context as context
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import project_probe_catalog, probe_policies
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeTimingDelivery, ProbeTimingSpec, ProbeReadTiming
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    apply_pandas_process_policy, pandas_runtime_profile, rsi_pinned_medium_runtime_profile,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
from agent_memory_lab.models.agent import (
    AgentCapability, AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessRequest,
    AgentProcessResult, FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.hook_dispatch import HookCadenceEffectEvidence
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.policies import AttemptPolicy
from tests.interface_contract.test_codex_coding_agent import codex_output
from tests.unit.test_memory_probe_runtime import plan
from tests.unit.test_memory_probe_scenarios import _scenario
from tests.unit.test_memory_probe_bindings import _catalog
from tests.unit.test_rsi_codex01591_none import _config
from tests.unit.test_rsi_codex01591_parameters import _check_envelopes
from tests.unit.test_rsi_memory_profiles import _base, _NATIVE_CAPTURE_SCRIPT
from tests.unit.test_rsi_sol61_medium_profile import _rehashed
from tests.unit.test_rsi_codex01591_high_none import _source
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit, _request, _report
from tools.rsi_memory_study.profiles import build_rsi_profile
from tools.rsi_memory_study.run_stage import validate_config


def _resolved(tmp_path):
    return build_rsi_profile(_base(tmp_path, "codex-pinned-low"), context.PROFILE_ID)


def _configuration():
    config = _config()
    config["profile_id"] = context.PROFILE_ID
    del config["native_client"]
    del config["native_client_solver_lock"]
    return config


def _plan():
    return replace(plan(), reader_effort="medium", source_timeout_seconds=900,
        reader_timeout_seconds=900, evaluation_timeout_seconds=120, source_max_attempts=2)


def _frozen_actor(tmp_path, *, version=context.CLI_VERSION, image_id=context.IMAGE_ID, hooks=True):
    cli = (ContainerCliVersion("claude", PurePosixPath("/usr/local/bin/claude"), "2.1.185 (Claude Code)"),
           ContainerCliVersion("codex", PurePosixPath("/usr/local/bin/codex"), version))
    request = replace(_request(), image_reference="agent-memory-lab-memory-probe-solver@" + image_id,
                      expected_cli_versions=cli)
    report = _report()
    report["cli_versions"] = [dict(cli_id=v.cli_id, executable_path=str(v.executable_path), version=v.version) for v in cli]

    class Runner(FakeDockerRunner):
        def __call__(self, command, **kwargs):
            if command[1:3] == ["image", "inspect"]:
                self.calls.append((list(command), dict(kwargs)))
                return subprocess.CompletedProcess(command, 0, image_id + "\tlinux\tarm64\n", "")
            return super().__call__(command, **kwargs)

    image = _admit(tmp_path, Runner(report=report), request=request)
    hook = HookCadenceEffectEvidence("codex-live-hooks-v1", "codex", "codex-cli-0.144.1-hooks",
        "dd23c130a743ecc4baf7f4c9879cd66369c009078bc9ffa32a72d75cb408cbba") if hooks else None
    actor = CodexCodingAgent(executable="/usr/local/bin/codex", model="gpt-5.6-sol",
        externally_sandboxed=True, hook_cadence_effect_evidence=hook)
    return FormalAgentRuntime("codex", "codex", "gpt-5.6-sol", (), actor, image)


def test_distinct_profile_preserves_raw_defaults_actor_and_static_low_contract(tmp_path):
    frozen = _base(tmp_path, "codex-pinned-low")
    old = build_rsi_profile(frozen, "codex-pinned-medium")
    expected_old = pandas_runtime_profile(rsi_pinned_medium_runtime_profile(frozen))
    assert old.gateway_profile == expected_old
    assert old.diagnostic_profile().model_runtime.model_request_parameters == context.RAW_PARAMETERS
    assert context.CONTEXT_PARAMETER_SPEC not in old.gateway_profile.sidecar_program.server_source
    new = _resolved(tmp_path)
    phases = build_learning_gateway_phase_profiles(new.gateway_profile)
    assert phases.diagnostic.model_runtime.model_request_parameters == context.PARAMETERS
    assert phases.capture.model_runtime.model_request_parameters == context.LOW_PARAMETERS
    assert context.context01441_profile(phases.diagnostic) and context.context01441_profile(phases.capture)
    assert phases.diagnostic.attempt_gateway_policy == phases.capture.attempt_gateway_policy == old.gateway_profile.attempt_gateway_policy
    assert new.metadata()["expected_capture_wire"] is None and new.metadata()["inline_capture_supported"] is False
    assert new.metadata()["native_client_requirement"] == context.CLI_VERSION
    actor = _frozen_actor(tmp_path / "actor")
    before = actor.agent
    context.require_context01441_runtime(new.gateway_profile, actor, plan=_plan(),
        success_capture=False, diagnostic_idle_seconds=800, native_client_id=None)
    assert actor.agent is before and AgentCapability.HOOKS in before.capabilities
    policies, learning = probe_policies(_plan(), source=False, diagnostic_idle_seconds=800,
        required_invocation_count=2)
    assert policies.attempt_policy.max_attempts_per_coding_task == 1
    assert policies.attempt_policy.agent_phase_timeout_seconds == 900
    assert learning.learning_policy.diagnostic.no_progress_timeout_seconds == 800


@pytest.mark.parametrize("role,capture", [("source", False), ("writer", False), ("source", True), ("reader", True)])
def test_profile_cannot_be_resolved_as_source_writer_or_capture(tmp_path, role, capture):
    with pytest.raises(ValueError):
        build_rsi_profile(_base(tmp_path, "codex-pinned-low"), context.PROFILE_ID, role=role, inline_capture=capture)


@pytest.mark.parametrize("damage", ["provider", "model", "contract", "context", "extra", "bool_parallel", "marker_missing",
    "marker_duplicate", "marker_version", "spec_duplicate", "raw_marker_missing", "sol_marker", "client_marker"])
def test_rehashed_marked_identity_rejected_at_all_shared_entries(tmp_path, damage):
    profile = _resolved(tmp_path).diagnostic_profile()
    source = profile.sidecar_program.server_source
    for boundary in (context.context01441_profile, build_learning_gateway_phase_profiles,
                     lambda value: LearningGatewayPhaseProfiles(value, value),
                     lambda value: apply_pandas_process_policy(_argv(tmp_path), value,
                        LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)):
        with pytest.raises(ValueError):
            if damage == "provider": changed = _rehashed(profile, coding_agent_id="claude-code", provider=AgentProvider.CLAUDE_CODE)
            elif damage == "model": changed = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol"))
            elif damage == "contract": changed = _rehashed(profile, profile_contract_id="other-contract")
            elif damage in ("context", "bool_parallel", "extra"):
                values = {p.name: p.value for p in context.PARAMETERS}
                if damage == "context": values["reasoning_context"] = "last_turn"
                elif damage == "bool_parallel": values["parallel_tool_calls"] = 0
                else: values["temperature"] = 0
                changed = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                    model_request_parameters=tuple(ModelRequestParameter(k, v) for k, v in sorted(values.items()))))
            else:
                value = {"marker_missing": source.replace(context.MARKER, ""),
                    "marker_duplicate": context.MARKER + source,
                    "marker_version": source.replace(context.MARKER, context.MARKER.replace("-v1", "-v2")),
                    "spec_duplicate": source + context.CONTEXT_PARAMETER_SPEC,
                    "raw_marker_missing": source.replace(context.RAW_MEDIUM_MARKER, ""),
                    "sol_marker": "// rsi-explicit-sol61-medium-v1\n" + source,
                    "client_marker": "// aml-codex01591-none-v1\n" + source}[damage]
                changed = _source(profile, value)
            boundary(changed)


def _argv(tmp_path, effort=LearningPhaseEffort.MEDIUM):
    actual = tmp_path / "benign-workdir"
    actual.mkdir(exist_ok=True)
    gateway = build_codex_probe_gateway_global_arguments("model", effort)
    return AgentProcessRequest(("/usr/local/bin/codex", *gateway, "exec", "--model", "gpt-5.6-sol", "--", "public prompt tail"),
        working_directory=PurePosixPath(actual.relative_to(tmp_path).as_posix()),
        environment=(("PUBLIC_FIXTURE", "preserve-nonempty-value"),))


@pytest.mark.parametrize("damage", ["wrong_high", "wrong_low", "duplicate_effort", "missing_effort", "wrong_model", "duplicate_model"])
def test_process_rejects_ambiguous_original_slots_without_rewriting(tmp_path, damage):
    profile = _resolved(tmp_path).diagnostic_profile()
    request = _argv(tmp_path)
    arguments = request.arguments
    if damage in ("wrong_high", "wrong_low"):
        arguments = tuple(value.replace('model_reasoning_effort="medium"',
            'model_reasoning_effort="high"' if damage == "wrong_high" else 'model_reasoning_effort="low"') for value in arguments)
    elif damage == "duplicate_effort": arguments = (arguments[0], "--config", 'model_reasoning_effort="medium"', *arguments[1:])
    elif damage == "missing_effort":
        index = arguments.index('model_reasoning_effort="medium"'); arguments = (*arguments[:index - 1], *arguments[index + 1:])
    elif damage == "wrong_model": arguments = tuple("other-model" if value == "gpt-5.6-sol" else value for value in arguments)
    else: arguments = (arguments[0], "--model", "gpt-5.6-sol", *arguments[1:])
    wrong = replace(request, arguments=arguments)
    with pytest.raises(ValueError):
        apply_pandas_process_policy(wrong, profile, LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)
    assert wrong.arguments == arguments and wrong.working_directory == request.working_directory and wrong.environment == request.environment


def test_real_public_session_one_call_preserves_original_model_input_and_nonempty_cwd_env(tmp_path):
    profile = _resolved(tmp_path).diagnostic_profile()
    actor = _frozen_actor(tmp_path / "actor").agent
    prompt = 'Harmless public fixture. The text --model other is part of the prompt.'
    session = actor.start_coding_task_session(StartCodingTaskSessionRequest("run", "synthetic", "task", 1, prompt))
    actual = tmp_path / "actual-workdir"; actual.mkdir()
    recorded = []

    class Transport(AgentProcessTransport):
        def execute_agent_process(self, request):
            assert request.arguments[-2:] == ("--", prompt)
            gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.MEDIUM)
            request = replace(request, arguments=(request.arguments[0], *gateway, *request.arguments[1:]),
                working_directory=PurePosixPath(actual.relative_to(tmp_path).as_posix()), environment=(("PUBLIC_FIXTURE", "same"),))
            transformed = apply_pandas_process_policy(request, profile, LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)
            assert transformed.working_directory == request.working_directory and transformed.environment == request.environment
            assert transformed.arguments[-2:] == ("--", prompt)
            head = transformed.arguments[:transformed.arguments.index("--")]
            assert head[head.index("--model") + 1] == "gpt-5.6-sol"
            assert head.count('model_reasoning_effort="medium"') == 1
            recorded.append(transformed)
            return AgentProcessResult(0, codex_output("public-thread"), "")

    transport = Transport()
    result = session.run_agent_phase(AgentPhaseRequest("attempt", prompt,
        AttemptPolicy(max_attempts_per_coding_task=1, agent_phase_timeout_seconds=900)), transport)
    summary = session.finalize(FinalizeCodingTaskSessionRequest("task"), transport)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert summary.agent_session_id == result.agent_session_id and summary.finalized is True
    assert len(recorded) == 1 and AgentCapability.HOOKS in actor.capabilities


@pytest.mark.parametrize("damage", ["task", "source", "memory", "policy", "environment", "native_client", "reader_budget", "idle", "trace"])
def test_context_config_fails_closed_for_non_none_task_or_scope(damage):
    config = _configuration()
    if damage == "task": config["cells"][0]["task_id"] = "other"
    elif damage == "source": config["cells"][0]["role"] = "source"
    elif damage == "memory": config["cells"][0]["memory"] = {}
    elif damage == "policy": config["agent_policy"] = {}
    elif damage == "environment": config["task_environment"] = {}
    elif damage == "native_client": config["native_client"] = "codex01591-none-v1"
    elif damage == "reader_budget": config["reader_seconds"] = 899
    elif damage == "idle": config["idle_seconds"] = 799
    else: config["source_trace"] = True
    with pytest.raises(ValueError): validate_config(config)


def test_config_uses_exact_old_default_lock_and_does_not_admit_another_lock(tmp_path, monkeypatch):
    validate_config(_configuration())
    from agent_memory_lab.experiment_orchestrator import memory_probe_environment
    bad = tmp_path / "wrong-lock.json"; bad.write_text("{}")
    monkeypatch.setattr(memory_probe_environment, "DEFAULT_PROBE_SOLVER_LOCK", bad)
    with pytest.raises(ValueError, match="default solver lock"):
        validate_config(_configuration())


@pytest.mark.parametrize("damage", ["image", "version", "hooks", "idle", "policy", "task", "source", "memory", "capture", "native_client"])
def test_backend_rejects_unsupported_execution_before_workspace_or_activation(tmp_path, damage):
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.profile = _resolved(tmp_path).gateway_profile
    backend.agent_runtime = _frozen_actor(tmp_path / "actor", hooks=damage != "hooks",
        version="codex-cli 0.159.1" if damage == "version" else context.CLI_VERSION,
        image_id="sha256:" + "e" * 64 if damage == "image" else context.IMAGE_ID)
    backend.plan = _plan(); backend.diagnostic_idle_seconds = 799 if damage == "idle" else 800
    backend.native_client_id = "other" if damage == "native_client" else None
    backend.success_capture = damage == "capture"
    backend.agent_wrapper = SimpleNamespace(agent_policy_id="arbitrary") if damage == "policy" else None
    backend.public_solver_hint = None
    work = tmp_path / "must-not-create" / "candidate"
    with pytest.raises(ValueError):
        backend.execute(task=ProbeTask("swe-context-sympy-10", "other" if damage == "task" else "rel-19484"),
            run_id="run", source=damage == "source", memory=object() if damage == "memory" else None,
            memory_text=None, work_root=work)
    assert not work.parent.exists()


def test_provenance_guard_hashes_actual_public_synthetic_projection_and_catalog(tmp_path, monkeypatch):
    profile = _resolved(tmp_path).gateway_profile
    scenario = load_probe_task(_scenario(tmp_path / "scenario", bundled=True), "rel-later")
    scenario = replace(scenario, scenario_id="memory-probe-v1-swe-context-sympy-10-rel-19484",
        source_revision=context.SOURCE_REVISION,
        coding_tasks=(replace(scenario.coding_tasks[0], coding_task_id="rel-19484"),))
    catalog = project_probe_catalog(_catalog(tmp_path / "catalog", scenario), "swe-context-sympy-10", scenario)
    monkeypatch.setattr(context, "PROJECTION_SHA256", probe_task_content_sha256(scenario))
    monkeypatch.setattr(context, "CATALOG_SHA256", catalog.content_sha256)
    monkeypatch.setattr(context, "EVALUATOR_CONFIGURATION_SHA256", catalog.configuration_sha256)
    context.require_context01441_provenance(profile, scenario, catalog)
    for changed_scenario, changed_catalog in (
        (replace(scenario, version="changed-public-fixture"), catalog),
        (replace(scenario, source_revision="other-revision"), catalog),
        (scenario, replace(catalog, content_sha256="d" * 64)),
        (scenario, replace(catalog, configuration_sha256="d" * 64)),
    ):
        with pytest.raises(ValueError): context.require_context01441_provenance(profile, changed_scenario, changed_catalog)


def test_full_context_envelope_is_declared_only_by_versioned_sidecar_and_never_rewritten(tmp_path):
    new = _resolved(tmp_path).diagnostic_profile()
    old = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-pinned-medium").diagnostic_profile()
    payload = {"model": "gpt-5.6-sol", "parallel_tool_calls": False,
        "reasoning": {"effort": "medium", "context": "all_turns"}, "text": {"verbosity": "low"},
        "input": [{"role": "user", "content": "harmless public fixture"}], "stream": True}
    original = deepcopy(payload)
    variants = [payload, deepcopy(payload), deepcopy(payload), deepcopy(payload)]
    del variants[1]["reasoning"]["context"]
    variants[2]["reasoning"]["context"] = "last_turn"
    variants[3]["reasoning"]["context"] = True
    result = _check_envelopes(tmp_path, new.sidecar_program.server_source, new.model_runtime, variants)
    assert result["runtime_valid"] is True and result["accepted"] == [True, False, False, False]
    assert result["payloads_unchanged"] is True and result["normalized_payloads"][0] == original
    # Preserve the historical forwarding fact: old3 ignored this unknown child.
    legacy = _check_envelopes(tmp_path, old.sidecar_program.server_source, old.model_runtime, [payload])
    assert legacy["accepted"] == [True] and legacy["payloads_unchanged"] is True
    assert len(old.model_runtime.model_request_parameters) == 3 and len(new.model_runtime.model_request_parameters) == 4


def test_legacy_native_capture_is_demonstrably_a_lossy_subset_not_complete_inference():
    payload = {"model": "gpt-5.6-sol", "parallel_tool_calls": False,
        "reasoning": {"effort": "medium", "context": "all_turns"}, "text": {"verbosity": "low"}}
    # Execute only the original fixture's pure extraction block, not its server,
    # imports, subprocesses or native CLI. This prevents a mirrored classifier.
    start = _NATIVE_CAPTURE_SCRIPT.index("            parameters={}")
    end = _NATIVE_CAPTURE_SCRIPT.index("            observed.append", start)
    namespace = {"body": payload}
    exec(textwrap.dedent(_NATIVE_CAPTURE_SCRIPT[start:end]), {}, namespace)
    assert namespace["parameters"] == {"parallel_tool_calls": False, "reasoning_effort": "medium", "verbosity": "low"}
    actual = {"parallel_tool_calls": payload["parallel_tool_calls"], "reasoning_context": payload["reasoning"]["context"],
              "reasoning_effort": payload["reasoning"]["effort"], "verbosity": payload["text"]["verbosity"]}
    assert namespace["parameters"] != actual and len(actual) == 4
