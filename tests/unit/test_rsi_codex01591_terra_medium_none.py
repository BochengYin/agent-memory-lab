"""Prospective finite Terra01591 checks; not native/account/task qualification.

Prepared only. Fake public transports never invoke a CLI, container or provider.
"""
from copy import deepcopy
from dataclasses import replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    TERRA_MEDIUM_MARKER, apply_pandas_process_policy, require_terra_medium_phase,
    terra_medium_profile, terra_medium_runtime_profile,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
from agent_memory_lab.models.agent import (
    AgentCapability, AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessRequest,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.policies import AttemptPolicy
from tests.unit.test_memory_probe_runtime import plan
from tests.unit.test_rsi_codex01591_high_none import _runtime, _source
from tests.unit.test_rsi_codex01591_none import _config
from tests.unit.test_rsi_codex01591_parameters import _check_envelopes, _payload
from tests.unit.test_rsi_codex_self_review_policy import RecordingTransport
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_sol61_medium_profile import _rehashed
from tools.rsi_memory_study.profiles import build_rsi_profile
from tools.rsi_memory_study.run_stage import validate_config


IDENTITIES = (
    (client.CLIENT_ID, client.PROFILE_ID, "medium"),
    (client.HIGH_CLIENT_ID, client.HIGH_PROFILE_ID, "high"),
    (client.XHIGH_CLIENT_ID, client.XHIGH_PROFILE_ID, "high"),
    (client.MAX_CLIENT_ID, client.MAX_PROFILE_ID, "high"),
    (client.ASTRA_MAX_CLIENT_ID, client.ASTRA_MAX_PROFILE_ID, "high"),
    (client.TERRA_MEDIUM_CLIENT_ID, client.TERRA_MEDIUM_PROFILE_ID, "medium"),
)
EXPECTED = {"parallel_tool_calls": False, "reasoning_context": "all_turns",
    "reasoning_effort": "medium", "verbosity": "low"}
PROMPT = "PUBLIC fixture: `literal` $(not_executed) 'single' \"double\" 中文\n--model gpt-6.1-terra model_reasoning_effort=\"high\"\n"


def _terra(tmp_path):
    return build_rsi_profile(_base(tmp_path, client.TERRA_MEDIUM_PROFILE_ID), client.TERRA_MEDIUM_PROFILE_ID)


def _terra_config():
    config = _config()
    config.update(profile_id=client.TERRA_MEDIUM_PROFILE_ID, native_client=client.TERRA_MEDIUM_CLIENT_ID)
    return config


def _run_request(text=PROMPT):
    return AgentPhaseRequest("synthetic-terra-attempt", text,
        AttemptPolicy(max_attempts_per_coding_task=1, agent_phase_timeout_seconds=900))


def _public_raw(text=PROMPT):
    agent = CodexCodingAgent(model="gpt-5.6-sol", externally_sandboxed=True)
    session = agent.start_coding_task_session(StartCodingTaskSessionRequest(
        "synthetic-terra-run", "synthetic-fixture", "synthetic-task", 1, text))
    transport = RecordingTransport()
    session.run_agent_phase(_run_request(text), transport)
    assert len(transport.requests) == 1
    return transport.requests[0]


def _valid_medium_request(tmp_path, text=PROMPT):
    actual_cwd = tmp_path / "real-native-workdir"
    actual_cwd.mkdir(exist_ok=True)
    raw = _public_raw(text)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.MEDIUM)
    return AgentProcessRequest((raw.arguments[0], *gateway, *raw.arguments[1:]),
        working_directory=PurePosixPath(actual_cwd.relative_to(tmp_path).as_posix()),
        environment=(("PUBLIC_FIXTURE", "preserve-benign-value-中文"),))


