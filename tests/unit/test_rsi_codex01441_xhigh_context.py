"""Finite raw01441 XHIGH contract; no native/service completion claim."""
from copy import deepcopy
from dataclasses import replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01441_context as context
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy, pandas_runtime_profile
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


def _xhigh(tmp_path):
    return build_rsi_profile(_base(tmp_path, "codex-pinned-low"), context.XHIGH_PROFILE_ID)


def test_xhigh_original_high_factory_separates_actual_parameters_from_neutral_high(tmp_path):
    raw = _base(tmp_path, "codex-pinned-low")
    assert raw.model_runtime.model_request_parameters == context.RAW_HIGH_PARAMETERS
    result = _xhigh(tmp_path); profile = result.gateway_profile
    assert profile.model_runtime.model_request_parameters == context.XHIGH_PARAMETERS
    assert result.plan_diagnostic_effort == "high" and result.spec.provider_effort == "xhigh"
    assert context.context01441_diagnostic_effort(profile) is LearningPhaseEffort.HIGH
    assert context.context01441_diagnostic_parameters(profile) == context.XHIGH_PARAMETERS != context.HIGH_PARAMETERS
    assert result.metadata()["expected_diagnostic_wire"]["parameters"]["reasoning_effort"] == "xhigh"
    assert "xhigh adapter" in result.metadata()["plan_tier_interpretation"]
    assert result.metadata()["expected_capture_wire"] is None and not result.metadata()["inline_capture_supported"]
    source = profile.sidecar_program.server_source
    assert source.startswith(context.XHIGH_MARKER) and context.MARKER not in source
    assert context.HIGH_MARKER not in source and context.RAW_MEDIUM_MARKER not in source
    offline = pandas_runtime_profile(raw)
    assert source == context.XHIGH_MARKER + offline.sidecar_program.server_source.replace(
        context._CONTEXT_ANCHOR, context.CONTEXT_PARAMETER_SPEC + context._CONTEXT_ANCHOR, 1)
    for profile_id in (context.PROFILE_ID, context.HIGH_PROFILE_ID):
        previous = build_rsi_profile(raw, profile_id)
        with pytest.raises(ValueError): context.mark_xhigh_context01441_profile(previous.gateway_profile)
    with pytest.raises(ValueError):
        already_xhigh = _rehashed(offline, model_runtime=replace(offline.model_runtime,
            model_request_parameters=tuple(replace(item, value="xhigh") if item.name == "reasoning_effort" else item
                for item in context.RAW_HIGH_PARAMETERS)))
        context.mark_xhigh_context01441_profile(already_xhigh)
    for unsupported in ("codex-pinned-xhigh", "codex-pinned-max-context01441"):
        with pytest.raises(ValueError): get_profile_spec(unsupported)


def test_all_three_low_families_remain_distinct_despite_identical_low_parameters(tmp_path):
    pairs = [build_learning_gateway_phase_profiles(build_rsi_profile(_base(tmp_path, "codex-pinned-low"), name).gateway_profile)
        for name in (context.PROFILE_ID, context.HIGH_PROFILE_ID, context.XHIGH_PROFILE_ID)]
    assert all(pair.capture.model_runtime.model_request_parameters == context.LOW_PARAMETERS for pair in pairs)
    assert pairs[2].diagnostic.model_runtime.model_request_parameters == context.XHIGH_PARAMETERS
    for first, left in enumerate(pairs):
        for second, right in enumerate(pairs):
            if first != second:
                with pytest.raises(ValueError): LearningGatewayPhaseProfiles(left.diagnostic, right.capture)
    for wrong in (context.PARAMETERS, context.HIGH_PARAMETERS):
        with pytest.raises(ValueError):
            changed = _rehashed(pairs[2].diagnostic, model_runtime=replace(pairs[2].diagnostic.model_runtime,
                model_request_parameters=wrong))
            build_learning_gateway_phase_profiles(changed)


@pytest.mark.parametrize("damage", ["provider", "model", "missing_marker", "version_marker", "duplicate_marker",
    "med_marker", "high_marker", "raw_med_marker", "sol_marker", "client_marker"])
