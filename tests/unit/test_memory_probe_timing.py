"""Execute the actual JavaScript intervention with Node, without a provider."""

import hashlib
import json
import shutil
import subprocess
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
    MEMORY_CONTEXT_PREFIX, ProbeReadTiming, ProbeTimingSpec, ProbeTimingDelivery,
    build_probe_timing_sidecar_program, timing_config, timing_controller_javascript,
    validate_timing_evidence, with_probe_timing_profile,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE, PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)


def _user(text="Fix the task"):
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def _tool(text, call_id="call-1", item_type="function_call_output"):
    return {"type": item_type, "call_id": call_id, "output": text}


def _run(timing, histories, *, memory="frozen experience", options=None):
    node = shutil.which("node")
    assert node, "these tests require Node to execute the actual gateway controller"
    config = timing_config(ProbeTimingSpec(timing, "numeric-related-v1", memory))
    harness = r"""
const crypto = require('crypto');
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const saves = [];
const controller = buildMemoryProbeTimingController(input.config,
  payload => saves.push(payload),
  value => crypto.createHash('sha256').update(value, 'utf8').digest('hex'));
const outcomes = [];
for (let index = 0; index < input.histories.length; index += 1) {
  const envelope = {model: 'gpt-test', stream: true,
    input: input.histories[index], ...(input.options || {})};
  const unchanged = JSON.stringify(envelope);
  try {
    const intervention = controller.prepare(envelope);
    intervention.commit();
    outcomes.push({envelope: intervention.envelope, original_unchanged: JSON.stringify(envelope) === unchanged});
  } catch (error) {
    outcomes.push({error: error.message});
  }
}
process.stdout.write(JSON.stringify({outcomes, evidence: controller.snapshot(), saves}));
"""
    result = subprocess.run(
        [node, "-e", timing_controller_javascript() + harness],
        input=json.dumps({"config": config, "histories": histories, "options": options}),
        text=True, capture_output=True, timeout=10, check=True,
    )
    return json.loads(result.stdout)


def test_task_start_inserts_exact_body_and_preserves_anchor_on_full_history_replay():
    first = [_user()]
    second = first + [_tool("ordinary output")]
    observed = _run(ProbeReadTiming.TASK_START, [first, second])
    message = _user(MEMORY_CONTEXT_PREFIX + "frozen experience")
    assert observed["outcomes"][0]["envelope"]["input"] == first + [message]
    assert observed["outcomes"][1]["envelope"]["input"] == first + [message, second[-1]]
    assert all(row["original_unchanged"] for row in observed["outcomes"])
    assert observed["evidence"]["first_exposure_request_sequence"] == 1
    assert observed["evidence"]["forwarded_injection_request_count"] == 2
    assert [e["event"] for e in observed["evidence"]["events"]] == ["memory_forwarded"]


def test_before_check_no_early_exposure_then_trigger_and_deduplicate_marker():
    first = [_user("Tool will emit AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1")]
    second = first + [_tool("Output:\nAML_MEMORY_PROBE_PENDING_V1:numeric-related-v1\n")]
    third = second + [_tool("AML_MEMORY_PROBE_EXECUTED_V1:numeric-related-v1", "call-2")]
    observed = _run(ProbeReadTiming.BEFORE_PUBLIC_CHECK, [first, second, third])
    assert observed["outcomes"][0]["envelope"]["input"] == first
    assert len(observed["outcomes"][1]["envelope"]["input"]) == len(second) + 1
    assert observed["evidence"]["first_exposure_request_sequence"] == 2
    assert observed["evidence"]["pending_marker_count"] == 1
    assert observed["evidence"]["executed_marker_count"] == 1


def test_after_failure_waits_for_real_failed_tool_output():
    first = [_user()]
    second = first + [_tool("AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1")]
    third = second + [_tool("check failed\nAML_MEMORY_PROBE_EXECUTED_V1:numeric-related-v1\nAML_MEMORY_PROBE_FAILED_V1:numeric-related-v1", "call-2")]
    observed = _run(ProbeReadTiming.AFTER_PUBLIC_CHECK_FAILURE, [first, second, third])
    assert observed["outcomes"][1]["envelope"]["input"] == second
    assert observed["evidence"]["first_exposure_request_sequence"] == 3
    assert observed["evidence"]["failure_marker_count"] == 1


