"""Fixed-model discriminating-checks policy: public API and finite-scope proofs.

Only a recording transport runs here. Instruction presence does not prove that
any model performed a distinguishing experiment or solved a task.
"""
from dataclasses import replace
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _PromptAgent
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.models.agent import FinalizeCodingTaskSessionRequest
from tests.unit.test_rsi_codex_self_review_policy import (
    RecordingCodex, RecordingTransport, _execution_arguments, _phase,
    _selected_config, _start, _string_values,
)


TEXT_SHA = 'ca72fe538aeb2af60256378b675cbeec939bbf28f00991ec4f2d9b5efc74c573'
SUFFIX_SHA = '10220fe38941c02aa073975903dbca6da33a94ebbc08d91c706e01274b41a564'
BASELINE = "PUBLIC synthetic input.\nPreserve `ticks`, $(text), 'single', \"double\", café, 中文.\n"
EXISTING_SUFFIX = 'Existing public Python 3.9 guidance. Preserve this suffix.\n'


def _selection():
    return dict(policy.DISCRIMINATING_CHECKS_POLICY_SELECTION)


def _config():
    config = _selected_config()
    config.update(native_client=client.CLIENT_ID, profile_id=client.PROFILE_ID,
        agent_policy=_selection())
    return config


def _execution():
    args = _execution_arguments()
    args.update(native_client_id=client.CLIENT_ID,
        plan=replace(args['plan'], reader_effort='medium'))
    return args


def _wrapper(tmp_path):
    return policy.AgentPolicyWrapper(_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'trusted-receipts' / 'policy.json')


def test_policy_identity_is_exact_and_old_policy_descriptors_stay_exact():
    assert policy.DISCRIMINATING_CHECKS_POLICY_ID == 'generic-discriminating-checks-v1'
    assert policy.DISCRIMINATING_CHECKS_POLICY_SHA256 == TEXT_SHA
    assert hashlib.sha256(policy.DISCRIMINATING_CHECKS_POLICY_TEXT.encode()).hexdigest() == TEXT_SHA
    suffix = policy.policy_suffix(_selection())
    assert hashlib.sha256(suffix.encode()).hexdigest() == SUFFIX_SHA
    assert policy.policy_descriptor(_selection()) == {
        'schema': 'rsi-memory-v1.versioned-agent-policy/v1', **_selection(),
        'text_bytes': 1135, 'suffix_sha256': SUFFIX_SHA,
        'placement': 'append_once_to_paired_initial_input', 'single_native_process': True,
        'prompt_policy_changed': True, 'source_memory': False,
        'self_review_performance': 'not_inferred_from_instruction_presence'}
    for selected, text_sha, text_bytes, suffix_sha, suffix_bytes in (
        (policy.POLICY_SELECTION,
         '3b252f1083e7e50459d5ae9ddbdebacfdb8397da2ba8eb4cf9cad1aad3ab2ac4', 479,
         '0b50322cf385d7802fcc0c4952638e3f14b9262b6a2a9da0088412323cb5c1ae', 560),
        (policy.LOCAL_VALIDATION_POLICY_SELECTION,
         '371b7a0c3edfef9d59a7647a322da33174e4a2eda4e1e3595ab1448cea5c46b7', 653,
         '9c8f41e4dd90dd56d78189687b01ece8c3554bc8878bc8c6a8acca265d7b91ae', 744),
    ):
        descriptor = policy.policy_descriptor(dict(selected))
        assert descriptor == {
            'schema': 'rsi-memory-v1.versioned-agent-policy/v1', **selected,
            'text_bytes': text_bytes, 'suffix_sha256': suffix_sha,
            'placement': 'append_once_to_paired_initial_input', 'single_native_process': True,
            'prompt_policy_changed': True, 'source_memory': False,
            'self_review_performance': 'not_inferred_from_instruction_presence'}
        assert selected['sha256'] == text_sha
        old_suffix = policy.policy_suffix(dict(selected))
        assert len(old_suffix.encode()) == suffix_bytes
        assert hashlib.sha256(old_suffix.encode()).hexdigest() == suffix_sha


