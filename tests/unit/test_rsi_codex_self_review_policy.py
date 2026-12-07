"""Prospective fixed-policy pairing checks using a real Codex agent and fake transport.

These tests do not establish that a model followed the policy or solved a task.
"""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import CodingTaskSession, CodingAgentError
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessResult
from agent_memory_lab.models.agent import FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.policies import AttemptPolicy
from tests.unit.test_rsi_codex01591_none import _config


BASELINE = 'PUBLIC synthetic fixture input. Preserve this prefix, punctuation, and final newline.\n'
CONDITIONS = ((client.CLIENT_ID, client.PROFILE_ID, 'medium'),
    (client.HIGH_CLIENT_ID, client.HIGH_PROFILE_ID, 'high'),
    (client.XHIGH_CLIENT_ID, client.XHIGH_PROFILE_ID, 'high'),
    (client.MAX_CLIENT_ID, client.MAX_PROFILE_ID, 'high'))


class RecordingTransport(AgentProcessTransport):
    def __init__(self, failure=None):
        self.requests = []
        self.failure = failure

    def execute_agent_process(self, request):
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        events = [{"type": "thread.started", "thread_id": "synthetic-policy-thread"},
            {"type": "turn.started"}, {"type": "item.completed", "item": {
                "id": "synthetic-command", "type": "command_execution", "exit_code": 0}},
            {"type": "turn.completed"}]
        return AgentProcessResult(0, '\n'.join(json.dumps(event) for event in events) + '\n', '')


class RecordingSession(CodingTaskSession):
    def __init__(self, delegate):
        self.delegate = delegate
        self.calls = []
        self.results = []
        self.finalizations = []
        self.summaries = []

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        self.calls.append((request, transport))
        result = self.delegate.run_agent_phase(request, transport)
        self.results.append(result)
        return result

    def finalize(self, request, transport):
        self.finalizations.append((request, transport))
        summary = self.delegate.finalize(request, transport)
        self.summaries.append(summary)
        return summary


class RecordingCodex(CodexCodingAgent):
    def __init__(self):
        super().__init__(model='gpt-5.6-sol', externally_sandboxed=True)
        self.starts = []
        self.sessions = []

    def start_coding_task_session(self, request):
        self.starts.append(request)
        session = RecordingSession(super().start_coding_task_session(request))
        self.sessions.append(session)
        return session


def _start(initial=BASELINE):
    return StartCodingTaskSessionRequest('synthetic-run', 'synthetic-scenario', 'synthetic-task', 1, initial)


def _phase(initial=BASELINE, attempt='synthetic-attempt', *, timeout=900, attempts=1, feedback=None):
    return AgentPhaseRequest(attempt, initial, AttemptPolicy(attempts, timeout), public_feedback=feedback)


def _selected_config():
    config = _config()
    config.update(profile_id=client.MAX_PROFILE_ID, native_client=client.MAX_CLIENT_ID)
    config['agent_policy'] = dict(policy.POLICY_SELECTION)
    return config


def _plan():
    return ProbePlan('synthetic-policy-plan', (ProbeEpisode('synthetic-episode',
        ProbeTask('swe-context-sympy-10', 'unused-source'), ProbeTask('swe-context-sympy-10', 'rel-19484')),),
        arms=('none',), reader_effort='high', source_timeout_seconds=900,
        reader_timeout_seconds=900, evaluation_timeout_seconds=120, source_max_attempts=2)


def _wrapper(tmp_path, diagnostic=None):
    path = tmp_path / 'trusted-host-receipts' / 'policy.json'
    path.parent.mkdir(exist_ok=True)
    return policy.AgentPolicyWrapper(dict(policy.POLICY_SELECTION), diagnostic or (lambda agent: agent), receipt_path=path), path


def _execution_arguments():
    return dict(task=ProbeTask('swe-context-sympy-10', 'rel-19484'), source=False, memory=None, memory_text=None,
        success_capture=False, allow_source_memory=False,
        delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'synthetic-policy-none', None), prompt_suffix=''),
        native_client_id=client.MAX_CLIENT_ID, plan=_plan())


def _string_values(value):
    if type(value) is str:
        return [value]
    if type(value) is dict:
        return [text for child in value.values() for text in _string_values(child)]
    if type(value) in (list, tuple):
        return [text for child in value for text in _string_values(child)]
    return []