@pytest.mark.parametrize("output", [
    "AML_MEMORY_PROBE_PENDING_V1:different-operation",
    "prefix AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1",
    "AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1 suffix",
    {"stdout": "AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1"},
])
def test_unmatched_or_unsupported_marker_never_injects(output):
    history = [_user(), _tool(output)]
    observed = _run(ProbeReadTiming.BEFORE_PUBLIC_CHECK, [history])
    assert observed["outcomes"][0]["envelope"]["input"] == history
    assert observed["evidence"]["status"] == "not_triggered"
    assert observed["evidence"]["assigned"] is True


@pytest.mark.parametrize("item_type", ["function_call_output", "custom_tool_call_output"])
def test_accepts_explicit_text_blocks_and_crlf(item_type):
    output = [{"type": "input_text", "text": "Output:\r\nAML_MEMORY_PROBE_PENDING_V1:numeric-related-v1\r\n"}]
    observed = _run(ProbeReadTiming.BEFORE_PUBLIC_CHECK, [[_user(), _tool(output, item_type=item_type)]])
    assert observed["evidence"]["status"] == "forwarded"


def test_no_memory_control_has_same_observation_without_an_insertion():
    history = [_user(), _tool("AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1")]
    observed = _run(ProbeReadTiming.BEFORE_PUBLIC_CHECK, [history], memory=None)
    assert observed["outcomes"][0]["envelope"]["input"] == history
    assert observed["evidence"]["pending_marker_count"] == 1
    assert observed["evidence"]["status"] == "not_assigned"


@pytest.mark.parametrize("terminal", ["FAILED", "EXECUTED"])
def test_before_timing_fails_closed_if_pending_barrier_was_bypassed(terminal):
    history = [_user(), _tool("AML_MEMORY_PROBE_PENDING_V1:numeric-related-v1\n"
                             f"AML_MEMORY_PROBE_{terminal}_V1:numeric-related-v1")]
    observed = _run(ProbeReadTiming.BEFORE_PUBLIC_CHECK, [history])
    assert "error" in observed["outcomes"][0]
    assert observed["evidence"]["error"] == "timing_barrier_bypassed"
    assert observed["evidence"]["first_exposure_request_sequence"] is None


def test_compacted_history_fails_closed_instead_of_relocating_memory():
    observed = _run(ProbeReadTiming.TASK_START, [[_user()], [_user("summary")]])
    assert "error" in observed["outcomes"][1]
    assert observed["evidence"]["error"] == "input_history_anchor_changed"
    assert observed["evidence"]["forwarded_injection_request_count"] == 1


def test_incremental_responses_input_is_rejected():
    observed = _run(ProbeReadTiming.TASK_START, [[_user()]], options={"previous_response_id": "resp_1"})
    assert observed["evidence"]["error"] == "full_responses_input_required"
    assert observed["evidence"]["first_exposure_request_sequence"] is None


def test_evidence_never_contains_memory_or_tool_output():
    observed = _run(ProbeReadTiming.TASK_START, [[_user("private task text"), _tool("private tool text")]],
                    memory="private memory text")
    evidence = json.dumps(observed["saves"])
    assert "private" not in evidence
    assert hashlib.sha256(b"private memory text").hexdigest() in evidence


def test_generated_sidecar_is_independently_hashed_and_node_syntax_valid():
    spec = ProbeTimingSpec(ProbeReadTiming.BEFORE_PUBLIC_CHECK, "numeric-related-v1", "example")
    program = build_probe_timing_sidecar_program(spec)
    assert program.server_source_sha256 != PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    assert hashlib.sha256(PRODUCTION_GATEWAY_SIDECAR_SOURCE.encode()).hexdigest() == PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    assert program.server_source.index("validateModelRequestEnvelope(envelope") < program.server_source.index("amlTiming.prepare(envelope)")
    assert program.server_source.index("record.forwarded = true;") < program.server_source.index("amlIntervention.commit();")
    subprocess.run([shutil.which("node"), "--check", "-"], input=program.server_source,
                   text=True, capture_output=True, timeout=10, check=True)


@pytest.mark.parametrize("kwargs", [
    {"timing": "task_start", "operation_id": "task", "memory_text": "memory"},
    {"timing": ProbeReadTiming.TASK_START, "operation_id": "task\nmarker", "memory_text": "memory"},
    {"timing": ProbeReadTiming.TASK_START, "operation_id": "task", "memory_text": " "},
    {"timing": ProbeReadTiming.TASK_START, "operation_id": "task", "memory_text": "a" * 65537},
])
def test_invalid_specs_are_rejected(kwargs):
    with pytest.raises(ValueError):
        ProbeTimingSpec(**kwargs)