def test_terra_registry_is_exact_four_parameter_medium_with_static_low_only(tmp_path):
    resolved = _terra(tmp_path)
    assert resolved.plan_diagnostic_effort == resolved.spec.provider_effort == "medium"
    assert resolved.diagnostic_profile().model_runtime.model_request_parameters == client.TERRA_MEDIUM_CLIENT_PARAMETERS
    assert {item.name: item.value for item in client.TERRA_MEDIUM_CLIENT_PARAMETERS} == EXPECTED
    assert resolved.diagnostic_profile().model_runtime.requested_model_id == "gpt-6.1-terra"
    assert resolved.diagnostic_profile().model_runtime.resolved_model_id == "gpt-6.1-terra"
    source = resolved.gateway_profile.sidecar_program.server_source
    assert source.count(TERRA_MEDIUM_MARKER) == source.count(client.TERRA_MEDIUM_CLIENT_MARKER) == 1
    assert source.count(client.CONTEXT_PARAMETER_SPEC) == 1
    phases = build_learning_gateway_phase_profiles(resolved.gateway_profile)
    assert terra_medium_profile(phases.diagnostic) and terra_medium_profile(phases.capture)
    assert {item.name: item.value for item in phases.capture.model_runtime.model_request_parameters} == {**EXPECTED, "reasoning_effort": "low"}
    assert phases.capture.model_runtime.requested_model_id == "gpt-6.1-terra"
    assert resolved.metadata()["inline_capture_supported"] is False
    assert resolved.metadata()["expected_capture_wire"] is None
    # Static shared phase compatibility is not permission to execute capture.
    with pytest.raises(ValueError):
        require_terra_medium_phase(phases.capture, LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW)
    with pytest.raises(ValueError):
        terra_medium_runtime_profile(resolved.gateway_profile)


@pytest.mark.parametrize("client_id,profile_id,effort,valid", [
    (candidate, profile_id, effort, candidate == owner)
    for candidate, _profile, _effort in IDENTITIES for owner, profile_id, effort in IDENTITIES])
def test_all_six_client_profile_bindings_are_mutually_exclusive(tmp_path, client_id, profile_id, effort, valid):
    profile = build_rsi_profile(_base(tmp_path, profile_id), profile_id).gateway_profile
    if valid:
        bound, binding = client.bind_none_client_agent(_runtime(tmp_path), profile,
            client_id=client_id, success_capture=False, reader_effort=effort)
        assert binding["client_id"] == client_id and binding["profile_id"] == profile_id
        assert AgentCapability.HOOKS not in bound.agent.capabilities
    else:
        with pytest.raises(ValueError):
            client.bind_none_client_agent(_runtime(tmp_path), profile,
                client_id=client_id, success_capture=False, reader_effort=effort)


def test_public_terra_session_transforms_one_model_slot_without_effort_or_input_rewrite(tmp_path):
    bound, binding = client.bind_none_client_agent(_runtime(tmp_path), _terra(tmp_path).gateway_profile,
        client_id=client.TERRA_MEDIUM_CLIENT_ID, success_capture=False, reader_effort="medium")
    assert binding["hook_support"] == binding["capture_support"] == binding["memory_support"] == "unsupported_unqualified"
    assert AgentCapability.TOOLS in bound.agent.capabilities and AgentCapability.HOOKS not in bound.agent.capabilities
    observed = RecordingTransport()
    before = []

    class PublicGatewayTransport(AgentProcessTransport):
        def execute_agent_process(self, request):
            before.append(request)
            gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.MEDIUM)
            routed = replace(request, arguments=(request.arguments[0], *gateway, *request.arguments[1:]))
            actual = apply_pandas_process_policy(routed, _terra(tmp_path).diagnostic_profile(),
                LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)
            assert actual.working_directory == request.working_directory and actual.environment == request.environment
            return observed.execute_agent_process(actual)

    session = bound.agent.start_coding_task_session(StartCodingTaskSessionRequest(
        "synthetic-terra-run", "synthetic-fixture", "synthetic-task", 1, PROMPT))
    result = session.run_agent_phase(_run_request(), PublicGatewayTransport())
    finalized = session.finalize(FinalizeCodingTaskSessionRequest("synthetic-task"), observed)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert finalized.finalized is True and finalized.agent_session_id == result.agent_session_id == session.agent_session_id
    assert len(before) == len(observed.requests) == 1
    initial, actual = before[0].arguments, observed.requests[0].arguments
    assert initial[-2:] == actual[-2:] == ("--", PROMPT)
    head = actual[:actual.index("--")]
    assert head.count("--model") == 1 and head[head.index("--model") + 1] == "gpt-6.1-terra"
    assert head.count('model_reasoning_effort="medium"') == 1
    assert "workspace-write" in head and "never" in head and "--ignore-user-config" in head
    assert not any("features.hooks" in value for value in head)


