"""Real typed synthetic close evidence for two versus three native processes.

These tests do not qualify native CLI behavior, provider requests, or a benchmark.
The existing fixture builds validated policy/runtime/close types without running
an environment.  No namespace or forged evidence replaces those types here.
"""

import json
from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as workflow
from agent_memory_lab.models.execution import AgentPhaseEvidence, AuthoritativeGatewayCloseEvidence
from tests.unit.test_rsi_codex_review_phase_projection import ATTEMPT, OUTER, TASK, _typed_phase


def _phase(processes=3, request_count=3):
    phase = _typed_phase(request_count)
    if processes == 2:
        return phase
    assert processes == 3
    third = replace(phase.process_transcript[-1], sequence_number=3,
        arguments=(*workflow._NATIVE_PREFIX, '--', 'PUBLIC synthetic oracle-review stage-3'),
        started_monotonic=1041.0, ended_monotonic=1050.0)
    return replace(phase, process_transcript=(*phase.process_transcript, third),
        agent_ended_monotonic=1060.0, close_started_monotonic=1060.0,
        close_deadline_monotonic=1090.0, close_ended_monotonic=1061.0)


def _project(phase, *, processes=3, attempt=ATTEMPT):
    project = (workflow.workflow_phase_projection_three if processes == 3
               else workflow.workflow_phase_projection)
    return project(phase, attempt_id=attempt, outer_session_id=OUTER,
        position_session_id=OUTER, coding_task_id=TASK)


@pytest.mark.parametrize('processes', [2, 3])
@pytest.mark.parametrize('request_count', [3, 100])
def test_exact_typed_process_count_shares_original_close_and_inclusive_budget(processes, request_count):
    phase = _phase(processes, request_count)
    assert type(phase) is AgentPhaseEvidence
    assert type(phase.authoritative_gateway_close) is AuthoritativeGatewayCloseEvidence
    projected = _project(phase, processes=processes)
    assert projected['schema'] == 'rsi-memory-v1.workflow-shared-phase-evidence/v1'
    assert projected['status'] == 'observed'
    assert projected['attempt_id'] == ATTEMPT and projected['grant_id'] == ATTEMPT + ':grant'
    assert projected['outer_session_id'] == OUTER and projected['coding_task_id'] == TASK
    assert projected['model_request_count'] == request_count
    assert projected['max_provider_requests_per_attempt'] == 100
    assert projected['max_concurrent_provider_requests'] == 4
    assert projected['agent_deadline_monotonic'] - projected['agent_started_monotonic'] == 900
    assert [row['sequence_number'] for row in projected['transcripts']] == list(range(1, processes + 1))
    assert all(previous['ended_monotonic'] <= following['started_monotonic']
        for previous, following in zip(projected['transcripts'], projected['transcripts'][1:]))
    assert all(projected[key] is True for key in (
        'grant_revoked', 'streams_drained', 'environment_quiescent',
        'agent_process_streams_drained', 'model_gateway_streams_drained',
        'oauth_gateway_streams_drained', 'transcript_segment_sealed', 'usage_segment_sealed'))
    assert all(projected[key] == 0 for key in (
        'active_request_count_at_seal', 'gateway_active_request_count_at_seal',
        'process_active_count_at_seal', 'model_active_request_count_at_seal',
        'oauth_active_request_count_at_seal'))
    assert projected['raw_provider_output_persisted'] is False
    assert 'PUBLIC synthetic' not in json.dumps(projected)


def test_public_entrypoints_cannot_accept_each_others_process_count():
    assert _project(_phase(3), processes=2)['status'] == 'unavailable_or_invalid'
    assert _project(_phase(2), processes=3)['status'] == 'unavailable_or_invalid'


def test_request101_rejects_at_the_real_typed_boundary_or_projection():
    try:
        phase = _phase(3, 101)
    except ValueError:
        # The actual typed policy evidence may reject the over-cap observation.
        return
    assert type(phase) is AgentPhaseEvidence
    assert _project(phase)['status'] == 'unavailable_or_invalid'


def test_three_process_projection_retains_attempt_close_and_deadline_binding():
    phase = _phase()
    assert _project(phase, attempt='another-public-attempt')['status'] == 'unavailable_or_invalid'
    different_task = replace(phase.authoritative_gateway_close, coding_task_id='another-public-task')
    assert _project(replace(phase, authoritative_gateway_close=different_task))['status'] == 'unavailable_or_invalid'
    different_budget = replace(phase, resolved_agent_phase_timeout_seconds=901,
        agent_deadline_monotonic=phase.agent_started_monotonic + 901)
    assert type(different_budget) is AgentPhaseEvidence
    assert _project(different_budget)['status'] == 'unavailable_or_invalid'


@pytest.mark.parametrize('damage', ['nonzero_exit', 'missing_lifecycle', 'missing_input_separator', 'overlap_second'])
def test_third_process_must_independently_complete_and_follow_second(damage):
    phase = _phase()
    third = phase.process_transcript[-1]
    if damage == 'nonzero_exit':
        third = replace(third, exit_code=1)
    elif damage == 'missing_lifecycle':
        third = replace(third, output_evidence=None)
    elif damage == 'missing_input_separator':
        third = replace(third, arguments=(*workflow._NATIVE_PREFIX, 'PUBLIC missing separator'))
    else:
        third = replace(third, started_monotonic=phase.process_transcript[1].ended_monotonic - 1)
    damaged = replace(phase, process_transcript=(*phase.process_transcript[:2], third))
    assert type(damaged) is AgentPhaseEvidence
    assert _project(damaged)['status'] == 'unavailable_or_invalid'


def test_real_typed_phase_rejects_noncontiguous_third_sequence():
    phase = _phase()
    third = replace(phase.process_transcript[-1], sequence_number=4)
    with pytest.raises(ValueError, match='contiguous'):
        replace(phase, process_transcript=(*phase.process_transcript[:2], third))
