"""Finite 0.159.1 XHIGH adapter checks; no real provider or native qualification."""
from copy import deepcopy
from dataclasses import replace
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    apply_pandas_process_policy, sol61_medium_profile, sol61_high_profile, sol61_xhigh_profile,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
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


def _xhigh(tmp_path):
    return build_rsi_profile(_base(tmp_path, client.XHIGH_PROFILE_ID), client.XHIGH_PROFILE_ID)


def _xhigh_config():
    config = _config(); config.update(profile_id=client.XHIGH_PROFILE_ID, native_client=client.XHIGH_CLIENT_ID)
    return config


def _valid_high_argv():
    raw = ("codex", "exec", "--model", "gpt-5.6-sol", "--", "unchanged public input")
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
    return AgentProcessRequest((raw[0], *gateway, *raw[1:]),
        working_directory=PurePosixPath("nondefault/nested/repo"), environment=(("PUBLIC_FIXTURE", "same"),))


def test_xhigh_is_a_distinct_none_configuration_with_same_fixed_budget():
    c = _xhigh_config(); validate_config(c); validate_config(_config())
    assert (c["reader_seconds"], c["idle_seconds"], c["evaluation_seconds"]) == (900, 800, 120)
    assert c["cells"][0]["role"] == "calibration" and c["cells"][0]["arm"] == "none"
    assert client.none_client_plan_matches(client.XHIGH_CLIENT_ID, "high")
    assert not client.none_client_plan_matches(client.XHIGH_CLIENT_ID, "xhigh")


@pytest.mark.parametrize("damage", ["medium_client", "high_client", "medium_profile", "high_profile", "old_xhigh",
    "missing_client", "arbitrary_client", "source", "reader_role", "memory", "capture_arm", "trace", "environment", "idle"])
def test_xhigh_config_requires_its_exact_pair_and_none_scope(damage):
    c = _xhigh_config()
    if damage == "medium_client": c["native_client"] = client.CLIENT_ID
    elif damage == "high_client": c["native_client"] = client.HIGH_CLIENT_ID
    elif damage == "medium_profile": c["profile_id"] = client.PROFILE_ID
    elif damage == "high_profile": c["profile_id"] = client.HIGH_PROFILE_ID
    elif damage == "old_xhigh": c["profile_id"] = "codex-sol61-xhigh"
    elif damage == "missing_client": del c["native_client"]
    elif damage == "arbitrary_client": c["native_client"] = "arbitrary-client"
    elif damage == "source": c["cells"][0]["role"] = "source"
    elif damage == "reader_role": c["cells"][0]["role"] = "reader"
    elif damage == "memory": c["cells"][0]["memory"] = {}
    elif damage == "capture_arm": c["cells"][0]["arm"] = "matched"
    elif damage == "trace": c["source_trace"] = True
    elif damage == "environment": c["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/x.json", "sha256": "a" * 64}
    else: c["idle_seconds"] = 799
    with pytest.raises(ValueError): validate_config(c)


def test_xhigh_four_parameters_neutral_high_and_derived_low_preserve_medium_high(tmp_path):
    resolved = _xhigh(tmp_path); metadata = resolved.metadata()
    expected = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "xhigh", "verbosity": "low"}
    assert resolved.plan_diagnostic_effort == "high" and resolved.spec.provider_effort == "xhigh"
    assert resolved.diagnostic_profile().model_runtime.model_request_parameters == client.XHIGH_CLIENT_PARAMETERS
    assert metadata["expected_diagnostic_wire"]["parameters"] == expected
    assert "actual effort is the separately declared provider value" in metadata["plan_tier_interpretation"]
    assert metadata["expected_capture_wire"] is None and metadata["inline_capture_supported"] is False
    phases = build_learning_gateway_phase_profiles(resolved.gateway_profile)
    assert sol61_xhigh_profile(phases.diagnostic) and sol61_xhigh_profile(phases.capture)
    assert not sol61_high_profile(phases.diagnostic) and not sol61_medium_profile(phases.diagnostic)
    assert {p.name: p.value for p in phases.capture.model_runtime.model_request_parameters} == {**expected, "reasoning_effort": "low"}
    old = build_rsi_profile(_base(tmp_path, "codex-sol61-xhigh"), "codex-sol61-xhigh")
    expected_source = client.XHIGH_CLIENT_MARKER + old.gateway_profile.sidecar_program.server_source.replace(
        client._CONTEXT_SPEC_ANCHOR, client.CONTEXT_PARAMETER_SPEC + client._CONTEXT_SPEC_ANCHOR, 1)
    assert resolved.gateway_profile.sidecar_program.server_source == expected_source
    for profile_id, marker, parameters in ((client.PROFILE_ID, client.CLIENT_MARKER, client.CLIENT_PARAMETERS),
                                          (client.HIGH_PROFILE_ID, client.HIGH_CLIENT_MARKER, client.HIGH_CLIENT_PARAMETERS)):
        previous = build_rsi_profile(_base(tmp_path, profile_id), profile_id)
        assert previous.diagnostic_profile().model_runtime.model_request_parameters == parameters
        assert previous.gateway_profile.sidecar_program.server_source.count(marker) == 1
        assert client.XHIGH_CLIENT_MARKER not in previous.gateway_profile.sidecar_program.server_source
        assert previous.gateway_profile.attempt_gateway_policy == resolved.gateway_profile.attempt_gateway_policy
        assert previous.gateway_profile.oauth_bootstrap_gateway_policy == resolved.gateway_profile.oauth_bootstrap_gateway_policy