def test_trusted_terra_slot_mapping_preserves_real_nonempty_cwd_env_and_unicode_prompt(tmp_path):
    request = _valid_medium_request(tmp_path)
    actual = apply_pandas_process_policy(request, _terra(tmp_path).diagnostic_profile(),
        LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)
    assert actual.working_directory == request.working_directory != PurePosixPath(".")
    assert actual.environment == request.environment == (("PUBLIC_FIXTURE", "preserve-benign-value-中文"),)
    assert actual.arguments[actual.arguments.index("--"):] == request.arguments[request.arguments.index("--"):] == ("--", PROMPT)
    assert actual.arguments[:actual.arguments.index("--")].count('model_reasoning_effort="medium"') == 1
    # Pre-supplied Terra or a second policy application cannot bypass the pinned seed slot.
    with pytest.raises(ValueError):
        apply_pandas_process_policy(actual, _terra(tmp_path).diagnostic_profile(),
            LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("damage", ["missing_effort", "low", "high", "xhigh", "max", "duplicate_effort", "joined_effort",
    "short_config", "pre_terra_model", "sol_model", "astra_model", "duplicate_model", "joined_model"])
def test_terra_requires_unique_original_medium_effort_and_pinned_model_slots(tmp_path, damage):
    request = _valid_medium_request(tmp_path)
    delimiter = request.arguments.index("--")
    head, tail = list(request.arguments[:delimiter]), request.arguments[delimiter:]
    effort = head.index('model_reasoning_effort="medium"')
    model = head.index("--model")
    if damage == "missing_effort": del head[effort - 1:effort + 1]
    elif damage in ("low", "high", "xhigh", "max"): head[effort] = 'model_reasoning_effort="' + damage + '"'
    elif damage == "duplicate_effort": head[effort + 1:effort + 1] = ["--config", 'model_reasoning_effort="medium"']
    elif damage == "joined_effort": head[effort - 1:effort + 1] = ['--config=model_reasoning_effort="medium"']
    elif damage == "short_config": head[effort - 1] = "-c"
    elif damage in ("pre_terra_model", "sol_model", "astra_model"):
        head[model + 1] = {"pre_terra_model": "gpt-6.1-terra", "sol_model": "gpt-6.1-sol", "astra_model": "gpt-6-astra"}[damage]
    elif damage == "duplicate_model": head += ["--model", "gpt-5.6-sol"]
    else: head[model:model + 2] = ["--model=gpt-5.6-sol"]
    with pytest.raises(ValueError):
        apply_pandas_process_policy(replace(request, arguments=(*head, *tail)), _terra(tmp_path).diagnostic_profile(),
            LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("phase,effort", [(None, None), (LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW), (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW), (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH)])
def test_terra_execution_phase_is_diagnostic_medium_only(tmp_path, phase, effort):
    profile = _terra(tmp_path).diagnostic_profile()
    with pytest.raises(ValueError): require_terra_medium_phase(profile, phase, effort)
    with pytest.raises(ValueError):
        apply_pandas_process_policy(_valid_medium_request(tmp_path), profile, effort, phase)


@pytest.mark.parametrize("damage", ["provider", "agent", "contract", "sol_model", "pinned_model", "astra_model",
    "missing_client_marker", "duplicate_client_marker", "missing_raw_marker", "duplicate_raw_marker",
    "context_missing", "context_bool", "verbosity_missing", "verbosity_high", "parallel_true", "duplicate_parameter", "extra_parameter"])
def test_terra_binding_rejects_rehashed_identity_and_full_four_parameter_drift(tmp_path, damage):
    profile = _terra(tmp_path).gateway_profile
    with pytest.raises(ValueError):
        if damage in ("provider", "agent", "contract"):
            bad = _rehashed(profile, **{"provider": {"provider": AgentProvider.CLAUDE_CODE},
                "agent": {"coding_agent_id": "claude-code"}, "contract": {"profile_contract_id": "other-contract"}}[damage])
        elif damage.endswith("model"):
            model = {"sol_model": "gpt-6.1-sol", "pinned_model": "gpt-5.6-sol", "astra_model": "gpt-6-astra"}[damage]
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, requested_model_id=model, resolved_model_id=model))
        elif "marker" in damage:
            marker = client.TERRA_MEDIUM_CLIENT_MARKER if "client" in damage else TERRA_MEDIUM_MARKER
            source = profile.sidecar_program.server_source
            source = source.replace(marker, "", 1) if damage.startswith("missing") else marker + source
            bad = _source(profile, source)
        else:
            params = profile.model_runtime.model_request_parameters
            if damage.endswith("missing"):
                name = "reasoning_context" if damage.startswith("context") else "verbosity"
                params = tuple(item for item in params if item.name != name)
            elif damage in ("duplicate_parameter", "extra_parameter"):
                extra = ModelRequestParameter("reasoning_effort", "medium") if damage.startswith("duplicate") else ModelRequestParameter("seed", 1)
                params = tuple(sorted((*params, extra), key=lambda item: item.name))
            else:
                name, value = {"context_bool": ("reasoning_context", True), "verbosity_high": ("verbosity", "high"),
                    "parallel_true": ("parallel_tool_calls", True)}[damage]
                params = tuple(ModelRequestParameter(item.name, value) if item.name == name else item for item in params)
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=params))
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=client.TERRA_MEDIUM_CLIENT_ID,
            success_capture=False, reader_effort="medium")


