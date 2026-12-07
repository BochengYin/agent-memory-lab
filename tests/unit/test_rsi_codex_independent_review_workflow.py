"""Two fresh public Codex sessions with fake transport; no CLI or provider.

Synthetic closed-phase JSON below exercises reporter validation only. It is not
authoritative gateway evidence or a substitute for production qualification.
"""
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as workflow
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _PromptAgent
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgentError, CodingTaskSession
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseTerminationReason, AgentProcessResult,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.diagnostics import DiagnosticAgent
from tools.rsi_memory_study.run_stage import cell_agent_wrapper, validate_config
from tools.rsi_memory_study.solver_calibration_report import build_report


PUBLIC = 'PUBLIC fixture with café, 中文, literal framing:' + workflow.FRAME + 'Keep this last character.'
CANARY = 'SYNTHETIC_PROPOSER_OUTPUT_NOT_REVIEW_INPUT'
PARAMETERS = {'parallel_tool_calls': False, 'reasoning_context': 'all_turns', 'reasoning_effort': 'medium', 'verbosity': 'low'}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def _start(public=PUBLIC, *, run='synthetic-workflow-run', scenario='public-projected-synthetic', task='numeric-unrelated'):
    return StartCodingTaskSessionRequest(run, scenario, task, 1, public)


def _phase(public=PUBLIC, *, attempt='synthetic-formal-attempt'):
    return AgentPhaseRequest(attempt, public, AttemptPolicy(1, 900))


def _legacy(role_agent):
    return _PromptAgent(_PromptAgent(role_agent, workflow.GUIDANCE), '')


class RecordingSession(CodingTaskSession):
    def __init__(self, delegate, damage=False):
        self.delegate, self.damage = delegate, damage
        self.calls, self.results, self.finalizations = [], [], []

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        self.calls.append((request, transport))
        result = self.delegate.run_agent_phase(request, transport)
        if self.damage:
            result = replace(result, agent_session_id='wrong-child-session')
        self.results.append(result)
        return result

    def finalize(self, request, transport):
        self.finalizations.append((request, transport))
        return self.delegate.finalize(request, transport)


class RecordingNativeCodex(CodexCodingAgent):
    def __init__(self, damage_child=None):
        super().__init__(executable='/usr/local/bin/codex', model='gpt-5.6-sol', externally_sandboxed=True)
        self.starts, self.sessions, self.damage_child = [], [], damage_child

    def start_coding_task_session(self, request):
        self.starts.append(request)
        session = RecordingSession(super().start_coding_task_session(request), len(self.starts) == self.damage_child)
        self.sessions.append(session)
        return session


class ScriptedTransport(AgentProcessTransport):
    def __init__(self, *, namespace='synthetic', exit_codes=(0, 0), cap_after=None,
            fail_at=None, malformed_at=None, repeat_thread=False, event_damage=None):
        self.namespace, self.exit_codes, self.cap_after = namespace, exit_codes, cap_after
        self.fail_at, self.malformed_at, self.repeat_thread = fail_at, malformed_at, repeat_thread
        self.event_damage = event_damage
        self.requests = []
        self.error = ExecutionEnvironmentError('synthetic bounded transport error')

    @property
    def model_request_limit_exhausted(self):
        return self.cap_after is not None and len(self.requests) >= self.cap_after

    def execute_agent_process(self, request):
        self.requests.append(request)
        index = len(self.requests)
        if index == self.fail_at:
            raise self.error
        thread = self.namespace + '-thread-' + str(1 if self.repeat_thread else index)
        code = self.exit_codes[index - 1]
        events = [{'type': 'thread.started', 'thread_id': thread}, {'type': 'turn.started'},
            {'type': 'item.completed', 'item': {'type': 'agent_message', 'id': 'message-' + str(index),
                'text': CANARY if index == 1 else 'SYNTHETIC_REVIEW_RESULT'}},
            {'type': 'item.completed', 'item': {'type': 'error', 'id': 'synthetic-item-error',
                'message': 'SYNTHETIC LOCAL TOOL DIAGNOSTIC'}},
            {'type': 'item.completed', 'item': {'type': 'command_execution', 'id': 'command-' + str(index),
                'status': 'failed', 'exit_code': 17}},
            {'type': 'turn.completed'}]
        if index == 1:
            if self.event_damage == 'missing_completed': events.pop()
            elif self.event_damage == 'duplicate_started': events.insert(1, {'type': 'thread.started', 'thread_id': thread})
            elif self.event_damage == 'root_error': events.insert(2, {'type': 'error', 'message': 'SYNTHETIC ROOT FAILURE'})
        stdout = ''.join(json.dumps(event) + '\n' for event in events)
        if index == self.malformed_at:
            stdout += 'not-json\n'
        return AgentProcessResult(code, stdout, '')


