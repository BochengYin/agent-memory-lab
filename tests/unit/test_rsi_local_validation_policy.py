"""Prospective finite policy tests; no provider or native process is needed."""
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.models.agent import FinalizeCodingTaskSessionRequest
from tests.unit.test_rsi_codex_self_review_policy import (
    BASELINE, CONDITIONS, RecordingCodex, RecordingTransport, _execution_arguments,
    _phase, _selected_config, _start, _string_values,
)
from tests.unit.test_solver_calibration_report import (
    _policy_stage, build_report, dump, evidence,
)


EXPECTED_LOCAL_TEXT = (
    "Start by inspecting the current repository and turning the user's requested behavior into a small executable local check. "
    "Run the check before changing production code so it demonstrates the problem. "
    "Then implement the change and rerun that check together with relevant existing tests, using the repository's documented environment. "
    "Inspect the final diff and resolve any remaining failures you caused. "
    "Preserve the requested scope and existing behavior; do not weaken, skip, or bypass checks to obtain a pass. "
    "Keep this work within the existing time and tool limits. "
    "In the final response, report the checks actually run and any unresolved uncertainty."
)


def _new_selection():
    return dict(policy.LOCAL_VALIDATION_POLICY_SELECTION)


def _new_wrapper(tmp_path):
    return policy.AgentPolicyWrapper(_new_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'policy-application.json')


def _new_config():
    config = _selected_config()
    config['agent_policy'] = _new_selection()
    return config


def test_v1_constants_descriptor_and_suffix_remain_exact():
    assert policy.POLICY_ID == 'generic-self-review-v1'
    assert policy.POLICY_SHA256 == '3b252f1083e7e50459d5ae9ddbdebacfdb8397da2ba8eb4cf9cad1aad3ab2ac4'
    assert hashlib.sha256(policy.POLICY_TEXT.encode()).hexdigest() == policy.POLICY_SHA256
    assert policy.POLICY_SUFFIX == '\n\n' + policy._OPEN + '\n' + policy.POLICY_TEXT + '\n' + policy._CLOSE
    assert policy.policy_suffix(dict(policy.POLICY_SELECTION)) == policy.POLICY_SUFFIX
    assert policy.policy_descriptor(dict(policy.POLICY_SELECTION)) == {
        'schema': 'rsi-memory-v1.versioned-agent-policy/v1', 'policy_id': policy.POLICY_ID,
        'sha256': policy.POLICY_SHA256, 'text_bytes': len(policy.POLICY_TEXT.encode()),
        'suffix_sha256': hashlib.sha256(policy.POLICY_SUFFIX.encode()).hexdigest(),
        'placement': 'append_once_to_paired_initial_input', 'single_native_process': True,
        'prompt_policy_changed': True, 'source_memory': False,
        'self_review_performance': 'not_inferred_from_instruction_presence'}


@pytest.mark.parametrize('native_client,profile,effort', CONDITIONS)
def test_v1_four_existing_native_pairs_remain_admitted(tmp_path, native_client, profile, effort):
    config = _selected_config(); config.update(native_client=native_client, profile_id=profile)
    assert policy.validate_agent_policy_config(config) is None
    wrapper = policy.AgentPolicyWrapper(dict(policy.POLICY_SELECTION), lambda agent: agent,
        receipt_path=tmp_path / 'v1.json')
    args = _execution_arguments(); args.update(native_client_id=native_client,
        plan=replace(args['plan'], reader_effort=effort))
    assert policy.require_agent_policy_execution(wrapper, **args) is None


def test_new_policy_is_exact_fixed_generic_text_and_max_only(tmp_path):
    assert policy.LOCAL_VALIDATION_POLICY_ID == 'generic-local-validation-v1'
    assert policy.LOCAL_VALIDATION_POLICY_TEXT == EXPECTED_LOCAL_TEXT
    assert policy.LOCAL_VALIDATION_POLICY_SHA256 == hashlib.sha256(EXPECTED_LOCAL_TEXT.encode()).hexdigest()
    assert policy.policy_suffix(_new_selection()) == policy.LOCAL_VALIDATION_POLICY_SUFFIX
    assert policy.validate_agent_policy_config(_new_config()) is None
    assert policy.require_agent_policy_execution(_new_wrapper(tmp_path), **_execution_arguments()) is None
    for forbidden in ('sympy', 'rel-19484', 'reference patch', 'hidden test', 'previous task', 'source memory'):
        assert forbidden not in policy.LOCAL_VALIDATION_POLICY_TEXT.casefold()


