"""Typed synthetic parent lease; no gateway, native agent, Docker or provider."""
from dataclasses import replace
import json
from pathlib import PurePosixPath
import uuid

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as w
from agent_memory_lab.implementations.execution.docker import _captured_text_output_evidence
from tests.unit.test_rsi_codex_review_phase_projection import _typed_phase, ATTEMPT, OUTER, TASK
from tests.unit.test_authoritative_gateway_evidence import _canonical, _sha256
from tests.unit.test_rsi_claude_review_workflow import stream


def typed_phase(request_count=2):
    phase = _typed_phase(request_count)
    close = phase.authoritative_gateway_close
    observed = json.loads(close.model_runtime_observation_canonical_json)
    observed['provider'] = AgentProvider.CLAUDE_CODE.value
    observed['response_model_observed_count'] = request_count
    observed['resolution_source'] = 'response_envelope'
    observed['model_runtime'] = {'requested_model_id': 'claude-sonnet-5', 'resolved_model_id': 'claude-sonnet-5',
        'model_request_parameters': [{'name': key, 'value': str(value) if type(value) is int else value,
            'value_type': 'integer' if type(value) is int else 'string'} for key, value in w.PARAMETERS.items()]}
    raw = _canonical(observed)
    close = replace(close, provider=AgentProvider.CLAUDE_CODE,
        model_runtime_content_sha256=_sha256(_canonical(observed['model_runtime'])),
        model_runtime_observation_canonical_json=raw, model_runtime_observation_content_sha256=_sha256(raw))
    rows = []
    for index, row in enumerate(phase.process_transcript):
        sid = str(uuid.uuid4()); stdout = stream(sid)
        evidence = _captured_text_output_evidence(stdout=stdout, stderr='', output_limit_bytes=65536,
            streams_truncated=False, termination_requested=False, process_reaped=True,
            streams_drained=True, process_group_quiescent=True)
        rows.append(replace(row, arguments=(*w.EFFECTIVE_NATIVE_PREFIX, sid, '--', 'PUBLIC role-' + str(index)),
            stdout=stdout, output_evidence=evidence))
    return replace(phase, authoritative_gateway_close=close, process_transcript=tuple(rows))


def project(phase):
    return w.workflow_phase_projection(phase, attempt_id=ATTEMPT,
        outer_session_id=OUTER, position_session_id=OUTER, coding_task_id=TASK)


@pytest.mark.parametrize('count', [2, 100])
def test_actual_typed_claude_lease_closes_two_independent_native_interactions(count):
    phase = typed_phase(count); value = project(phase)
    assert value['status'] == 'observed' and value['provider'] == AgentProvider.CLAUDE_CODE.value
    assert value['model_request_count'] == count and value['per_role_gateway_request_counts'] is None
    assert value['agent_deadline_monotonic'] - value['agent_started_monotonic'] == 900
    assert value['max_provider_requests_per_attempt'] == 100 and value['max_concurrent_provider_requests'] == 4
    assert len(value['transcripts']) == 2
    for source, row in zip(phase.process_transcript, value['transcripts']):
        assert row['claude_review_native']['result_num_turns'] == 1
        assert row['claude_review_native']['result_output_tokens'] == 7
        assert row['stdout_sha256'] == _sha256(source.stdout)
        assert row['remaining_parent_seconds_at_start'] == 1900 - source.started_monotonic


def test_parent_budget_has_no_hard600_300_split():
    phase = typed_phase(); first, second = phase.process_transcript
    first = replace(first, ended_monotonic=1777.0)
    second = replace(second, started_monotonic=1778.0, ended_monotonic=1788.0)
    phase = replace(phase, process_transcript=(first, second), agent_ended_monotonic=1789.0,
        close_started_monotonic=1789.0, close_deadline_monotonic=1819.0, close_ended_monotonic=1790.0)
    value = project(phase)
    assert value['status'] == 'observed'
    assert value['transcripts'][1]['remaining_parent_seconds_at_start'] == 122.0


@pytest.mark.parametrize('damage', ['one', 'three', 'overlap', 'sdk_argv', 'wrong_effort', 'wrong_model',
    'no_assistant', 'zero_output', 'duplicate_session', 'nonzero', 'stream_hash', 'low_request_count'])
def test_aggregate_success_cannot_hide_unproven_review_or_altered_lease(damage):
    phase = typed_phase(); first, second = phase.process_transcript
    if damage == 'one': phase = replace(phase, process_transcript=(first,))
    elif damage == 'three': phase = replace(phase, process_transcript=(first, second, replace(second, sequence_number=3)))
    elif damage == 'overlap': phase = replace(phase, process_transcript=(first, replace(second, started_monotonic=1002.0)))
    elif damage == 'sdk_argv': phase = replace(phase, process_transcript=(first, replace(second, arguments=(*w._NATIVE_PREFIX, *second.arguments[-3:]))))
    elif damage == 'wrong_effort': phase = replace(phase, process_transcript=(first, replace(second, arguments=tuple('high' if x == 'low' else x for x in second.arguments))))
    elif damage == 'wrong_model':
        close = phase.authoritative_gateway_close; obs = json.loads(close.model_runtime_observation_canonical_json)
        obs['model_runtime']['requested_model_id'] = obs['model_runtime']['resolved_model_id'] = 'other-model'
        raw = _canonical(obs)
        close = replace(close, model_runtime_content_sha256=_sha256(_canonical(obs['model_runtime'])),
            model_runtime_observation_canonical_json=raw, model_runtime_observation_content_sha256=_sha256(raw))
        phase = replace(phase, authoritative_gateway_close=close)
    elif damage in ('no_assistant', 'zero_output'):
        stdout = stream(second.arguments[-3], damage=damage)
        capture = _captured_text_output_evidence(stdout=stdout, stderr='', output_limit_bytes=65536,
            streams_truncated=False, termination_requested=False, process_reaped=True,
            streams_drained=True, process_group_quiescent=True)
        phase = replace(phase, process_transcript=(first, replace(second, stdout=stdout, output_evidence=capture)))
    elif damage == 'duplicate_session':
        phase = replace(phase, process_transcript=(first, replace(second,
            arguments=(*second.arguments[:-3], *first.arguments[-3:]), stdout=first.stdout, output_evidence=first.output_evidence)))
    elif damage == 'nonzero': phase = replace(phase, process_transcript=(first, replace(second, exit_code=1)))
    elif damage == 'stream_hash': phase = replace(phase, process_transcript=(first, replace(second, stdout=second.stdout + '\n')))
    elif damage == 'low_request_count': phase = typed_phase(1)
    assert project(phase)['status'] == 'unavailable_or_invalid'


def test_untyped_provider_neutral_metadata_is_not_authoritative_phase_evidence():
    assert project({'provider': 'claude_code', 'requests': 2})['status'] == 'unavailable_or_invalid'