def test_native_high_slot_maps_to_xhigh_once_without_prompt_cwd_environment_or_authority_change(tmp_path):
    frozen = _runtime(tmp_path); resolved = _xhigh(tmp_path)
    bound, binding = client.bind_none_client_agent(frozen, resolved.gateway_profile,
        client_id=client.XHIGH_CLIENT_ID, success_capture=False, reader_effort="high")
    assert binding["client_id"] == client.XHIGH_CLIENT_ID and binding["profile_id"] == client.XHIGH_PROFILE_ID
    assert binding["image_content_id"] == frozen.image.image_content_id and bound.image is frozen.image
    assert AgentCapability.HOOKS not in bound.agent.capabilities and AgentCapability.TOOLS in bound.agent.capabilities
    assert binding["hook_support"] == binding["capture_support"] == binding["memory_support"] == "unsupported_unqualified"
    prompt = 'PUBLIC fixture model_reasoning_effort="high" stays in user input'
    session = bound.agent.start_coding_task_session(StartCodingTaskSessionRequest("run", "scenario", "rel-19484", 1, prompt))
    raw = session._build_arguments(prompt)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
    request = AgentProcessRequest((raw[0], *gateway, *raw[1:]),
        working_directory=PurePosixPath("nondefault/nested/repo"), environment=(("PUBLIC_FIXTURE", "same"),))
    actual = apply_pandas_process_policy(request, resolved.diagnostic_profile(), LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    before = request.arguments[:request.arguments.index("--")]; head = actual.arguments[:actual.arguments.index("--")]
    assert before.count('model_reasoning_effort="high"') == 1
    assert head.count('model_reasoning_effort="xhigh"') == 1 and 'model_reasoning_effort="high"' not in head
    assert head[head.index("--model") + 1] == "gpt-6.1-sol"
    assert actual.arguments[-2:] == ("--", prompt) and actual.working_directory == request.working_directory and actual.environment == request.environment
    assert "workspace-write" in head and "never" in head and "--ignore-user-config" in head
    assert not any("features.hooks" in item for item in head)


@pytest.mark.parametrize("client_id,profile_id,effort,valid", [
    (c, p, e, c == expected) for c in ("codex01591-none-v1", "codex01591-high-none-v1", "codex01591-xhigh-none-v1")
    for p, e, expected in (("codex-sol61-medium-cli01591", "medium", "codex01591-none-v1"),
                           ("codex-sol61-high-cli01591", "high", "codex01591-high-none-v1"),
                           ("codex-sol61-xhigh-cli01591", "high", "codex01591-xhigh-none-v1"))])
def test_all_three_native_identities_are_mutually_exclusive_even_with_same_high_plan(tmp_path, client_id, profile_id, effort, valid):
    profile = build_rsi_profile(_base(tmp_path, profile_id), profile_id).gateway_profile
    args = dict(client_id=client_id, success_capture=False, reader_effort=effort)
    if valid:
        _, metadata = client.bind_none_client_agent(_runtime(tmp_path), profile, **args)
        assert metadata["profile_id"] == profile_id
    else:
        with pytest.raises(ValueError): client.bind_none_client_agent(_runtime(tmp_path), profile, **args)


@pytest.mark.parametrize("damage", ["medium_marker", "high_marker", "mixed_medium", "mixed_high", "duplicate_marker",
    "no_marker", "context_missing", "verbosity_missing", "context_auto", "verbosity_high", "effort_high", "extra_parameter"])
def test_xhigh_profile_binding_rejects_rehashed_identity_and_parameter_drift(tmp_path, damage):
    profile = _xhigh(tmp_path).gateway_profile
    with pytest.raises(ValueError):
        if damage.endswith("marker") or damage.startswith("mixed_"):
            source = profile.sidecar_program.server_source
            if damage == "medium_marker": source = source.replace(client.XHIGH_CLIENT_MARKER, client.CLIENT_MARKER, 1)
            elif damage == "high_marker": source = source.replace(client.XHIGH_CLIENT_MARKER, client.HIGH_CLIENT_MARKER, 1)
            elif damage == "mixed_medium": source = client.CLIENT_MARKER + source
            elif damage == "mixed_high": source = client.HIGH_CLIENT_MARKER + source
            elif damage == "duplicate_marker": source = client.XHIGH_CLIENT_MARKER + source
            else: source = source.replace(client.XHIGH_CLIENT_MARKER, "", 1)
            bad = _source(profile, source)
        else:
            params = profile.model_runtime.model_request_parameters
            name = "reasoning_context" if damage.startswith("context_") else "verbosity" if damage.startswith("verbosity_") else "reasoning_effort"
            if damage.endswith("missing"): params = tuple(p for p in params if p.name != name)
            elif damage == "extra_parameter": params = tuple(sorted((*params, ModelRequestParameter("seed", 1)), key=lambda p: p.name))
            else:
                value = {"context_auto": "auto", "verbosity_high": "high", "effort_high": "high"}[damage]
                params = tuple(ModelRequestParameter(p.name, value) if p.name == name else p for p in params)
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=params))
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=client.XHIGH_CLIENT_ID, success_capture=False, reader_effort="high")