@pytest.mark.parametrize('native_client,profile,effort', [
    (client.CLIENT_ID, client.PROFILE_ID, 'medium'),
    (client.HIGH_CLIENT_ID, client.HIGH_PROFILE_ID, 'high'),
    (client.XHIGH_CLIENT_ID, client.XHIGH_PROFILE_ID, 'high'),
])
def test_new_policy_rejects_other_sol_pairs_before_receipt_or_agent_work(tmp_path, native_client, profile, effort):
    config = _new_config(); config.update(native_client=native_client, profile_id=profile)
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)
    wrapper = _new_wrapper(tmp_path); args = _execution_arguments()
    args.update(native_client_id=native_client, plan=replace(args['plan'], reader_effort=effort))
    with pytest.raises(ValueError): policy.require_agent_policy_execution(wrapper, **args)
    assert not wrapper.receipt_path.exists()


@pytest.mark.parametrize('native_client,profile', [
    (client.MAX_CLIENT_ID, client.MAX_PROFILE_ID),
    (client.ASTRA_MAX_CLIENT_ID, client.ASTRA_MAX_PROFILE_ID),
])
@pytest.mark.parametrize('damage', ['source', 'memory', 'capture', 'task', 'scenario', 'reader_budget', 'idle',
    'source_package', 'task_environment', 'trace', 'cross_profile'])
def test_new_policy_keeps_original_none_task_and_budget_scope(tmp_path, damage, native_client, profile):
    config = _new_config(); config.update(native_client=native_client, profile_id=profile)
    if damage == 'source': config['cells'][0]['role'] = 'source'
    elif damage == 'memory': config['cells'][0]['memory'] = None
    elif damage == 'capture': config['cells'][0]['arm'] = 'matched'
    elif damage == 'task': config['cells'][0]['task_id'] = 'other-task'
    elif damage == 'scenario': config['cells'][0]['scenario_id'] = 'other-scenario'
    elif damage == 'reader_budget': config['reader_seconds'] = 901
    elif damage == 'idle': config['idle_seconds'] = 799
    elif damage == 'source_package': config['source_package'] = {}
    elif damage == 'task_environment': config['task_environment'] = {}
    elif damage == 'trace': config['source_trace'] = True
    elif damage == 'cross_profile': config['profile_id'] = client.HIGH_PROFILE_ID
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)
    assert not (tmp_path / 'policy-application.json').exists()


def test_selected_snapshot_cannot_be_changed_by_caller_selection_or_returned_dict(tmp_path):
    selected = _new_selection(); wrapper = policy.AgentPolicyWrapper(selected, lambda agent: agent,
        receipt_path=tmp_path / 'immutable.json')
    selected.update(policy_id=policy.POLICY_ID, sha256=policy.POLICY_SHA256)
    returned = wrapper.selection; returned['sha256'] = '0' * 64
    assert wrapper.selection == _new_selection() and wrapper.agent_policy_id == policy.LOCAL_VALIDATION_POLICY_ID
    with pytest.raises(AttributeError): wrapper.agent_policy_id = policy.POLICY_ID
    with pytest.raises(FrozenInstanceError): wrapper._spec.text = 'untrusted replacement'
    agent = RecordingCodex(); wrapper(agent).start_coding_task_session(_start())
    assert agent.starts[0].initial_input == BASELINE + policy.LOCAL_VALIDATION_POLICY_SUFFIX