def _wrapper(directory):
    return workflow.CodexReviewWorkflowWrapper(dict(workflow.WORKFLOW_SELECTION),
        lambda agent: DiagnosticAgent(agent, directory / 'diagnostics.json',
            observe_codex_items=True, observe_codex_public_argument=True),
        receipt_path=directory / 'workflow.json')


def _strings(value):
    if type(value) is str:
        return [value]
    if type(value) is dict:
        return [text for child in value.values() for text in _strings(child)]
    if type(value) in (tuple, list):
        return [text for child in value for text in _strings(child)]
    return []


def _config():
    return {'schema': 'rsi-memory-v1.stage-config/v1', 'stage': 'stage2-synthetic-workflow-screen-001',
        'output': 'artifacts/rsi-memory-v1/synthetic-review/screen-001', 'purpose': 'public synthetic fixture only',
        'profile_id': workflow.PROFILE_ID, 'native_client': workflow.CLIENT_ID,
        'native_client_solver_lock': {'path': 'artifacts/rsi-memory-v1/synthetic-review/solver-image.lock.json', 'sha256': 'a' * 64},
        'agent_workflow': dict(workflow.WORKFLOW_SELECTION),
        'source_seconds': 900, 'reader_seconds': 900, 'source_attempts': 2, 'idle_seconds': 800, 'evaluation_seconds': 120,
        'cells': [{'cell_id': 'public-workflow-r1', 'scenario_id': 'memory-probe-synthetic-v2', 'task_id': 'numeric-unrelated',
            'family': 'public-synthetic', 'role': 'calibration', 'arm': 'none', 'repetition': 1}]}


def test_versioned_workflow_is_two_processes_without_changing_old_policy_descriptor():
    descriptor = workflow.workflow_descriptor(dict(workflow.WORKFLOW_SELECTION))
    assert descriptor['workflow_id'] == 'codex-independent-review-v1'
    assert descriptor['native_processes'] == descriptor['fresh_child_sessions'] == 2
    assert descriptor['formal_attempts'] == 1
    assert descriptor['baseline_composition'] == 'P+F+F+G_both_stages'
    assert descriptor['implementation_suffix_bytes'] == 1163
    assert descriptor['implementation_policy']['single_native_process'] is True
    assert policy.policy_descriptor(dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION))['single_native_process'] is True
    assert descriptor['review_suffix_sha256'] == sha(workflow.REVIEW_SUFFIX)
    assert descriptor['review_suffix_sha256'] != descriptor['implementation_suffix_sha256']
    descriptor['implementation_policy']['text_bytes'] = 0
    assert workflow.workflow_descriptor(dict(workflow.WORKFLOW_SELECTION))['implementation_policy']['text_bytes'] == 1068
    assert workflow.workflow_phase_projection(SimpleNamespace(attempt_id='metadata-only'), attempt_id='A',
        outer_session_id='S', position_session_id='S')['status'] == 'unavailable_or_invalid'
    validate_config(_config())  # Honest public-control IDs, never a forged original-task ID.


@pytest.mark.parametrize('damage', ['selector', 'policy', 'clean', 'higher_client', 'source', 'memory', 'budget'])
def test_workflow_configuration_rejects_unfrozen_or_mixed_conditions(damage):
    config = _config()
    if damage == 'selector': config['agent_workflow']['sha256'] = '0' * 64
    elif damage == 'policy': config['agent_policy'] = dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)
    elif damage == 'clean': config['none_prompt_rendering'] = dict(policy.NONE_RENDERING_SELECTION)
    elif damage == 'higher_client': config.update(profile_id='codex-sol61-high-cli01591', native_client='codex01591-high-none-v1')
    elif damage == 'source': config['cells'][0]['role'] = 'source'
    elif damage == 'memory': config['cells'][0]['memory'] = None
    elif damage == 'budget': config['reader_seconds'] = 901
    with pytest.raises(ValueError): workflow.validate_workflow_config(config)


