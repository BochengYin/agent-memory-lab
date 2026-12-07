"""Pure finite-profile/JS envelope checks; no native CLI, Docker or provider."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile
from agent_memory_lab.model_gateway.production_sidecar import PRODUCTION_GATEWAY_SIDECAR_SOURCE
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram, _model_runtime_payload, _parse_model_runtime
from agent_memory_lab.models.experiment import ModelRequestParameter
from tests.unit.test_rsi_codex01591_none import _image
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_sol61_medium_profile import _rehashed
from tools.rsi_memory_study.profiles import build_rsi_profile


def _resolved(tmp_path):
    return build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID)


def _payload():
    return {"model": "gpt-6.1-sol", "parallel_tool_calls": False,
        "reasoning": {"effort": "medium", "context": "all_turns"},
        "text": {"verbosity": "low"}, "input": [{"role": "user", "content": "synthetic public input"}],
        "store": False, "stream": True, "include": ["reasoning.encrypted_content"],
        "client_metadata": {"thread_id": "synthetic-thread", "turn_id": "synthetic-turn",
            "x-codex-turn-metadata": '{"session_id":"synthetic-session"}'}}


def _javascript_function(source, name):
    start = source.index("function " + name + "(")
    return source[start:source.index("\n}\n", start) + 3]


def _check_envelopes(tmp_path, source, runtime, payloads):
    """Evaluate actual production policy functions without opening a listener."""
    start = source.index("const MODEL_RUNTIME_PARAMETER_SPECS = {")
    specs = source[start:source.index("\n};", start) + 3]
    names = ("exactKeys", "exactArray", "validateModelRuntime", "hasOwn", "declaredParameterMap",
             "parsePythonHexFloat", "parameterValueMatches", "validateKnownParameter",
             "observedParameterAtPath", "validateModelRequestEnvelope")
    policy = "\n".join(_javascript_function(source, name) for name in names)
    program = "const modelObservationProvider = 'codex';\n" + specs + "\n" + policy + "\n" + r'''
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const before = input.payloads.map(payload => JSON.stringify(payload));
const accepted = input.payloads.map(payload => validateModelRequestEnvelope(payload, input.runtime));
process.stdout.write(JSON.stringify({runtime_valid: validateModelRuntime(input.runtime), accepted,
  payloads_unchanged: input.payloads.every((payload, i) => JSON.stringify(payload) === before[i]),
  normalized_payloads: input.payloads.map(payload => JSON.parse(JSON.stringify(payload)))}));
'''
    node = shutil.which("node")
    assert node is not None, "Node.js is required for isolated production envelope checks"
    completed = subprocess.run((node, "-e", program),
        input=json.dumps({"runtime": _model_runtime_payload(runtime), "payloads": payloads}),
        text=True, capture_output=True, check=True, timeout=10,
        env={"PATH": str(Path(node).parent), "HOME": str(tmp_path)})
    return json.loads(completed.stdout)


def test_new_client_declares_exact_typed_context_and_verbosity_without_changing_old_profiles(tmp_path):
    resolved = _resolved(tmp_path)
    phases = build_learning_gateway_phase_profiles(resolved.gateway_profile)
    assert resolved.diagnostic_profile().model_runtime.model_request_parameters == client.CLIENT_PARAMETERS
    assert {p.name: p.value for p in client.CLIENT_PARAMETERS} == {
        "parallel_tool_calls": False, "reasoning_context": "all_turns",
        "reasoning_effort": "medium", "verbosity": "low"}
    assert all(type(p.value) is str for p in client.CLIENT_PARAMETERS if p.name != "parallel_tool_calls")
    assert _parse_model_runtime(_model_runtime_payload(phases.diagnostic.model_runtime)) == phases.diagnostic.model_runtime
    assert sol61_medium_profile(phases.diagnostic) and sol61_medium_profile(phases.capture)
    assert dict((p.name, p.value) for p in phases.capture.model_runtime.model_request_parameters) == {
        "parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "low", "verbosity": "low"}
    metadata = resolved.metadata()
    assert metadata["expected_capture_wire"] is None and metadata["inline_capture_supported"] is False
    assert metadata["expected_diagnostic_wire"]["parameters"] == dict((p.name, p.value) for p in client.CLIENT_PARAMETERS)
    for profile_id, effort in (("codex-sol61-medium", "medium"), ("codex-sol61-high", "high"),
                              ("codex-sol61-xhigh", "xhigh")):
        old = build_rsi_profile(_base(tmp_path, profile_id), profile_id)
        assert {p.name: p.value for p in old.diagnostic_profile().model_runtime.model_request_parameters} == {
            "parallel_tool_calls": False, "reasoning_effort": effort}
        assert client.CONTEXT_PARAMETER_SPEC not in old.gateway_profile.sidecar_program.server_source
    assert client.CONTEXT_PARAMETER_SPEC not in PRODUCTION_GATEWAY_SIDECAR_SOURCE


def test_strict_declared_envelope_keeps_context_verbosity_and_client_metadata_unchanged(tmp_path):
    profile = _resolved(tmp_path).diagnostic_profile()
    payload = _payload()
    original = deepcopy(payload)
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, profile.model_runtime, [payload])
    assert result["runtime_valid"] is True and result["accepted"] == [True]
    assert result["payloads_unchanged"] is True and result["normalized_payloads"] == [original]
    assert payload == original


@pytest.mark.parametrize("damage", ["context_missing", "context_auto", "context_current_turn", "context_null",
    "context_number", "context_bool", "context_list", "context_object", "reasoning_null", "reasoning_list",
    "verbosity_missing", "verbosity_high", "verbosity_null", "verbosity_number", "text_list",
    "effort_high", "parallel_true", "model_other", "undeclared_seed"])
def test_new_context_and_existing_parameters_reject_wrong_or_missing_values_without_mutating_payload(tmp_path, damage):
    profile = _resolved(tmp_path).diagnostic_profile()
    payload = _payload()
    if damage == "context_missing": del payload["reasoning"]["context"]
    elif damage.startswith("context_"):
        payload["reasoning"]["context"] = {"auto": "auto", "current_turn": "current_turn", "null": None,
            "number": 1, "bool": True, "list": ["all_turns"], "object": {"mode": "all_turns"}}[damage[8:]]
    elif damage in ("reasoning_null", "reasoning_list"):
        payload["reasoning"] = None if damage.endswith("null") else []
    elif damage == "verbosity_missing": del payload["text"]["verbosity"]
    elif damage.startswith("verbosity_"):
        payload["text"]["verbosity"] = {"high": "high", "null": None, "number": 1}[damage[10:]]
    elif damage == "text_list": payload["text"] = []
    elif damage == "effort_high": payload["reasoning"]["effort"] = "high"
    elif damage == "parallel_true": payload["parallel_tool_calls"] = True
    elif damage == "model_other": payload["model"] = "gpt-6-sol"
    else: payload["seed"] = 1
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, profile.model_runtime, [payload])
    assert result["runtime_valid"] is True and result["accepted"] == [False]
    assert result["payloads_unchanged"] is True


@pytest.mark.parametrize("name", ["reasoning_context", "verbosity"])
def test_observed_parameter_cannot_be_forwarded_if_omitted_from_declaration(tmp_path, name):
    profile = _resolved(tmp_path).diagnostic_profile()
    runtime = replace(profile.model_runtime, model_request_parameters=tuple(
        p for p in profile.model_runtime.model_request_parameters if p.name != name))
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, runtime, [_payload()])
    assert result["accepted"] == [False] and result["payloads_unchanged"] is True


@pytest.mark.parametrize("damage", ["context_missing", "context_auto", "context_bool", "verbosity_high",
    "verbosity_missing", "extra_parameter", "duplicate_parameter", "client_marker_missing", "duplicate_marker",
    "context_spec_missing", "xhigh_marker", "model"])
def test_new_client_profile_and_binding_fail_closed_with_rehash_in_rejection_scope(tmp_path, damage):
    profile = _resolved(tmp_path).diagnostic_profile()
    runtime = SimpleNamespace(coding_agent_id="codex", provider_id="codex", model_id="gpt-5.6-sol", image=_image(tmp_path))
    with pytest.raises(ValueError):
        parameters = profile.model_runtime.model_request_parameters
        if damage.endswith("missing") and damage.startswith(("context_", "verbosity_")) and damage != "context_spec_missing":
            name = "reasoning_context" if damage.startswith("context_") else "verbosity"
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                model_request_parameters=tuple(p for p in parameters if p.name != name)))
        elif damage in ("context_auto", "context_bool", "verbosity_high"):
            name, value = {"context_auto": ("reasoning_context", "auto"),
                "context_bool": ("reasoning_context", True), "verbosity_high": ("verbosity", "high")}[damage]
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=tuple(
                ModelRequestParameter(p.name, value) if p.name == name else p for p in parameters)))
        elif damage in ("extra_parameter", "duplicate_parameter"):
            parameters += (ModelRequestParameter("seed", 1) if damage == "extra_parameter"
                           else ModelRequestParameter("reasoning_context", "all_turns"),)
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                model_request_parameters=tuple(sorted(parameters, key=lambda p: p.name))))
        elif damage == "model":
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                requested_model_id="gpt-6-sol", resolved_model_id="gpt-6-sol"))
        else:
            source = profile.sidecar_program.server_source
            if damage == "client_marker_missing": source = source.replace(client.CLIENT_MARKER, "", 1)
            elif damage == "duplicate_marker": source = client.CLIENT_MARKER + source
            elif damage == "context_spec_missing": source = source.replace(client.CONTEXT_PARAMETER_SPEC, "", 1)
            else: source = "// rsi-explicit-sol61-xhigh-v1\n" + source
            bad = _rehashed(profile, sidecar_program=GatewaySidecarProgram(
                node_executable=profile.sidecar_program.node_executable, server_source=source,
                server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))
        client.bind_none_client_agent(runtime, bad, client_id=client.CLIENT_ID,
            success_capture=False, reader_effort="medium")


def test_legacy_marker_cannot_bless_four_parameters_or_client_marker_with_only_two(tmp_path):
    old = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), "codex-sol61-medium").gateway_profile
    with pytest.raises(ValueError):
        bad = _rehashed(old, model_runtime=replace(old.model_runtime, model_request_parameters=client.CLIENT_PARAMETERS))
        sol61_medium_profile(bad)
    with pytest.raises(ValueError):
        source = client.CLIENT_MARKER + old.sidecar_program.server_source
        bad = _rehashed(old, sidecar_program=GatewaySidecarProgram(
            node_executable=old.sidecar_program.node_executable, server_source=source,
            server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))
        sol61_medium_profile(bad)


@pytest.mark.parametrize("damage", ["missing", "duplicate", "preexisting_spec"])
def test_client_parameter_transform_requires_the_exact_original_source_anchor(tmp_path, damage):
    old = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), "codex-sol61-medium").gateway_profile
    with pytest.raises(ValueError, match="context parameter source anchor"):
        source = old.sidecar_program.server_source
        if damage == "missing": source = source.replace(client._CONTEXT_SPEC_ANCHOR, "", 1)
        elif damage == "duplicate": source = source.replace(client._CONTEXT_SPEC_ANCHOR, client._CONTEXT_SPEC_ANCHOR * 2, 1)
        else: source = source.replace(client._CONTEXT_SPEC_ANCHOR, client.CONTEXT_PARAMETER_SPEC + client._CONTEXT_SPEC_ANCHOR, 1)
        bad = _rehashed(old, sidecar_program=GatewaySidecarProgram(
            node_executable=old.sidecar_program.node_executable, server_source=source,
            server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))
        client.mark_none_client_profile(bad)