def test_new_policy_pairs_public_start_run_and_receipt_without_changing_native_arguments(tmp_path):
    original_agent = RecordingCodex(); original = original_agent.start_coding_task_session(_start())
    before = RecordingTransport(); original.run_agent_phase(_phase(), before)
    agent = RecordingCodex(); wrapper = _new_wrapper(tmp_path)
    assert wrapper.metadata()['application_status'] == 'not_observed'
    session = wrapper(agent).start_coding_task_session(_start())
    after_start = wrapper.metadata()['observed_receipt']
    assert after_start['policy']['policy_id'] == policy.LOCAL_VALIDATION_POLICY_ID
    assert after_start['application_status'] == 'session_start_only'
    transport = RecordingTransport(); request = _phase(); result = session.run_agent_phase(request, transport)
    assert result is agent.sessions[0].results[0]
    composed = BASELINE + policy.LOCAL_VALIDATION_POLICY_SUFFIX
    assert agent.starts[0].initial_input == agent.sessions[0].calls[0][0].input_text == composed
    assert composed.startswith(BASELINE) and composed.count(policy.LOCAL_VALIDATION_POLICY_SUFFIX) == 1
    assert policy.POLICY_TEXT not in composed
    assert before.requests[0].arguments[:-1] == transport.requests[0].arguments[:-1]
    assert before.requests[0].environment == transport.requests[0].environment
    assert before.requests[0].working_directory == transport.requests[0].working_directory
    assert transport.requests[0].arguments[-2:] == ('--', composed)
    final_request = FinalizeCodingTaskSessionRequest('synthetic-task')
    summary = session.finalize(final_request, transport)
    assert summary is agent.sessions[0].summaries[0]
    assert agent.sessions[0].finalizations[0][0] is final_request
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['agent_session_id'] == result.agent_session_id == summary.agent_session_id
    assert receipt['attempt_id'] == request.attempt_id
    assert receipt['policy'] == policy.policy_descriptor(_new_selection())
    assert receipt['session_start_input_sha256'] == receipt['initial_phase_input_sha256'] == hashlib.sha256(composed.encode()).hexdigest()
    assert receipt['session_start_input_bytes'] == len(BASELINE.encode()) + len(policy.LOCAL_VALIDATION_POLICY_SUFFIX.encode())
    assert receipt['phase_call_count'] == receipt['policy_append_count'] == 1
    assert receipt['delegate_result_returned'] is receipt['local_finalization_returned'] is True
    assert receipt['policy']['self_review_performance'] == 'not_inferred_from_instruction_presence'
    assert len(transport.requests) == 1 and request.input_text == BASELINE
    assert all(BASELINE.strip() not in value and EXPECTED_LOCAL_TEXT not in value for value in _string_values(receipt))


@pytest.mark.parametrize('selection', [dict(policy.POLICY_SELECTION), dict(policy.LOCAL_VALIDATION_POLICY_SELECTION)])
@pytest.mark.parametrize('other_text', [policy.POLICY_TEXT, policy.POLICY_SUFFIX,
    policy.LOCAL_VALIDATION_POLICY_TEXT, policy.LOCAL_VALIDATION_POLICY_SUFFIX,
    '[Agent policy: generic-self-review-v1]', '[/Agent policy: generic-local-validation-v1]'])
def test_both_policies_reject_existing_markers_or_text_across_both_conditions(selection, other_text):
    agent = RecordingCodex(); wrapped = policy.apply_agent_policy(agent, selection)
    with pytest.raises(ValueError): wrapped.start_coding_task_session(_start(BASELINE + other_text))
    assert agent.starts == []


@pytest.mark.parametrize('damage', ['unknown', 'cross_hash', 'extra_text', 'extra_suffix', 'bool_hash'])
def test_new_policy_never_accepts_arbitrary_selection_or_text(damage):
    selected = _new_selection()
    if damage == 'unknown': selected['policy_id'] = 'generic-arbitrary-v1'
    elif damage == 'cross_hash': selected['sha256'] = policy.POLICY_SHA256
    elif damage == 'extra_text': selected['text'] = 'arbitrary instruction'
    elif damage == 'extra_suffix': selected['suffix'] = 'arbitrary instruction'
    elif damage == 'bool_hash': selected['sha256'] = True
    agent = RecordingCodex()
    with pytest.raises(ValueError): policy.apply_agent_policy(agent, selected)
    assert agent.starts == []


def test_new_policy_failure_consumes_only_slot_and_preserves_original_exception():
    error = ExecutionEnvironmentError('synthetic delegate failure')
    agent = RecordingCodex(); session = policy.apply_agent_policy(agent, _new_selection()).start_coding_task_session(_start())
    transport = RecordingTransport(failure=error)
    with pytest.raises(ExecutionEnvironmentError) as raised: session.run_agent_phase(_phase(), transport)
    assert raised.value is error
    transport.failure = None
    with pytest.raises(ValueError): session.run_agent_phase(_phase(attempt='forbidden-second'), transport)
    assert len(agent.sessions[0].calls) == len(transport.requests) == 1


def _new_reporter_stage(evidence, kind, count, monkeypatch):
    # Reuse only the public synthetic reporter fixture's finite metadata writer.
    # Restore old constants before invoking the production reporter.
    with monkeypatch.context() as temporary:
        temporary.setattr(policy, 'POLICY_SELECTION', _new_selection())
        temporary.setattr(policy, 'POLICY_SUFFIX', policy.LOCAL_VALIDATION_POLICY_SUFFIX)
        return _policy_stage(evidence, kind, count)