def test_public_policy_wrapper_pairs_start_and_first_phase_through_real_codex_once():
    agent = RecordingCodex(); observations = []
    wrapped = policy.apply_agent_policy(agent, dict(policy.POLICY_SELECTION), observe=observations.append)
    assert wrapped.capabilities == agent.capabilities and wrapped.setup_renderer is agent.setup_renderer
    started = _start(); session = wrapped.start_coding_task_session(started)
    composed = BASELINE + policy.POLICY_SUFFIX
    assert len(agent.starts) == 1 and agent.starts[0].initial_input == composed
    assert started.initial_input == BASELINE and composed.startswith(BASELINE)
    assert composed.count(policy.POLICY_SUFFIX) == 1
    transport = RecordingTransport(); request = _phase()
    result = session.run_agent_phase(request, transport)
    delegated = agent.sessions[0]
    assert len(delegated.calls) == len(transport.requests) == 1
    assert delegated.calls[0][0].input_text == composed and delegated.calls[0][1] is transport
    assert delegated.calls[0][0].attempt_id == request.attempt_id
    assert delegated.calls[0][0].attempt_policy is request.attempt_policy
    assert delegated.calls[0][0].public_feedback is None
    assert request.input_text == BASELINE
    assert result is delegated.results[0]
    assert result.agent_session_id == session.agent_session_id == delegated.agent_session_id
    assert result.attempt_id == request.attempt_id and result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count == 1 and result.tool_action_count == 1
    assert result.model_turn_count_observed is True and result.tool_action_count_observed is True
    argv = transport.requests[0].arguments
    assert argv[argv.index('--'):] == ('--', composed) and 'resume' not in argv
    assert observations
    assert observations[0]['phase_call_count'] == 0 and observations[-1]['phase_call_count'] == 1
    assert observations[-1]['delegate_result_returned'] is True
    assert all(BASELINE.strip() not in text and policy.POLICY_TEXT not in text and composed not in text
               for text in _string_values(observations))
    final_request = FinalizeCodingTaskSessionRequest(started.coding_task_id)
    summary = session.finalize(final_request, transport)
    assert delegated.finalizations == [(final_request, transport)]
    assert delegated.finalizations[0][0] is final_request and summary is delegated.summaries[0]
    assert summary.agent_session_id == session.agent_session_id and summary.finalized is True and summary.model_usage == 0
    assert len(transport.requests) == 1
    assert observations[-1]['local_finalization_returned'] is True


def test_existing_suffix_and_none_adapters_remain_exact_baseline_prefix_in_actual_public_path():
    from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _PromptAgent
    original = BASELINE
    existing_suffix = "Existing public interpreter guidance. Preserve its punctuation.\n"
    baseline_agent = _PromptAgent(_PromptAgent(RecordingCodex(), existing_suffix), "")
    variant_agent = _PromptAgent(_PromptAgent(
        policy.apply_agent_policy(RecordingCodex(), dict(policy.POLICY_SELECTION)), existing_suffix), "")
    baseline = baseline_agent.start_coding_task_session(_start(original))
    variant = variant_agent.start_coding_task_session(_start(original))
    before, after = RecordingTransport(), RecordingTransport()
    baseline.run_agent_phase(_phase(original), before)
    variant.run_agent_phase(_phase(original), after)
    assert len(before.requests) == len(after.requests) == 1
    original_argv, changed_argv = before.requests[0].arguments, after.requests[0].arguments
    assert changed_argv[:-1] == original_argv[:-1]
    assert changed_argv[-1] == original_argv[-1] + policy.POLICY_SUFFIX
    assert original_argv[-1].startswith(original) and existing_suffix in original_argv[-1]
    assert changed_argv[-1].count(policy.POLICY_SUFFIX) == 1


