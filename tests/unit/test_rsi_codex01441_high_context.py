"""Finite raw01441 HIGH boundaries; fresh native/service proof is separate."""
from copy import deepcopy
from dataclasses import replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01441_context as context
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    apply_pandas_process_policy, pandas_runtime_profile, rsi_pinned_medium_runtime_profile,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
from agent_memory_lab.models.agent import (AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessResult,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest)
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.policies import AttemptPolicy
from tests.interface_contract.test_codex_coding_agent import codex_output
from tests.unit.test_rsi_codex01441_context import _argv, _configuration, _frozen_actor, _plan
from tests.unit.test_rsi_codex01591_high_none import _source
from tests.unit.test_rsi_codex01591_parameters import _check_envelopes
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_sol61_medium_profile import _rehashed
from tools.rsi_memory_study.profiles import build_rsi_profile, get_profile_spec
from tools.rsi_memory_study.run_stage import validate_config


def _high(tmp_path):
    return build_rsi_profile(_base(tmp_path, "codex-pinned-low"), context.HIGH_PROFILE_ID)


def test_high_derives_original_high_without_med_converter_and_preserves_med_bytes(tmp_path):
    raw = _base(tmp_path, "codex-pinned-low")
    assert raw.model_runtime.model_request_parameters == context.RAW_HIGH_PARAMETERS
    high = _high(tmp_path)
    offline = pandas_runtime_profile(raw)
    expected_source = context.HIGH_MARKER + offline.sidecar_program.server_source.replace(
        context._CONTEXT_ANCHOR, context.CONTEXT_PARAMETER_SPEC + context._CONTEXT_ANCHOR, 1)
    assert high.gateway_profile.sidecar_program.server_source == expected_source
    assert context.RAW_MEDIUM_MARKER not in expected_source and context.MARKER not in expected_source
    assert high.gateway_profile.model_runtime.model_request_parameters == context.HIGH_PARAMETERS
    assert high.plan_diagnostic_effort == "high" and high.metadata()["expected_provider_effort"] == "high"
    assert high.metadata()["expected_capture_wire"] is None and high.metadata()["inline_capture_supported"] is False
    medium = build_rsi_profile(raw, context.PROFILE_ID)
    medium_offline = pandas_runtime_profile(rsi_pinned_medium_runtime_profile(raw))
    medium_source = context.MARKER + medium_offline.sidecar_program.server_source.replace(
        context._CONTEXT_ANCHOR, context.CONTEXT_PARAMETER_SPEC + context._CONTEXT_ANCHOR, 1)
    assert medium.gateway_profile.sidecar_program.server_source == medium_source
    assert medium.gateway_profile.model_runtime.model_request_parameters == context.PARAMETERS
    assert context.HIGH_MARKER not in medium_source
    with pytest.raises(ValueError): context.mark_high_context01441_profile(medium_offline)
    with pytest.raises(ValueError):
        falsely_relabeled = _rehashed(medium_offline, model_runtime=replace(medium_offline.model_runtime,
            model_request_parameters=context.RAW_HIGH_PARAMETERS))
        context.mark_high_context01441_profile(falsely_relabeled)
    for unknown in ("codex-pinned-high", "codex-pinned-max-context01441"):
        with pytest.raises(ValueError): get_profile_spec(unknown)