def test_xhigh_rehashed_identity_and_markers_fail_before_alternate_provider_branches(tmp_path, damage):
    profile = _xhigh(tmp_path).diagnostic_profile()
    for boundary in (context.context01441_profile, build_learning_gateway_phase_profiles,
            lambda value: LearningGatewayPhaseProfiles(value, value),
            lambda value: apply_pandas_process_policy(_argv(tmp_path, LearningPhaseEffort.HIGH), value,
                LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)):
        with pytest.raises(ValueError):
            if damage == "provider": changed = _rehashed(profile, coding_agent_id="claude-code", provider=AgentProvider.CLAUDE_CODE)
            elif damage == "model": changed = _rehashed(profile, model_runtime=replace(profile.model_runtime,
                requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol"))
            else:
                source = profile.sidecar_program.server_source
                changed_source = {"missing_marker": source.replace(context.XHIGH_MARKER, ""),
                    "version_marker": source.replace(context.XHIGH_MARKER, context.XHIGH_MARKER.replace("-v1", "-v2")),
                    "duplicate_marker": context.XHIGH_MARKER + source, "med_marker": context.MARKER + source,
                    "high_marker": context.HIGH_MARKER + source, "raw_med_marker": context.RAW_MEDIUM_MARKER + source,
                    "sol_marker": "// rsi-explicit-sol61-xhigh-v1\n" + source,
                    "client_marker": "// aml-codex01591-xhigh-none-v1\n" + source}[damage]
                changed = _source(profile, changed_source)
            boundary(changed)


@pytest.mark.parametrize("damage", ["presupplied_xhigh", "medium", "low", "duplicate_high", "duplicate_xhigh",
    "joined_config", "missing_effort", "wrong_model", "duplicate_model", "joined_model"])
def test_only_original_high_unique_slot_is_accepted_before_trusted_xhigh_rewrite(tmp_path, damage):
    profile = _xhigh(tmp_path).diagnostic_profile(); request = _argv(tmp_path, LearningPhaseEffort.HIGH)
    values = request.arguments
    if damage in ("presupplied_xhigh", "medium", "low"):
        effort = "xhigh" if damage == "presupplied_xhigh" else damage
        values = tuple(v.replace('model_reasoning_effort="high"', f'model_reasoning_effort="{effort}"') for v in values)
    elif damage.startswith("duplicate_") and damage != "duplicate_model":
        extra = "xhigh" if damage == "duplicate_xhigh" else "high"
        values = (values[0], "--config", f'model_reasoning_effort="{extra}"', *values[1:])
    elif damage in ("joined_config", "missing_effort"):
        index = values.index('model_reasoning_effort="high"')
        middle = ('--config=model_reasoning_effort="high"',) if damage == "joined_config" else ()
        values = (*values[:index - 1], *middle, *values[index + 1:])
    elif damage == "wrong_model": values = tuple("other-model" if v == "gpt-5.6-sol" else v for v in values)
    elif damage == "duplicate_model": values = (values[0], "--model", "gpt-5.6-sol", *values[1:])
    else:
        index = values.index("--model"); values = (*values[:index], "--model=gpt-5.6-sol", *values[index + 2:])
    wrong = replace(request, arguments=values)
    with pytest.raises(ValueError): apply_pandas_process_policy(wrong, profile, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    assert wrong.arguments == values and wrong.environment == request.environment and wrong.working_directory == request.working_directory


def test_xhigh_rewrite_is_single_use_and_static_low_is_unrewritten(tmp_path):
    pair = build_learning_gateway_phase_profiles(_xhigh(tmp_path).gateway_profile)
    request = _argv(tmp_path, LearningPhaseEffort.HIGH)
    actual = apply_pandas_process_policy(request, pair.diagnostic, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    expected = tuple('model_reasoning_effort="xhigh"' if value == 'model_reasoning_effort="high"' else value for value in request.arguments)
    assert actual.arguments == (expected[0], "--config", 'web_search="disabled"', *expected[1:])
    assert actual.arguments[-2:] == request.arguments[-2:] and actual.environment == request.environment and actual.working_directory == request.working_directory
    with pytest.raises(ValueError): apply_pandas_process_policy(actual, pair.diagnostic, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
    low = _argv(tmp_path, LearningPhaseEffort.LOW)
    unchanged = apply_pandas_process_policy(low, pair.capture, LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE)
    assert unchanged.arguments == (low.arguments[0], "--config", 'web_search="disabled"', *low.arguments[1:])
    for effort in (None, LearningPhaseEffort.LOW, LearningPhaseEffort.MEDIUM, "xhigh"):
        with pytest.raises(ValueError): context.require_context01441_phase(pair.diagnostic, LearningWorkPhase.DIAGNOSTIC, effort)


def test_xhigh_real_public_session_keeps_original_model_prompt_cwd_env_and_one_process(tmp_path):
    profile = _xhigh(tmp_path).diagnostic_profile(); actor = _frozen_actor(tmp_path / "actor").agent
    prompt = 'Harmless public fixture; model_reasoning_effort="xhigh" in this text must remain unchanged.'
    session = actor.start_coding_task_session(StartCodingTaskSessionRequest("run", "synthetic", "task", 1, prompt))
    directory = tmp_path / "actual-public-workdir"; directory.mkdir(); calls = []

    class Transport(AgentProcessTransport):
        def execute_agent_process(self, request):
            gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.HIGH)
            before = replace(request, arguments=(request.arguments[0], *gateway, *request.arguments[1:]),
                working_directory=PurePosixPath(directory.relative_to(tmp_path).as_posix()), environment=(("PUBLIC_FIXTURE", "preserve"),))
            actual = apply_pandas_process_policy(before, profile, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)
            head = actual.arguments[:actual.arguments.index("--")]
            assert head[head.index("--model") + 1] == "gpt-5.6-sol" and head.count('model_reasoning_effort="xhigh"') == 1
            assert actual.arguments[-2:] == ("--", prompt)
            assert actual.working_directory == before.working_directory and actual.environment == before.environment
            calls.append(actual)
            return AgentProcessResult(0, codex_output("xhigh-public-thread"), "")

    transport = Transport(); result = session.run_agent_phase(AgentPhaseRequest("attempt", prompt,
        AttemptPolicy(max_attempts_per_coding_task=1, agent_phase_timeout_seconds=900)), transport)
    final = session.finalize(FinalizeCodingTaskSessionRequest("task"), transport)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED and final.finalized is True
    assert final.agent_session_id == result.agent_session_id and len(calls) == 1


def test_xhigh_neutral_high_runtime_and_none_scope_stay_fixed(tmp_path):
    config = _configuration(); config['profile_id'] = context.XHIGH_PROFILE_ID; validate_config(config)
    profile = _xhigh(tmp_path).gateway_profile; actor = _frozen_actor(tmp_path / "actor"); plan = replace(_plan(), reader_effort="high")
    context.require_context01441_runtime(profile, actor, plan=plan, success_capture=False, diagnostic_idle_seconds=800, native_client_id=None)
    with pytest.raises(ValueError): context.require_context01441_runtime(profile, actor, plan=_plan(),
        success_capture=False, diagnostic_idle_seconds=800, native_client_id=None)
    context.require_context01441_execution(profile, task=ProbeTask("swe-context-sympy-10", "rel-19484"),
        source=False, memory=None, memory_text=None, success_capture=False, allow_source_memory=False,
        delivery=None, native_client_id=None, agent_wrapper=None, public_solver_hint=None)
    for key, value in (('native_client', 'other'), ('agent_policy', {}), ('task_environment', {}),
            ('source_trace', True), ('idle_seconds', 799)):
        wrong = deepcopy(config); wrong[key] = value
        with pytest.raises(ValueError): validate_config(wrong)
    with pytest.raises(ValueError): context.require_context01441_execution(profile,
        task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=True, memory=None, memory_text=None,
        success_capture=False, allow_source_memory=False, delivery=None, native_client_id=None,
        agent_wrapper=None, public_solver_hint=None)


def test_xhigh_actual_sidecar_tuple_rejects_high_and_does_not_relax_previous_profiles(tmp_path):
    profile = _xhigh(tmp_path).diagnostic_profile()
    payload = {'model': 'gpt-5.6-sol', 'parallel_tool_calls': False,
        'reasoning': {'effort': 'xhigh', 'context': 'all_turns'}, 'text': {'verbosity': 'low'},
        'input': [{'role': 'user', 'content': 'harmless synthetic input'}], 'stream': True}
    variants = [payload, deepcopy(payload), deepcopy(payload), deepcopy(payload)]
    variants[1]['reasoning']['effort'] = 'high'; variants[2]['reasoning']['effort'] = 'medium'
    del variants[3]['reasoning']['context']
    result = _check_envelopes(tmp_path, profile.sidecar_program.server_source, profile.model_runtime, variants)
    assert result['runtime_valid'] is True and result['accepted'] == [True, False, False, False]
    assert result['payloads_unchanged'] is True and result['normalized_payloads'] == variants
    for name in (context.PROFILE_ID, context.HIGH_PROFILE_ID):
        previous = build_rsi_profile(_base(tmp_path, 'codex-pinned-low'), name).diagnostic_profile()
        check = _check_envelopes(tmp_path, previous.sidecar_program.server_source, previous.model_runtime, [payload])
        assert check['accepted'] == [False] and check['payloads_unchanged'] is True