def test_runner_uses_public_policy_wrapper_inside_existing_diagnostics(tmp_path):
    from tools.rsi_memory_study.run_stage import cell_agent_wrapper
    selected = _selected_config()
    wrapper = cell_agent_wrapper(selected, selected['cells'][0], tmp_path)
    assert type(wrapper) is policy.AgentPolicyWrapper
    agent = RecordingCodex()
    session = wrapper(agent).start_coding_task_session(_start())
    transport = RecordingTransport()
    session.run_agent_phase(_phase(), transport)
    session.finalize(FinalizeCodingTaskSessionRequest('synthetic-task'), transport)
    assert len(transport.requests) == 1
    assert transport.requests[0].arguments[-1] == BASELINE + policy.POLICY_SUFFIX
    assert wrapper.metadata()['observed_receipt']['local_finalization_returned'] is True


def test_one_phase_limit_refuses_a_second_codex_turn_before_delegate_or_transport():
    agent = RecordingCodex(); session = policy.apply_agent_policy(agent, dict(policy.POLICY_SELECTION)).start_coding_task_session(_start())
    transport = RecordingTransport(); session.run_agent_phase(_phase(), transport)
    with pytest.raises((ValueError, CodingAgentError)):
        session.run_agent_phase(_phase(attempt='second-distinct-attempt'), transport)
    assert len(agent.sessions[0].calls) == len(transport.requests) == 1


def test_delegate_exception_propagates_exactly_and_consumes_the_only_slot():
    agent = RecordingCodex(); observations = []
    session = policy.apply_agent_policy(agent, dict(policy.POLICY_SELECTION), observe=observations.append).start_coding_task_session(_start())
    error = ExecutionEnvironmentError('synthetic environment failure')
    transport = RecordingTransport(failure=error)
    with pytest.raises(ExecutionEnvironmentError) as raised:
        session.run_agent_phase(_phase(), transport)
    assert raised.value is error and len(agent.sessions[0].calls) == len(transport.requests) == 1
    assert observations[-1]['delegate_failed'] is True
    assert observations[-1]['phase_call_count'] == 1 and observations[-1]['initial_phase_request_observed'] is True
    assert 'delegate_result_returned' not in observations[-1]
    transport.failure = None
    with pytest.raises((ValueError, CodingAgentError)):
        session.run_agent_phase(_phase(attempt='must-not-retry'), transport)
    assert len(agent.sessions[0].calls) == len(transport.requests) == 1


@pytest.mark.parametrize('failure', [False, True])
def test_observer_failure_never_replaces_delegate_result_exception_or_finalization(failure):
    observations, available = [], [False]
    def unavailable(receipt):
        if not available[0]:
            raise OSError('synthetic host receipt unavailable')
        observations.append(receipt)
    agent = RecordingCodex()
    session = policy.apply_agent_policy(agent, dict(policy.POLICY_SELECTION), observe=unavailable).start_coding_task_session(_start())
    error = ExecutionEnvironmentError('original synthetic delegate failure') if failure else None
    transport = RecordingTransport(failure=error)
    if failure:
        with pytest.raises(ExecutionEnvironmentError) as raised:
            session.run_agent_phase(_phase(), transport)
        assert raised.value is error
    else:
        result = session.run_agent_phase(_phase(), transport)
        assert result is agent.sessions[0].results[0]
    available[0] = True
    summary = session.finalize(FinalizeCodingTaskSessionRequest('synthetic-task'), transport)
    assert summary is agent.sessions[0].summaries[0]
    assert observations[-1]['receipt_recording_failed'] is True
    assert observations[-1]['local_finalization_returned'] is True
    assert len(transport.requests) == 1


@pytest.mark.parametrize('damage', ['input', 'timeout', 'attempts', 'public_feedback'])
def test_first_phase_drift_rejected_before_real_codex_run(damage):
    baseline = BASELINE; request = _phase()
    if damage == 'input': request = _phase(BASELINE + 'extra public text')
    elif damage == 'timeout': request = _phase(timeout=901)
    elif damage == 'attempts': request = _phase(attempts=2)
    else:
        feedback = PublicFeedback('synthetic-prior', 1, True, 0)
        baseline = feedback.rendered_text
        request = _phase(baseline, feedback=feedback)
    agent = RecordingCodex(); session = policy.apply_agent_policy(agent, dict(policy.POLICY_SELECTION)).start_coding_task_session(_start(baseline))
    transport = RecordingTransport()
    with pytest.raises((ValueError, CodingAgentError)): session.run_agent_phase(request, transport)
    assert agent.sessions[0].calls == [] and transport.requests == []


