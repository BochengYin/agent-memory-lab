"""Typed close-projection contract only; no process, gateway or provider runs.

The existing authoritative-evidence unit helpers construct real validated model,
policy, close and phase types. These are synthetic facts, not actual runtime proof.
"""
from dataclasses import replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as workflow
from agent_memory_lab.implementations.execution.docker import _captured_text_output_evidence
from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence, AgentPhaseUsageEvidence, AgentProcessTranscriptEntry,
    AuthoritativeGatewayCloseEvidence,
)
from tests.unit.test_authoritative_gateway_evidence import (
    _agent_phase_evidence, _canonical, _evidence, _model_runtime_observation_payload,
    _policy, _policy_evidence, _sha256,
)


ATTEMPT = 'synthetic-workflow-attempt'
OUTER = 'synthetic-outer-session'
TASK = 'numeric-unrelated'


def _typed_phase(request_count):
    base_policy = _policy()
    policy = replace(base_policy, model=replace(base_policy.model,
        max_provider_requests_per_attempt=100, max_concurrent_provider_requests=4,
        rate=replace(base_policy.model.rate, max_provider_requests=100)))
    policy_evidence = _policy_evidence(policy, model_request_count=request_count)
    evidence_json = policy_evidence.canonical_bytes(policy=policy).decode('utf-8')
    observation = _model_runtime_observation_payload(
        provider=AgentProvider.CODEX, inference_request_count=request_count)
    observation_json = _canonical(observation)
    # Reuse the real validated close helper; replace related canonical values
    # together so the constructor revalidates counts, identities and policy.
    close = replace(_evidence(), coding_task_id=TASK, attempt_id=ATTEMPT,
        grant_id=ATTEMPT + ':grant',
        model_runtime_content_sha256=_sha256(_canonical(observation['model_runtime'])),
        model_runtime_observation_canonical_json=observation_json,
        model_runtime_observation_content_sha256=_sha256(observation_json),
        attempt_gateway_policy_canonical_json=policy.canonical_bytes.decode('utf-8'),
        attempt_gateway_policy_content_sha256=policy.canonical_sha256,
        gateway_policy_evidence_canonical_json=evidence_json,
        gateway_policy_evidence_content_sha256=_sha256(evidence_json),
        model_request_count=request_count, model_usage_event_count=request_count)
    output = _captured_text_output_evidence(stdout='', stderr='', output_limit_bytes=65536,
        streams_truncated=False, termination_requested=False, process_reaped=True,
        streams_drained=True, process_group_quiescent=True)
    transcripts = tuple(AgentProcessTranscriptEntry(
        sequence_number=index + 1,
        arguments=(*workflow._NATIVE_PREFIX, '--', 'PUBLIC synthetic role-' + str(index + 1)),
        working_directory=PurePosixPath('.'),
        started_monotonic=1001.0 + index * 20, ended_monotonic=1010.0 + index * 20,
        exit_code=0, stdout='', stderr='', output_evidence=output)
        for index in range(2))
    template = _agent_phase_evidence(authoritative_gateway_close=_evidence(),
        credential_rotation_registration=None)
    return replace(template, attempt_id=ATTEMPT, grant_id=ATTEMPT + ':grant',
        evidence_segment_id='synthetic-workflow-segment',
        resolved_agent_phase_timeout_seconds=900,
        resolved_agent_phase_close_timeout_seconds=30,
        agent_started_monotonic=1000.0, agent_deadline_monotonic=1900.0,
        agent_ended_monotonic=1040.0, close_started_monotonic=1040.0,
        close_deadline_monotonic=1070.0, close_ended_monotonic=1041.0,
        process_transcript=transcripts,
        model_usage=AgentPhaseUsageEvidence(model_request_count=request_count, usage_observed=True),
        authoritative_gateway_close=close)


def _project(phase, *, outer=OUTER, position=OUTER, task=TASK):
    return workflow.workflow_phase_projection(phase, attempt_id=ATTEMPT,
        outer_session_id=outer, position_session_id=position, coding_task_id=task)


@pytest.mark.parametrize('request_count', [2, 100])
def test_real_typed_close_projects_two_transcripts_and_accepts_inclusive100(request_count):
    phase = _typed_phase(request_count)
    assert type(phase) is AgentPhaseEvidence
    close = phase.authoritative_gateway_close
    assert type(close) is AuthoritativeGatewayCloseEvidence
    policy = AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
    assert policy.model.max_provider_requests_per_attempt == 100
    assert policy.model.max_concurrent_provider_requests == 4
    assert close.coding_task_id == TASK and close.provider is AgentProvider.CODEX
    assert close.model_request_count == phase.model_usage.model_request_count == request_count
    assert close.process_active_count_at_seal == close.model_active_request_count_at_seal == close.oauth_active_request_count_at_seal == 0
    projected = _project(phase)
    assert projected['status'] == 'observed'
    assert projected['coding_task_id'] == TASK and projected['provider'] == 'codex'
    assert projected['outer_session_id'] == OUTER
    assert projected['attempt_id'] == ATTEMPT and projected['grant_id'] == ATTEMPT + ':grant'
    assert projected['model_request_count'] == request_count
    assert projected['model_runtime_observation_content_sha256'] == close.model_runtime_observation_content_sha256
    assert projected['max_provider_requests_per_attempt'] == 100 and projected['max_concurrent_provider_requests'] == 4
    assert projected['agent_deadline_monotonic'] - projected['agent_started_monotonic'] == 900
    assert projected['process_active_count_at_seal'] == projected['model_active_request_count_at_seal'] == projected['oauth_active_request_count_at_seal'] == 0
    assert projected['raw_provider_output_persisted'] is False
    assert projected['agent_process_streams_drained'] is projected['model_gateway_streams_drained'] is projected['oauth_gateway_streams_drained'] is True
    assert [row['sequence_number'] for row in projected['transcripts']] == [1, 2]
    assert all(row['exit_code'] == 0 and row['lifecycle_proven'] is True for row in projected['transcripts'])
    assert projected['transcripts'][0]['ended_monotonic'] <= projected['transcripts'][1]['started_monotonic']
    assert all(phase.agent_started_monotonic <= row['started_monotonic'] <= row['ended_monotonic'] <= phase.agent_ended_monotonic
        for row in projected['transcripts'])


def test_request101_fails_closed_at_typed_constructor_or_workflow_projection():
    try:
        phase = _typed_phase(101)
    except ValueError:
        # Real typed gateway evidence may reject the over-policy count earlier.
        return
    assert _project(phase)['status'] == 'unavailable_or_invalid'


@pytest.mark.parametrize('outer,position', [(None, None), ('', ''), (OUTER, 'different-position')])
def test_outer_and_position_must_be_the_same_nonempty_typed_identity(outer, position):
    assert _project(_typed_phase(2), outer=outer, position=position)['status'] == 'unavailable_or_invalid'


def test_typed_close_coding_task_must_match_the_requested_projection():
    assert _project(_typed_phase(2), task='different-public-task')['status'] == 'unavailable_or_invalid'
