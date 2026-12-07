"""The explicit Claude calibration: hash-bound profile, verified wire, exact argv slots."""
from dataclasses import replace
import json
import shutil
import subprocess

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import THREAD_ENVIRONMENT, resource_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    CLAUDE_EXPLICIT_MARKER, apply_pandas_process_policy, claude_explicit_effort_runtime_profile,
    claude_explicit_profile, pandas_runtime_profile,
)
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_pandas_goal_gateway import _profile

FROZEN_RUNTIME = {"requested_model_id": "claude-sonnet-4-5", "resolved_model_id": "claude-sonnet-4-5-20250929",
                  "model_request_parameters": [{"name": "max_tokens", "value": "32000", "value_type": "integer"},
                                               {"name": "thinking_budget_tokens", "value": "31999", "value_type": "integer"}]}
EXPLICIT_RUNTIME = {"requested_model_id": "claude-sonnet-5", "resolved_model_id": "claude-sonnet-5",
                    "model_request_parameters": [{"name": "effort", "value": "max", "value_type": "string"},
                                                 {"name": "max_tokens", "value": "32000", "value_type": "integer"},
                                                 {"name": "thinking_type", "value": "adaptive", "value_type": "string"}]}


def _full(tmp_path):
    frozen = _profile(tmp_path, AgentProvider.CLAUDE_CODE)
    explicit = claude_explicit_effort_runtime_profile(frozen, model="claude-sonnet-5", effort="max")
    return frozen, resource_runtime_profile(pandas_goal_runtime_profile(explicit, max_model_requests=300, max_model_wall_seconds=1800))


def test_explicit_profile_is_hash_bound_and_keeps_frozen_controls(tmp_path):
    frozen, updated = _full(tmp_path)
    phases = build_learning_gateway_phase_profiles(updated)
    diagnostic = phases.diagnostic
    assert phases.capture is diagnostic
    assert claude_explicit_profile(diagnostic) and not claude_explicit_profile(frozen)
    assert diagnostic.model_runtime.requested_model_id == diagnostic.model_runtime.resolved_model_id == "claude-sonnet-5"
    assert {p.name: p.value for p in diagnostic.model_runtime.model_request_parameters} == {
        "effort": "max", "max_tokens": 32000, "thinking_type": "adaptive"}
    assert diagnostic.attempt_gateway_policy == frozen.attempt_gateway_policy
    assert diagnostic.profile_content_sha256 == diagnostic.expected_content_sha256() != frozen.profile_content_sha256
    assert diagnostic.sidecar_program.server_source.count(CLAUDE_EXPLICIT_MARKER) == 1
    assert CLAUDE_EXPLICIT_MARKER not in frozen.sidecar_program.server_source
    assert {p.name: p.value for p in frozen.model_runtime.model_request_parameters}["thinking_budget_tokens"] == 31999
    # The ordinary minimum path is untouched.
    minimum = pandas_runtime_profile(frozen)
    assert {p.name: p.value for p in minimum.model_runtime.model_request_parameters}["thinking_budget_tokens"] == 1024
    with pytest.raises(ValueError):
        claude_explicit_effort_runtime_profile(_profile(tmp_path), model="claude-sonnet-5", effort="max")
    with pytest.raises(ValueError):
        claude_explicit_effort_runtime_profile(frozen, model="claude-sonnet-5", effort="ultra")
    with pytest.raises(ValueError):
        claude_explicit_effort_runtime_profile(updated, model="claude-sonnet-5", effort="max")


