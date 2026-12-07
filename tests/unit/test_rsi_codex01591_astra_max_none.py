"""Prospective finite 0.159.1 Astra/MAX tests; no claim of native/tool/capture qualification."""
from copy import deepcopy
from dataclasses import replace
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    ASTRA_MAX_MARKER, apply_pandas_process_policy, pandas_runtime_profile,
    sol61_medium_profile, sol61_high_profile, sol61_xhigh_profile,
    astra_max_profile, astra_medium_runtime_profile,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
from agent_memory_lab.models.agent import AgentCapability, AgentProcessRequest, StartCodingTaskSessionRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_memory_probe_runtime import plan
from tests.unit.test_rsi_codex01591_none import _config
from tests.unit.test_rsi_codex01591_high_none import _runtime, _source
from tests.unit.test_rsi_codex01591_parameters import _check_envelopes, _payload
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_sol61_medium_profile import _rehashed
from tools.rsi_memory_study.profiles import build_rsi_profile
from tools.rsi_memory_study.run_stage import validate_config


IDENTITIES = (
    ("codex01591-none-v1", "codex-sol61-medium-cli01591", "medium"),
    ("codex01591-high-none-v1", "codex-sol61-high-cli01591", "high"),
    ("codex01591-xhigh-none-v1", "codex-sol61-xhigh-cli01591", "high"),
    ("codex01591-max-none-v1", "codex-sol61-max-cli01591", "high"),
    ("codex01591-astra-max-none-v1", "codex-astra-max-cli01591", "high"),
)


def _max_profile(tmp_path):
    return build_rsi_profile(_base(tmp_path, client.ASTRA_MAX_PROFILE_ID), client.ASTRA_MAX_PROFILE_ID)


def _max_config():
    config = _config()
    config.update(profile_id=client.ASTRA_MAX_PROFILE_ID, native_client=client.ASTRA_MAX_CLIENT_ID)
    return config


def _valid_high_argv(tmp_path, prompt="unchanged synthetic public input"):
    actual = tmp_path / "native-workdir"
    actual.mkdir(exist_ok=True)
    cwd = PurePosixPath(actual.relative_to(tmp_path).as_posix())
    raw = ("codex", "exec", "--model", "gpt-5.6-sol", "--", prompt)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
    return AgentProcessRequest((raw[0], *gateway, *raw[1:]), working_directory=cwd,
        environment=(("PUBLIC_FIXTURE", "preserve-benign-nonempty-value"),))


def test_max_is_distinct_with_fixed_budget_and_neutral_high():
    config = _max_config(); validate_config(config); validate_config(_config())
    assert (config["source_seconds"], config["reader_seconds"], config["idle_seconds"], config["evaluation_seconds"]) == (900, 900, 800, 120)
    assert config["cells"][0]["role"] == "calibration" and config["cells"][0]["arm"] == "none"
    assert client.none_client_plan_matches(client.ASTRA_MAX_CLIENT_ID, "high")
    assert not client.none_client_plan_matches(client.ASTRA_MAX_CLIENT_ID, "max")
    assert not client.none_client_plan_matches(client.ASTRA_MAX_CLIENT_ID, "xhigh")


@pytest.mark.parametrize("damage", ["medium_client", "high_client", "xhigh_client", "solmax_client", "medium_profile", "high_profile", "xhigh_profile", "solmax_profile",
    "raw_max", "missing_client", "missing_lock", "arbitrary_client", "source", "writer", "reader_role", "memory", "capture_arm", "trace", "environment", "idle"])