def test_observer_reads_only_owned_gateway_evidence_and_preserves_unknown():
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "numeric-related-v1", "frozen experience")
    evidence = _run(ProbeReadTiming.TASK_START, [[_user()]])["evidence"]
    calls = []
    def runner(argv, timeout):
        calls.append((argv, timeout))
        return SimpleNamespace(returncode=0, stdout=json.dumps(evidence))
    runtime = SimpleNamespace(
        deployment=SimpleNamespace(container=SimpleNamespace(container_id="owned-id"),
                                   control_node_executable=PurePosixPath("/usr/local/bin/node")),
        _owned_container_labels=lambda container, timeout: True,
        _command_runner=runner,
    )
    position = SimpleNamespace(_task_environment=SimpleNamespace(_gateway_runtime=runtime))
    result = ProbeTimingDelivery(spec).observe(position)
    assert result["exposed"] is True
    assert len(calls) == 1
    assert calls[0][0][:6] == ("docker", "exec", "--user", "10001:10001", "owned-id", "/usr/local/bin/node")
    assert "aml-memory-probe-timing.json" in calls[0][0][-1]
    runtime._owned_container_labels = lambda container, timeout: False
    result = ProbeTimingDelivery(spec).observe(position)
    assert result["exposed"] is None
    assert result["status"] == "unknown"
    assert len(calls) == 1


def test_evidence_rejects_unexpected_potentially_private_data():
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "numeric-related-v1", "frozen experience")
    evidence = _run(ProbeReadTiming.TASK_START, [[_user()]])["evidence"]
    assert validate_timing_evidence(json.dumps(evidence), spec) == evidence
    evidence["raw_input"] = "should never enter an artifact"
    with pytest.raises(ValueError, match="schema keys"):
        validate_timing_evidence(json.dumps(evidence), spec)


def test_sidecar_refuses_linux_single_argument_overflow():
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "task", "m" * 65536)
    with pytest.raises(ValueError, match="single-argument budget"):
        build_probe_timing_sidecar_program(spec)


def test_complete_sidecar_initializes_controller_before_rejecting_missing_environment(tmp_path):
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "numeric-related-v1", "memory")
    program = build_probe_timing_sidecar_program(spec)
    evidence_file = tmp_path / "timing-evidence.json"
    # Only relocate the evidence file so independent local tests never collide.
    source = program.server_source.replace(
        '"/tmp/aml-memory-probe-timing.json"', json.dumps(str(evidence_file)),
    )
    result = subprocess.run([shutil.which("node"), "-e", source], env={},
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == 90  # Original sidecar's missing-topology rejection.
    assert result.stderr == ""
    evidence = validate_timing_evidence(evidence_file.read_text(), spec)
    assert evidence["status"] == "not_triggered"
    assert evidence["observed_request_count"] == 0


@pytest.mark.parametrize("timing,event_stage", [
    (ProbeReadTiming.TASK_START, "task_start"),
    (ProbeReadTiming.BEFORE_PUBLIC_CHECK, "before_related_operation"),
    (ProbeReadTiming.AFTER_PUBLIC_CHECK_FAILURE, "after_related_failure"),
])
def test_delivery_has_existing_memory_event_stage_vocabulary(timing, event_stage):
    delivery = ProbeTimingDelivery(ProbeTimingSpec(timing, "task", "memory"))
    assert delivery.event_stage == event_stage


@pytest.mark.parametrize("layer", ["offline", "astra-medium", "astra-high-goal"])
def test_timing_preserves_existing_model_network_and_budget_profiles(tmp_path, layer):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile, pandas_runtime_profile
    from tests.unit.test_pandas_goal_gateway import _profile

    original = _profile(tmp_path)
    if layer == "astra-high-goal":
        original = pandas_goal_runtime_profile(
            astra_medium_runtime_profile(original, effort="high"),
            max_model_requests=74, max_model_wall_seconds=601)
    else:
        if layer == "astra-medium":
            original = astra_medium_runtime_profile(original, effort="medium")
        original = pandas_runtime_profile(original)
    original_source = original.sidecar_program.server_source
    updated = ProbeTimingDelivery(
        ProbeTimingSpec(ProbeReadTiming.TASK_START, "real-repo", "source experience"),
        prompt_suffix="",
    ).build_profile(original)
    source = updated.sidecar_program.server_source
    assert original.sidecar_program.server_source == original_source
    assert updated.model_runtime == original.model_runtime
    assert updated.attempt_gateway_policy == original.attempt_gateway_policy
    assert updated.profile_contract_id == original.profile_contract_id
    assert updated.profile_content_sha256 == updated.expected_content_sha256()
    assert updated.profile_content_sha256 != original.profile_content_sha256
    assert "function pandasNetworkEnvelopeRejection(" in source
    assert source.index("const pandasNetworkReason") < source.index("amlTiming.prepare(envelope)")
    if layer.startswith("astra"):
        assert f"// pandas-goal-explicit-{layer.split('-goal')[0]}" in source
    if layer == "astra-high-goal":
        assert "function createPandasGoalBudget(" in source
        assert "createPandasGoalBudget(74, 601000," in source
        assert source.index("amlTiming.prepare(envelope)") < source.index("const pandasGoalReason")
        diagnostic = build_learning_gateway_phase_profiles(updated).diagnostic
        assert {p.name: p.value for p in diagnostic.model_runtime.model_request_parameters}["reasoning_effort"] == "high"
    subprocess.run([shutil.which("node"), "--check", "-"], input=source,
                   text=True, capture_output=True, timeout=10, check=True)


@pytest.mark.parametrize("anchor", [
    "const http = require('http');",
    "    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');",
    "    record.forwarded = true;",
])
@pytest.mark.parametrize("copies", [0, 2])
def test_composed_timing_rejects_missing_or_ambiguous_seams(anchor, copies):
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "task", "memory")
    with pytest.raises(ValueError, match="seam changed"):
        build_probe_timing_sidecar_program(spec, base_source=(
            PRODUCTION_GATEWAY_SIDECAR_SOURCE.replace(anchor, anchor * copies)))


