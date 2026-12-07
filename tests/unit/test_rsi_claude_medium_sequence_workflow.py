"""New sequence controller with actual Claude driver sessions and fake CLI I/O."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as old
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_medium_sequence_workflow as w
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_profile import mark_medium_sequence_profile
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentPhaseRequest, FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.models.feedback import PublicFeedback
from tests.unit.test_rsi_claude_review_workflow import actor, Transport, PUBLIC, PRIVATE_SUMMARY, stream
from tests.unit.test_rsi_claude_review_execution_gate import arguments as old_gate_arguments
from tests.unit.test_memory_probe_memory_v2 import card
from tests.unit.test_rsi_claude_lessons import _profile
from tools.rsi_memory_study.multirepo_inventory import repo_spec, qualification_spec, REPO_IDS


def wrap(tmp_path, **kwargs):
    return w.ClaudeMediumSequenceWorkflowWrapper(w.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'receipt.json', repo_spec=kwargs.pop('repo_spec', qualification_spec()), **kwargs)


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
    assert w.IMPLEMENTATION_SUFFIX == old.IMPLEMENTATION_SUFFIX and w.REVIEW_SUFFIX == old.REVIEW_SUFFIX
    assert descriptor['qualification_or_quality_inherited'] is False
    assert descriptor['hard_stage_caps_seconds'] is None
    assert descriptor['diagnostic_seconds'] == 900 and descriptor['capture_seconds'] == 90
    assert descriptor['evaluation_seconds'] == 180
    assert descriptor['provider_parameters_from_actual_wire']['effort'] == 'medium'
    assert descriptor['capture_actual_provider_effort'] == 'medium' and descriptor['capture_plan_effort'] == 'low'
    assert sum(len(repo_spec(r).task_ids) for r in REPO_IDS) == 31
    for repo_id in REPO_IDS:
        spec = repo_spec(repo_id)
        assert all(w.task_allowed(spec.scenario_id, task, spec) for task in spec.task_ids)
        assert not w.task_allowed('swe-context-django-16', spec.task_ids[0], spec)
    assert not w.task_allowed('swe-context-sympy-10', 'unregistered', repo_spec('sympy'))
    assert w.task_allowed('memory-probe-synthetic-v2', 'numeric-related-v1', qualification_spec())
    assert not w.task_allowed('memory-probe-synthetic-v2', 'numeric-related-v1', repo_spec('sympy'))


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
    native = observed['native_process']['claude_medium_sequence_capture_native']
    assert native['schema'] == w.CAPTURE_OBSERVATION_SCHEMA and native['resume'] is True
    assert native['first_session_id_flag'] is False
    assert native['completed_session_sha256'] == receipt['stages'][1]['native_process']['claude_review_native']['completed_session_sha256']
    assert observed['read_only_MEDIUM90_success_gate'] == 'external_supervisor_evidence_required'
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
    effective = (*w.EFFECTIVE_NATIVE_PREFIX[:-1], '--resume', sid, '--', prompt)
    first = w.claude_medium_sequence_capture_native_observation(incoming, stream(sid))
    assert first == w.claude_medium_sequence_effective_capture_native_observation(effective, stream(sid))
    assert first['resume'] is True and first['first_session_id_flag'] is False
    with pytest.raises(CodingAgentError): w.claude_medium_sequence_capture_native_observation((*old._NATIVE_PREFIX, sid, '--', prompt), stream(sid))
    with pytest.raises(CodingAgentError): w.claude_medium_sequence_capture_native_observation(incoming, stream(str(uuid.uuid4())))


def execution_arguments(tmp_path):
    args = old_gate_arguments(tmp_path)
    args.update(task=ProbeTask('swe-context-sympy-10', 'exp-18199'),
        plan=replace(args['plan'], source_max_attempts=1, source_effort='high', evaluation_timeout_seconds=180),
        runtime_profile=mark_medium_sequence_profile(_profile(tmp_path, 'claude-sonnet5-medium')), delivery=None)
    return args


def test_medium_gate_uses_new_marker_not_old_qualified_profile(tmp_path):
    args = execution_arguments(tmp_path); wrapper = wrap(tmp_path, repo_spec=repo_spec('sympy'))
    w.require_workflow_execution(wrapper, **args)
    with pytest.raises(ValueError):
        w.require_workflow_execution(wrapper, **{**args, 'runtime_profile': old_gate_arguments(tmp_path)['runtime_profile']})
    source = {**args, 'source': True, 'success_capture': True}
    source_wrapper = wrap(tmp_path / 'source', repo_spec=repo_spec('sympy'), capture_enabled=True)
    w.require_workflow_execution(source_wrapper, **source)
    with pytest.raises(ValueError):
        w.require_workflow_execution(source_wrapper, **{**source, 'plan': replace(source['plan'], source_effort='low')})
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **source)


def test_prior_success_v2_anchor_is_admitted_only_for_a_different_task(tmp_path):
    args = execution_arguments(tmp_path)
    memory = replace(card(), source_task_id='exp-19487')
    wrapper = wrap(tmp_path, repo_spec=repo_spec('sympy'), memory_text='FROZEN RENDER', selected_memory_ids=(memory.memory_id,))
    args.update(memory=memory, memory_text=wrapper.memory_text)
    w.require_workflow_execution(wrapper, **args)
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **{**args, 'task': ProbeTask('swe-context-sympy-10', 'exp-19487')})
    public = {**args, 'task': ProbeTask('memory-probe-synthetic-v2', 'numeric-columns-v1'),
        'memory': replace(memory, source_task_id='numeric-related-v1')}
    public_wrapper = wrap(tmp_path / 'public', memory_text=wrapper.memory_text, selected_memory_ids=(memory.memory_id,))
    w.require_workflow_execution(public_wrapper, **public)
    with pytest.raises(ValueError): w.require_workflow_execution(public_wrapper, **{**public, 'memory': memory})


@pytest.mark.parametrize('damage', ['oldwrapper', 'attempts', 'task', 'image', 'hint', 'memory', 'native_client'])
def test_new_runtime_gate_cannot_expand_old_conditions(tmp_path, damage):
    args = execution_arguments(tmp_path); wrapper = wrap(tmp_path, repo_spec=repo_spec('sympy'))
    if damage == 'oldwrapper': wrapper = SimpleNamespace(selection=w.workflow_selection())
    elif damage == 'attempts': args['plan'] = replace(args['plan'], source_max_attempts=2)
    elif damage == 'task': args['task'] = ProbeTask('swe-context-django-16', 'target')
    elif damage == 'image': args['agent_runtime'] = replace(args['agent_runtime'], image=args['frozen_image'])
    elif damage == 'hint': args['public_solver_hint'] = 'extra prompt'
    elif damage == 'memory': args['memory_text'] = 'undeclared'
    elif damage == 'native_client': args['native_client_id'] = 'claude2185-lessons-v1'
    with pytest.raises(ValueError): w.require_workflow_execution(wrapper, **args)


@pytest.mark.parametrize('repo_id', REPO_IDS)
def test_each_repository_uses_only_its_pinned_guidance_and_task_graph(tmp_path, repo_id):
    spec = repo_spec(repo_id); task = spec.task_ids[0]
    request = StartCodingTaskSessionRequest('sequence-run', 'memory-probe-v1-' + spec.scenario_id + '-' + task, task, 1, PUBLIC)
    wrapper = wrap(tmp_path, repo_spec=spec)
    session = wrapper.build(actor(), lambda value: value).start_coding_task_session(request)
    transport = Transport(); session.run_agent_phase(diagnostic(), transport)
    expected_base = PUBLIC + '\n\n' + spec.guidance + old.CONTRACT_SUFFIX
    assert [p.arguments[-1] for p in transport.requests] == [expected_base + old.IMPLEMENTATION_SUFFIX, expected_base + old.REVIEW_SUFFIX]
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['repo_spec'] == spec.metadata()
    assert receipt['stages'][1]['native_process']['claude_review_native']['schema'] == w.NATIVE_OBSERVATION_SCHEMA
    assert w.baseline_descriptor(spec)['base_suffix_sha256'] == hashlib.sha256(('\n\n' + spec.guidance + old.CONTRACT_SUFFIX).encode()).hexdigest()
    if repo_id == 'pandas':
        assert 'Python 3.11' in spec.guidance and 'python3.9' not in spec.guidance


@pytest.mark.parametrize('damage', ['image', 'guidance', 'task', 'scenario', 'lock', 'manifest'])
def test_repo_spec_cannot_be_an_arbitrary_task_image_or_suffix(tmp_path, damage):
    spec = repo_spec('xarray')
    if damage == 'image': spec = replace(spec, image_content_id=repo_spec('sympy').image_content_id)
    elif damage == 'guidance': spec = replace(spec, guidance=spec.guidance + ' arbitrary instructions')
    elif damage == 'task': spec = replace(spec, task_ids=spec.task_ids + ('extra-task',))
    elif damage == 'scenario': spec = replace(spec, scenario_id='swe-context-django-16')
    elif damage == 'lock': spec = replace(spec, solver_lock_sha256='0' * 64)
    elif damage == 'manifest': spec = replace(spec, task_environment_manifest_sha256='0' * 64)
    with pytest.raises(ValueError): wrap(tmp_path, repo_spec=spec)


def test_repo_binding_rejects_foreign_tasks_and_foreign_images(tmp_path):
    wrapper = wrap(tmp_path, repo_spec=repo_spec('sphinx'))
    with pytest.raises(CodingAgentError): wrapper.build(actor(), lambda value: value).start_coding_task_session(
        StartCodingTaskSessionRequest('sequence-run', 'swe-context-sympy-10', 'exp-19487', 1, PUBLIC))
    args = execution_arguments(tmp_path)
    panda = repo_spec('pandas')
    args['task'] = ProbeTask(panda.scenario_id, panda.task_ids[0])
    with pytest.raises(ValueError): w.require_workflow_execution(wrap(tmp_path / 'pandas', repo_spec=panda), **args)


def medium_phase(request_count=2):
    import json
    from tests.unit.test_rsi_claude_review_phase_projection import typed_phase
    from tests.unit.test_authoritative_gateway_evidence import _canonical, _sha256
    phase = typed_phase(request_count)
    close = phase.authoritative_gateway_close
    observation = json.loads(close.model_runtime_observation_canonical_json)
    for parameter in observation['model_runtime']['model_request_parameters']:
        if parameter['name'] == 'effort': parameter['value'] = 'medium'
    raw = _canonical(observation)
    close = replace(close, model_runtime_content_sha256=_sha256(_canonical(observation['model_runtime'])),
        model_runtime_observation_canonical_json=raw, model_runtime_observation_content_sha256=_sha256(raw))
    transcript = tuple(replace(row, arguments=(*w.EFFECTIVE_NATIVE_PREFIX, *row.arguments[-3:])) for row in phase.process_transcript)
    from tests.unit.medium_sequence_fixtures import sequence_policy_phase
    return sequence_policy_phase(replace(phase, authoritative_gateway_close=close, process_transcript=transcript))


def project(phase):
    from tests.unit.test_rsi_codex_review_phase_projection import ATTEMPT, OUTER, TASK
    return w.workflow_phase_projection(phase, attempt_id=ATTEMPT, outer_session_id=OUTER,
        position_session_id=OUTER, coding_task_id=TASK)


def test_medium_projection_independently_observes_medium_gateway_and_both_native_roles(monkeypatch):
    monkeypatch.setattr(old, 'workflow_phase_projection', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('LOW projection must not be called')))
    value = project(medium_phase())
    assert value['status'] == 'observed' and value['workflow_id'] == w.WORKFLOW_ID
    assert value['max_provider_requests_per_attempt'] == 300 and value['max_concurrent_provider_requests'] == 4
    assert len(value['transcripts']) == 2
    assert all(t['claude_review_native']['schema'] == w.NATIVE_OBSERVATION_SCHEMA for t in value['transcripts'])


@pytest.mark.parametrize('damage', ['low_wire', 'low_argv', 'model', 'overlap', 'session_reuse', 'missing_review', 'no_assistant', 'stream_hash', 'requests', 'deadline'])
def test_medium_projection_cannot_borrow_low_or_hide_an_invalid_review(damage):
    import json
    from tests.unit.test_rsi_claude_review_phase_projection import typed_phase
    from tests.unit.test_authoritative_gateway_evidence import _canonical, _sha256
    phase = medium_phase(); first, second = phase.process_transcript
    if damage == 'low_wire':
        phase = replace(phase, authoritative_gateway_close=typed_phase().authoritative_gateway_close)
    elif damage == 'low_argv': phase = replace(phase, process_transcript=(first, replace(second, arguments=(*old.EFFECTIVE_NATIVE_PREFIX, *second.arguments[-3:]))))
    elif damage == 'model':
        close = phase.authoritative_gateway_close; obs = json.loads(close.model_runtime_observation_canonical_json)
        obs['model_runtime']['requested_model_id'] = obs['model_runtime']['resolved_model_id'] = 'different-model'
        raw = _canonical(obs); close = replace(close, model_runtime_content_sha256=_sha256(_canonical(obs['model_runtime'])),
            model_runtime_observation_canonical_json=raw, model_runtime_observation_content_sha256=_sha256(raw))
        phase = replace(phase, authoritative_gateway_close=close)
    elif damage == 'overlap': phase = replace(phase, process_transcript=(first, replace(second, started_monotonic=1002.0)))
    elif damage == 'session_reuse': phase = replace(phase, process_transcript=(first, replace(second,
        arguments=(*second.arguments[:-3], *first.arguments[-3:]), stdout=first.stdout, output_evidence=first.output_evidence)))
    elif damage == 'missing_review': phase = replace(phase, process_transcript=(first,))
    elif damage == 'no_assistant':
        from agent_memory_lab.implementations.execution.docker import _captured_text_output_evidence
        stdout = stream(second.arguments[-3], damage='no_assistant')
        evidence = _captured_text_output_evidence(stdout=stdout, stderr='', output_limit_bytes=65536,
            streams_truncated=False, termination_requested=False, process_reaped=True, streams_drained=True, process_group_quiescent=True)
        phase = replace(phase, process_transcript=(first, replace(second, stdout=stdout, output_evidence=evidence)))
    elif damage == 'stream_hash': phase = replace(phase, process_transcript=(first, replace(second, stdout=second.stdout + '\n')))
    elif damage == 'requests': phase = medium_phase(1)
    elif damage == 'deadline': phase = replace(phase, resolved_agent_phase_timeout_seconds=901,
        agent_deadline_monotonic=phase.agent_started_monotonic + 901)
    assert project(phase)['status'] == 'unavailable_or_invalid'



@pytest.mark.parametrize('cap,rate,window,concurrency',[(100,20,60,4),(300,21,60,4),(300,20,61,4),(300,20,60,5)])
def test_old100_or_relaxed_controls_do_not_gain_new300_qualification(cap,rate,window,concurrency):
    from tests.unit.medium_sequence_fixtures import sequence_policy_phase
    phase=sequence_policy_phase(medium_phase(),cap=cap,rate=rate,window=window,concurrency=concurrency)
    assert project(phase)['status']=='unavailable_or_invalid'

def test_inclusive300_requests_keep_the_same_parent900_and_fixed_rate():
    from tests.unit.medium_sequence_fixtures import sequence_policy_phase
    value=project(sequence_policy_phase(medium_phase(),count=300))
    assert value['status']=='observed' and value['model_request_count']==300
    assert value['rate_requests']==20 and value['rate_window_seconds']==60 and value['max_concurrent_provider_requests']==4
    assert value['agent_deadline_monotonic']-value['agent_started_monotonic']==900