def test_only_existing_sol_medium_pair_is_admitted(tmp_path):
    from tools.rsi_memory_study.run_stage import validate_config
    validate_config(_config())
    assert policy.require_agent_policy_execution(_wrapper(tmp_path), **_execution()) is None


@pytest.mark.parametrize('native_client,profile,effort', [
    (client.HIGH_CLIENT_ID, client.HIGH_PROFILE_ID, 'high'),
    (client.XHIGH_CLIENT_ID, client.XHIGH_PROFILE_ID, 'high'),
    (client.MAX_CLIENT_ID, client.MAX_PROFILE_ID, 'high'),
    (client.ASTRA_MAX_CLIENT_ID, client.ASTRA_MAX_PROFILE_ID, 'high'),
    (client.CLIENT_ID, client.HIGH_PROFILE_ID, 'medium'),
])
def test_other_and_crossed_pairs_reject_before_receipt_or_agent_work(tmp_path, native_client, profile, effort):
    config = _config(); config.update(native_client=native_client, profile_id=profile)
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)
    wrapper = _wrapper(tmp_path); args = _execution()
    args.update(native_client_id=native_client, plan=replace(args['plan'], reader_effort=effort))
    if native_client != client.CLIENT_ID:
        with pytest.raises(ValueError): policy.require_agent_policy_execution(wrapper, **args)
    assert not wrapper.receipt_path.exists()


@pytest.mark.parametrize('damage', ['hash', 'unknown', 'budget', 'memory', 'capture', 'source'])
def test_config_keeps_exact_hash_budget_and_none_scope(damage):
    config = _config()
    if damage == 'hash': config['agent_policy']['sha256'] = policy.POLICY_SHA256
    elif damage == 'unknown': config['agent_policy']['policy_id'] = 'generic-contract-contrasts-v1'
    elif damage == 'budget': config['reader_seconds'] = 901
    elif damage == 'memory': config['cells'][0]['memory'] = None
    elif damage == 'capture': config['cells'][0]['arm'] = 'matched'
    elif damage == 'source': config['cells'][0]['role'] = 'source'
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)


@pytest.mark.parametrize('damage', ['source', 'memory', 'capture', 'budget', 'effort'])
def test_runtime_scope_rejects_before_receipt_or_process(tmp_path, damage):
    args = _execution()
    if damage == 'source': args['source'] = True
    elif damage == 'memory': args['memory_text'] = 'synthetic forbidden memory'
    elif damage == 'capture': args['success_capture'] = True
    elif damage == 'budget': args['plan'] = replace(args['plan'], reader_timeout_seconds=901)
    elif damage == 'effort': args['plan'] = replace(args['plan'], reader_effort='high')
    wrapper = _wrapper(tmp_path)
    with pytest.raises(ValueError): policy.require_agent_policy_execution(wrapper, **args)
    assert not wrapper.receipt_path.exists()