@pytest.mark.parametrize('selection', [None, {}, {'policy_id': 'unknown', 'sha256': '0' * 64},
    {'policy_id': 'generic-self-review-v1', 'sha256': '0' * 64},
    {'policy_id': 'generic-self-review-v1', 'sha256': True}])
def test_unknown_or_damaged_selection_is_rejected_before_agent_start(selection):
    agent = RecordingCodex()
    with pytest.raises((ValueError, TypeError)): policy.apply_agent_policy(agent, selection)
    assert agent.starts == []


def test_extra_selection_field_is_rejected_and_policy_hash_is_exact():
    assert policy.POLICY_SELECTION == {'policy_id': policy.POLICY_ID, 'sha256': policy.POLICY_SHA256}
    assert policy.POLICY_SHA256 == hashlib.sha256(policy.POLICY_TEXT.encode()).hexdigest()
    invalid = {**policy.POLICY_SELECTION, 'text': 'untrusted replacement text'}
    with pytest.raises((ValueError, TypeError)): policy.apply_agent_policy(RecordingCodex(), invalid)
    for forbidden in ('source memory', 'prior task', 'previous task', 'reference solution', 'reference patch', 'hidden test', 'rel-19484', 'sympy'):
        assert forbidden not in policy.POLICY_TEXT.casefold()


@pytest.mark.parametrize('extra', [policy.POLICY_TEXT, policy.POLICY_SUFFIX])
def test_already_present_fixed_policy_is_rejected_before_delegate_start(extra):
    agent = RecordingCodex(); wrapped = policy.apply_agent_policy(agent, dict(policy.POLICY_SELECTION))
    with pytest.raises(ValueError): wrapped.start_coding_task_session(_start(BASELINE + extra))
    assert agent.starts == []


def test_config_without_selection_is_unchanged_and_selected_max_scope_is_valid():
    absent = {'profile_id': 'unrelated-old-profile'}; before = deepcopy(absent)
    assert policy.validate_agent_policy_config(absent) is None and absent == before
    config = _selected_config(); before = deepcopy(config)
    assert policy.validate_agent_policy_config(config) is None and config == before


@pytest.mark.parametrize('native_client,profile_id,effort', CONDITIONS)
def test_all_four_known_native_pairs_keep_exact_budget_and_none_scope(tmp_path, native_client, profile_id, effort):
    config = _selected_config(); config.update(native_client=native_client, profile_id=profile_id)
    assert policy.validate_agent_policy_config(config) is None
    wrapper, _receipt = _wrapper(tmp_path)
    args = _execution_arguments(); args.update(native_client_id=native_client, plan=replace(_plan(), reader_effort=effort))
    assert policy.require_agent_policy_execution(wrapper, **args) is None


@pytest.mark.parametrize('selected,profile_id', [(candidate[0], actual[1]) for candidate in CONDITIONS
    for actual in CONDITIONS if candidate[0] != actual[0]])
def test_crossed_native_client_profile_pairs_cannot_be_relabelled(selected, profile_id):
    config = _selected_config(); config.update(native_client=selected, profile_id=profile_id)
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)


@pytest.mark.parametrize('damage', ['policy', 'profile', 'client', 'missing_client', 'missing_lock', 'task', 'scenario', 'source', 'writer',
    'memory', 'memory_control', 'matched', 'source_trace', 'task_environment', 'source_seconds', 'reader_seconds',
    'idle_seconds', 'evaluation_seconds', 'source_attempts', 'source_package', 'empty_cells', 'mixed_cell'])
def test_policy_config_scope_or_budget_drift_fails_closed(damage):
    config = _selected_config()
    if damage == 'policy': config['agent_policy'] = {**policy.POLICY_SELECTION, 'sha256': '0' * 64}
    elif damage == 'profile': config['profile_id'] = client.HIGH_PROFILE_ID
    elif damage == 'client': config['native_client'] = client.HIGH_CLIENT_ID
    elif damage == 'missing_client': del config['native_client']
    elif damage == 'missing_lock': del config['native_client_solver_lock']
    elif damage == 'task': config['cells'][0]['task_id'] = 'other-task'
    elif damage == 'scenario': config['cells'][0]['scenario_id'] = 'other-scenario'
    elif damage in ('source', 'writer'): config['cells'][0]['role'] = damage
    elif damage in ('memory', 'memory_control'): config['cells'][0][damage] = None
    elif damage == 'matched': config['cells'][0]['arm'] = 'matched'
    elif damage == 'source_trace': config['source_trace'] = True
    elif damage == 'task_environment': config['task_environment'] = {'path': 'forbidden-environment', 'sha256': '0' * 64}
    elif damage == 'source_package': config['source_package'] = {}
    elif damage == 'empty_cells': config['cells'] = []
    elif damage == 'mixed_cell': config['cells'].append({**config['cells'][0], 'task_id': 'other-task'})
    else: config[damage] -= 1
    with pytest.raises((ValueError, TypeError)): policy.validate_agent_policy_config(config)