def test_reporter_verifies_new_selected_suffix_and_eight_fresh_synthetic_receipts(evidence, monkeypatch):
    root, campaign, _stage = evidence
    _new_reporter_stage(evidence, 'screen', 3, monkeypatch)
    _new_reporter_stage(evidence, 'confirm', 5, monkeypatch)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_profiles'] == [client.MAX_PROFILE_ID]
    assert report['agent_policy']['configured']['policy_id'] == policy.LOCAL_VALIDATION_POLICY_ID
    assert sum(len(stage['cells']) for stage in report['stages']) == 8
    assert all(cell['agent_policy']['observed']['paired_application_verified'] is True
        for stage in report['stages'] for cell in stage['cells'])


def test_reporter_rejects_v1_suffix_length_relabelled_as_new_policy(evidence, monkeypatch):
    root, campaign, _stage = evidence
    _new_reporter_stage(evidence, 'screen', 3, monkeypatch)
    directory, name = _new_reporter_stage(evidence, 'confirm', 5, monkeypatch)
    cell_id = 'confirm-001-r0'
    receipt_path = directory / name / 'agent-policy-receipts' / (cell_id + '.json')
    receipt = json.loads(receipt_path.read_bytes())
    receipt['session_start_input_bytes'] = receipt['baseline_input_bytes'] + len(policy.POLICY_SUFFIX.encode())
    dump(receipt_path, receipt)
    telemetry_path = directory / name / 'work' / cell_id / 'telemetry.json'
    telemetry = json.loads(telemetry_path.read_bytes())
    telemetry['agent_policy'].update(observed_receipt=receipt,
        receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    dump(telemetry_path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_profiles'] == []
    cell = next(cell for stage in report['stages'] for cell in stage['cells'] if cell['cell_id'] == cell_id)
    assert cell['safe_completion_verified'] is False and 'agent_policy' in cell['evidence_issues']


def _astra_local_config():
    config = _new_config()
    config.update(native_client=client.ASTRA_MAX_CLIENT_ID, profile_id=client.ASTRA_MAX_PROFILE_ID)
    return config


def test_local_validation_admits_only_named_astra_max_pair_at_config_and_runtime(tmp_path):
    from tools.rsi_memory_study.run_stage import validate_config

    config = _astra_local_config()
    assert validate_config(config) is None
    wrapper = _new_wrapper(tmp_path); args = _execution_arguments()
    args['native_client_id'] = client.ASTRA_MAX_CLIENT_ID
    assert policy.require_agent_policy_execution(wrapper, **args) is None
    assert not wrapper.receipt_path.exists()  # Admission is not observed application.


@pytest.mark.parametrize('native_client,profile', [
    (client.ASTRA_MAX_CLIENT_ID, client.MAX_PROFILE_ID),
    (client.MAX_CLIENT_ID, client.ASTRA_MAX_PROFILE_ID),
    (client.ASTRA_MAX_CLIENT_ID, 'codex-astra-max'),
    ('codex01591-unlisted-none-v1', client.ASTRA_MAX_PROFILE_ID),
    (None, client.ASTRA_MAX_PROFILE_ID),
])
def test_local_validation_rejects_crossed_or_unlisted_native_pairs(tmp_path, native_client, profile):
    from tools.rsi_memory_study.run_stage import validate_config

    config = _new_config(); config.update(native_client=native_client, profile_id=profile)
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)
    with pytest.raises(ValueError): validate_config(config)
    assert not (tmp_path / 'policy-application.json').exists()


@pytest.mark.parametrize('effort', [None, 'low', 'medium', 'xhigh', 'max'])
def test_local_validation_astra_does_not_accept_wrong_neutral_plan_effort(tmp_path, effort):
    wrapper = _new_wrapper(tmp_path); args = _execution_arguments()
    args['native_client_id'] = client.ASTRA_MAX_CLIENT_ID
    with pytest.raises(ValueError):
        args['plan'] = replace(args['plan'], reader_effort=effort)
        policy.require_agent_policy_execution(wrapper, **args)
    assert not wrapper.receipt_path.exists()


def test_local_validation_astra_admission_does_not_widen_self_review(tmp_path):
    config = _astra_local_config(); config['agent_policy'] = dict(policy.POLICY_SELECTION)
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)
    wrapper = policy.AgentPolicyWrapper(dict(policy.POLICY_SELECTION), lambda agent: agent,
        receipt_path=tmp_path / 'self-review-astra.json')
    args = _execution_arguments(); args['native_client_id'] = client.ASTRA_MAX_CLIENT_ID
    with pytest.raises(ValueError): policy.require_agent_policy_execution(wrapper, **args)
    assert not wrapper.receipt_path.exists()