def test_xhigh_wrong_cli_version_does_not_reuse_old_native_evidence(tmp_path):
    with pytest.raises(ValueError):
        client.bind_none_client_agent(_runtime(tmp_path, version="codex-cli 0.144.1"), _xhigh(tmp_path).gateway_profile,
            client_id=client.XHIGH_CLIENT_ID, success_capture=False, reader_effort="high")


def test_xhigh_envelope_strict_full_parameters_and_client_metadata_unchanged(tmp_path):
    profile = _xhigh(tmp_path).diagnostic_profile(); payload = _payload(); payload["reasoning"]["effort"] = "xhigh"
    invalid=[]
    for key,value in (("effort", "high"), ("context", "auto")):
        bad=deepcopy(payload);bad["reasoning"][key]=value;invalid.append(bad)
    bad=deepcopy(payload);del bad["text"]["verbosity"];invalid.append(bad)
    result=_check_envelopes(tmp_path,profile.sidecar_program.server_source,profile.model_runtime,[payload,*invalid])
    assert result["runtime_valid"] is True and result["accepted"] == [True,False,False,False]
    assert result["payloads_unchanged"] is True and result["normalized_payloads"] == [payload,*invalid]


@pytest.mark.parametrize("phase,effort", [(LearningWorkPhase.DIAGNOSTIC,None),
    (LearningWorkPhase.DIAGNOSTIC,LearningPhaseEffort.LOW), (LearningWorkPhase.DIAGNOSTIC,LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE,LearningPhaseEffort.HIGH)])
def test_xhigh_phase_guard_uses_valid_high_argv_and_rejects_before_process_policy(tmp_path,phase,effort):
    request=_valid_high_argv()
    with pytest.raises(ValueError,match="diagnostic high or capture low"):
        apply_pandas_process_policy(request,_xhigh(tmp_path).diagnostic_profile(),effort,phase)


def test_xhigh_diagnostic_rejects_preinjected_native_xhigh_slot(tmp_path):
    valid=_valid_high_argv()
    bad=replace(valid,arguments=tuple('model_reasoning_effort="xhigh"' if a=='model_reasoning_effort="high"' else a for a in valid.arguments))
    with pytest.raises(ValueError): apply_pandas_process_policy(bad,_xhigh(tmp_path).diagnostic_profile(),LearningPhaseEffort.HIGH,LearningWorkPhase.DIAGNOSTIC)