@pytest.mark.parametrize("old_client,old_profile,old_effort", IDENTITIES[:-1])
def test_terra_marker_cannot_ride_any_old_profile_or_client(tmp_path, old_client, old_profile, old_effort):
    old = build_rsi_profile(_base(tmp_path, old_profile), old_profile).gateway_profile
    with pytest.raises(ValueError):
        bad = _source(old, client.TERRA_MEDIUM_CLIENT_MARKER + old.sidecar_program.server_source)
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=old_client, success_capture=False, reader_effort=old_effort)
    terra = _terra(tmp_path).gateway_profile
    marker = next(value for value in (client.CLIENT_MARKER, client.HIGH_CLIENT_MARKER, client.XHIGH_CLIENT_MARKER,
        client.MAX_CLIENT_MARKER, client.ASTRA_MAX_CLIENT_MARKER) if value in old.sidecar_program.server_source)
    with pytest.raises(ValueError):
        bad = _source(terra, marker + terra.sidecar_program.server_source)
        client.bind_none_client_agent(_runtime(tmp_path), bad, client_id=client.TERRA_MEDIUM_CLIENT_ID,
            success_capture=False, reader_effort="medium")


@pytest.mark.parametrize("damage", ["provider", "contract"])
def test_marked_terra_identity_is_checked_before_provider_and_contract_early_returns(tmp_path, damage):
    profile = _terra(tmp_path).gateway_profile
    fields = {"provider": AgentProvider.CLAUDE_CODE} if damage == "provider" else {"profile_contract_id": "other-contract"}
    with pytest.raises(ValueError):
        bad = _rehashed(profile, **fields)
        build_learning_gateway_phase_profiles(bad)
    with pytest.raises(ValueError):
        bad = _rehashed(profile, **fields)
        LearningGatewayPhaseProfiles(diagnostic=bad, capture=bad)
    with pytest.raises(ValueError):
        bad = _rehashed(profile, **fields)
        apply_pandas_process_policy(_valid_medium_request(tmp_path), bad, LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("phase,name,value", [("diagnostic", "reasoning_effort", "high"),
    ("capture", "reasoning_effort", "medium"), ("capture", "reasoning_context", "current_turn"),
    ("capture", "parallel_tool_calls", True)])
def test_terra_static_phase_pair_rejects_wrong_effort_and_other_parameter_drift(tmp_path, phase, name, value):
    phases = build_learning_gateway_phase_profiles(_terra(tmp_path).gateway_profile)
    with pytest.raises(ValueError):
        selected = getattr(phases, phase)
        params = tuple(ModelRequestParameter(item.name, value) if item.name == name else item
            for item in selected.model_runtime.model_request_parameters)
        bad = _rehashed(selected, model_runtime=replace(selected.model_runtime, model_request_parameters=params))
        LearningGatewayPhaseProfiles(diagnostic=bad if phase == "diagnostic" else phases.diagnostic,
            capture=bad if phase == "capture" else phases.capture)


def test_terra_envelope_requires_exact_model_and_four_typed_parameters_without_body_rewrite(tmp_path):
    resolved = _terra(tmp_path).diagnostic_profile()
    payload = _payload(); payload["model"] = "gpt-6.1-terra"
    invalid = []
    for model in ("gpt-6.1-sol", "gpt-5.6-sol", "gpt-6-astra"):
        bad = deepcopy(payload); bad["model"] = model; invalid.append(bad)
    for name, value in (("effort", "high"), ("context", True)):
        bad = deepcopy(payload); bad["reasoning"][name] = value; invalid.append(bad)
    bad = deepcopy(payload); del bad["text"]["verbosity"]; invalid.append(bad)
    result = _check_envelopes(tmp_path, resolved.sidecar_program.server_source, resolved.model_runtime, [payload, *invalid])
    assert result["runtime_valid"] is True and result["accepted"] == [True] + [False] * len(invalid)
    assert result["payloads_unchanged"] is True and result["normalized_payloads"] == [payload, *invalid]


@pytest.mark.parametrize("damage", ["source", "reader_role", "capture", "memory", "trace", "environment", "source_package",
    "task", "scenario", "source_seconds", "reader_seconds", "idle_seconds", "evaluation_seconds", "source_attempts", "missing_lock"])
def test_terra_config_is_exact_original_none900_scope_before_any_actor(damage):
    config = _terra_config()
    if damage in ("source", "reader_role"): config["cells"][0]["role"] = "source" if damage == "source" else "reader"
    elif damage == "capture": config["cells"][0]["arm"] = "matched"
    elif damage == "memory": config["cells"][0]["memory"] = {}
    elif damage == "trace": config["source_trace"] = True
    elif damage == "environment": config["task_environment"] = {}
    elif damage == "source_package": config["source_package"] = {}
    elif damage in ("task", "scenario"): config["cells"][0]["task_id" if damage == "task" else "scenario_id"] = "other"
    elif damage == "missing_lock": del config["native_client_solver_lock"]
    else: config[damage] += 1
    with pytest.raises(ValueError): validate_config(config)


def test_terra_vanilla_config_is_admitted_but_neither_instruction_policy_is_admitted(tmp_path):
    validate_config(_terra_config())
    assert client.none_client_plan_matches(client.TERRA_MEDIUM_CLIENT_ID, "medium")
    assert not client.none_client_plan_matches(client.TERRA_MEDIUM_CLIENT_ID, "high")
    for selected in (policy.POLICY_SELECTION, policy.LOCAL_VALIDATION_POLICY_SELECTION):
        config = _terra_config(); config["agent_policy"] = dict(selected)
        with pytest.raises(ValueError): validate_config(config)
        assert not (tmp_path / "policy-application.json").exists()


@pytest.mark.parametrize("role,capture", [("source", False), ("writer", False), ("source", True), ("reader", True)])
def test_terra_has_no_source_writer_or_executable_capture_profile(tmp_path, role, capture):
    with pytest.raises(ValueError):
        build_rsi_profile(_base(tmp_path, client.TERRA_MEDIUM_PROFILE_ID), client.TERRA_MEDIUM_PROFILE_ID,
            role=role, inline_capture=capture)


@pytest.mark.parametrize("damage", ["source", "memory", "text", "capture", "source_memory", "task", "timing", "suffix"])
def test_terra_unsupported_execution_fails_before_workspace(tmp_path, damage):
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.native_client_id = client.TERRA_MEDIUM_CLIENT_ID
    backend.success_capture = False; backend.public_solver_hint = None
    args = dict(task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=False, memory=None, memory_text=None,
        allow_source_memory=False, delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix=""))
    if damage == "source": args["source"] = True
    elif damage == "memory": args["memory"] = object()
    elif damage == "text": args["memory_text"] = "synthetic forbidden memory"
    elif damage == "capture": backend.success_capture = True
    elif damage == "source_memory": args["allow_source_memory"] = True
    elif damage == "task": args["task"] = ProbeTask("other", "rel-19484")
    elif damage == "timing": args["delivery"] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.BEFORE_PUBLIC_CHECK, "fixture", None), prompt_suffix="")
    else: args["delivery"] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix="extra")
    work = tmp_path / "must-not-open" / "work"
    with pytest.raises(ValueError): backend.execute(run_id="synthetic-terra", work_root=work, **args)
    assert not work.parent.exists()