def test_high_low_phase_pair_and_medium_family_cannot_be_crossed(tmp_path):
    high = build_learning_gateway_phase_profiles(_high(tmp_path).gateway_profile)
    med = build_learning_gateway_phase_profiles(build_rsi_profile(_base(tmp_path, "codex-pinned-low"), context.PROFILE_ID).gateway_profile)
    assert high.diagnostic.model_runtime.model_request_parameters == context.HIGH_PARAMETERS
    assert high.capture.model_runtime.model_request_parameters == med.capture.model_runtime.model_request_parameters == context.LOW_PARAMETERS
    assert context.context01441_diagnostic_effort(high.capture) is LearningPhaseEffort.HIGH
    context.require_context01441_phase(high.diagnostic, LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH)
    context.require_context01441_phase(high.capture, LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW)
    for pair in ((high.diagnostic, med.capture), (med.diagnostic, high.capture)):
        with pytest.raises(ValueError): LearningGatewayPhaseProfiles(*pair)
    for phase, effort in ((LearningWorkPhase.DIAGNOSTIC, None), (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
                         (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM), (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH)):
        with pytest.raises(ValueError): context.require_context01441_phase(high.diagnostic, phase, effort)


@pytest.mark.parametrize("damage", ["provider", "model", "medium_parameters", "missing_marker", "version_marker",
    "duplicate_marker", "med_marker", "raw_med_marker", "client_marker"])
def test_high_marked_rehashed_identity_fails_at_all_shared_entries(tmp_path, damage):
    profile = _high(tmp_path).diagnostic_profile()
    for boundary in (context.context01441_profile, build_learning_gateway_phase_profiles,
            lambda value: LearningGatewayPhaseProfiles(value, value),
            lambda value: apply_pandas_process_policy(_argv(tmp_path, LearningPhaseEffort.HIGH), value,
                LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)):
        with pytest.raises(ValueError):
            if damage == "provider": changed = _rehashed(profile, coding_agent_id="claude-code", provider=AgentProvider.CLAUDE_CODE)
            elif damage == "model": changed = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                requested_model_id="gpt-6-astra", resolved_model_id="gpt-6-astra"))
            elif damage == "medium_parameters": changed = _rehashed(profile,
                model_runtime=replace(profile.model_runtime, model_request_parameters=context.PARAMETERS))
            else:
                source = profile.sidecar_program.server_source
                value = {"missing_marker": source.replace(context.HIGH_MARKER, ""),
                    "version_marker": source.replace(context.HIGH_MARKER, context.HIGH_MARKER.replace("-v1", "-v2")),
                    "duplicate_marker": context.HIGH_MARKER + source,
                    "med_marker": context.MARKER + source, "raw_med_marker": context.RAW_MEDIUM_MARKER + source,
                    "client_marker": "// aml-codex01591-high-none-v1\n" + source}[damage]
                changed = _source(profile, value)
            boundary(changed)