def test_composition_wraps_policy_before_diagnostics_and_execution_scope_accepts_none(tmp_path):
    diagnostic_inputs = []
    def diagnostic(agent):
        diagnostic_inputs.append(agent)
        return agent
    wrapper, _receipt = _wrapper(tmp_path, diagnostic)
    assert wrapper.agent_policy_id == policy.POLICY_ID
    assert policy.require_agent_policy_execution(wrapper, **_execution_arguments()) is None
    agent = RecordingCodex(); composed = wrapper(agent)
    assert diagnostic_inputs == [composed] and composed is not agent
    session = composed.start_coding_task_session(_start())
    session.run_agent_phase(_phase(), RecordingTransport())
    assert agent.starts[0].initial_input == BASELINE + policy.POLICY_SUFFIX


def test_host_receipt_distinguishes_configuration_start_and_actual_paired_request(tmp_path):
    wrapper, path = _wrapper(tmp_path)
    before = wrapper.metadata()
    assert before['application_status'] == 'not_observed' and 'observed_receipt' not in before
    assert before['configured']['policy_id'] == policy.POLICY_ID
    assert before['configured']['sha256'] == policy.POLICY_SHA256
    assert before['configured']['source_memory'] is False
    assert before['configured']['prompt_policy_changed'] is True
    assert before['configured']['single_native_process'] is True
    assert before['configured']['self_review_performance'] == 'not_inferred_from_instruction_presence'
    agent = RecordingCodex(); session = wrapper(agent).start_coding_task_session(_start())
    after_start = wrapper.metadata()['observed_receipt']
    assert after_start['application_status'] == 'session_start_only' and after_start['phase_call_count'] == 0
    assert after_start['initial_phase_request_observed'] is False and after_start['attempt_id'] is None
    request = _phase(); result = session.run_agent_phase(request, RecordingTransport())
    snapshot = wrapper.metadata(); receipt = snapshot['observed_receipt']; composed = BASELINE + policy.POLICY_SUFFIX
    assert receipt['run_id'] == 'synthetic-run' and receipt['scenario_id'] == 'synthetic-scenario'
    assert receipt['coding_task_id'] == 'synthetic-task' and receipt['task_position'] == 1
    assert receipt['agent_session_id'] == result.agent_session_id and receipt['attempt_id'] == request.attempt_id
    assert receipt['baseline_input_sha256'] == hashlib.sha256(BASELINE.encode()).hexdigest()
    assert receipt['baseline_input_bytes'] == len(BASELINE.encode())
    assert receipt['session_start_input_sha256'] == receipt['initial_phase_input_sha256'] == hashlib.sha256(composed.encode()).hexdigest()
    assert receipt['session_start_input_bytes'] == len(composed.encode())
    assert receipt['original_prefix_preserved'] is True and receipt['policy_append_count'] == 1
    assert receipt['initial_phase_request_observed'] is True and receipt['paired_input_hashes_match'] is True
    assert receipt['phase_call_count'] == 1 and receipt['delegate_result_returned'] is True
    assert snapshot['receipt_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert not path.with_suffix('.tmp').exists()
    assert all(BASELINE.strip() not in text and policy.POLICY_TEXT not in text for text in _string_values(receipt))
    # Metadata is read from the trusted-host artifact, not a mutable parent-only dict.
    snapshot['observed_receipt']['phase_call_count'] = 99
    assert wrapper.metadata()['observed_receipt']['phase_call_count'] == 1
    path.unlink()
    assert wrapper.metadata()['application_status'] == 'not_observed'


@pytest.mark.parametrize('damage', ['invalid_json', 'wrong_schema', 'wrong_policy', 'array', 'null'])
def test_corrupt_host_receipt_never_claims_observed_application(tmp_path, damage):
    wrapper, path = _wrapper(tmp_path)
    agent = RecordingCodex(); wrapper(agent).start_coding_task_session(_start())
    if damage == 'invalid_json': path.write_text('{invalid json')
    elif damage in ('array', 'null'): path.write_text('[]' if damage == 'array' else 'null')
    else:
        document = json.loads(path.read_bytes())
        if damage == 'wrong_schema': document['schema'] = 'other-schema'
        else: document['policy']['sha256'] = '0' * 64
        path.write_text(json.dumps(document))
    metadata = wrapper.metadata()
    assert metadata['application_status'] == 'receipt_invalid_or_unavailable' and 'observed_receipt' not in metadata


def test_host_receipt_must_be_a_fresh_absolute_path(tmp_path):
    with pytest.raises(TypeError):
        policy.AgentPolicyWrapper(dict(policy.POLICY_SELECTION), lambda agent: agent,
            receipt_path=type(tmp_path)('relative-policy-receipt.json'))
    wrapper, path = _wrapper(tmp_path)
    wrapper(RecordingCodex()).start_coding_task_session(_start())
    original = path.read_bytes()
    with pytest.raises(ValueError):
        policy.AgentPolicyWrapper(dict(policy.POLICY_SELECTION), lambda agent: agent, receipt_path=path)
    assert path.read_bytes() == original


@pytest.mark.parametrize('damage', ['wrapper', 'wrapper_subclass', 'task', 'scenario', 'source', 'memory', 'memory_text', 'capture',
    'source_memory', 'delivery_missing', 'delivery_suffix', 'delivery_memory', 'delivery_timing', 'native_client',
    'plan_agent', 'plan_effort', 'plan_reader', 'plan_source', 'plan_evaluation', 'plan_attempts', 'idle'])
def test_execution_scope_rejects_before_any_start_activation_or_workspace(tmp_path, damage):
    wrapper, _receipt = _wrapper(tmp_path); args = _execution_arguments()
    if damage == 'wrapper': wrapper = lambda agent: agent
    elif damage == 'wrapper_subclass':
        class Derived(policy.AgentPolicyWrapper): pass
        wrapper = Derived(dict(policy.POLICY_SELECTION), lambda agent: agent, receipt_path=tmp_path / 'other.json')
    elif damage == 'task': args['task'] = ProbeTask('swe-context-sympy-10', 'other-task')
    elif damage == 'scenario': args['task'] = ProbeTask('other-scenario', 'rel-19484')
    elif damage == 'source': args['source'] = True
    elif damage == 'memory': args['memory'] = object()
    elif damage == 'memory_text': args['memory_text'] = 'unqualified synthetic memory'
    elif damage == 'capture': args['success_capture'] = True
    elif damage == 'source_memory': args['allow_source_memory'] = True
    elif damage == 'delivery_missing': args['delivery'] = None
    elif damage == 'delivery_suffix': args['delivery'] = ProbeTimingDelivery(args['delivery'].spec, prompt_suffix='extra text')
    elif damage == 'delivery_memory': args['delivery'] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'synthetic-memory', 'not-admitted'))
    elif damage == 'delivery_timing': args['delivery'] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.BEFORE_PUBLIC_CHECK, 'synthetic-timing', None))
    elif damage == 'native_client': args['native_client_id'] = client.CLIENT_ID
    elif damage == 'idle': args['diagnostic_idle_seconds'] = 799
    else:
        field, value = {'plan_agent': ('agent_id', 'claude-code'), 'plan_effort': ('reader_effort', 'medium'),
            'plan_reader': ('reader_timeout_seconds', 899), 'plan_source': ('source_timeout_seconds', 899),
            'plan_evaluation': ('evaluation_timeout_seconds', 119), 'plan_attempts': ('source_max_attempts', 1)}[damage]
        args['plan'] = replace(args['plan'], **{field: value})
    with pytest.raises((ValueError, TypeError)): policy.require_agent_policy_execution(wrapper, **args)
    assert not _receipt.exists()