def test_two_real_fresh_children_pair_same_original_baseline_and_share_one_public_transport(tmp_path):
    native, wrapper = RecordingNativeCodex(), _wrapper(tmp_path)
    start, phase = _start(), _phase()
    session = wrapper.build(native, _legacy).start_coding_task_session(start)
    baseline = PUBLIC + workflow.FRAME + workflow.FRAME + workflow.GUIDANCE
    inputs = [baseline + policy.policy_suffix(dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)), baseline + workflow.REVIEW_SUFFIX]
    assert len(native.starts) == 2  # Both complete review inputs exist before any proposer output.
    assert [request.initial_input for request in native.starts] == inputs
    assert native.sessions[0].agent_session_id != native.sessions[1].agent_session_id
    assert session.agent_session_id not in {child.agent_session_id for child in native.sessions}
    # Synthetic exhaustion flag appears only after both normal completions;
    # this is not a claim about an actual 100-request gateway ledger.
    transport = ScriptedTransport(cap_after=2)
    result = session.run_agent_phase(phase, transport)
    assert transport.model_request_limit_exhausted is True
    assert len(transport.requests) == 2
    for index, request in enumerate(transport.requests):
        assert request.arguments == (*workflow._NATIVE_PREFIX, '--', inputs[index])
        assert request.environment == () and str(request.working_directory) == '.'
        assert 'resume' not in request.arguments and CANARY not in request.arguments[-1]
        assert native.sessions[index].calls[0][0].attempt_id == phase.attempt_id
    assert native.sessions[0].calls[0][1].delegate is native.sessions[1].calls[0][1].delegate
    assert result.agent_session_id == session.agent_session_id and result.attempt_id == phase.attempt_id
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.model_turn_count_observed is result.tool_action_count_observed is True
    assert result.model_turn_count == result.tool_action_count == 2
    final_request = FinalizeCodingTaskSessionRequest(start.coding_task_id)
    summary = session.finalize(final_request, transport)
    assert summary.agent_session_id == session.agent_session_id and summary.finalized is True and summary.model_usage == 0
    assert session.finalize(final_request, transport) is summary
    assert [len(child.finalizations) for child in native.sessions] == [1, 1]
    assert len(transport.requests) == 2
    metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
    assert receipt['outer_session_id'] == result.agent_session_id == summary.agent_session_id
    assert receipt['attempt_id'] == phase.attempt_id and receipt['formal_phase_call_count'] == 1
    assert receipt['baseline_input_sha256'] == sha(baseline) and receipt['original_input_sha256'] == sha(PUBLIC)
    assert receipt['review_input_precommitted'] is True and receipt['proposer_output_forwarded'] is False
    assert receipt['completed'] is receipt['local_finalization_returned'] is True
    diagnostics = json.loads((tmp_path / 'diagnostics.json').read_bytes())
    assert len(diagnostics['processes']) == 2 and diagnostics['recording_failed'] is False
    for index, stage in enumerate(receipt['stages']):
        pairing, process = stage['input_pairing'], stage['native_process']
        assert stage['typed_completed'] is True
        assert pairing['child_session_id'] == native.sessions[index].agent_session_id
        assert pairing['attempt_id'] == phase.attempt_id and pairing['baseline_input_sha256'] == sha(baseline)
        assert pairing['session_start_input_sha256'] == pairing['initial_phase_input_sha256'] == process['input_sha256'] == sha(inputs[index])
        assert pairing['session_start_input_bytes'] == process['input_bytes'] == len(inputs[index].encode())
        assert pairing['local_finalization_returned'] is True
        assert process['exit_code'] == 0 and process['native_thread_sha256'] == sha('synthetic-thread-' + str(index + 1))
        assert process['completion_events'] == {'thread.started': 1, 'turn.completed': 1, 'turn.failed': 0, 'error': 0}
        assert diagnostics['processes'][index]['codex_public_native_argument']['input_sha256'] == sha(inputs[index])
    assert receipt['stages'][0]['native_process']['native_thread_sha256'] != receipt['stages'][1]['native_process']['native_thread_sha256']
    assert all(all(raw not in text for raw in (PUBLIC, workflow.GUIDANCE, inputs[0], inputs[1], CANARY)) for text in _strings(metadata))
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(attempt='no-third-attempt'), transport)
    assert len(transport.requests) == 2 and start.initial_input == phase.input_text == PUBLIC


