"""Finite HIGH client boundaries; prepared offline checks, no provider credentials."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    apply_pandas_process_policy, sol61_medium_profile, sol61_high_profile,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.agent import AgentCapability, AgentProcessRequest, StartCodingTaskSessionRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_memory_probe_runtime import plan
from tests.unit.test_rsi_codex01591_none import _config, _image
from tests.unit.test_rsi_codex01591_parameters import _check_envelopes, _payload
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_sol61_medium_profile import _rehashed
from tools.rsi_memory_study.profiles import build_rsi_profile
from tools.rsi_memory_study.run_stage import validate_config


def _high_config():
    config = _config()
    config.update(profile_id=client.HIGH_PROFILE_ID, native_client=client.HIGH_CLIENT_ID)
    return config


def _high(tmp_path):
    return build_rsi_profile(_base(tmp_path, client.HIGH_PROFILE_ID), client.HIGH_PROFILE_ID)


def _runtime(tmp_path, *, version=client.CLI_VERSION):
    return FormalAgentRuntime("codex", "codex", "gpt-5.6-sol", (), CodexCodingAgent(),
                              _image(tmp_path, version=version))


def _source(profile, source):
    return _rehashed(profile, sidecar_program=GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))


def test_high_pair_is_finite_and_does_not_relabel_medium_configuration():
    medium = _config(); high = _high_config()
    validate_config(medium); validate_config(high)
    assert medium["profile_id"] == client.PROFILE_ID and medium["native_client"] == client.CLIENT_ID
    assert high["profile_id"] != medium["profile_id"] and high["native_client"] != medium["native_client"]


@pytest.mark.parametrize("damage", ["medium_client", "medium_profile", "old_high", "missing_client",
    "missing_lock", "arbitrary_client", "source", "reader_cell_role", "memory", "trace", "environment", "idle"])
def test_high_config_fails_closed_before_runtime_for_crossed_identity_or_scope(damage):
    config = _high_config()
    if damage == "medium_client": config["native_client"] = client.CLIENT_ID
    elif damage == "medium_profile": config["profile_id"] = client.PROFILE_ID
    elif damage == "old_high": config["profile_id"] = "codex-sol61-high"
    elif damage == "missing_client": del config["native_client"]
    elif damage == "missing_lock": del config["native_client_solver_lock"]
    elif damage == "arbitrary_client": config["native_client"] = "codex01591-latest"
    elif damage == "source": config["cells"][0]["role"] = "source"
    elif damage == "reader_cell_role": config["cells"][0]["role"] = "reader"
    elif damage == "memory": config["cells"][0]["memory"] = {}
    elif damage == "trace": config["source_trace"] = True
    elif damage == "environment": config["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/x.json", "sha256": "a" * 64}
    else: config["idle_seconds"] = 799
    with pytest.raises(ValueError): validate_config(config)


def test_high_profile_preserves_old_medium_and_adds_only_effort_to_distinct_declaration(tmp_path):
    high = _high(tmp_path)
    medium = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID)
    legacy = build_rsi_profile(_base(tmp_path, "codex-sol61-high"), "codex-sol61-high")
    expected = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "high", "verbosity": "low"}
    assert dict((p.name, p.value) for p in high.diagnostic_profile().model_runtime.model_request_parameters) == expected
    assert high.diagnostic_profile().model_runtime.model_request_parameters == client.HIGH_CLIENT_PARAMETERS
    assert medium.diagnostic_profile().model_runtime.model_request_parameters == client.CLIENT_PARAMETERS
    assert high.plan_diagnostic_effort == "high"
    assert high.metadata()["expected_capture_wire"] is None and high.metadata()["inline_capture_supported"] is False
    assert high.metadata()["native_client_requirement"] == client.CLI_VERSION
    assert high.gateway_profile.attempt_gateway_policy == medium.gateway_profile.attempt_gateway_policy == legacy.gateway_profile.attempt_gateway_policy
    assert high.gateway_profile.oauth_bootstrap_gateway_policy == legacy.gateway_profile.oauth_bootstrap_gateway_policy
    expected_source = client.HIGH_CLIENT_MARKER + legacy.gateway_profile.sidecar_program.server_source.replace(
        client._CONTEXT_SPEC_ANCHOR, client.CONTEXT_PARAMETER_SPEC + client._CONTEXT_SPEC_ANCHOR, 1)
    assert high.gateway_profile.sidecar_program.server_source == expected_source
    assert client.CLIENT_MARKER not in expected_source
    assert sol61_high_profile(high.diagnostic_profile()) and not sol61_medium_profile(high.diagnostic_profile())
    phases = build_learning_gateway_phase_profiles(high.gateway_profile)
    assert {p.name: p.value for p in phases.capture.model_runtime.model_request_parameters} == {**expected, "reasoning_effort": "low"}
    assert {p.name: p.value for p in legacy.diagnostic_profile().model_runtime.model_request_parameters} == {"parallel_tool_calls": False, "reasoning_effort": "high"}


def test_high_bound_native_argv_preserves_prompt_cwd_env_and_tool_authority(tmp_path):
    frozen = _runtime(tmp_path)
    resolved = _high(tmp_path)
    bound, metadata = client.bind_none_client_agent(frozen, resolved.gateway_profile,
        client_id=client.HIGH_CLIENT_ID, success_capture=False, reader_effort="high")
    assert metadata["client_id"] == client.HIGH_CLIENT_ID and metadata["profile_id"] == client.HIGH_PROFILE_ID
    assert metadata["image_content_id"] == frozen.image.image_content_id
    assert metadata["hook_support"] == metadata["capture_support"] == metadata["memory_support"] == "unsupported_unqualified"
    assert bound.image is frozen.image and bound.agent is not frozen.agent
    assert AgentCapability.HOOKS not in bound.agent.capabilities and AgentCapability.TOOLS in bound.agent.capabilities
    prompt = 'PUBLIC fixture effort="medium"; preserve every character'
    session = bound.agent.start_coding_task_session(StartCodingTaskSessionRequest("run", "scenario", "rel-19484", 1, prompt))
    raw = session._build_arguments(prompt)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
    request = AgentProcessRequest((raw[0], *gateway, *raw[1:]),
        working_directory=PurePosixPath("nested/nondefault/repo"), environment=(("PUBLIC_FIXTURE", "same"),))
    actual = apply_pandas_process_policy(request, resolved.diagnostic_profile(), LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    assert actual.working_directory == request.working_directory and actual.environment == request.environment
    assert actual.arguments[-2:] == ("--", prompt)
    head = actual.arguments[:actual.arguments.index("--")]
    assert head[head.index("--model") + 1] == "gpt-6.1-sol"
    assert head.count('model_reasoning_effort="high"') == 1 and 'model_reasoning_effort="medium"' not in head
    assert "workspace-write" in head and "never" in head and "--ignore-user-config" in head
    assert not any("features.hooks" in part for part in head)


@pytest.mark.parametrize("client_id,profile_id,effort", [
    ("codex01591-none-v1", "codex-sol61-high-cli01591", "medium"),
    ("codex01591-high-none-v1", "codex-sol61-medium-cli01591", "high"),
    ("codex01591-high-none-v1", "codex-sol61-high-cli01591", "medium"),
    ("codex01591-none-v1", "codex-sol61-medium-cli01591", "high"),
    ("codex01591-high-none-v1", "codex-sol61-high", "high"),
    ("codex01591-high-none-v1", "codex-sol61-high-cli01591", "low"),
])
def test_crossed_native_pair_profile_or_effort_never_inherits_binding(tmp_path, client_id, profile_id, effort):
    profile = build_rsi_profile(_base(tmp_path, profile_id), profile_id).gateway_profile
    with pytest.raises(ValueError):
        client.bind_none_client_agent(_runtime(tmp_path), profile, client_id=client_id,
                                     success_capture=False, reader_effort=effort)


def test_high_wrong_cli_version_is_not_admitted(tmp_path):
    with pytest.raises(ValueError):
        client.bind_none_client_agent(_runtime(tmp_path, version="codex-cli 0.144.1"), _high(tmp_path).gateway_profile,
            client_id=client.HIGH_CLIENT_ID, success_capture=False, reader_effort="high")


@pytest.mark.parametrize("damage", ["medium_marker", "mixed_markers", "duplicate_marker", "no_marker", "xhigh_marker",
    "context_missing", "verbosity_missing", "context_auto", "verbosity_high", "effort_medium"])
def test_high_identity_requires_exact_marker_and_all_four_parameters(tmp_path, damage):
    profile = _high(tmp_path).gateway_profile
    with pytest.raises(ValueError):
        source = profile.sidecar_program.server_source
        if damage == "medium_marker": source = source.replace(client.HIGH_CLIENT_MARKER, client.CLIENT_MARKER, 1)
        elif damage == "mixed_markers": source = client.CLIENT_MARKER + source
        elif damage == "duplicate_marker": source = client.HIGH_CLIENT_MARKER + source
        elif damage == "no_marker": source = source.replace(client.HIGH_CLIENT_MARKER, "", 1)
        elif damage == "xhigh_marker": source = "// rsi-explicit-sol61-xhigh-v1\n" + source
        if damage.endswith("marker") or damage == "mixed_markers":
            bad = _source(profile, source)
        else:
            name = "reasoning_context" if damage.startswith("context_") else "verbosity" if damage.startswith("verbosity_") else "reasoning_effort"
            parameters = tuple(p for p in profile.model_runtime.model_request_parameters if not (damage.endswith("missing") and p.name == name))
            if not damage.endswith("missing"):
                value = {"context_auto": "auto", "verbosity_high": "high", "effort_medium": "medium"}[damage]
                parameters = tuple(ModelRequestParameter(p.name, value) if p.name == name else p for p in parameters)
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=parameters))
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=client.HIGH_CLIENT_ID,
                                     success_capture=False, reader_effort="high")


def test_high_envelope_requires_full_four_values_and_never_rewrites_client_payload(tmp_path):
    profile = _high(tmp_path).diagnostic_profile()
    payload = _payload(); payload["reasoning"]["effort"] = "high"
    invalid = []
    for name, value in [("effort", "medium"), ("context", "auto")]:
        bad = deepcopy(payload); bad["reasoning"][name] = value; invalid.append(bad)
    bad = deepcopy(payload); del bad["text"]["verbosity"]; invalid.append(bad)
    bad = deepcopy(payload); bad["parallel_tool_calls"] = True; invalid.append(bad)
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, profile.model_runtime, [payload, *invalid])
    assert result["runtime_valid"] is True and result["accepted"] == [True, False, False, False, False]
    assert result["payloads_unchanged"] is True and result["normalized_payloads"] == [payload, *invalid]


@pytest.mark.parametrize("phase,effort", [(LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH)])
def test_high_process_policy_rejects_other_phase_tiers(tmp_path, phase, effort):
    request = AgentProcessRequest(("codex", "exec", "--model", "gpt-5.6-sol", "--", "unchanged"))
    with pytest.raises(ValueError): apply_pandas_process_policy(request, _high(tmp_path).diagnostic_profile(), effort, phase)


@pytest.mark.parametrize("role,capture", [("source", False), ("writer", False), ("source", True), ("reader", True)])
def test_high_factory_rejects_nonreader_or_capture(tmp_path, role, capture):
    with pytest.raises(ValueError): build_rsi_profile(_base(tmp_path, client.HIGH_PROFILE_ID), client.HIGH_PROFILE_ID,
                                                   role=role, inline_capture=capture)


@pytest.mark.parametrize("damage", ["source", "memory", "text", "capture", "source_memory", "task", "timing", "suffix"])
def test_high_unsupported_execution_stops_before_workspace_creation(tmp_path, damage):
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.native_client_id = client.HIGH_CLIENT_ID; backend.success_capture = False; backend.public_solver_hint = None
    args = dict(task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=False, memory=None, memory_text=None,
        allow_source_memory=False, delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix=""))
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


class _GuardReached(Exception):
    pass


@pytest.mark.parametrize("client_id,effort,valid", [("codex01591-high-none-v1", "high", True),
    ("codex01591-none-v1", "medium", True), ("codex01591-high-none-v1", "medium", False),
    ("codex01591-none-v1", "high", False), ("arbitrary-client", "high", False)])
def test_backend_and_study_use_same_finite_pair_guard_before_activation(tmp_path, monkeypatch, client_id, effort, valid):
    def reached(): raise _GuardReached()
    monkeypatch.setattr(runtime, "load_frozen_learning_runtime", reached)
    expected = _GuardReached if valid else ValueError
    with pytest.raises(expected):
        runtime.ProductionProbeBackend(replace(plan(), reader_effort=effort),
            native_client_id=client_id, success_capture=False)
    class Output:
        def resolve(self): raise _GuardReached()
    with pytest.raises(expected):
        Study(Output(), native_client_id=client_id, reader_effort=effort,
              success_capture=False, solver_lock=tmp_path / "synthetic-explicit-lock.json")


def test_high_marker_cannot_enter_unbound_old_backend(tmp_path, monkeypatch):
    profile = _high(tmp_path).gateway_profile
    def forbidden_ready(): pytest.fail("OAuth readiness was reached")
    fake = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id="codex"),),
        execution_environment_runtime=SimpleNamespace(construction_spec=SimpleNamespace(gateway_profiles=(profile,)),
            _build_project_oauth_keychain_store=forbidden_ready))
    monkeypatch.setattr(runtime, "load_frozen_learning_runtime", lambda: fake)
    with pytest.raises(ValueError, match="separately admitted native client"):
        runtime.ProductionProbeBackend(plan(), success_capture=False)