@pytest.mark.parametrize('other_model', ['gpt-6.1-sol', 'gpt-5.6-sol', 'unlisted-public-model'])
def test_local_validation_admission_does_not_bypass_existing_astra_model_binder(tmp_path, other_model):
    from tests.unit.test_rsi_codex01591_astra_max_none import _max_profile, _runtime
    from tests.unit.test_rsi_sol61_medium_profile import _rehashed

    assert policy.validate_agent_policy_config(_astra_local_config()) is None
    profile = _max_profile(tmp_path).gateway_profile
    # The policy admits a client/profile pair, never a model override. Keep the
    # existing production binder and its identity rehash validation authoritative.
    with pytest.raises(ValueError):
        wrong = _rehashed(profile, model_runtime=replace(profile.model_runtime,
            requested_model_id=other_model, resolved_model_id=other_model))
        client.bind_none_client_agent(_runtime(tmp_path), wrong,
            client_id=client.ASTRA_MAX_CLIENT_ID, success_capture=False, reader_effort='high')


def test_local_validation_astra_uses_same_public_paired_wrapper_and_host_receipt(tmp_path):
    from tests.unit.test_rsi_codex01591_astra_max_none import _max_profile, _runtime

    bound, binding = client.bind_none_client_agent(_runtime(tmp_path), _max_profile(tmp_path).gateway_profile,
        client_id=client.ASTRA_MAX_CLIENT_ID, success_capture=False, reader_effort='high')
    assert binding['client_id'] == client.ASTRA_MAX_CLIENT_ID
    wrapper = _new_wrapper(tmp_path)
    session = wrapper(bound.agent).start_coding_task_session(_start())
    transport = RecordingTransport(); request = _phase()
    result = session.run_agent_phase(request, transport)
    final = session.finalize(FinalizeCodingTaskSessionRequest('synthetic-task'), transport)
    receipt = wrapper.metadata()['observed_receipt']
    composed = BASELINE + policy.LOCAL_VALIDATION_POLICY_SUFFIX
    assert len(transport.requests) == receipt['phase_call_count'] == receipt['policy_append_count'] == 1
    assert transport.requests[0].arguments[-2:] == ('--', composed)
    assert request.input_text == BASELINE and composed.startswith(BASELINE)
    assert composed.count(policy.LOCAL_VALIDATION_POLICY_SUFFIX) == 1
    assert receipt['session_start_input_sha256'] == receipt['initial_phase_input_sha256'] == hashlib.sha256(composed.encode()).hexdigest()
    assert receipt['agent_session_id'] == result.agent_session_id == final.agent_session_id
    assert receipt['attempt_id'] == request.attempt_id
    assert receipt['policy'] == policy.policy_descriptor(_new_selection())
    assert receipt['delegate_result_returned'] is receipt['local_finalization_returned'] is True
    assert all(BASELINE.strip() not in value and EXPECTED_LOCAL_TEXT not in value for value in _string_values(receipt))


def test_local_validation_pair_admission_keeps_registered_descriptor_text_and_suffix_stable():
    assert policy.LOCAL_VALIDATION_POLICY_TEXT == EXPECTED_LOCAL_TEXT
    assert len(EXPECTED_LOCAL_TEXT.encode()) == 653
    assert len(policy.LOCAL_VALIDATION_POLICY_SUFFIX.encode()) == 744
    assert policy.policy_descriptor(_new_selection()) == {
        'schema': 'rsi-memory-v1.versioned-agent-policy/v1',
        'policy_id': 'generic-local-validation-v1',
        'sha256': '371b7a0c3edfef9d59a7647a322da33174e4a2eda4e1e3595ab1448cea5c46b7',
        'text_bytes': 653,
        'suffix_sha256': '9c8f41e4dd90dd56d78189687b01ece8c3554bc8878bc8c6a8acca265d7b91ae',
        'placement': 'append_once_to_paired_initial_input', 'single_native_process': True,
        'prompt_policy_changed': True, 'source_memory': False,
        'self_review_performance': 'not_inferred_from_instruction_presence'}