@pytest.mark.parametrize("damage", ["medium_slot", "duplicate_effort", "missing_effort", "wrong_model", "duplicate_model"])
def test_high_unique_argv_slots_are_validated_without_effort_or_model_rewrite(tmp_path, damage):
    profile = _high(tmp_path).diagnostic_profile(); request = _argv(tmp_path, LearningPhaseEffort.HIGH)
    argv = request.arguments
    if damage == "medium_slot": argv = tuple(v.replace('model_reasoning_effort="high"', 'model_reasoning_effort="medium"') for v in argv)
    elif damage == "duplicate_effort": argv = (argv[0], "--config", 'model_reasoning_effort="high"', *argv[1:])
    elif damage == "missing_effort":
        index = argv.index('model_reasoning_effort="high"'); argv = (*argv[:index - 1], *argv[index + 1:])
    elif damage == "wrong_model": argv = tuple("gpt-6-astra" if v == "gpt-5.6-sol" else v for v in argv)
    else: argv = (argv[0], "--model", "gpt-5.6-sol", *argv[1:])
    wrong = replace(request, arguments=argv)
    with pytest.raises(ValueError): apply_pandas_process_policy(wrong, profile, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    assert wrong.arguments == argv and wrong.environment == request.environment and wrong.working_directory == request.working_directory


def test_high_public_session_one_process_unchanged_prompt_cwd_env_and_original_model(tmp_path):
    profile = _high(tmp_path).diagnostic_profile(); actor = _frozen_actor(tmp_path / "actor").agent
    prompt = "Harmless public HIGH fixture; model_reasoning_effort=medium here is plain prompt text."
    session = actor.start_coding_task_session(StartCodingTaskSessionRequest("run", "synthetic", "task", 1, prompt))
    actual = tmp_path / "public-workdir"; actual.mkdir(); calls = []

    class Transport(AgentProcessTransport):
        def execute_agent_process(self, request):
            assert request.arguments[-2:] == ("--", prompt)
            gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
            request = replace(request, arguments=(request.arguments[0], *gateway, *request.arguments[1:]),
                working_directory=PurePosixPath(actual.relative_to(tmp_path).as_posix()), environment=(("PUBLIC_FIXTURE", "keep-nonempty"),))
            transformed = apply_pandas_process_policy(request, profile, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
            assert transformed.arguments == (request.arguments[0], "--config", 'web_search="disabled"', *request.arguments[1:])
            assert transformed.environment == request.environment and transformed.working_directory == request.working_directory
            calls.append(transformed)
            return AgentProcessResult(0, codex_output("high-public-thread"), "")

    transport = Transport(); result = session.run_agent_phase(AgentPhaseRequest("attempt", prompt,
        AttemptPolicy(max_attempts_per_coding_task=1, agent_phase_timeout_seconds=900)), transport)
    final = session.finalize(FinalizeCodingTaskSessionRequest("task"), transport)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert final.finalized is True and final.agent_session_id == result.agent_session_id and len(calls) == 1


def test_high_config_runtime_budget_and_scope_remain_fixed(tmp_path):
    config = _configuration(); config['profile_id'] = context.HIGH_PROFILE_ID
    validate_config(config); validate_config(_configuration())
    profile = _high(tmp_path).gateway_profile; actor = _frozen_actor(tmp_path / "actor")
    high_plan = replace(_plan(), reader_effort="high")
    context.require_context01441_runtime(profile, actor, plan=high_plan, success_capture=False,
        diagnostic_idle_seconds=800, native_client_id=None)
    for plan, capture, idle, client in ((_plan(), False, 800, None), (high_plan, True, 800, None),
            (high_plan, False, 799, None), (high_plan, False, 800, "codex01591-high-none-v1")):
        with pytest.raises(ValueError): context.require_context01441_runtime(profile, actor, plan=plan,
            success_capture=capture, diagnostic_idle_seconds=idle, native_client_id=client)
    for key, value in (('native_client', 'codex01591-high-none-v1'), ('agent_policy', {}),
            ('task_environment', {}), ('source_trace', True), ('reader_seconds', 899)):
        changed = deepcopy(config); changed[key] = value
        with pytest.raises(ValueError): validate_config(changed)
    for role, capture in (('source', False), ('writer', False), ('source', True)):
        with pytest.raises(ValueError): build_rsi_profile(_base(tmp_path, 'codex-pinned-low'),
            context.HIGH_PROFILE_ID, role=role, inline_capture=capture)


def test_high_actual_sidecar_four_parameters_and_medium_not_relaxed(tmp_path):
    profile = _high(tmp_path).diagnostic_profile()
    payload = {'model': 'gpt-5.6-sol', 'parallel_tool_calls': False,
        'reasoning': {'effort': 'high', 'context': 'all_turns'}, 'text': {'verbosity': 'low'},
        'input': [{'role': 'user', 'content': 'harmless synthetic input'}], 'stream': True}
    values = [payload, deepcopy(payload), deepcopy(payload), deepcopy(payload)]
    values[1]['reasoning']['effort'] = 'medium'; values[2]['reasoning']['effort'] = 'low'
    del values[3]['reasoning']['context']
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, profile.model_runtime, values)
    assert result['runtime_valid'] is True and result['accepted'] == [True, False, False, False]
    assert result['payloads_unchanged'] is True and result['normalized_payloads'] == values
    med = build_rsi_profile(_base(tmp_path, 'codex-pinned-low'), context.PROFILE_ID).diagnostic_profile()
    previous = _check_envelopes(tmp_path, med.sidecar_program.server_source, med.model_runtime, [payload])
    assert previous['accepted'] == [False] and previous['payloads_unchanged'] is True