def test_public_codex_pair_preserves_original_prefix_argv_and_one_process_with_host_receipt(tmp_path):
    before_agent = RecordingCodex()
    plain = _PromptAgent(_PromptAgent(before_agent, EXISTING_SUFFIX), '')
    plain_session = plain.start_coding_task_session(_start(BASELINE))
    before = RecordingTransport(); plain_session.run_agent_phase(_phase(BASELINE), before)
    agent = RecordingCodex(); wrapper = _wrapper(tmp_path)
    changed = _PromptAgent(_PromptAgent(wrapper(agent), EXISTING_SUFFIX), '')
    request = _start(BASELINE); session = changed.start_coding_task_session(request)
    phase = _phase(BASELINE); after = RecordingTransport()
    result = session.run_agent_phase(phase, after)
    original_argv = before.requests[0].arguments
    actual = after.requests[0]
    expected = original_argv[-1] + policy.DISCRIMINATING_CHECKS_POLICY_SUFFIX
    assert actual.arguments[:-1] == original_argv[:-1]
    assert actual.arguments[-2:] == ('--', expected)
    assert expected.startswith(original_argv[-1]) and original_argv[-1].startswith(BASELINE)
    assert EXISTING_SUFFIX in original_argv[-1]
    assert expected.count(policy.DISCRIMINATING_CHECKS_POLICY_SUFFIX) == 1
    assert agent.starts[0].initial_input == agent.sessions[0].calls[0][0].input_text == expected
    assert actual.environment == before.requests[0].environment
    assert actual.working_directory == before.requests[0].working_directory
    assert request.initial_input == phase.input_text == BASELINE
    assert result is agent.sessions[0].results[0]
    final = FinalizeCodingTaskSessionRequest('synthetic-task')
    summary = session.finalize(final, after)
    assert summary is agent.sessions[0].summaries[0]
    assert agent.sessions[0].finalizations[0][0] is final
    assert len(agent.starts) == len(agent.sessions[0].calls) == len(after.requests) == 1
    receipt = json.loads(wrapper.receipt_path.read_bytes())
    assert wrapper.metadata()['observed_receipt'] == receipt
    assert receipt['policy'] == policy.policy_descriptor(_selection())
    assert receipt['run_id'] == request.benchmark_run_id
    assert receipt['scenario_id'] == request.scenario_id and receipt['coding_task_id'] == request.coding_task_id
    assert receipt['agent_session_id'] == result.agent_session_id == summary.agent_session_id
    assert receipt['attempt_id'] == phase.attempt_id
    assert receipt['original_prefix_preserved'] is True
    assert receipt['session_start_input_sha256'] == receipt['initial_phase_input_sha256'] == hashlib.sha256(expected.encode()).hexdigest()
    assert receipt['baseline_input_sha256'] == hashlib.sha256(original_argv[-1].encode()).hexdigest()
    assert receipt['paired_input_hashes_match'] is receipt['delegate_result_returned'] is receipt['local_finalization_returned'] is True
    assert receipt['policy_append_count'] == receipt['phase_call_count'] == 1
    assert all(BASELINE not in value and expected not in value and policy.DISCRIMINATING_CHECKS_POLICY_TEXT not in value
        for value in _string_values(receipt))
    with pytest.raises(ValueError): session.run_agent_phase(_phase(BASELINE, attempt='forbidden-second'), after)
    assert len(after.requests) == 1


def test_failed_delegate_consumes_only_phase_without_replacing_exception_or_rescuing():
    error = ExecutionEnvironmentError('synthetic transport failure')
    agent = RecordingCodex()
    session = policy.apply_agent_policy(agent, _selection()).start_coding_task_session(_start())
    transport = RecordingTransport(failure=error)
    with pytest.raises(ExecutionEnvironmentError) as raised: session.run_agent_phase(_phase(), transport)
    assert raised.value is error
    transport.failure = None
    with pytest.raises(ValueError): session.run_agent_phase(_phase(attempt='forbidden-rescue'), transport)
    assert len(agent.sessions[0].calls) == len(transport.requests) == 1


@pytest.mark.parametrize('selected,preexisting', [
    ('new', 'new'), ('new', 'self'), ('new', 'local'), ('self', 'new'), ('local', 'new'),
])
def test_registered_policy_suffixes_cannot_be_nested_or_duplicated(selected, preexisting):
    choices = {'new': _selection(), 'self': dict(policy.POLICY_SELECTION),
        'local': dict(policy.LOCAL_VALIDATION_POLICY_SELECTION)}
    agent = RecordingCodex(); wrapped = policy.apply_agent_policy(agent, choices[selected])
    with pytest.raises(ValueError):
        wrapped.start_coding_task_session(_start(BASELINE + policy.policy_suffix(choices[preexisting])))
    assert agent.starts == []
