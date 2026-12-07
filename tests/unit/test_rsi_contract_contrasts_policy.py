"""Conditional policy draft: fake transport, no claim of model compliance."""
import hashlib

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _PromptAgent
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.models.agent import FinalizeCodingTaskSessionRequest
from tests.unit.test_rsi_codex_self_review_policy import (
    RecordingCodex, RecordingTransport, _phase, _start,
)
from tests.unit.test_rsi_discriminating_checks_policy import _config, _execution


TEXT_SHA = 'fbf51944d2bb4417d73c423f122ca8713c981a235d5e6c1d3ac61647840a698d'
SUFFIX_SHA = '94de92108516749dd49d993ad9abb4dd1bb83fa40b0f90e6c4ce8b07ba237699'
BASELINE = "PUBLIC fixture\n`literal` $(text) 'one' \"two\" café 中文\n"
GUIDANCE = 'Existing public Python 3.9 guidance. Preserve this suffix.\n'


def _selection():
    return dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)


def _selected_config():
    config = _config(); config['agent_policy'] = _selection()
    return config


def _wrapper(tmp_path):
    return policy.AgentPolicyWrapper(_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'trusted-policy-receipts' / 'contract.json')


def test_exact_contract_descriptor_and_earlier_discriminating_identity():
    assert policy.CONTRACT_CONTRASTS_POLICY_ID == 'generic-contract-contrasts-v1'
    assert policy.CONTRACT_CONTRASTS_POLICY_SHA256 == TEXT_SHA
    assert hashlib.sha256(policy.CONTRACT_CONTRASTS_POLICY_TEXT.encode()).hexdigest() == TEXT_SHA
    assert policy.policy_descriptor(_selection()) == {
        'schema': 'rsi-memory-v1.versioned-agent-policy/v1', **_selection(),
        'text_bytes': 1068, 'suffix_sha256': SUFFIX_SHA,
        'placement': 'append_once_to_paired_initial_input', 'single_native_process': True,
        'prompt_policy_changed': True, 'source_memory': False,
        'self_review_performance': 'not_inferred_from_instruction_presence'}
    suffix = policy.policy_suffix(_selection())
    assert suffix == policy.CONTRACT_CONTRASTS_POLICY_SUFFIX and len(suffix.encode()) == 1163
    assert hashlib.sha256(suffix.encode()).hexdigest() == SUFFIX_SHA
    assert policy.DISCRIMINATING_CHECKS_POLICY_SHA256 == 'ca72fe538aeb2af60256378b675cbeec939bbf28f00991ec4f2d9b5efc74c573'
    assert hashlib.sha256(policy.policy_suffix(dict(policy.DISCRIMINATING_CHECKS_POLICY_SELECTION)).encode()).hexdigest() == '10220fe38941c02aa073975903dbca6da33a94ebbc08d91c706e01274b41a564'


def test_registered_contract_selection_is_medium_only_at_config_and_execution(tmp_path):
    from tools.rsi_memory_study.run_stage import validate_config
    validate_config(_selected_config())
    assert policy.require_agent_policy_execution(_wrapper(tmp_path), **_execution()) is None


@pytest.mark.parametrize('damage', ['hash', 'high_pair', 'cross_client', 'budget', 'memory'])
def test_conditional_policy_preserves_existing_finite_scope(damage):
    config = _selected_config()
    if damage == 'hash': config['agent_policy']['sha256'] = policy.DISCRIMINATING_CHECKS_POLICY_SHA256
    elif damage == 'high_pair': config.update(native_client=client.HIGH_CLIENT_ID, profile_id=client.HIGH_PROFILE_ID)
    elif damage == 'cross_client': config['native_client'] = client.ASTRA_MAX_CLIENT_ID
    elif damage == 'budget': config['reader_seconds'] = 901
    elif damage == 'memory': config['cells'][0]['memory'] = None
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)