def test_nonzero_cap_result_cannot_be_relabelled_completed_and_unstarted_review_is_finalized(tmp_path):
    native, wrapper = RecordingNativeCodex(), _wrapper(tmp_path)
    session = wrapper.build(native, _legacy).start_coding_task_session(_start())
    transport = ScriptedTransport(exit_codes=(1, 0), cap_after=1)
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(), transport)
    assert native.sessions[0].results[0].termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert len(transport.requests) == 1 and native.sessions[1].calls == []
    summary = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert summary.model_usage == 0 and [len(child.finalizations) for child in native.sessions] == [1, 1]
    assert wrapper.metadata()['observed_receipt']['completed'] is False
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(attempt='no-rescue'), transport)
    assert len(transport.requests) == 1


@pytest.mark.parametrize('event_damage', ['missing_completed', 'duplicate_started', 'root_error'])
def test_zero_native_exit_without_exact_root_completion_events_never_reaches_review(tmp_path, event_damage):
    native, wrapper = RecordingNativeCodex(), _wrapper(tmp_path)
    session = wrapper.build(native, _legacy).start_coding_task_session(_start())
    transport = ScriptedTransport(event_damage=event_damage)
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(), transport)
    assert len(transport.requests) == 1 and native.sessions[1].calls == []
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['completed'] is False
    native_observation = receipt['stages'][0]['native_process']
    assert native_observation['transport_returned'] is True and native_observation['exit_code'] == 0
    assert native_observation['native_observation_failed'] is True
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(attempt='no-replacement'), transport)
    assert len(transport.requests) == 1


@pytest.mark.parametrize('failure', ['capacity', 'first_transport', 'second_transport', 'malformed', 'same_thread', 'wrong_child'])
def test_failed_stage_never_returns_aggregate_completion_or_allows_replacement(tmp_path, failure):
    native = RecordingNativeCodex(damage_child=1 if failure == 'wrong_child' else None)
    wrapper = _wrapper(tmp_path); session = wrapper.build(native, _legacy).start_coding_task_session(_start())
    kwargs = {'cap_after': 1} if failure == 'capacity' else {'fail_at': 1} if failure == 'first_transport' else \
        {'fail_at': 2} if failure == 'second_transport' else {'malformed_at': 1} if failure == 'malformed' else \
        {'repeat_thread': True} if failure == 'same_thread' else {}
    transport = ScriptedTransport(**kwargs)
    with pytest.raises((CodingAgentError, ExecutionEnvironmentError)):
        session.run_agent_phase(_phase(), transport)
    expected_calls = 2 if failure in ('second_transport', 'same_thread') else 1
    assert len(transport.requests) == expected_calls
    assert wrapper.metadata()['observed_receipt']['completed'] is False
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert [len(child.finalizations) for child in native.sessions] == [1, 1]
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(attempt='no-replacement'), transport)
    assert len(transport.requests) == expected_calls


def _binding():
    return {'client_id': workflow.CLIENT_ID, 'profile_id': workflow.PROFILE_ID, 'cli_version': 'codex-cli 0.159.1',
        'image_content_id': workflow.IMAGE_ID, 'platform': 'linux/arm64'}