def test_max_config_rejects_crossed_identity_and_unsupported_scope(damage):
    config = _max_config()
    if damage.endswith("client") and damage in ("medium_client", "high_client", "xhigh_client", "solmax_client"):
        config["native_client"] = {"medium_client": client.CLIENT_ID, "high_client": client.HIGH_CLIENT_ID,
                                   "xhigh_client": client.XHIGH_CLIENT_ID, "solmax_client": client.MAX_CLIENT_ID}[damage]
    elif damage in ("medium_profile", "high_profile", "xhigh_profile", "solmax_profile"):
        config["profile_id"] = {"medium_profile": client.PROFILE_ID, "high_profile": client.HIGH_PROFILE_ID,
                                "xhigh_profile": client.XHIGH_PROFILE_ID, "solmax_profile": client.MAX_PROFILE_ID}[damage]
    elif damage == "raw_max": config["profile_id"] = "codex-astra-max"
    elif damage == "missing_client": del config["native_client"]
    elif damage == "missing_lock": del config["native_client_solver_lock"]
    elif damage == "arbitrary_client": config["native_client"] = "codex01591-latest"
    elif damage in ("source", "writer"): config["cells"][0]["role"] = damage
    elif damage == "reader_role": config["cells"][0]["role"] = "reader"
    elif damage == "memory": config["cells"][0]["memory"] = {}
    elif damage == "capture_arm": config["cells"][0]["arm"] = "matched"
    elif damage == "trace": config["source_trace"] = True
    elif damage == "environment": config["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/x.json", "sha256": "a" * 64}
    else: config["idle_seconds"] = 799
    with pytest.raises(ValueError): validate_config(config)


def test_astra_four_parameters_and_fake_low_phase_preserve_four_prior_clients(tmp_path):
    resolved = _max_profile(tmp_path); metadata = resolved.metadata()
    expected = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "max", "verbosity": "low"}
    assert resolved.plan_diagnostic_effort == "high" and resolved.spec.provider_effort == "max"
    assert resolved.diagnostic_profile().model_runtime.model_request_parameters == client.ASTRA_MAX_CLIENT_PARAMETERS
    assert metadata["expected_diagnostic_wire"]["parameters"] == expected
    assert "actual effort is the separately declared provider value" in metadata["plan_tier_interpretation"]
    assert metadata["expected_capture_wire"] is None and metadata["inline_capture_supported"] is False
    phases = build_learning_gateway_phase_profiles(resolved.gateway_profile)
    assert astra_max_profile(phases.diagnostic) and astra_max_profile(phases.capture)
    assert not sol61_medium_profile(phases.diagnostic) and not sol61_high_profile(phases.diagnostic) and not sol61_xhigh_profile(phases.diagnostic)
    # This derived LOW object tests shared static compatibility, not executable/native capture support.
    assert {p.name: p.value for p in phases.capture.model_runtime.model_request_parameters} == {**expected, "reasoning_effort": "low"}
    raw = pandas_runtime_profile(astra_medium_runtime_profile(_base(tmp_path, client.ASTRA_MAX_PROFILE_ID), effort="max"))
    expected_source = client.ASTRA_MAX_CLIENT_MARKER + raw.sidecar_program.server_source.replace(
        client._CONTEXT_SPEC_ANCHOR, client.CONTEXT_PARAMETER_SPEC + client._CONTEXT_SPEC_ANCHOR, 1)
    assert resolved.gateway_profile.sidecar_program.server_source == expected_source
    assert expected_source.count(ASTRA_MAX_MARKER) == 1
    for profile_id, marker, parameters in ((client.PROFILE_ID, client.CLIENT_MARKER, client.CLIENT_PARAMETERS),
            (client.HIGH_PROFILE_ID, client.HIGH_CLIENT_MARKER, client.HIGH_CLIENT_PARAMETERS),
            (client.XHIGH_PROFILE_ID, client.XHIGH_CLIENT_MARKER, client.XHIGH_CLIENT_PARAMETERS),
            (client.MAX_PROFILE_ID, client.MAX_CLIENT_MARKER, client.MAX_CLIENT_PARAMETERS)):
        previous = build_rsi_profile(_base(tmp_path, profile_id), profile_id)
        assert previous.diagnostic_profile().model_runtime.model_request_parameters == parameters
        assert previous.gateway_profile.sidecar_program.server_source.count(marker) == 1
        assert client.ASTRA_MAX_CLIENT_MARKER not in previous.gateway_profile.sidecar_program.server_source
        assert previous.gateway_profile.attempt_gateway_policy == resolved.gateway_profile.attempt_gateway_policy
        assert previous.gateway_profile.oauth_bootstrap_gateway_policy == resolved.gateway_profile.oauth_bootstrap_gateway_policy
    with pytest.raises(ValueError, match="original pinned"):
        astra_medium_runtime_profile(resolved.gateway_profile, effort="max")