def test_real_codex_public_pair_argv_receipt_finalization_and_one_phase(tmp_path):
    plain = _PromptAgent(_PromptAgent(RecordingCodex(), GUIDANCE), '')
    before_session = plain.start_coding_task_session(_start(BASELINE))
    before = RecordingTransport(); before_session.run_agent_phase(_phase(BASELINE), before)
    agent = RecordingCodex(); wrapper = _wrapper(tmp_path)
    variant = _PromptAgent(_PromptAgent(wrapper(agent), GUIDANCE), '')
    start = _start(BASELINE); session = variant.start_coding_task_session(start)
    phase = _phase(BASELINE); after = RecordingTransport()
    result = session.run_agent_phase(phase, after)
    original = before.requests[0]; actual = after.requests[0]
    composed = original.arguments[-1] + policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    assert actual.arguments[:-1] == original.arguments[:-1]
    assert actual.arguments[-2:] == ('--', composed)
    assert actual.working_directory == original.working_directory and actual.environment == original.environment
    assert composed.startswith(original.arguments[-1]) and original.arguments[-1].startswith(BASELINE)
    assert GUIDANCE in original.arguments[-1] and composed.count(policy.CONTRACT_CONTRASTS_POLICY_SUFFIX) == 1
    assert agent.starts[0].initial_input == agent.sessions[0].calls[0][0].input_text == composed
    assert result is agent.sessions[0].results[0] and start.initial_input == phase.input_text == BASELINE
    final = FinalizeCodingTaskSessionRequest('synthetic-task'); summary = session.finalize(final, after)
    assert summary is agent.sessions[0].summaries[0] and agent.sessions[0].finalizations[0][0] is final
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['policy'] == policy.policy_descriptor(_selection())
    assert receipt['run_id'] == start.benchmark_run_id and receipt['coding_task_id'] == start.coding_task_id
    assert receipt['scenario_id'] == start.scenario_id and receipt['attempt_id'] == phase.attempt_id
    assert receipt['agent_session_id'] == result.agent_session_id == summary.agent_session_id
    assert receipt['session_start_input_sha256'] == receipt['initial_phase_input_sha256'] == hashlib.sha256(composed.encode()).hexdigest()
    assert receipt['baseline_input_sha256'] == hashlib.sha256(original.arguments[-1].encode()).hexdigest()
    assert receipt['original_prefix_preserved'] is receipt['paired_input_hashes_match'] is receipt['local_finalization_returned'] is True
    assert receipt['phase_call_count'] == receipt['policy_append_count'] == len(after.requests) == 1
    with pytest.raises(ValueError): session.run_agent_phase(_phase(BASELINE, attempt='forbidden-second'), after)
    assert len(after.requests) == 1


def test_delegate_error_is_unchanged_and_does_not_enable_rescue():
    error = ExecutionEnvironmentError('synthetic transport failure')
    session = policy.apply_agent_policy(RecordingCodex(), _selection()).start_coding_task_session(_start())
    transport = RecordingTransport(failure=error)
    with pytest.raises(ExecutionEnvironmentError) as raised: session.run_agent_phase(_phase(), transport)
    assert raised.value is error
    transport.failure = None
    with pytest.raises(ValueError): session.run_agent_phase(_phase(attempt='forbidden-rescue'), transport)
    assert len(transport.requests) == 1


@pytest.mark.parametrize('new_selected', [True, False])
def test_new_and_prior_policy_cannot_be_nested_in_either_order(new_selected):
    prior = dict(policy.DISCRIMINATING_CHECKS_POLICY_SELECTION)
    selected, existing = (_selection(), prior) if new_selected else (prior, _selection())
    agent = RecordingCodex(); wrapped = policy.apply_agent_policy(agent, selected)
    with pytest.raises(ValueError): wrapped.start_coding_task_session(_start(BASELINE + policy.policy_suffix(existing)))
    assert agent.starts == []