def test_composed_timing_rejects_duplicate_controller(tmp_path):
    from tests.unit.test_pandas_goal_gateway import _profile
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "task", "memory")
    updated = with_probe_timing_profile(_profile(tmp_path), spec)
    with pytest.raises(ValueError, match="already applied"):
        with_probe_timing_profile(updated, spec)


@pytest.mark.parametrize("memory", [None, "source experience"])
def test_composed_real_sidecar_injects_at_wire_and_keeps_offline_and_goal_limits(
    tmp_path, monkeypatch, memory,
):
    from agent_memory_lab.experiment_orchestrator import pandas_goal_gateway as goal
    from agent_memory_lab.experiment_orchestrator import pandas_probe_network as network
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
    from tests.integration import test_production_gateway_sidecar_contract as contract
    from tests.unit.test_pandas_goal_gateway import _profile

    monkeypatch.setattr(network, "NETWORK_EVIDENCE_PATH", str(tmp_path / "network.json"))
    monkeypatch.setattr(goal, "GOAL_EVIDENCE_PATH", str(tmp_path / "goal.json"))
    original = goal.pandas_goal_runtime_profile(
        astra_medium_runtime_profile(_profile(tmp_path), effort="high"),
        max_model_requests=1, max_model_wall_seconds=600)
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "real-repository-task", memory)
    delivery = ProbeTimingDelivery(spec, prompt_suffix="")
    assert delivery.prompt_suffix == ""
    updated = delivery.build_profile(original)
    source = updated.sidecar_program.server_source.replace(
        '"/tmp/aml-memory-probe-timing.json"', json.dumps(str(tmp_path / "timing.json")))
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE", source)
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256",
                        hashlib.sha256(source.encode()).hexdigest())
    history = [_user("Fix this real repository task")]
    body = contract._codex_request_body(model="gpt-6-astra", input=history)
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port)):
        upstream.codex_response_model = "gpt-6-astra"
        runtime = contract._runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="timing-composed-bootstrap")
        runtime.close_oauth_bootstrap()
        contract._activate(runtime, attempt_id="timing-composed-attempt",
            grant_id="timing-composed-grant", model_runtime=updated.model_runtime,
            policy=contract._attempt_policy_with_limits(
                policy_id="timing-composed-policy", model_requests=10, model_rate=10))
        blocked = contract._codex_request_body(model="gpt-6-astra", input=history,
                                               tools=[{"type": "web_search"}])
        assert contract._send_model_request(blocked)[0] == 403
        assert contract._send_model_request(body)[0] == 200
        assert contract._send_model_request(body)[0] == 403
        closed = contract._close(runtime, "timing-composed-grant", late=False)
        assert closed.grant_evidence.gateway_usage_seal.model_provider_request_count == 1
        assert len(upstream.requests) == 1
        received = json.loads(upstream.requests[0]["body"])
        assert received["input"] == history + (
            [_user(MEMORY_CONTEXT_PREFIX + memory)] if memory else [])
        assert received["model"] == "gpt-6-astra"
        assert received["reasoning"]["effort"] == "high"
    timing = validate_timing_evidence((tmp_path / "timing.json").read_text(), spec)
    assert timing["status"] == ("forwarded" if memory else "not_assigned")
    assert timing["forwarded_injection_request_count"] == (1 if memory else 0)
    assert timing["first_exposure_request_sequence"] == (1 if memory else None)
    network_evidence = json.loads((tmp_path / "network.json").read_text())
    assert network_evidence["rejected_requests"] == 1
    budget = goal.validate_goal_evidence((tmp_path / "goal.json").read_text())
    assert budget["forwarded_model_requests"] == 1
    assert budget["rejected_requests"] == 1