@pytest.mark.parametrize("phase,name,value", [("diagnostic", "reasoning_effort", "high"),
    ("capture", "reasoning_effort", "high"), ("capture", "reasoning_context", "current_turn"),
    ("capture", "parallel_tool_calls", True)])
def test_max_phase_pair_rejects_wrong_capture_effort_or_non_effort_parameter_drift(tmp_path, phase, name, value):
    phases = build_learning_gateway_phase_profiles(_max_profile(tmp_path).gateway_profile)
    with pytest.raises(ValueError):
        profile = getattr(phases, phase)
        parameters = tuple(ModelRequestParameter(p.name, value) if p.name == name else p
                           for p in profile.model_runtime.model_request_parameters)
        bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=parameters))
        LearningGatewayPhaseProfiles(diagnostic=bad if phase == "diagnostic" else phases.diagnostic,
                                     capture=bad if phase == "capture" else phases.capture)


def test_native_high_maps_to_max_once_preserving_real_cwd_nonempty_env_prompt_and_authority(tmp_path):
    frozen = _runtime(tmp_path); resolved = _max_profile(tmp_path)
    bound, binding = client.bind_none_client_agent(frozen, resolved.gateway_profile,
        client_id=client.ASTRA_MAX_CLIENT_ID, success_capture=False, reader_effort="high")
    assert binding["client_id"] == client.ASTRA_MAX_CLIENT_ID and binding["profile_id"] == client.ASTRA_MAX_PROFILE_ID
    assert binding["image_content_id"] == frozen.image.image_content_id and bound.image is frozen.image
    assert binding["native_model_slot"] == "existing_trusted_gpt5.6_slot_to_exact_astra_before_spawn"
    assert AgentCapability.HOOKS not in bound.agent.capabilities and AgentCapability.TOOLS in bound.agent.capabilities
    assert binding["hook_support"] == binding["capture_support"] == binding["memory_support"] == "unsupported_unqualified"
    prompt = 'PUBLIC fixture --model gpt-5.6-sol model_reasoning_effort="high" remains unchanged'
    session = bound.agent.start_coding_task_session(StartCodingTaskSessionRequest("run", "scenario", "rel-19484", 1, prompt))
    raw = session._build_arguments(prompt)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
    actual_cwd = tmp_path / "real-agent-cwd"; actual_cwd.mkdir()
    cwd = PurePosixPath(actual_cwd.relative_to(tmp_path).as_posix())
    environment = (("PUBLIC_FIXTURE", "preserve-benign-nonempty-value"),)
    request = AgentProcessRequest((raw[0], *gateway, *raw[1:]), working_directory=cwd, environment=environment)
    actual = apply_pandas_process_policy(request, resolved.diagnostic_profile(), LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    before = request.arguments[:request.arguments.index("--")]; head = actual.arguments[:actual.arguments.index("--")]
    assert before.count('model_reasoning_effort="high"') == 1
    assert head.count('model_reasoning_effort="max"') == 1 and 'model_reasoning_effort="high"' not in head
    assert head.count("--model") == 1 and head[head.index("--model") + 1] == "gpt-6-astra"
    assert actual.arguments[actual.arguments.index("--"):] == ("--", prompt)
    assert actual.working_directory == request.working_directory == cwd != PurePosixPath(".")
    assert actual.environment == request.environment == environment
    assert "workspace-write" in head and "never" in head and "--ignore-user-config" in head
    assert not any("features.hooks" in item for item in head)


@pytest.mark.parametrize("client_id,profile_id,effort,valid", [
    (candidate, profile, effort, candidate == expected) for candidate, _p, _e in IDENTITIES
    for expected, profile, effort in IDENTITIES])
def test_all_five_native_identities_are_mutually_exclusive(tmp_path, client_id, profile_id, effort, valid):
    profile = build_rsi_profile(_base(tmp_path, profile_id), profile_id).gateway_profile
    args = dict(client_id=client_id, success_capture=False, reader_effort=effort)
    if valid:
        _, metadata = client.bind_none_client_agent(_runtime(tmp_path), profile, **args)
        assert metadata["profile_id"] == profile_id and metadata["client_id"] == client_id
    else:
        with pytest.raises(ValueError): client.bind_none_client_agent(_runtime(tmp_path), profile, **args)


@pytest.mark.parametrize("damage", ["medium_marker", "high_marker", "xhigh_marker", "solmax_marker", "mixed_medium", "mixed_high", "mixed_xhigh", "mixed_solmax",
    "duplicate_marker", "no_marker", "raw_marker_missing", "raw_marker_conflict", "context_missing", "verbosity_missing",
    "context_auto", "context_bool", "verbosity_high", "effort_high", "effort_xhigh", "extra_parameter", "duplicate_parameter",
    "model", "provider", "agent", "contract", "parallel_true"])
def test_max_binding_rejects_rehashed_identity_marker_model_provider_and_parameter_drift(tmp_path, damage):
    profile = _max_profile(tmp_path).gateway_profile
    with pytest.raises(ValueError):
        if damage.endswith("marker") or damage.startswith("mixed_") or damage.startswith("raw_marker_"):
            source = profile.sidecar_program.server_source
            replacements = {"medium_marker": client.CLIENT_MARKER, "high_marker": client.HIGH_CLIENT_MARKER,
                            "xhigh_marker": client.XHIGH_CLIENT_MARKER, "solmax_marker": client.MAX_CLIENT_MARKER}
            if damage in replacements: source = source.replace(client.ASTRA_MAX_CLIENT_MARKER, replacements[damage], 1)
            elif damage.startswith("mixed_"):
                source = {"mixed_medium": client.CLIENT_MARKER, "mixed_high": client.HIGH_CLIENT_MARKER,
                          "mixed_xhigh": client.XHIGH_CLIENT_MARKER, "mixed_solmax": client.MAX_CLIENT_MARKER}[damage] + source
            elif damage == "duplicate_marker": source = client.ASTRA_MAX_CLIENT_MARKER + source
            elif damage == "no_marker": source = source.replace(client.ASTRA_MAX_CLIENT_MARKER, "", 1)
            elif damage == "raw_marker_missing": source = source.replace(ASTRA_MAX_MARKER, "", 1)
            else: source = "// rsi-explicit-sol61-xhigh-v1\n" + source
            bad = _source(profile, source)
        elif damage in ("provider", "agent", "contract"):
            bad = _rehashed(profile, **{"provider": {"provider": AgentProvider.CLAUDE_CODE},
                "agent": {"coding_agent_id": "claude-code"}, "contract": {"profile_contract_id": "another-contract"}}[damage])
        elif damage == "model":
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, requested_model_id="gpt-6-sol", resolved_model_id="gpt-6-sol"))
        else:
            params = profile.model_runtime.model_request_parameters
            name = "reasoning_context" if damage.startswith("context_") else "verbosity" if damage.startswith("verbosity_") else "reasoning_effort"
            if damage.endswith("missing"): params = tuple(p for p in params if p.name != name)
            elif damage in ("extra_parameter", "duplicate_parameter"):
                params = tuple(sorted((*params, ModelRequestParameter("seed", 1) if damage == "extra_parameter"
                                      else ModelRequestParameter("reasoning_effort", "max")), key=lambda p: p.name))
            else:
                name, value = {"context_auto": ("reasoning_context", "auto"), "context_bool": ("reasoning_context", True),
                    "verbosity_high": ("verbosity", "high"), "effort_high": ("reasoning_effort", "high"),
                    "effort_xhigh": ("reasoning_effort", "xhigh"), "parallel_true": ("parallel_tool_calls", True)}[damage]
                params = tuple(ModelRequestParameter(p.name, value) if p.name == name else p for p in params)
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=params))
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=client.ASTRA_MAX_CLIENT_ID, success_capture=False, reader_effort="high")