def test_xhigh_marker_identity_validation_precedes_contract_early_return(tmp_path):
    with pytest.raises(ValueError,match="xhigh profile identity"):
        bad=_rehashed(_xhigh(tmp_path).gateway_profile,profile_contract_id="another-contract")
        apply_pandas_process_policy(_valid_high_argv(),bad,LearningPhaseEffort.HIGH,LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("role,capture",[("source",False),("writer",False),("source",True),("reader",True)])
def test_xhigh_factory_rejects_unsupported_source_writer_capture(tmp_path,role,capture):
    with pytest.raises(ValueError): build_rsi_profile(_base(tmp_path,client.XHIGH_PROFILE_ID),client.XHIGH_PROFILE_ID,role=role,inline_capture=capture)


@pytest.mark.parametrize("damage",["source","memory","text","capture","source_memory","task","timing","suffix"])
def test_xhigh_unsupported_execution_rejected_before_workspace(tmp_path,damage):
    backend=object.__new__(runtime.ProductionProbeBackend)
    backend.native_client_id=client.XHIGH_CLIENT_ID;backend.success_capture=False;backend.public_solver_hint=None
    args=dict(task=ProbeTask("swe-context-sympy-10","rel-19484"),source=False,memory=None,memory_text=None,allow_source_memory=False,
        delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START,"fixture",None),prompt_suffix=""))
    if damage=="source":args["source"]=True
    elif damage=="memory":args["memory"]=object()
    elif damage=="text":args["memory_text"]="forbidden synthetic memory"
    elif damage=="capture":backend.success_capture=True
    elif damage=="source_memory":args["allow_source_memory"]=True
    elif damage=="task":args["task"]=ProbeTask("other","rel-19484")
    elif damage=="timing":args["delivery"]=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.BEFORE_PUBLIC_CHECK,"fixture",None),prompt_suffix="")
    else:args["delivery"]=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START,"fixture",None),prompt_suffix="extra")
    work=tmp_path/"must-not-open"/"work"
    with pytest.raises(ValueError):backend.execute(run_id="fixture",work_root=work,**args)
    assert not work.parent.exists()


class _GuardReached(Exception):pass


@pytest.mark.parametrize("client_id,effort,valid",[("codex01591-xhigh-none-v1","high",True),
    ("codex01591-xhigh-none-v1","medium",False),("arbitrary-client","high",False)])
def test_shared_backend_and_study_admit_only_named_xhigh_high_plan_before_activation(tmp_path,monkeypatch,client_id,effort,valid):
    def reached():raise _GuardReached()
    monkeypatch.setattr(runtime,"load_frozen_learning_runtime",reached)
    expected=_GuardReached if valid else ValueError
    with pytest.raises(expected):runtime.ProductionProbeBackend(replace(plan(),reader_effort=effort),native_client_id=client_id,success_capture=False)
    class Output:
        def resolve(self):raise _GuardReached()
    with pytest.raises(expected):Study(Output(),native_client_id=client_id,reader_effort=effort,success_capture=False,solver_lock=tmp_path/"explicit-lock.json")


def test_unbound_old_backend_rejects_xhigh_marker_before_oauth_readiness(tmp_path,monkeypatch):
    profile=_xhigh(tmp_path).gateway_profile
    def forbidden_ready():pytest.fail("OAuth readiness reached")
    fake=SimpleNamespace(agents=(SimpleNamespace(coding_agent_id="codex"),),execution_environment_runtime=SimpleNamespace(
        construction_spec=SimpleNamespace(gateway_profiles=(profile,)),_build_project_oauth_keychain_store=forbidden_ready))
    monkeypatch.setattr(runtime,"load_frozen_learning_runtime",lambda:fake)
    with pytest.raises(ValueError,match="separately admitted native client"):runtime.ProductionProbeBackend(plan(),success_capture=False)


@pytest.mark.parametrize("profile_id,recognizes",[("codex-sol61-medium-cli01591",sol61_medium_profile),
    ("codex-sol61-high-cli01591",sol61_high_profile)])
def test_xhigh_marker_cannot_bless_or_mix_into_existing_medium_high(tmp_path,profile_id,recognizes):
    profile=build_rsi_profile(_base(tmp_path,profile_id),profile_id).gateway_profile
    with pytest.raises(ValueError):
        bad=_source(profile,client.XHIGH_CLIENT_MARKER+profile.sidecar_program.server_source)
        recognizes(bad)