@pytest.mark.parametrize("timing,memory", [
    (ProbeReadTiming.TASK_START, "source experience"),
    (ProbeReadTiming.BEFORE_PUBLIC_CHECK, None),
    (ProbeReadTiming.AFTER_PUBLIC_CHECK_FAILURE, None),
])
def test_claude_timing_only_admits_unconditioned_task_start(tmp_path, timing, memory):
    from agent_memory_lab.authentication import AgentProvider
    from tools.rsi_memory_study.profiles import build_rsi_profile
    from tests.unit.test_pandas_goal_gateway import _profile

    original = build_rsi_profile(
        _profile(tmp_path, AgentProvider.CLAUDE_CODE), "claude-sonnet5-high",
    ).gateway_profile
    with pytest.raises(ValueError, match="unconditioned task-start"):
        ProbeTimingDelivery(ProbeTimingSpec(timing, "real-repository-task", memory),
                            prompt_suffix="").build_profile(original)


def test_claude_none_real_sidecar_preserves_messages_effort_network_and_request_limits(
    tmp_path, monkeypatch,
):
    from agent_memory_lab.authentication import AgentProvider
    from agent_memory_lab.experiment_orchestrator import pandas_probe_network as network
    from tools.rsi_memory_study.profiles import build_rsi_profile
    from tests.integration import test_production_gateway_sidecar_contract as contract
    from tests.unit.test_pandas_goal_gateway import _profile

    monkeypatch.setattr(network, "NETWORK_EVIDENCE_PATH", str(tmp_path / "network.json"))
    provider = AgentProvider.CLAUDE_CODE
    resolution = build_rsi_profile(_profile(tmp_path, provider), "claude-sonnet5-high")
    original = resolution.gateway_profile
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "real-repository-task", None)
    updated = ProbeTimingDelivery(spec, prompt_suffix="").build_profile(original)
    assert updated.model_runtime == original.model_runtime
    assert updated.attempt_gateway_policy == original.attempt_gateway_policy
    assert updated.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    assert updated.profile_content_sha256 == updated.expected_content_sha256()
    source = updated.sidecar_program.server_source.replace(
        '"/tmp/aml-memory-probe-timing.json"', json.dumps(str(tmp_path / "timing.json")))
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE", source)
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256",
                        hashlib.sha256(source.encode()).hexdigest())
    request = {
        "model": "claude-sonnet-5", "max_tokens": 32000,
        "thinking": {"type": "adaptive"}, "output_config": {"effort": "high"},
        "system": [{"type": "text", "text": "Keep the task behavior unchanged."}],
        "messages": [{"role": "user", "content": [{"type": "text", "text": "Fix the task."}]}],
        "tools": [{"name": "Bash", "description": "Local shell", "input_schema": {
            "type": "object", "properties": {"command": {"type": "string"}}}}],
    }
    second = {**request, "messages": request["messages"] + [
        {"role": "assistant", "content": [{"type": "text", "text": "I will inspect the code."}]},
        {"role": "user", "content": [{"type": "text", "text": "Continue."}]},
    ]}
    encode = lambda body: json.dumps(body).encode()
    path = "/v1/messages"
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port, provider=provider)):
        upstream.claude_response_model = "claude-sonnet-5"
        runtime = contract._runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="claude-none-bootstrap")
        runtime.close_oauth_bootstrap()
        contract._activate(runtime, attempt_id="claude-none-attempt", grant_id="claude-none-grant",
            provider=provider, model_runtime=resolution.diagnostic_profile().model_runtime,
            policy=contract._attempt_policy_with_limits(
                policy_id="claude-none-policy", provider=provider, model_requests=2, model_rate=2))
        wrong_effort = {**request, "output_config": {"effort": "low"}}
        assert contract._send_model_request(encode(wrong_effort), path=path)[0] == 400
        blocked = {**request, "tools": [{"name": "WebSearch", "input_schema": {}}]}
        assert contract._send_model_request(encode(blocked), path=path)[0] == 403
        assert contract._send_model_request(encode(request), path=path)[0] == 200
        assert contract._send_model_request(encode(second), path=path)[0] == 200
        assert contract._send_model_request(encode(request), path=path)[0] == 429
        closed = contract._close(runtime, "claude-none-grant", late=False)
        seal = closed.grant_evidence.gateway_usage_seal
        assert seal.model_provider_request_count == 2
        observation = closed.grant_evidence.model_runtime_observation
        assert observation.inference_request_count == 2
        assert observation.inference_parameter_capture_complete is True
        assert observation.model_runtime == resolution.diagnostic_profile().model_runtime
        assert [json.loads(row["body"]) for row in upstream.requests] == [request, second]
    timing = validate_timing_evidence((tmp_path / "timing.json").read_text(), spec)
    assert timing["status"] == "not_assigned"
    assert timing["injection_channel"] == "none"
    assert timing["marker_source"] == "none"
    assert timing["observed_request_count"] == 2
    assert timing["forwarded_injection_request_count"] == 0
    assert timing["first_exposure_request_sequence"] is None
    assert timing["events"] == []
    assert json.loads((tmp_path / "network.json").read_text())["rejected_requests"] == 1


