"""New controller and real Claude driver with fake CLI processes, no provider."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as w
from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as old
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessResult,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy


PUBLIC = 'PUBLIC café 中文. Preserve this final character.'
PRIVATE_SUMMARY = 'SYNTHETIC_IMPLEMENTER_SUMMARY_NEVER_FORWARDED'


def actor():
    return ClaudeCodeAgent(executable='/usr/local/bin/claude', model='claude-sonnet-4-5', externally_sandboxed=True)


def start():
    return StartCodingTaskSessionRequest('public-synthetic-run', 'memory-probe-synthetic-v2', 'numeric-related-v1', 1, PUBLIC)


def phase():
    return AgentPhaseRequest('public-synthetic-run-attempt-1', PUBLIC, AttemptPolicy(1, 900))


def stream(sid, *, damage=None):
    events = [{'type': 'system', 'subtype': 'init', 'session_id': sid},
        {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': PRIVATE_SUMMARY},
            {'type': 'tool_use', 'id': 'local-check', 'name': 'Bash', 'input': {}}]}},
        {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': sid, 'num_turns': 1,
            'usage': {'input_tokens': 10, 'output_tokens': 7, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 3}}]
    if damage == 'result_replay': events.append(deepcopy(events[-1]))
    elif damage == 'divergent_result': events.append({**events[-1], 'num_turns': 2})
    elif damage == 'no_assistant': events.pop(1)
    elif damage == 'no_init': events.pop(0)
    elif damage == 'duplicate_init': events.insert(1, deepcopy(events[0]))
    elif damage == 'hook_system': events.insert(1, {'type': 'system', 'subtype': 'hook_started', 'session_id': sid})
    elif damage == 'root_error': events.insert(1, {'type': 'error', 'message': 'synthetic error'})
    elif damage == 'zero_output': events[-1]['usage']['output_tokens'] = 0
    elif damage == 'bool_usage': events[-1]['usage']['input_tokens'] = True
    elif damage == 'missing_usage': events[-1].pop('usage')
    elif damage == 'failed_result': events[-1]['is_error'] = True
    elif damage == 'session': events[-1]['session_id'] = str(uuid.uuid4())
    elif damage == 'bool_turns': events[-1]['num_turns'] = True
    return ''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in events)


class Transport(AgentProcessTransport):
    def __init__(self, *, cap=None, fail_at=None, damage=None, exit_code=0):
        self.requests, self.cap, self.fail_at, self.damage, self.exit_code = [], cap, fail_at, damage, exit_code

    @property
    def model_request_limit_exhausted(self):
        return self.cap is not None and len(self.requests) >= self.cap

    def execute_agent_process(self, request):
        self.requests.append(request)
        if len(self.requests) == self.fail_at:
            raise TimeoutError('synthetic original parent deadline exhausted')
        return AgentProcessResult(self.exit_code, stream(request.arguments[-3], damage=self.damage), '')


def wrapper(tmp_path):
    return w.ClaudeReviewWorkflowWrapper(w.workflow_selection(), lambda a: a, receipt_path=tmp_path / 'receipt.json')


def config():
    return {'agent_workflow': w.workflow_selection(), 'profile_id': 'claude-sonnet5-low',
        'source_seconds': 900, 'reader_seconds': 900, 'idle_seconds': 800, 'evaluation_seconds': 120,
        'source_attempts': 2, 'cells': [{'role': 'calibration', 'arm': 'none',
            'scenario_id': 'memory-probe-synthetic-v2', 'task_id': 'numeric-related-v1'}]}


def test_definition_preserves_old_base_and_has_no_hard_role_slices():
    d = w.workflow_descriptor(w.workflow_selection())
    assert w.BASE_SUFFIX == '\n\n' + old._CLAUDE_LOW_PY39_GUIDANCE + old.CONTRACT_CONTRASTS_POLICY_SUFFIX
    assert d['hard_stage_caps_seconds'] is None and d['diagnostic_seconds'] == 900
    assert d['native_processes'] == d['fresh_child_sessions'] == 2
    assert d['max_requests'] == 100 and d['max_concurrency'] == 4
    assert d['plan_effort'] == 'high' and d['provider_parameters_from_actual_wire']['effort'] == 'low'
    d['provider_parameters_from_actual_wire']['effort'] = 'max'
    assert w.workflow_descriptor(w.workflow_selection())['provider_parameters_from_actual_wire']['effort'] == 'low'
    assert not any(x in (w.IMPLEMENTATION_TEXT + w.REVIEW_TEXT).lower() for x in ('sympy', 'django', 'sign(', 'abs('))


@pytest.mark.parametrize('damage', ['profile', 'client', 'policy', 'memory', 'capture', 'bool', 'time', 'task', 'source', 'selector'])
def test_finite_config_rejects_scope_or_budget_changes(damage):
    cfg = config(); w.validate_workflow_config(cfg)
    if damage == 'profile': cfg['profile_id'] = 'claude-sonnet5-high'
    elif damage == 'client': cfg['native_client'] = 'claude2185-lessons-v1'
    elif damage == 'policy': cfg['agent_policy'] = {}
    elif damage == 'memory': cfg['cells'][0]['memory'] = None
    elif damage == 'capture': cfg['capture_format'] = 'original-card-v1'
    elif damage == 'bool': cfg['source_attempts'] = True
    elif damage == 'time': cfg['reader_seconds'] = 600
    elif damage == 'task': cfg['cells'][0]['task_id'] = 'unregistered-public-task'
    elif damage == 'source': cfg['cells'][0]['role'] = 'source'
    elif damage == 'selector': cfg['agent_workflow']['sha256'] = '0' * 64
    with pytest.raises(ValueError): w.validate_workflow_config(cfg)


def test_two_real_driver_sessions_have_paired_inputs_and_one_parent_transport(tmp_path):
    wrap, transport = wrapper(tmp_path), Transport()
    session = wrap.build(actor(), lambda a: a).start_coding_task_session(start())
    pre = wrap.metadata()['observed_receipt']
    assert pre['review_input_precommitted'] is True and len(pre['stages']) == 2
    assert len({x['input_pairing']['child_session_id'] for x in pre['stages']}) == 2
    request = phase(); result = session.run_agent_phase(request, transport)
    assert result.agent_session_id == session.agent_session_id and result.attempt_id == request.attempt_id
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == result.tool_action_count == 2
    assert len(transport.requests) == 2
    for index, req in enumerate(transport.requests):
        assert req.arguments[:-3] == w._NATIVE_PREFIX
        assert req.arguments[-1] == PUBLIC + w.BASE_SUFFIX + (w.IMPLEMENTATION_SUFFIX if index == 0 else w.REVIEW_SUFFIX)
        assert PRIVATE_SUMMARY not in req.arguments[-1] and '--resume' not in req.arguments
    assert transport.requests[0].arguments[-3] != transport.requests[1].arguments[-3]
    summary = session.finalize(FinalizeCodingTaskSessionRequest(start().coding_task_id), transport)
    assert summary.finalized is True and summary.model_usage == 0
    assert session.finalize(FinalizeCodingTaskSessionRequest(start().coding_task_id), transport) is summary
    receipt = wrap.metadata()['observed_receipt']
    assert receipt['completed'] is receipt['local_finalization_returned'] is True
    assert receipt['failed'] is receipt['receipt_recording_failed'] is False
    assert receipt['formal_phase_call_count'] == 1 and receipt['per_role_gateway_request_counts'] is None
    for q in receipt['stages']:
        pair, process = q['input_pairing'], q['native_process']; obs = process['claude_review_native']
        assert q['typed_completed'] is pair['local_finalization_returned'] is True
        assert pair['session_start_input_sha256'] == pair['initial_phase_input_sha256'] == process['input_sha256'] == obs['input_sha256']
        assert pair['initial_phase_input_bytes'] == obs['input_bytes']
        assert obs['requested_session_sha256'] == obs['completed_session_sha256']
        assert obs['assistant_message_count'] == obs['result_num_turns'] == 1 and obs['result_output_tokens'] == 7
    assert PUBLIC not in (tmp_path / 'receipt.json').read_text()
    assert PRIVATE_SUMMARY not in (tmp_path / 'receipt.json').read_text()
    with pytest.raises(CodingAgentError): session.run_agent_phase(phase(), transport)
    assert len(transport.requests) == 2


@pytest.mark.parametrize('failure', ['cap', 'timeout', 'exit', 'native'])
def test_missing_or_failed_second_role_never_becomes_success_or_resets_budget(tmp_path, failure):
    wrap = wrapper(tmp_path); session = wrap.build(actor(), lambda a: a).start_coding_task_session(start())
    transport = Transport(cap=1) if failure == 'cap' else Transport(fail_at=2) if failure == 'timeout' else Transport(exit_code=1) if failure == 'exit' else Transport(damage='no_assistant')
    with pytest.raises(Exception): session.run_agent_phase(phase(), transport)
    receipt = wrap.metadata()['observed_receipt']
    assert receipt['completed'] is False and receipt['failed'] is True
    assert receipt['stages'][1]['typed_completed'] is False
    assert len(transport.requests) == (2 if failure == 'timeout' else 1)
    session.finalize(FinalizeCodingTaskSessionRequest(start().coding_task_id), transport)
    assert len(transport.requests) == (2 if failure == 'timeout' else 1)


@pytest.mark.parametrize('damage', ['no_assistant', 'no_init', 'duplicate_init', 'divergent_result', 'root_error',
    'zero_output', 'bool_usage', 'missing_usage', 'failed_result', 'session', 'bool_turns'])
def test_native_observer_requires_actual_role_interaction_not_aggregate_success(damage):
    sid = str(uuid.uuid4()); args = (*w._NATIVE_PREFIX, sid, '--', PUBLIC)
    with pytest.raises(CodingAgentError): w.claude_review_native_observation(args, stream(sid, damage=damage))


def test_native_result_exact_replays_and_hook_system_events_keep_original_driver_semantics():
    sid = str(uuid.uuid4()); args = (*w._NATIVE_PREFIX, sid, '--', PUBLIC)
    replay = w.claude_review_native_observation(args, stream(sid, damage='result_replay'))
    assert replay['raw_result_count'] == 2 and replay['result_count'] == replay['exact_result_replay_count'] == 1
    hook = w.claude_review_native_observation(args, stream(sid, damage='hook_system'))
    assert hook['init_count'] == 1 and hook['result_count'] == 1


@pytest.mark.parametrize('damage', ['resume', 'uuid1', 'upperuuid', 'injection', 'model'])
def test_sdk_argument_observer_rejects_nonfirst_or_modified_invocation(damage):
    sid = str(uuid.uuid4()); args = (*w._NATIVE_PREFIX, sid, '--', PUBLIC)
    if damage == 'resume': args = (*args[:-4], '--resume', *args[-3:])
    elif damage == 'uuid1': args = (*w._NATIVE_PREFIX, str(uuid.uuid1()), '--', PUBLIC)
    elif damage == 'upperuuid': args = (*w._NATIVE_PREFIX, sid.upper(), '--', PUBLIC)
    elif damage == 'injection': args = (args[0], '--effort', 'low', *args[1:])
    elif damage == 'model': args = tuple('claude-sonnet-5' if x == 'claude-sonnet-4-5' else x for x in args)
    with pytest.raises(CodingAgentError): w.claude_review_native_observation(args, stream(sid))


def test_effective_lease_arguments_have_same_native_observation_but_different_full_argv():
    sid = str(uuid.uuid4()); sdk = (*w._NATIVE_PREFIX, sid, '--', PUBLIC)
    effective = (*w.EFFECTIVE_NATIVE_PREFIX, sid, '--', PUBLIC); output = stream(sid)
    assert sdk != effective
    assert w.claude_review_native_observation(sdk, output) == w.claude_review_effective_native_observation(effective, output)
    with pytest.raises(CodingAgentError): w.claude_review_effective_native_observation(sdk, output)
    bad = tuple('medium' if x == 'low' else x for x in effective)
    with pytest.raises(CodingAgentError): w.claude_review_effective_native_observation(bad, output)


def test_identity_composer_cannot_insert_legacy_frames_or_duplicate_base(tmp_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _PromptAgent
    wrap = wrapper(tmp_path)
    with pytest.raises(CodingAgentError):
        wrap.build(actor(), lambda a: _PromptAgent(a, w.GUIDANCE)).start_coding_task_session(start())


def test_real_fake_cli_processes_share_workspace_but_not_session_or_summary(tmp_path):
    """Execute two local Python stand-ins using actual driver-generated argv."""
    script = tmp_path / 'fake_cli.py'
    script.write_text('''import sys,json,pathlib
a=sys.argv[1:]; sid=a[a.index('--session-id')+1]; text=a[a.index('--')+1]
assert '--resume' not in a and 'SYNTHETIC_IMPLEMENTER_SUMMARY_NEVER_FORWARDED' not in text
p=pathlib.Path('shared-candidate.txt')
if '[Implementation role:' in text:p.write_text('implemented')
else:
 assert p.read_text()=='implemented'
 p.write_text('reviewed')
events=[{'type':'system','subtype':'init','session_id':sid},{'type':'assistant','message':{'content':[{'type':'text','text':'SYNTHETIC_IMPLEMENTER_SUMMARY_NEVER_FORWARDED'}]}},{'type':'result','subtype':'success','is_error':False,'session_id':sid,'num_turns':1,'usage':{'input_tokens':1,'output_tokens':2,'cache_creation_input_tokens':0,'cache_read_input_tokens':0}}]
print(''.join(json.dumps(e)+'\\n' for e in events),end='')
''')
    class FakeCli(Transport):
        def execute_agent_process(self, request):
            self.requests.append(request)
            p = subprocess.run([sys.executable, '-I', str(script), *request.arguments[1:]], cwd=tmp_path,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
            return AgentProcessResult(p.returncode, p.stdout, p.stderr)
    transport = FakeCli(); session = wrapper(tmp_path).build(actor(), lambda a: a).start_coding_task_session(start())
    session.run_agent_phase(phase(), transport)
    assert len(transport.requests) == 2 and (tmp_path / 'shared-candidate.txt').read_text() == 'reviewed'
