"""Independent Messages observation, not provider/model or upstream qualification."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lesson_delivery as delivery
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lessons as client
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec


BODY = 'A complete admitted public lesson: preserve boundary values. 中文'
PUBLIC = 'PUBLIC task. Keep a literal [Transferable lesson: v2] quotation.\n'


def _envelope(body=BODY, *, string=False):
    text = client.compose_input(PUBLIC, body)
    content = text if string else [{'type': 'text', 'text': text, 'cache_control': {'type': 'ephemeral'}}]
    return {'model': 'claude-sonnet-5', 'max_tokens': 32000, 'thinking': {'type': 'adaptive'},
            'output_config': {'effort': 'low'}, 'system': [{'type': 'text', 'text': 'Unchanged system'}],
            'tools': [{'name': 'Bash', 'input_schema': {'type': 'object'}}],
            'messages': [{'role': 'user', 'content': content}]}


def _run(envelopes, body=BODY, *, actions=None, operation_id='test-operation'):
    spec = delivery.ClaudeLessonDeliverySpec(body, operation_id)
    source = delivery.observer_javascript() + r'''
const crypto=require('crypto');const fs=require('fs');
const data=JSON.parse(fs.readFileSync(0,'utf8')),saves=[];
const controller=buildClaudeLessonMessagesObserver(data.config,v=>saves.push(v),
 v=>crypto.createHash('sha256').update(v,'utf8').digest('hex'));
const pending=[],unchanged=[];
for(const action of data.actions){
 if(action.kind==='prepare'){
  const envelope=data.envelopes[action.index],before=JSON.stringify(envelope);
  pending[action.index]=controller.prepare(envelope);unchanged.push(before===JSON.stringify(envelope));
 }else if(action.kind==='close')pending[action.index].close({response_ended_successfully:action.complete!==false});
 else pending[action.index][action.kind]();
}
process.stdout.write(JSON.stringify({evidence:controller.snapshot(),saves,unchanged}));
'''
    if actions is None:
        actions = [a for i in range(len(envelopes)) for a in (
            {'kind': 'prepare', 'index': i}, {'kind': 'commit', 'index': i},
            {'kind': 'responseStarted', 'index': i}, {'kind': 'close', 'index': i})]
    completed = subprocess.run(['node', '-e', source], input=json.dumps({
        'config': delivery.observation_config(spec), 'envelopes': envelopes, 'actions': actions}),
        text=True, capture_output=True, check=True)
    result = json.loads(completed.stdout)
    return result, spec


@pytest.mark.parametrize('body', [None, BODY])
@pytest.mark.parametrize('string', [False, True])
def test_passive_first_request_and_append_only_history_exact_native_argument(body, string):
    first = _envelope(body, string=string)
    second = deepcopy(first)
    second['messages'] += [{'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 't', 'name': 'Bash', 'input': {}}]},
                           {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't', 'content': 'PRIVATE tool result'}]}]
    before = deepcopy([first, second])
    result, spec = _run([first, second], body)
    evidence = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert delivery.ClaudeLessonDelivery(body, 'test-operation').validate_observation(evidence)
    assert result['unchanged'] == [True, True] and [first, second] == before
    assert evidence['first_inference_sequence'] == evidence['first_committed_sequence'] == 1
    assert evidence['committed_request_count'] == evidence['response_completed_count'] == 2
    assert evidence['history_anchor_checks'] == 1
    assert evidence['native_input_sha256'] == hashlib.sha256(client.compose_input(PUBLIC, body).encode()).hexdigest()
    assert evidence['base_input_sha256'] == hashlib.sha256(client.base_input(PUBLIC).encode()).hexdigest()
    assert evidence['public_input_sha256'] == hashlib.sha256(PUBLIC.encode()).hexdigest()
    assert evidence['context_occurrences'] == (0 if body is None else 1)
    assert evidence['exposed'] is (body is not None)
    assert evidence['gateway_injection_count'] is None
    assert evidence['anchor_content_kind'] == ('string' if string else 'text_block')
    encoded = json.dumps(result['saves'], ensure_ascii=False)
    assert PUBLIC not in encoded and BODY not in encoded and 'PRIVATE tool result' not in encoded


@pytest.mark.parametrize('mutation,error', [
    ('truncate', 'context_occurrences_invalid'), ('move', 'history_anchor_changed'),
    ('cache', 'cache_metadata_shape_invalid'), ('prefix', 'history_anchor_changed'),
    ('duplicate', 'context_occurrences_invalid'), ('tool_only', 'context_occurrences_invalid'),
])
def test_history_or_duplicate_observation_never_becomes_zero_exposure(mutation, error):
    first, later = _envelope(), _envelope()
    block = later['messages'][0]['content'][0]
    if mutation == 'truncate': block['text'] = 'summary'
    elif mutation == 'move': later['messages'].insert(0, {'role': 'user', 'content': 'earlier message'})
    elif mutation == 'cache': block['cache_control']['ttl'] = '2h'
    elif mutation == 'prefix': block['text'] = 'changed P' + block['text']
    elif mutation == 'duplicate': later['messages'].append({'role': 'user', 'content': client.context_text(BODY)})
    else: later['messages'][0]['content'] = [{'type': 'tool_result', 'tool_use_id': 't', 'content': block['text']}]
    result, spec = _run([first, later])
    p = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert p['error'] == error and p['status'] == 'observation_error' and p['exposed'] is None
    assert p['committed_request_count'] == 2  # Proxy still forwards unchanged.
    assert result['unchanged'] == [True, True] and not delivery.validate_observation(p)


def test_first_missing_native_input_is_sticky_not_skipped_for_a_later_match():
    first = _envelope()
    first['messages'][0]['content'][0]['text'] = 'Accessory first inference'
    result, spec = _run([first, _envelope()])
    p = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert p['error'] == 'context_occurrences_invalid' and p['first_inference_sequence'] == 1
    assert p['native_input_sha256'] is None and p['prepared_request_count'] == 0
    assert not delivery.validate_observation(p)


@pytest.mark.parametrize('body', [None, BODY])
@pytest.mark.parametrize('initial_hint', [False, True])
def test_only_exact_ephemeral_user_text_cache_appearance_and_removal_are_normalized(body, initial_hint):
    first = _envelope(body)
    if not initial_hint:
        del first['messages'][0]['content'][0]['cache_control']
    second = deepcopy(first)
    if initial_hint:
        del second['messages'][0]['content'][0]['cache_control']
    else:
        second['messages'][0]['content'][0]['cache_control'] = {'type': 'ephemeral'}
    third = deepcopy(first)
    result, spec = _run([first, second, third], body)
    p = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert delivery.validate_observation(p) and result['unchanged'] == [True, True, True]
    assert p['anchor_comparison_policy'] == delivery.CACHE_COMPARISON_POLICY
    assert p['raw_anchor_block_change_count'] == p['raw_history_prefix_change_count'] == p['cache_metadata_change_count'] == 2
    assert p['anchor_block_sha256'] == p['last_anchor_block_sha256']
    assert p['history_prefix_sha256'] == p['last_history_prefix_sha256']
    assert p['first_cache_metadata_sha256'] == p['last_cache_metadata_sha256']
    assert p['stable_anchor_block_sha256'] == hashlib.sha256(json.dumps(
        {'type': 'text', 'text': client.compose_input(PUBLIC, body)}, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def test_normalization_covers_other_user_text_blocks_in_full_observed_prefix_only():
    first = _envelope()
    first['messages'].insert(0, {'role': 'user', 'content': [
        {'type': 'text', 'text': 'Immutable earlier user text.', 'cache_control': {'type': 'ephemeral'}},
        {'type': 'tool_result', 'tool_use_id': 'prior', 'content': 'Immutable prior tool result.'}]})
    second = deepcopy(first)
    del second['messages'][0]['content'][0]['cache_control']
    result, _ = _run([first, second])
    p = result['evidence']
    assert delivery.validate_observation(p)
    assert p['raw_anchor_block_change_count'] == 0
    assert p['raw_history_prefix_change_count'] == p['cache_metadata_change_count'] == 1
    assert p['anchor_block_sha256'] == p['last_anchor_block_sha256']
    assert p['history_prefix_sha256'] != p['last_history_prefix_sha256']


@pytest.mark.parametrize('cache', [None, [], 'ephemeral', {}, {'type': 'persistent'},
    {'type': 'ephemeral', 'ttl': '2h'}, {'type': 'ephemeral', 'extra': False},
    {'type': 'ephemeral', 'ttl': None}, {'type': 'ephemeral', 'ttl': 3600},
    {'type': 'ephemeral', 'ttl': '1h', 'extra': False}])
@pytest.mark.parametrize('first_request', [False, True])
def test_unknown_user_text_cache_metadata_is_rejected_without_mutating_original(cache, first_request):
    bad = _envelope()
    bad['messages'][0]['content'][0]['cache_control'] = cache
    result, _ = _run([bad] if first_request else [_envelope(), bad])
    assert result['evidence']['error'] == 'cache_metadata_shape_invalid'
    assert delivery.validate_observation_metadata(result['evidence'])
    assert result['unchanged'] == ([True] if first_request else [True, True])
    assert not delivery.validate_observation(result['evidence'])


@pytest.mark.parametrize('body', [None, BODY])
@pytest.mark.parametrize('ttl', ['5m', '1h'])
def test_api_exact_optional_ttl_then_removal_is_observed_without_modifying_wire(body, ttl):
    first, second = _envelope(body), _envelope(body)
    first['messages'][0]['content'][0]['cache_control']['ttl'] = ttl
    del second['messages'][0]['content'][0]['cache_control']
    original = deepcopy([first, second])
    result, spec = _run([first, second], body)
    p = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert delivery.validate_observation_metadata(p) and delivery.validate_observation(p)
    assert result['unchanged'] == [True, True] and [first, second] == original
    expected = {'ephemeral_default': 0, 'ephemeral_5m': 0, 'ephemeral_1h': 0}
    expected['ephemeral_' + ttl] = 1
    assert p['first_recognized_cache_counts'] == p['recognized_cache_counts'] == expected
    assert p['last_recognized_cache_counts'] == {'ephemeral_default': 0, 'ephemeral_5m': 0, 'ephemeral_1h': 0}
    assert p['unsupported_cache_shape'] is None
    assert p['raw_anchor_block_change_count'] == p['raw_history_prefix_change_count'] == p['cache_metadata_change_count'] == 1


def test_known_ttl_value_and_control_key_order_change_have_honest_raw_change_counts():
    first, second, third = _envelope(), _envelope(), _envelope()
    first['messages'][0]['content'][0]['cache_control'] = {'type': 'ephemeral', 'ttl': '5m'}
    second['messages'][0]['content'][0]['cache_control'] = {'type': 'ephemeral', 'ttl': '1h'}
    third['messages'][0]['content'][0]['cache_control'] = {'ttl': '1h', 'type': 'ephemeral'}
    result, _ = _run([first, second, third])
    p = result['evidence']
    assert delivery.validate_observation(p)
    assert p['recognized_cache_counts'] == {'ephemeral_default': 0, 'ephemeral_5m': 1, 'ephemeral_1h': 2}
    assert p['first_cache_metadata_sha256'] != p['last_cache_metadata_sha256']
    assert p['raw_anchor_block_change_count'] == p['raw_history_prefix_change_count'] == p['cache_metadata_change_count'] == 2
    assert result['unchanged'] == [True, True, True]


def test_unknown_cache_summary_only_retains_known_enums_types_and_digests():
    secret = 'NEVER_COPY_PRIVATE_CACHE_VALUE'
    unknown_key = 'NEVER_COPY_PRIVATE_CACHE_KEY'
    bad = _envelope()
    bad['messages'][0]['content'][0]['cache_control'] = {'type': 'ephemeral', 'ttl': '1h', unknown_key: {'nested': secret}}
    result, spec = _run([bad])
    p = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert delivery.validate_observation_metadata(p) and not delivery.validate_observation(p)
    summary = p['unsupported_cache_shape']
    assert summary['value_kind'] == 'object' and summary['object_key_count'] == 3
    assert summary['request_sequence'] == 1 and summary['message_index'] == summary['block_index'] == 0
    assert summary['key_descriptors'][0]['recognized_value'] == 'ephemeral'
    assert summary['key_descriptors'][1]['recognized_value'] == '1h'
    unknown = summary['key_descriptors'][2]
    assert unknown['known_name'] is unknown['recognized_value'] is None
    assert unknown['name_sha256'] == hashlib.sha256(unknown_key.encode()).hexdigest() and unknown['value_kind'] == 'object'
    assert secret not in json.dumps(result) and unknown_key not in json.dumps(result)
    assert p['first_recognized_cache_counts'] is p['last_recognized_cache_counts'] is None
    assert p['recognized_cache_counts'] == {'ephemeral_default': 0, 'ephemeral_5m': 0, 'ephemeral_1h': 0}


def test_unknown_cache_summary_has_bounded_key_descriptors_and_never_stores_arbitrary_values():
    bad = _envelope()
    bad['messages'][0]['content'][0]['cache_control'] = {str(i): 'PRIVATE_UNKNOWN' + str(i) for i in range(20)}
    result, _ = _run([bad])
    p, summary = result['evidence'], result['evidence']['unsupported_cache_shape']
    assert delivery.validate_observation_metadata(p)
    assert summary['object_key_count'] == 20 and len(summary['key_descriptors']) == 8
    assert summary['key_descriptors_truncated'] is True and 'PRIVATE_UNKNOWN' not in json.dumps(p)


@pytest.mark.parametrize('change', ['missing_counts', 'bool_count', 'negative_count', 'unknown_form', 'excessive_count', 'impossible_total', 'extra_total', 'wrong_policy', 'old_schema'])
def test_successful_ttl_receipt_rejects_missing_or_forged_cache_counts(change):
    first, second = _envelope(), _envelope()
    for envelope in (first, second): envelope['messages'][0]['content'][0]['cache_control']['ttl'] = '1h'
    result, _ = _run([first, second])
    p = result['evidence']
    if change == 'missing_counts': del p['recognized_cache_counts']
    elif change == 'bool_count': p['recognized_cache_counts']['ephemeral_1h'] = True
    elif change == 'negative_count': p['first_recognized_cache_counts']['ephemeral_default'] = -1
    elif change == 'unknown_form': p['recognized_cache_counts']['ephemeral_2h'] = 0
    elif change == 'excessive_count': p['recognized_cache_counts']['ephemeral_1h'] = 2000001
    elif change == 'impossible_total': p['recognized_cache_counts']['ephemeral_1h'] = 1
    elif change == 'extra_total': p['recognized_cache_counts']['ephemeral_1h'] = 3
    elif change == 'wrong_policy': p['anchor_comparison_policy'] = 'claude2185-user-text-ephemeral-cache-v1'
    else: p['schema_version'] = 'rsi-memory-v1.claude-lesson-messages-observation/v2'
    assert not delivery.validate_observation(p)


def test_unchanged_cache_metadata_cannot_invent_a_middle_ttl_observation():
    result, _ = _run([_envelope(), _envelope(), _envelope()])
    p = result['evidence']
    assert p['cache_metadata_change_count'] == 0 and delivery.validate_observation(p)
    p['recognized_cache_counts']['ephemeral_1h'] = 1
    assert not delivery.validate_observation(p)


@pytest.mark.parametrize('key,value', [('value_kind', []), ('value_sha256', 'PRIVATE_TEXT'), ('key_descriptors', [{'raw': 'PRIVATE'}]),
    ('object_key_count', True), ('key_descriptors_truncated', False), ('extra', 'PRIVATE')])
def test_unknown_shape_metadata_validator_refuses_unbounded_or_untyped_summary(key, value):
    bad = _envelope()
    bad['messages'][0]['content'][0]['cache_control'] = {str(i): 'value' for i in range(9)}
    result, _ = _run([bad])
    p = result['evidence']
    p['unsupported_cache_shape'][key] = value
    assert delivery.validate_observation_metadata(p) is False


@pytest.mark.parametrize('mutation', ['text', 'type', 'role', 'block_metadata', 'message_metadata',
    'tool_result', 'assistant_cache', 'tool_cache', 'message_cache'])
def test_comparison_preserves_all_nonpermitted_observed_prefix_changes(mutation):
    first = _envelope()
    first['messages'].insert(0, {'role': 'assistant', 'content': [
        {'type': 'text', 'text': 'Immutable assistant text.', 'cache_control': {'type': 'ephemeral'}}]})
    first['messages'].insert(1, {'role': 'user', 'content': [
        {'type': 'text', 'text': 'Immutable user text.'},
        {'type': 'tool_result', 'tool_use_id': 'prior', 'content': 'Immutable tool text.', 'cache_control': {'type': 'ephemeral'}}],
        'cache_control': {'type': 'ephemeral'}})
    second = deepcopy(first)
    prior, native = second['messages'][1], second['messages'][2]
    if mutation == 'text': prior['content'][0]['text'] += ' Changed.'
    elif mutation == 'type': prior['content'][0]['type'] = 'tool_result'
    elif mutation == 'role': prior['role'] = 'assistant'
    elif mutation == 'block_metadata': native['content'][0]['other'] = True
    elif mutation == 'message_metadata': native['other'] = True
    elif mutation == 'tool_result': prior['content'][1]['content'] += ' Changed.'
    elif mutation == 'assistant_cache': del second['messages'][0]['content'][0]['cache_control']
    elif mutation == 'tool_cache': del prior['content'][1]['cache_control']
    else: del prior['cache_control']
    result, _ = _run([first, second])
    assert result['evidence']['error'] == 'history_anchor_changed'
    assert result['unchanged'] == [True, True]
    assert not delivery.validate_observation(result['evidence'])


@pytest.mark.parametrize('key,value', [('anchor_comparison_policy', 'unversioned'),
    ('raw_anchor_block_change_count', True), ('raw_history_prefix_change_count', 2),
    ('cache_metadata_change_count', None), ('last_anchor_block_sha256', 'a' * 64),
    ('last_history_prefix_sha256', 'a' * 64), ('last_cache_metadata_sha256', 'a' * 64),
    ('stable_anchor_block_sha256', None), ('stable_history_prefix_sha256', None)])
def test_cache_comparison_receipt_rejects_missing_or_inconsistent_proof(key, value):
    result, _ = _run([_envelope(), _envelope()])
    assert not delivery.validate_observation({**result['evidence'], key: value})


def test_single_cache_change_requires_distinct_raw_and_cache_endpoints():
    first, second = _envelope(), _envelope()
    del second['messages'][0]['content'][0]['cache_control']
    result, _ = _run([first, second])
    p = result['evidence']
    assert delivery.validate_observation(p)
    for first_key, last_key in [('anchor_block_sha256', 'last_anchor_block_sha256'),
        ('history_prefix_sha256', 'last_history_prefix_sha256'),
        ('first_cache_metadata_sha256', 'last_cache_metadata_sha256')]:
        assert p[first_key] != p[last_key]
        assert not delivery.validate_observation({**p, last_key: p[first_key]})


@pytest.mark.parametrize('actions,error', [
    ([{'kind': 'prepare', 'index': 0}], None),
    ([{'kind': 'prepare', 'index': 0}, {'kind': 'writeFailed', 'index': 0}, {'kind': 'close', 'index': 0}], 'upstream_write_failed'),
    ([{'kind': 'prepare', 'index': 0}, {'kind': 'commit', 'index': 0}, {'kind': 'responseStarted', 'index': 0}, {'kind': 'close', 'index': 0, 'complete': False}], 'response_incomplete'),
])
def test_prepare_or_transport_failure_is_not_successful_observation(actions, error):
    result, spec = _run([_envelope()], actions=actions)
    p = delivery.validate_evidence(json.dumps(result['evidence']), spec)
    assert p['error'] == error and p['exposed'] is None and not delivery.validate_observation(p)
    if len(actions) == 1: assert p['committed_request_count'] == 0 and p['pending_request_count'] == 1


def test_concurrent_flush_order_still_requires_first_logical_request_and_same_anchor():
    actions = [{'kind': 'prepare', 'index': 0}, {'kind': 'prepare', 'index': 1}]
    actions += [a for i in (1, 0) for a in ({'kind': 'commit', 'index': i}, {'kind': 'responseStarted', 'index': i}, {'kind': 'close', 'index': i})]
    result, _ = _run([_envelope(), _envelope()], actions=actions)
    assert delivery.validate_observation(result['evidence'])
    assert result['evidence']['first_committed_sequence'] == 1


def _profile(tmp_path):
    from tests.unit.test_pandas_goal_gateway import _profile as base
    from tools.rsi_memory_study.profiles import build_rsi_profile
    original = build_rsi_profile(base(tmp_path, AgentProvider.CLAUDE_CODE), 'claude-sonnet5-low').gateway_profile
    return client.mark_lesson_client_profile(original)


def test_profile_preserves_all_policies_and_commits_at_successful_https_write(tmp_path):
    profile = _profile(tmp_path)
    updated = delivery.ClaudeLessonDelivery(BODY).build_profile(profile)
    assert updated.model_runtime == profile.model_runtime
    assert updated.attempt_gateway_policy == profile.attempt_gateway_policy
    assert updated.oauth_bootstrap_gateway_policy == profile.oauth_bootstrap_gateway_policy
    assert updated.profile_content_sha256 == updated.expected_content_sha256()
    source = updated.sidecar_program.server_source
    assert source.index('upstream.end(forwardingBuffer, amlLessonWriteError') < source.index('else record.amlClaudeLessonObservation.commit();')
    assert 'record.forwarded = true;\n    amlIntervention.commit();' in source
    assert 'record.amlClaudeLessonObservation = amlClaudeLesson.prepare(envelope);' in source
    assert 'envelope = amlClaudeLesson' not in source
    assert len(source.encode()) <= delivery.MAX_SOURCE_BYTES
    assert profile.sidecar_program.server_source.count(delivery.OBSERVER_MARKER) == 0
    with pytest.raises(ValueError): delivery.ClaudeLessonDelivery(BODY).build_profile(updated)


@pytest.mark.parametrize('anchor', ["const http = require('http');", "  upstream.on('response', providerResponse => {\n    record.responseStarted = true;",
    '  upstream.end(forwardingBuffer, () => {', "    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');"])
def test_builder_rejects_missing_or_duplicated_owned_insertion_anchor(tmp_path, anchor):
    profile = _profile(tmp_path)
    old = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'test', None), prompt_suffix='').build_profile(profile)
    for source in (old.sidecar_program.server_source.replace(anchor, ''), old.sidecar_program.server_source + '\n' + anchor):
        with pytest.raises(ValueError, match='anchor'):
            delivery.build_observer_program(source, delivery.ClaudeLessonDeliverySpec(BODY), PurePosixPath('/usr/local/bin/node'))


def test_old_claude_timing_still_rejects_nonempty_memory(tmp_path):
    profile = _profile(tmp_path)
    with pytest.raises(ValueError, match='unconditioned task-start'):
        ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'test', BODY), prompt_suffix='').build_profile(profile)


@pytest.mark.parametrize('body', ['x' * 6000, '😀' * 1500, '"\\' * 3000, 'x' + '\n' * 5999])
def test_maximum_body_is_complete_or_explicitly_rejected_at_native_argument_cap(tmp_path, body):
    assert len(body.encode()) == 6000
    try:
        updated = delivery.ClaudeLessonDelivery(body).build_profile(_profile(tmp_path))
    except ValueError as error:
        # The selection limit is not a guarantee that every escaping-heavy body
        # can also fit Linux's independent single-argument execution limit.
        assert str(error) == 'Claude lesson observer exceeds the native sidecar argv budget'
        return
    assert json.dumps(client.context_text(body), ensure_ascii=False, separators=(',', ':')) in updated.sidecar_program.server_source
    assert len(updated.sidecar_program.server_source.encode()) <= delivery.MAX_SOURCE_BYTES


@pytest.mark.parametrize('body', [None, BODY])
def test_real_sidecar_fake_upstream_preserves_messages_wire_guards_and_records_actual_close(tmp_path, monkeypatch, body):
    from agent_memory_lab.experiment_orchestrator import pandas_probe_network as network
    from tests.integration import test_production_gateway_sidecar_contract as contract
    monkeypatch.setattr(network, 'NETWORK_EVIDENCE_PATH', str(tmp_path / 'network.json'))
    original = _profile(tmp_path)
    obj = delivery.ClaudeLessonDelivery(body, 'fake-upstream')
    observed = obj.build_profile(original)
    source = observed.sidecar_program.server_source.replace(
        '"/tmp/aml-memory-probe-timing.json"', json.dumps(str(tmp_path / 'timing.json'))).replace(
        json.dumps(delivery.EVIDENCE_CONTAINER_PATH), json.dumps(str(tmp_path / 'messages.json')))
    monkeypatch.setattr(contract, 'PRODUCTION_GATEWAY_SIDECAR_SOURCE', source)
    monkeypatch.setattr(contract, 'PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256', hashlib.sha256(source.encode()).hexdigest())
    request, later = _envelope(body), _envelope(body)
    request['messages'][0]['content'][0]['cache_control']['ttl'] = '1h'
    del later['messages'][0]['content'][0]['cache_control']
    later['messages'] += [{'role': 'assistant', 'content': [{'type': 'text', 'text': 'Checking public behavior.'}]},
                          {'role': 'user', 'content': [{'type': 'text', 'text': 'Continue.'}]}]
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port, provider=AgentProvider.CLAUDE_CODE)):
        upstream.claude_response_model = 'claude-sonnet-5'
        runtime = contract._runtime(AgentProvider.CLAUDE_CODE)
        runtime.open_oauth_bootstrap(bootstrap_id='lesson-fake-bootstrap')
        runtime.close_oauth_bootstrap()
        contract._activate(runtime, attempt_id='lesson-fake-attempt', grant_id='lesson-fake-grant',
            provider=AgentProvider.CLAUDE_CODE, model_runtime=original.model_runtime,
            policy=contract._attempt_policy_with_limits(policy_id='lesson-fake-policy',
                provider=AgentProvider.CLAUDE_CODE, model_requests=2, model_rate=2))
        send = lambda value: contract._send_model_request(json.dumps(value).encode(), path='/v1/messages')
        assert send({**request, 'output_config': {'effort': 'high'}})[0] == 400
        assert send({**request, 'tools': [{'name': 'WebSearch', 'input_schema': {}}]})[0] == 403
        assert send(request)[0] == send(later)[0] == 200
        assert send(request)[0] == 429
        closed = contract._close(runtime, 'lesson-fake-grant', late=False)
        wire = closed.grant_evidence.model_runtime_observation
        assert wire.inference_parameter_capture_complete is True and wire.inference_request_count == 2
        assert wire.model_runtime == original.model_runtime
        assert [json.loads(row['body']) for row in upstream.requests] == [request, later]
    receipt = delivery.validate_evidence((tmp_path / 'messages.json').read_text(), obj.spec)
    assert obj.validate_observation(receipt)
    assert receipt['response_started_count'] == receipt['response_completed_count'] == receipt['closed_request_count'] == 2
    assert receipt['observed_request_count'] == receipt['committed_request_count'] == 2
    assert receipt['raw_anchor_block_change_count'] == receipt['raw_history_prefix_change_count'] == receipt['cache_metadata_change_count'] == 1
    assert receipt['anchor_block_sha256'] != receipt['last_anchor_block_sha256']
    assert receipt['history_prefix_sha256'] != receipt['last_history_prefix_sha256']
    assert receipt['recognized_cache_counts'] == {'ephemeral_default': 0, 'ephemeral_5m': 0, 'ephemeral_1h': 1}
    assert receipt['exposed'] is (body is not None)
    assert json.loads((tmp_path / 'network.json').read_text())['rejected_requests'] == 1


@pytest.mark.parametrize('body', ['', ' ', '\x00', False, '😀' * 1501])
def test_delivery_rejects_bad_or_partial_body(body):
    with pytest.raises(ValueError): delivery.ClaudeLessonDelivery(body)


@pytest.mark.parametrize('key,value', [('committed_request_count', True), ('context_occurrences', True),
    ('body_bytes', None), ('context_bytes', None), ('first_inference_sequence', 2),
    ('native_input_sha256', 'a' * 64), ('gateway_injection_count', 1), ('unexpected', 'payload')])
def test_success_validator_rejects_forged_metadata_without_throwing(key, value):
    result, _ = _run([_envelope()])
    evidence = {**result['evidence'], key: value}
    assert delivery.validate_observation(evidence) is False


def test_owned_observer_preserves_unknown_and_only_reads_fixed_owned_file():
    observed, spec = _run([_envelope()])
    calls = []
    gateway = SimpleNamespace(deployment=SimpleNamespace(container=SimpleNamespace(container_id='owned'),
        control_node_executable=PurePosixPath('/usr/local/bin/node')),
        _owned_container_labels=lambda container, timeout: True)
    def command(argv, timeout):
        calls.append((argv, timeout))
        return SimpleNamespace(returncode=0, stdout=json.dumps(observed['evidence']))
    gateway._command_runner = command
    position = SimpleNamespace(_task_environment=SimpleNamespace(_gateway_runtime=gateway))
    obj = delivery.ClaudeLessonDelivery(BODY, 'test-operation')
    assert obj.validate_observation(obj.observe(position))
    assert calls[0][0][:5] == ('docker', 'exec', '--user', '10001:10001', 'owned')
    assert delivery.EVIDENCE_CONTAINER_PATH in calls[0][0][-1] and calls[0][1] == 5
    gateway._owned_container_labels = lambda *args: False
    unknown = obj.observe(position)
    assert unknown['status'] == 'unknown' and unknown['exposed'] is None and len(calls) == 1