def test_unconditioned_messages_controller_never_scans_or_modifies_messages_and_rejects_responses():
    spec = ProbeTimingSpec(ProbeReadTiming.TASK_START, "real-repository-task", None)
    configuration = {**timing_config(spec), "unconditioned_messages": True}
    harness = r"""
const crypto = require('crypto');
const config = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const controller = buildMemoryProbeTimingController(config, () => {},
  value => crypto.createHash('sha256').update(value, 'utf8').digest('hex'));
const request = {model: 'claude-test', messages: [{role: 'user', content: [
  {type: 'text', text: 'AML_MEMORY_PROBE_PENDING_V1:real-repository-task'},
]}]};
const original = JSON.stringify(request);
const first = controller.prepare(request);
first.commit();
const valid = controller.snapshot();
let mixedRejected = false, laterRejected = false;
try { controller.prepare({...request, input: []}); } catch (_) { mixedRejected = true; }
try { controller.prepare(request); } catch (_) { laterRejected = true; }
process.stdout.write(JSON.stringify({valid, mixedRejected, laterRejected,
  sameObject: first.envelope === request, unchanged: JSON.stringify(request) === original}));
"""
    result = subprocess.run([shutil.which("node"), "-e", timing_controller_javascript() + harness],
        input=json.dumps(configuration), text=True, capture_output=True, timeout=10, check=True)
    observed = json.loads(result.stdout)
    assert observed["sameObject"] is True and observed["unchanged"] is True
    assert observed["mixedRejected"] is True and observed["laterRejected"] is True
    evidence = validate_timing_evidence(json.dumps(observed["valid"]), spec)
    assert evidence["observed_request_count"] == 1
    assert evidence["pending_marker_count"] == 0
    assert evidence["forwarded_injection_request_count"] == 0
    assert evidence["events"] == []
    evidence["forwarded_injection_request_count"] = 1
    with pytest.raises(ValueError, match="unconditioned Messages"):
        validate_timing_evidence(json.dumps(evidence), spec)


@pytest.mark.parametrize("timing,memory", [
    (ProbeReadTiming.TASK_START, "memory"),
    (ProbeReadTiming.BEFORE_PUBLIC_CHECK, None),
    (ProbeReadTiming.AFTER_PUBLIC_CHECK_FAILURE, None),
])
def test_messages_passthrough_builder_cannot_enable_memory_or_marker_timing(timing, memory):
    with pytest.raises(ValueError, match="unconditioned task-start"):
        build_probe_timing_sidecar_program(
            ProbeTimingSpec(timing, "task", memory), unconditioned_messages=True,
        )