def test_terra_rejects_old_native_version_and_preserves_other_admitted_clients(tmp_path):
    with pytest.raises(ValueError):
        client.bind_none_client_agent(_runtime(tmp_path, version="codex-cli 0.144.1"), _terra(tmp_path).gateway_profile,
            client_id=client.TERRA_MEDIUM_CLIENT_ID, success_capture=False, reader_effort="medium")
    for _client_id, profile_id, _effort in IDENTITIES[:-1]:
        previous = build_rsi_profile(_base(tmp_path, profile_id), profile_id)
        assert client.TERRA_MEDIUM_CLIENT_MARKER not in previous.gateway_profile.sidecar_program.server_source
        assert TERRA_MEDIUM_MARKER not in previous.gateway_profile.sidecar_program.server_source


@pytest.mark.parametrize("marker", [
    "// rsi-explicit-sol61-medium-v1\n", "// rsi-explicit-sol61-high-v1\n",
    "// rsi-explicit-sol61-xhigh-v1\n", "// rsi-explicit-sol61-max-v1\n",
    "// pandas-goal-explicit-astra-high-v1\n", "// pandas-goal-explicit-astra-medium-v2\n",
    "// rsi-explicit-astra-low-v1\n", "// rsi-explicit-astra-xhigh-v1\n", "// rsi-explicit-astra-max-v1\n",
    "// rsi-explicit-pinned-codex-medium-v1\n",
    "// rsi-explicit-pinned-codex-medium-context01441-v1\n",
    "// rsi-explicit-pinned-codex-high-context01441-v1\n",
    "// rsi-explicit-pinned-codex-xhigh-context01441-v1\n",
    "// pandas-goal-explicit-claude-adaptive-effort-v1\n",
])
def test_terra_recognizer_rejects_all_existing_raw_identity_markers(tmp_path, marker):
    profile = _terra(tmp_path).gateway_profile
    with pytest.raises(ValueError):
        bad = _source(profile, marker + profile.sidecar_program.server_source)
        terra_medium_profile(bad)


@pytest.mark.parametrize("client_id,profile_id,_effort", IDENTITIES[:-1])
def test_terra_stage_config_rejects_both_crossed_client_profile_directions(client_id, profile_id, _effort):
    crossed_client = _terra_config(); crossed_client["native_client"] = client_id
    crossed_profile = _terra_config(); crossed_profile["profile_id"] = profile_id
    with pytest.raises(ValueError): validate_config(crossed_client)
    with pytest.raises(ValueError): validate_config(crossed_profile)


@pytest.mark.parametrize("damage", ["absent_client", "unknown_client", "unsafe_lock_path", "malformed_lock_sha"])
def test_terra_lock_and_client_identity_are_required_before_runtime(damage):
    config = _terra_config()
    if damage == "absent_client": del config["native_client"]
    elif damage == "unknown_client": config["native_client"] = "codex01591-terra-latest"
    elif damage == "unsafe_lock_path": config["native_client_solver_lock"]["path"] = "../outside.json"
    else: config["native_client_solver_lock"]["sha256"] = "not-a-sha256"
    with pytest.raises(ValueError): validate_config(config)