@pytest.mark.parametrize("damage", ["missing", "wrong_low", "wrong_medium", "preinjected_xhigh", "preinjected_max", "duplicate", "joined", "short_config", "wrong_model", "duplicate_model"])
def test_max_accepts_only_the_unique_validated_original_high_native_slot(tmp_path, damage):
    valid = _valid_high_argv(tmp_path); before_prompt = valid.arguments.index("--")
    head = list(valid.arguments[:before_prompt]); tail = valid.arguments[before_prompt:]
    slot = head.index('model_reasoning_effort="high"')
    if damage == "missing": del head[slot - 1:slot + 1]
    elif damage in ("wrong_low", "wrong_medium", "preinjected_xhigh", "preinjected_max"):
        effort = {"wrong_low": "low", "wrong_medium": "medium", "preinjected_xhigh": "xhigh", "preinjected_max": "max"}[damage]
        head[slot] = 'model_reasoning_effort="' + effort + '"'
    elif damage == "duplicate": head[slot + 1:slot + 1] = ["--config", 'model_reasoning_effort="high"']
    elif damage == "joined": head[slot - 1:slot + 1] = ['--config=model_reasoning_effort="high"']
    elif damage == "short_config": head[slot - 1] = "-c"
    elif damage == "wrong_model": head[head.index("--model") + 1] = "gpt-6-astra"
    else: head += ["--model", "gpt-5.6-sol"]
    bad = replace(valid, arguments=(*head, *tail))
    with pytest.raises(ValueError):
        apply_pandas_process_policy(bad, _max_profile(tmp_path).diagnostic_profile(), LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("phase,effort", [(LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW), (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH)])
def test_max_phase_guard_rejects_invalid_phase_effort_with_otherwise_valid_high_argv(tmp_path, phase, effort):
    with pytest.raises(ValueError, match="diagnostic high or capture low"):
        apply_pandas_process_policy(_valid_high_argv(tmp_path), _max_profile(tmp_path).diagnostic_profile(), effort, phase)


def test_max_marker_identity_validation_precedes_legacy_contract_return(tmp_path):
    with pytest.raises(ValueError, match="max profile identity"):
        bad = _rehashed(_max_profile(tmp_path).gateway_profile, profile_contract_id="another-contract")
        apply_pandas_process_policy(_valid_high_argv(tmp_path), bad, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


def test_max_full_envelope_is_strict_and_metadata_is_not_rewritten(tmp_path):
    profile = _max_profile(tmp_path).diagnostic_profile(); payload = _payload(); payload["model"] = "gpt-6-astra"; payload["reasoning"]["effort"] = "max"
    invalid = []
    for key, value in (("effort", "high"), ("effort", "xhigh"), ("context", "auto")):
        bad = deepcopy(payload); bad["reasoning"][key] = value; invalid.append(bad)
    bad = deepcopy(payload); del bad["text"]["verbosity"]; invalid.append(bad)
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, profile.model_runtime, [payload, *invalid])
    assert result["runtime_valid"] is True and result["accepted"] == [True, False, False, False, False]
    assert result["payloads_unchanged"] is True and result["normalized_payloads"] == [payload, *invalid]


def test_max_wrong_cli_version_does_not_inherit_old_native_evidence(tmp_path):
    with pytest.raises(ValueError):
        client.bind_none_client_agent(_runtime(tmp_path, version="codex-cli 0.144.1"), _max_profile(tmp_path).gateway_profile,
            client_id=client.ASTRA_MAX_CLIENT_ID, success_capture=False, reader_effort="high")


@pytest.mark.parametrize("profile_id", [identity[1] for identity in IDENTITIES])
@pytest.mark.parametrize("role,capture", [("source", False), ("writer", False), ("source", True), ("reader", True)])
def test_all_five_native_profiles_keep_source_writer_and_capture_unqualified(tmp_path, profile_id, role, capture):
    with pytest.raises(ValueError): build_rsi_profile(_base(tmp_path, profile_id), profile_id, role=role, inline_capture=capture)


@pytest.mark.parametrize("damage", ["source", "memory", "text", "capture", "source_memory", "task", "timing", "suffix"])
def test_max_unsupported_execution_rejected_before_workspace(tmp_path, damage):
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.native_client_id = client.ASTRA_MAX_CLIENT_ID; backend.success_capture = False; backend.public_solver_hint = None
    args = dict(task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=False, memory=None, memory_text=None, allow_source_memory=False,
        delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix=""))
    if damage == "source": args["source"] = True
    elif damage == "memory": args["memory"] = object()
    elif damage == "text": args["memory_text"] = "forbidden synthetic memory"
    elif damage == "capture": backend.success_capture = True
    elif damage == "source_memory": args["allow_source_memory"] = True
    elif damage == "task": args["task"] = ProbeTask("other", "rel-19484")
    elif damage == "timing": args["delivery"] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.BEFORE_PUBLIC_CHECK, "fixture", None), prompt_suffix="")
    else: args["delivery"] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix="extra")
    work = tmp_path / "must-not-open" / "work"
    with pytest.raises(ValueError): backend.execute(run_id="fixture", work_root=work, **args)
    assert not work.parent.exists()