def test_process_policy_rewrites_only_validated_slots_and_declares_no_budget(tmp_path):
    _, updated = _full(tmp_path)
    diagnostic = build_learning_gateway_phase_profiles(updated).diagnostic
    request = AgentProcessRequest(("claude", "--effort", "high", "--print", "--model", "claude-sonnet-4-5",
                                   "--session-id", "s", "--", "public task --effort high --model x"))
    result = apply_pandas_process_policy(request, diagnostic, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    head = result.arguments[:result.arguments.index("--")]
    assert head[head.index("--model") + 1] == "claude-sonnet-5"
    assert head[head.index("--effort") + 1] == "max"
    assert head.count("--model") == head.count("--effort") == 1
    assert result.arguments[-2:] == ("--", "public task --effort high --model x")
    assert "WebSearch,WebFetch" in head and "--strict-mcp-config" in head
    assert "MAX_THINKING_TOKENS" not in dict(result.environment)
    assert result.environment == THREAD_ENVIRONMENT
    assert request.arguments[request.arguments.index("--model") + 1] == "claude-sonnet-4-5"
    for effort in (LearningPhaseEffort.LOW, LearningPhaseEffort.MEDIUM):
        with pytest.raises(ValueError):
            apply_pandas_process_policy(request, diagnostic, effort, LearningWorkPhase.DIAGNOSTIC)
    with pytest.raises(ValueError):
        apply_pandas_process_policy(request, diagnostic, LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE)
    with pytest.raises(ValueError, match="override"):
        apply_pandas_process_policy(replace(request, environment=(("MAX_THINKING_TOKENS", "1024"),)),
                                    diagnostic, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    for arguments in ((("claude", "--effort", "high", "--model", "claude-opus-4-1", "--", "x")),
                      (("claude", "--effort", "medium", "--model", "claude-sonnet-4-5", "--", "x")),
                      (("claude", "--effort", "high", "--model=claude-sonnet-4-5", "--", "x")),
                      (("claude", "--effort", "high", "--model", "claude-sonnet-4-5", "--model", "claude-sonnet-4-5", "--", "x"))):
        with pytest.raises(ValueError):
            apply_pandas_process_policy(AgentProcessRequest(arguments), diagnostic, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


def _js_function(source, name):
    start = source.index(f"\nfunction {name}(") + 1
    return source[start:source.index("\n}\n", start) + 3]


def _js_block(source, head, tail):
    start = source.index(head)
    return source[start:source.index(tail, start) + len(tail)]


def test_patched_sidecar_validates_only_the_declared_adaptive_envelope(tmp_path):
    node = shutil.which("node")
    assert node, "node is required for the sidecar validation test"
    _, updated = _full(tmp_path)
    source = updated.sidecar_program.server_source
    subprocess.run([node, "--check"], input=source, text=True, check=True, timeout=30)
    names = ("exactKeys", "exactArray", "hasOwn", "declaredParameterMap", "parsePythonHexFloat",
             "parameterValueMatches", "validateKnownParameter", "observedParameterAtPath",
             "validateModelRuntime", "validateModelRequestEnvelope")
    program = ("const modelObservationProvider = 'claude_code';\n"
               + _js_block(source, "const MODEL_RUNTIME_PARAMETER_SPECS = {", "\n};\n")
               + "".join(_js_function(source, name) for name in names)
               + f"const explicit = {json.dumps(EXPLICIT_RUNTIME)};\nconst frozen = {json.dumps(FROZEN_RUNTIME)};\n"
               + """
const good = {model: 'claude-sonnet-5', max_tokens: 32000, thinking: {type: 'adaptive'},
              output_config: {effort: 'max'}, stream: true, messages: [], context_management: {}};
const results = {
  explicit_runtime_declarable: validateModelRuntime(explicit),
  frozen_runtime_declarable: validateModelRuntime(frozen),
  adaptive_max: validateModelRequestEnvelope(good, explicit),
  lower_effort: validateModelRequestEnvelope({...good, output_config: {effort: 'high'}}, explicit),
  missing_effort: validateModelRequestEnvelope({model: 'claude-sonnet-5', max_tokens: 32000, thinking: {type: 'adaptive'}}, explicit),
  budget_thinking: validateModelRequestEnvelope({...good, thinking: {type: 'enabled', budget_tokens: 31999}}, explicit),
  adaptive_with_budget: validateModelRequestEnvelope({...good, thinking: {type: 'adaptive', budget_tokens: 1}}, explicit),
  no_thinking: validateModelRequestEnvelope({model: 'claude-sonnet-5', max_tokens: 32000, output_config: {effort: 'max'}}, explicit),
  other_model: validateModelRequestEnvelope({...good, model: 'claude-sonnet-4-5'}, explicit),
  other_max_tokens: validateModelRequestEnvelope({...good, max_tokens: 8192}, explicit),
  frozen_enabled_budget: validateModelRequestEnvelope({model: 'claude-sonnet-4-5', max_tokens: 32000,
    thinking: {type: 'enabled', budget_tokens: 31999}}, frozen),
  frozen_rejects_adaptive: validateModelRequestEnvelope({model: 'claude-sonnet-4-5', max_tokens: 32000,
    thinking: {type: 'adaptive'}}, frozen),
  frozen_rejects_effort: validateModelRequestEnvelope({model: 'claude-sonnet-4-5', max_tokens: 32000,
    thinking: {type: 'enabled', budget_tokens: 31999}, output_config: {effort: 'max'}}, frozen),
};
process.stdout.write(JSON.stringify(results));
""")
    completed = subprocess.run([node, "-e", program], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(completed.stdout) == {
        "explicit_runtime_declarable": True, "frozen_runtime_declarable": True, "adaptive_max": True,
        "lower_effort": False, "missing_effort": False, "budget_thinking": False, "adaptive_with_budget": False,
        "no_thinking": False, "other_model": False, "other_max_tokens": False, "frozen_enabled_budget": True,
        "frozen_rejects_adaptive": False, "frozen_rejects_effort": False}