def _workflow_reporter_stage(evidence, kind, count):
    root, _campaign, stage = evidence
    protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
    protocol.update(profile_id=workflow.PROFILE_ID, agent='codex', model='gpt-6.1-sol', effort='medium',
        neutral_plan_diagnostic_effort='medium', native_client=workflow.CLIENT_ID,
        agent_workflow=dict(workflow.WORKFLOW_SELECTION), agent_variant_id=workflow.PROFILE_ID + '+' + workflow.WORKFLOW_ID,
        actual_admitted_image_content_id=workflow.IMAGE_ID, expected_native_client_binding=_binding(), declared_full_parameters=PARAMETERS)
    protocol['benchmark'].update(scenario_id='memory-probe-synthetic-v2', task_id='numeric-unrelated')
    protocol['fixed_budget'].update(diagnostic_seconds=900, no_progress_seconds=800, max_concurrent_provider_requests=4)
    dump(protocol_path, protocol); directory, name = stage(kind, count)
    request = _config(); request.update(stage=name, output=str(directory),
        cells=json.loads((directory / 'request.json').read_bytes())['cells'])
    descriptor = workflow.workflow_descriptor(dict(workflow.WORKFLOW_SELECTION))
    dump(directory / 'agent-workflow.json', {'configured': descriptor, 'application_status': 'configured_only_not_application_proof'})
    plan_path = directory / name / 'plan.json'; plan = json.loads(plan_path.read_bytes())
    plan['config']['task_commitments'] = {'memory-probe-synthetic-v2/numeric-unrelated': {'projection_sha256': 'projection', 'catalog_sha256': 'catalog'}}
    plan['config']['notes'] = {'agent_workflow': descriptor,
        'agent_workflow_descriptor_sha256': hashlib.sha256((directory / 'agent-workflow.json').read_bytes()).hexdigest()}
    plan['sha256'] = canonical(plan['config']); dump(plan_path, plan)
    budget = json.loads((directory / 'budget-evidence.json').read_bytes())
    budget.update(reader_seconds=900, diagnostic_no_progress_seconds=800)
    budget['attempt_policy']['model']['max_concurrent_provider_requests'] = 4
    dump(directory / 'budget-evidence.json', budget)
    rows = json.loads((directory / 'cells.json').read_bytes())
    for assignment, row in zip(request['cells'], rows, strict=True):
        assignment.update(scenario_id='memory-probe-synthetic-v2', task_id='numeric-unrelated', role='calibration')
        row.update(scenario_id='memory-probe-synthetic-v2', task_id='numeric-unrelated', role='calibration')
    for assignment, row in zip(request['cells'], rows, strict=True):
        cell = assignment['cell_id']; runtime_scenario = 'public-projected-' + cell
        wrapper = cell_agent_wrapper(request, assignment, directory / name)
        session = wrapper.build(RecordingNativeCodex(), _legacy).start_coding_task_session(
            _start(run=row['run_id'], scenario=runtime_scenario))
        phase = _phase(attempt='attempt-' + cell); transport = ScriptedTransport(namespace=cell)
        session.run_agent_phase(phase, transport)
        session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
        metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
        path = directory / name / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
        telemetry.update(session_id=session.agent_session_id, agent_workflow=metadata, native_client=_binding())
        snapshot = sha('synthetic-snapshot-' + cell)
        telemetry['attempts'][0].update(agent_session_id=session.agent_session_id, attempt_id=phase.attempt_id,
            evaluation_reused=False, evaluation_id='evaluation-' + cell,
            candidate_snapshot_sha256=snapshot, evaluated_snapshot_sha256=snapshot)
        telemetry['provenance'].update(scenario_id=runtime_scenario, coding_task_id='numeric-unrelated', agent_image=workflow.IMAGE_ID)
        diagnostic = telemetry['phases'][0]
        diagnostic['gateway_runtime'].update(requested_model_id='gpt-6.1-sol', resolved_model_id='gpt-6.1-sol', parameters=PARAMETERS,
            content_sha256=sha('synthetic-runtime-observation-' + cell))
        # Deliberately synthetic JSON for reporter validation, not a claimed typed gateway close.
        diagnostic['workflow_shared_phase'] = {'schema': 'rsi-memory-v1.workflow-shared-phase-evidence/v1', 'status': 'observed',
            'attempt_id': phase.attempt_id, 'grant_id': phase.attempt_id + ':grant', 'outer_session_id': session.agent_session_id,
            'coding_task_id': 'numeric-unrelated', 'provider': 'codex',
            'resolved_agent_phase_timeout_seconds': 900, 'agent_started_monotonic': 1000.0,
            'agent_deadline_monotonic': 1900.0, 'agent_ended_monotonic': 1040.0,
            'grant_state_transitions': ['active', 'revoking', 'revoked'], 'grant_revoked': True, 'streams_drained': True,
            'environment_quiescent': True, 'usage_observed': True, 'transcript_segment_sealed': True, 'usage_segment_sealed': True,
            'model_usage_segment_sealed': True, 'oauth_usage_segment_sealed': True, 'gateway_policy_compliant': True,
            'active_request_count_at_seal': 0, 'gateway_active_request_count_at_seal': 0,
            'process_active_count_at_seal': 0, 'model_active_request_count_at_seal': 0, 'oauth_active_request_count_at_seal': 0,
            'agent_process_streams_drained': True, 'model_gateway_streams_drained': True, 'oauth_gateway_streams_drained': True,
            'raw_provider_output_persisted': False,
            'max_provider_requests_per_attempt': 100, 'max_concurrent_provider_requests': 4,
            'model_request_count': diagnostic['gateway_runtime']['model_request_count'],
            'model_runtime_observation_content_sha256': diagnostic['gateway_runtime']['content_sha256'],
            'transcripts': [{'sequence_number': index + 1, 'exit_code': 0,
                'input_sha256': stage_receipt['native_process']['input_sha256'],
                'input_bytes': stage_receipt['native_process']['input_bytes'],
                'started_monotonic': 1001.0 + 15 * index, 'ended_monotonic': 1010.0 + 15 * index,
                'lifecycle_proven': True} for index, stage_receipt in enumerate(receipt['stages'])]}
        telemetry['phases'].append({'stage': 'evaluation', 'result': 'LearningOperationCompleted', 'elapsed_seconds': 2})
        dump(path, telemetry)
    dump(directory / 'request.json', request); dump(directory / 'cells.json', rows)
    source_path = root / (directory.name + '.json'); dump(source_path, request)
    dump(directory / 'request-seal.json', {'request_sha256': canonical(request),
        'source_config_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest()})
    return directory, name


def test_reporter_accepts_eight_synthetic_workflow_proofs_as_the_new_variant(evidence):
    root, campaign, _ = evidence
    _workflow_reporter_stage(evidence, 'screen', 3); _workflow_reporter_stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_agent_variants'] == [workflow.PROFILE_ID + '+' + workflow.WORKFLOW_ID]
    assert 'agent_policy' not in report
    assert all(cell['agent_workflow']['observed']['workflow_verified'] is True for stage in report['stages'] for cell in stage['cells'])


@pytest.mark.parametrize('damage', ['thread_reused', 'input_unjoined', 'grant_replaced', 'second_exit', 'deadline_reset',
    'request_counts_disagree', 'observation_sha_mismatch', 'undeclared'])
def test_reporter_rejects_broken_two_stage_or_shared_budget_evidence(evidence, damage):
    root, campaign, _ = evidence
    directory, name = _workflow_reporter_stage(evidence, 'screen', 3); cell = 'screen-001-r0'
    path = directory / name / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
    metadata = telemetry['agent_workflow']; receipt_path = directory / name / 'workflow-receipts' / (cell + '.json')
    receipt = json.loads(receipt_path.read_bytes())
    if damage == 'thread_reused':
        receipt['stages'][1]['native_process']['native_thread_sha256'] = receipt['stages'][0]['native_process']['native_thread_sha256']
    elif damage == 'input_unjoined':
        diag_path = directory / name / 'diagnostics' / (cell + '.json'); diagnostic = json.loads(diag_path.read_bytes())
        diagnostic['processes'][1]['codex_public_native_argument']['input_sha256'] = '0' * 64
        dump(diag_path, diagnostic)
    elif damage == 'grant_replaced': telemetry['phases'][0]['workflow_shared_phase']['grant_id'] = 'different-grant'
    elif damage == 'second_exit': telemetry['phases'][0]['workflow_shared_phase']['transcripts'][1]['exit_code'] = 1
    elif damage == 'deadline_reset': telemetry['phases'][0]['workflow_shared_phase']['agent_deadline_monotonic'] = 2800.0
    elif damage == 'request_counts_disagree': telemetry['phases'][0]['gateway_runtime']['inference_request_count'] += 1
    elif damage == 'observation_sha_mismatch': telemetry['phases'][0]['workflow_shared_phase']['model_runtime_observation_content_sha256'] = '0' * 64
    else:
        protocol = json.loads((root / 'protocol.json').read_bytes()); del protocol['agent_workflow']
        dump(root / 'protocol.json', protocol)
    dump(receipt_path, receipt)
    metadata.update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    dump(path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['safe_completion_verified'] is False
    if damage == 'undeclared': assert 'agent_workflow_undeclared' in damaged['evidence_issues']
    else: assert damaged['agent_workflow']['observed']['workflow_verified'] is False
    assert report['stages'][0]['accepted'] is False