class _GuardReached(Exception): pass


@pytest.mark.parametrize("client_id,effort,valid", [("codex01591-astra-max-none-v1", "high", True),
    ("codex01591-astra-max-none-v1", "medium", False), ("codex01591-astra-max-none-v1", "max", False), ("arbitrary-client", "high", False)])
def test_shared_backend_and_study_admit_only_named_max_high_plan_before_activation(tmp_path, monkeypatch, client_id, effort, valid):
    def reached(): raise _GuardReached()
    monkeypatch.setattr(runtime, "load_frozen_learning_runtime", reached)
    expected = _GuardReached if valid else ValueError
    with pytest.raises(expected): runtime.ProductionProbeBackend(replace(plan(), reader_effort=effort), native_client_id=client_id, success_capture=False)
    class Output:
        def resolve(self): raise _GuardReached()
    with pytest.raises(expected): Study(Output(), native_client_id=client_id, reader_effort=effort, success_capture=False, solver_lock=tmp_path / "explicit-lock.json")


def test_unbound_old_backend_rejects_max_marker_before_oauth_readiness(tmp_path, monkeypatch):
    profile = _max_profile(tmp_path).gateway_profile
    def forbidden_ready(): pytest.fail("OAuth readiness reached")
    fake = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id="codex"),), execution_environment_runtime=SimpleNamespace(
        construction_spec=SimpleNamespace(gateway_profiles=(profile,)), _build_project_oauth_keychain_store=forbidden_ready))
    monkeypatch.setattr(runtime, "load_frozen_learning_runtime", lambda: fake)
    with pytest.raises(ValueError, match="separately admitted native client"): runtime.ProductionProbeBackend(plan(), success_capture=False)


@pytest.mark.parametrize("client_id,profile_id,_effort", IDENTITIES[:4])
def test_new_max_client_marker_cannot_ride_an_old_client_binding(tmp_path, client_id, profile_id, _effort):
    profile = build_rsi_profile(_base(tmp_path, profile_id), profile_id).gateway_profile
    with pytest.raises(ValueError):
        bad = _source(profile, client.ASTRA_MAX_CLIENT_MARKER + profile.sidecar_program.server_source)
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=client_id, success_capture=False, reader_effort=_effort)
