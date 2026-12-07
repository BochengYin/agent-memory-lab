"""New sequence controller with actual Claude driver sessions and fake CLI I/O."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as old
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_workflow as w
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_profile import mark_sequence_profile
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentPhaseRequest, FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.models.feedback import PublicFeedback
from tests.unit.test_rsi_claude_review_workflow import actor, Transport, PUBLIC, PRIVATE_SUMMARY, stream
from tests.unit.test_rsi_claude_review_execution_gate import arguments as old_gate_arguments
from tests.unit.test_memory_probe_memory_v2 import card


def wrap(tmp_path, **kwargs):
    return w.ClaudeSequenceWorkflowWrapper(w.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'receipt.json', **kwargs)


def start(text=PUBLIC, task='numeric-related-v1', *, projected=False):
    scenario = 'memory-probe-synthetic-v2'
    if projected:
        scenario = 'memory-probe-v1-' + scenario + '-' + task
    return StartCodingTaskSessionRequest('sequence-run', scenario, task, 1, text)


def diagnostic(text=PUBLIC):
    return AgentPhaseRequest('sequence-run-attempt-1', text, AttemptPolicy(1, 900))


def capture():
    return AgentPhaseRequest('sequence-run-capture', w._capture_prompt(), AttemptPolicy(1, 900))


def test_new_definition_keeps_old_prompt_bytes_and_does_not_inherit_qualification():
    descriptor = w.workflow_descriptor(w.workflow_selection())
    assert w.WORKFLOW_ID != old.WORKFLOW_ID
    assert w.workflow_selection() != old.workflow_selection()
    assert w.BASE_SUFFIX == old.BASE_SUFFIX
    assert w.IMPLEMENTATION_SUFFIX == old.IMPLEMENTATION_SUFFIX and w.REVIEW_SUFFIX == old.REVIEW_SUFFIX
    assert descriptor['qualification_or_quality_inherited'] is False
    assert descriptor['hard_stage_caps_seconds'] is None
    assert descriptor['diagnostic_seconds'] == 900 and descriptor['capture_seconds'] == 90
    assert descriptor['source_memory'] == 'optional_prior_success_v2'
    assert len(w.TASK_IDS) == len(set(w.TASK_IDS)) == 10
    for task in w.TASK_IDS:
        assert w.task_allowed('swe-context-sympy-10', task)
    assert not w.task_allowed('swe-context-django-16', 'rel-19484')
    assert not w.task_allowed('swe-context-sympy-10', 'unregistered')
    assert w.task_allowed('memory-probe-synthetic-v2', 'numeric-related-v1')
    assert w.task_allowed('memory-probe-synthetic-v2', 'numeric-columns-v1')
    assert not w.task_allowed('memory-probe-synthetic-v2', 'numeric-unrelated')


@pytest.mark.parametrize('memory', [None, 'FROZEN bounded transferable lesson 中文'])
def test_runtime_memory_is_forwarded_once_to_two_fresh_roles_not_appended_twice(tmp_path, memory):
    kwargs = {} if memory is None else {'memory_text': memory, 'selected_memory_ids': ('card-a', 'card-b'),
        'memory_manifest_sha256': 'a' * 64}
    wrapper = wrap(tmp_path, **kwargs)
    incoming = PUBLIC if memory is None else PUBLIC + w.MEMORY_PREFIX + memory
    session = wrapper.build(actor(), lambda agent: agent).start_coding_task_session(start(incoming, 'numeric-columns-v1', projected=True))
    transport = Transport()
    result = session.run_agent_phase(diagnostic(incoming), transport)
    assert result.agent_session_id == session.agent_session_id
    assert len(transport.requests) == 2
    assert [request.arguments[-1] for request in transport.requests] == [
        incoming + old.BASE_SUFFIX + old.IMPLEMENTATION_SUFFIX, incoming + old.BASE_SUFFIX + old.REVIEW_SUFFIX]
    assert len({request.arguments[-3] for request in transport.requests}) == 2
    assert all('--resume' not in request.arguments for request in transport.requests)
    assert all(PRIVATE_SUMMARY not in request.arguments[-1] for request in transport.requests)
    if memory is not None:
        assert all(request.arguments[-1].count(memory) == 1 for request in transport.requests)
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['schema'] == w.RECEIPT_SCHEMA and receipt['completed'] is True
    assert receipt['public_input_sha256'] == hashlib.sha256(PUBLIC.encode()).hexdigest()
    assert receipt['memory']['native_argument_inclusion'] is (memory is not None)
    assert receipt['memory']['model_application'] == 'unknown'
    assert receipt['memory']['source_admission'] == 'external_runner_required'
    assert receipt['capture']['phase_call_count'] == 0


def test_zero_match_has_exact_NONE_input_and_no_invented_selected_card(tmp_path):
    wrapper = wrap(tmp_path, memory_manifest_sha256='a' * 64)
    session = wrapper.build(actor(), lambda agent: agent).start_coding_task_session(start())
    transport = Transport(); session.run_agent_phase(diagnostic(), transport)
    memory = wrapper.metadata()['observed_receipt']['memory']
    assert memory['selected_memory_ids'] == [] and memory['body_sha256'] is None
    assert memory['body_bytes'] == 0 and memory['native_argument_inclusion'] is False
    assert memory['manifest_sha256'] == 'a' * 64
    assert transport.requests[0].arguments[-1] == PUBLIC + old.BASE_SUFFIX + old.IMPLEMENTATION_SUFFIX


def test_success_capture_resumes_only_review_session_and_returns_outer_identity(tmp_path):
    wrapper = wrap(tmp_path, capture_enabled=True)
    session = wrapper.build(actor(), lambda agent: agent).start_coding_task_session(start(projected=True))
    transport = Transport(); first = session.run_agent_phase(diagnostic(), transport)
    assert len(transport.requests) == 2
    captured = session.run_agent_phase(capture(), transport)
    assert captured.agent_session_id == session.agent_session_id == first.agent_session_id
    assert captured.attempt_id == 'sequence-run-capture'
    assert len(transport.requests) == 3
    review, writing = transport.requests[1:]
    assert review.arguments[-3] == writing.arguments[-3]
    assert '--session-id' in review.arguments and '--resume' in writing.arguments
    assert writing.arguments[-1] == w._capture_prompt()
    assert old.REVIEW_SUFFIX not in writing.arguments[-1] and PUBLIC not in writing.arguments[-1]
    receipt = wrapper.metadata()['observed_receipt']; observed = receipt['capture']
    assert receipt['formal_phase_call_count'] == 1 and len(receipt['stages']) == 2
    assert observed['phase_call_count'] == 1 and observed['completed'] is True and observed['failed'] is False
    native = observed['native_process']['claude_sequence_capture_native']
    assert native['schema'] == w.CAPTURE_OBSERVATION_SCHEMA and native['resume'] is True
    assert native['first_session_id_flag'] is False
    assert native['completed_session_sha256'] == receipt['stages'][1]['native_process']['claude_review_native']['completed_session_sha256']
    assert observed['read_only_LOW90_success_gate'] == 'external_supervisor_evidence_required'
    with pytest.raises(CodingAgentError):
        session.run_agent_phase(capture(), transport)
    assert len(transport.requests) == 3
    final = session.finalize(FinalizeCodingTaskSessionRequest('numeric-related-v1'), transport)
    assert final.agent_session_id == session.agent_session_id and final.model_usage == 0


@pytest.mark.parametrize('damage', ['disabled', 'early', 'prompt', 'feedback', 'id', 'policy', 'replay_diagnostic'])
def test_capture_cannot_be_arbitrary_second_solve_or_budget_rescue(tmp_path, damage):
    wrapper = wrap(tmp_path, capture_enabled=damage != 'disabled')
    session = wrapper.build(actor(), lambda agent: agent).start_coding_task_session(start())
    transport = Transport()
    if damage != 'early':
        session.run_agent_phase(diagnostic(), transport)
    request = capture()
    if damage == 'prompt': request = replace(request, input_text='write arbitrary instructions')
    elif damage == 'feedback':
        feedback = PublicFeedback('sequence-run-attempt-1', 1, False, 1)
        request = replace(request, public_feedback=feedback, input_text=feedback.rendered_text)
    elif damage == 'id': request = replace(request, attempt_id='other-capture')
    elif damage == 'policy': request = replace(request, attempt_policy=AttemptPolicy(1, 90))
    elif damage == 'replay_diagnostic': request = diagnostic()
    before = len(transport.requests)
    with pytest.raises(CodingAgentError): session.run_agent_phase(request, transport)
    assert len(transport.requests) == before


def test_failed_review_cannot_be_followed_by_capture(tmp_path):
    wrapper = wrap(tmp_path, capture_enabled=True)
    session = wrapper.build(actor(), lambda agent: agent).start_coding_task_session(start())
    transport = Transport(fail_at=2)
    with pytest.raises(CodingAgentError): session.run_agent_phase(diagnostic(), transport)
    with pytest.raises(CodingAgentError): session.run_agent_phase(capture(), transport)
    assert len(transport.requests) == 2 and wrapper.metadata()['observed_receipt']['capture']['phase_call_count'] == 0


@pytest.mark.parametrize('kwargs', [
    {'memory_text': ''}, {'memory_text': 'é' * 3001}, {'memory_text': 'x\x00'},
    {'selected_memory_ids': ('a',)}, {'memory_text': 'x', 'selected_memory_ids': ('a', 'b', 'c')},
    {'memory_text': 'x', 'selected_memory_ids': ('a', 'a')}, {'memory_text': 'x', 'selected_memory_ids': ['a']},
    {'memory_manifest_sha256': 'invalid'}, {'capture_enabled': 1},
])
def test_new_memory_capture_constructor_is_bounded(tmp_path, kwargs):
    with pytest.raises(ValueError): wrap(tmp_path, **kwargs)


def test_inline_memory_must_match_once_and_wrapper_configuration_is_read_only(tmp_path):
    wrapper = wrap(tmp_path, memory_text='MEMORY', selected_memory_ids=('prior',))
    with pytest.raises(AttributeError): wrapper.memory_text = 'replacement'
    agent = wrapper.build(actor(), lambda value: value)
    with pytest.raises(CodingAgentError): agent.start_coding_task_session(start(PUBLIC))


def test_runtime_memory_cannot_be_appended_twice(tmp_path):
    wrapper = wrap(tmp_path, memory_text='MEMORY')
    agent = wrapper.build(actor(), lambda value: value)
    with pytest.raises(CodingAgentError):
        agent.start_coding_task_session(start(PUBLIC + (w.MEMORY_PREFIX + 'MEMORY') * 2))


def test_capture_native_observation_preserves_resume_and_effective_argv_identity():
    import uuid
    sid = str(uuid.uuid4()); prompt = w._capture_prompt()
    incoming = (*old._NATIVE_PREFIX[:-1], '--resume', sid, '--', prompt)
    effective = (*old.EFFECTIVE_NATIVE_PREFIX[:-1], '--resume', sid, '--', prompt)
    first = w.claude_sequence_capture_native_observation(incoming, stream(sid))
    assert first == w.claude_sequence_effective_capture_native_observation(effective, stream(sid))
    assert first['resume'] is True and first['first_session_id_flag'] is False
    with pytest.raises(CodingAgentError): w.claude_sequence_capture_native_observation((*old._NATIVE_PREFIX, sid, '--', prompt), stream(sid))
    with pytest.raises(CodingAgentError): w.claude_sequence_capture_native_observation(incoming, stream(str(uuid.uuid4())))


def execution_arguments(tmp_path):
    args = old_gate_arguments(tmp_path)
    args.update(task=ProbeTask('swe-context-sympy-10', 'exp-18199'),
        plan=replace(args['plan'], source_max_attempts=1),
        runtime_profile=mark_sequence_profile(args['runtime_profile']), delivery=None)
    return args


def test_sequence_gate_uses_new_marker_not_old_qualified_profile(tmp_path):
    args = execution_arguments(tmp_path); wrapper = wrap(tmp_path)
    w.require_workflow_execution(wrapper, **args)
    with pytest.raises(ValueError):
        w.require_workflow_execution(wrapper, **{**args, 'runtime_profile': old_gate_arguments(tmp_path)['runtime_profile']})
    source = {**args, 'source': True, 'success_capture': True}
    source_wrapper = wrap(tmp_path / 'source', capture_enabled=True)
    w.require_workflow_execution(source_wrapper, **source)
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **source)


def test_prior_success_v2_anchor_is_admitted_only_for_a_different_task(tmp_path):
    args = execution_arguments(tmp_path)
    memory = replace(card(), source_task_id='exp-19487')
    wrapper = wrap(tmp_path, memory_text='FROZEN RENDER', selected_memory_ids=(memory.memory_id,))
    args.update(memory=memory, memory_text=wrapper.memory_text)
    w.require_workflow_execution(wrapper, **args)
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **{**args, 'task': ProbeTask('swe-context-sympy-10', 'exp-19487')})
    public = {**args, 'task': ProbeTask('memory-probe-synthetic-v2', 'numeric-columns-v1'),
        'memory': replace(memory, source_task_id='numeric-related-v1')}
    w.require_workflow_execution(wrapper, **public)
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **{**public, 'memory': memory})


@pytest.mark.parametrize('damage', ['oldwrapper', 'attempts', 'task', 'image', 'hint', 'memory', 'native_client'])
def test_new_runtime_gate_cannot_expand_old_conditions(tmp_path, damage):
    args = execution_arguments(tmp_path); wrapper = wrap(tmp_path)
    if damage == 'oldwrapper': wrapper = SimpleNamespace(selection=w.workflow_selection())
    elif damage == 'attempts': args['plan'] = replace(args['plan'], source_max_attempts=2)
    elif damage == 'task': args['task'] = ProbeTask('swe-context-django-16', 'target')
    elif damage == 'image': args['agent_runtime'] = replace(args['agent_runtime'], image=args['frozen_image'])
    elif damage == 'hint': args['public_solver_hint'] = 'extra prompt'
    elif damage == 'memory': args['memory_text'] = 'undeclared'
    elif damage == 'native_client': args['native_client_id'] = 'claude2185-lessons-v1'
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **args)


def test_new_phase_projection_reuses_only_shared_LOW3_close_and_has_new_identity(monkeypatch):
    sentinel = object(); captured = {}
    def original(phase, **kwargs):
        captured.update(phase=phase, **kwargs)
        return {'status': 'observed', 'workflow_id': old.WORKFLOW_ID, 'transcripts': [1, 2]}
    monkeypatch.setattr(old, 'workflow_phase_projection', original)
    result = w.workflow_phase_projection(sentinel, attempt_id='a', outer_session_id='s', position_session_id='s', coding_task_id='exp-18199')
    assert result == {'status':'observed','workflow_id':w.WORKFLOW_ID,'transcripts':[1,2]}
    assert captured['phase'] is sentinel
    monkeypatch.setattr(old, 'workflow_phase_projection', lambda *_a, **_kw: {'status':'unavailable_or_invalid'})
    assert w.workflow_phase_projection(None, attempt_id='a', outer_session_id='s', position_session_id='s') == {'status':'unavailable_or_invalid'}
