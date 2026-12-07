"""Observed public checker workflow with synthetic files and fake native IO.

These tests do not execute a checker, CLI, provider, or authoritative evaluator.
Synthetic reporter JSON exercises joins, not production qualification or checker
semantics. The host witness establishes endpoint observations only.
"""
import hashlib
import json
import shlex
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.execution.test_first_host_witness import (
    TestFirstHostWitness, TestFirstHostWitnessError,
    test_first_host_witness_spec as host_witness_spec,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as old_workflow
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_test_first_workflow as workflow
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _PromptAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentProcessResult, AgentPhaseTerminationReason, FinalizeCodingTaskSessionRequest
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, MaterializedCodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.workspace import WorkspaceManager
from tests.unit.test_rsi_codex_independent_review_workflow import (
    RecordingNativeCodex, ScriptedTransport, _config as review_config,
    _start, _phase, _strings, sha, canonical, _workflow_reporter_stage,
)
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.diagnostics import DiagnosticAgent
from tools.rsi_memory_study.run_stage import validate_config
from tools.rsi_memory_study.solver_calibration_report import build_report


PUBLIC = 'PUBLIC fixture with café and 中文; literal frame:' + workflow.FRAME + 'No terminal newline.'
CHECKER = b'print("SYNTHETIC checker; never executed by these tests")\n'
CHECKER_SHA = hashlib.sha256(CHECKER).hexdigest()


def _legacy(agent):
    return _PromptAgent(_PromptAgent(agent, workflow.GUIDANCE), '')


def _config():
    config = review_config()
    config['agent_workflow'] = dict(workflow.WORKFLOW_SELECTION)
    config['stage'] = 'stage2-synthetic-test-first-screen-001'
    config['output'] = 'artifacts/rsi-memory-v1/synthetic-test-first/screen-001'
    return config


def test_new_finite_selector_keeps_single_process_policy_and_review_workflow_unchanged():
    selection = dict(workflow.WORKFLOW_SELECTION)
    assert selection['workflow_id'] == 'codex-test-first-observed-v1'
    assert selection != old_workflow.WORKFLOW_SELECTION
    descriptor = workflow.workflow_descriptor(selection)
    assert descriptor['workflow_id'] == selection['workflow_id']
    assert descriptor['sha256'] == selection['sha256']
    assert policy.policy_descriptor(dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION))['single_native_process'] is True
    assert old_workflow.workflow_descriptor(dict(old_workflow.WORKFLOW_SELECTION))['workflow_id'] == 'codex-independent-review-v1'
    descriptor['workflow_id'] = 'mutable-test-copy'
    assert workflow.workflow_descriptor(selection)['workflow_id'] == selection['workflow_id']
    validate_config(_config())


@pytest.mark.parametrize('damage', ['selector', 'policy', 'clean', 'client', 'budget', 'memory'])
def test_test_first_config_rejects_unfrozen_or_mixed_conditions(damage):
    config = _config()
    if damage == 'selector': config['agent_workflow']['sha256'] = '0' * 64
    elif damage == 'policy': config['agent_policy'] = dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)
    elif damage == 'clean': config['none_prompt_rendering'] = dict(policy.NONE_RENDERING_SELECTION)
    elif damage == 'client': config['native_client'] = 'codex01591-high-none-v1'
    elif damage == 'budget': config['reader_seconds'] = 901
    else: config['cells'][0]['memory'] = None
    with pytest.raises(ValueError): workflow.validate_workflow_config(config)


def _command_item(*, code=1, command=None, digest=CHECKER_SHA, output=None):
    return {'type': 'item.completed', 'item': {'type': 'command_execution', 'id': 'checker-run',
        'command': workflow.CHECKER_COMMAND if command is None else command,
        'status': 'failed' if code == 1 else 'completed', 'exit_code': code,
        'aggregated_output': digest + '  ' + workflow.CHECKER_PATH + '\nSYNTHETIC diagnostic\n' if output is None else output}}


def _jsonl(events):
    return ''.join(json.dumps(event) + '\n' for event in events)


@pytest.mark.parametrize('code', [1, 0])
@pytest.mark.parametrize('sdk_display', ['bare', 'qualified-sh'])
def test_command_parser_accepts_one_exact_report_and_retains_metadata_only(code, sdk_display):
    unrelated = _command_item(command='/usr/bin/true', output='unrelated output')
    unrelated['item']['id'] = 'unrelated-command'
    events = [{'type': 'item.started', 'item': _command_item(code=code)['item']}, unrelated,
        {'type': 'item.completed', 'item': {'id': 'local-error', 'type': 'error', 'message': 'SYNTHETIC tool error'}},
        _command_item(code=code, command=(workflow.CHECKER_COMMAND if sdk_display == 'bare'
            else '/bin/sh -lc ' + shlex.quote(workflow.CHECKER_COMMAND)))]
    observed = workflow._command_observation(_jsonl(events), expected_exit=code)
    assert observed == {'schema': 'rsi-memory-v1.sdk-reported-checker-command/v1', 'matched_completed_items': 1,
        'command_sha256': sha(workflow.CHECKER_COMMAND), 'command_bytes': len(workflow.CHECKER_COMMAND.encode()),
        'command_token_match': True, 'exit_code': code, 'reported_checker_sha256': CHECKER_SHA,
        'unique_exact_path_sha_line': True, 'scope': workflow.OBSERVATION_SCOPE}
    assert all(workflow.CHECKER_COMMAND not in text and 'SYNTHETIC diagnostic' not in text for text in _strings(observed))


@pytest.mark.parametrize('damage', ['wrapper', 'bash-wrapper', 'nested-wrapper', 'wrapper-assignment', 'wrapper-extra',
    'wrapper-newline', 'bare-newline', 'assignment', 'extra_command', 'wrong_interpreter', 'missing_digest',
    'wrong_path', 'duplicate_digest', 'uppercase_digest', 'boolean_exit', 'wrong_exit', 'nonterminal',
    'two_completed', 'malformed_json', 'duplicate_json_field'])
def test_command_parser_rejects_ambiguous_or_unqualified_observation(damage):
    event = _command_item(); item = event['item']; events = [event]
    if damage == 'wrapper': item['command'] = '/bin/sh -c ' + repr(workflow.CHECKER_COMMAND)
    elif damage == 'bash-wrapper': item['command'] = '/bin/bash -lc ' + shlex.quote(workflow.CHECKER_COMMAND)
    elif damage == 'nested-wrapper': item['command'] = '/bin/sh -lc ' + shlex.quote('/bin/sh -lc ' + shlex.quote(workflow.CHECKER_COMMAND))
    elif damage == 'wrapper-assignment': item['command'] = '/bin/sh -lc ' + shlex.quote('PYTHONPATH=/tmp ' + workflow.CHECKER_COMMAND)
    elif damage == 'wrapper-extra': item['command'] = '/bin/sh -lc ' + shlex.quote(workflow.CHECKER_COMMAND + ' && /usr/bin/true')
    elif damage == 'wrapper-newline': item['command'] = '/bin/sh -lc ' + shlex.quote(workflow.CHECKER_COMMAND.replace(' ', '\n', 1))
    elif damage == 'bare-newline': item['command'] = workflow.CHECKER_COMMAND.replace(' ', '\n', 1)
    elif damage == 'assignment': item['command'] = 'PYTHONPATH=/tmp ' + workflow.CHECKER_COMMAND
    elif damage == 'extra_command': item['command'] += ' && /usr/bin/true'
    elif damage == 'wrong_interpreter': item['command'] = workflow.CHECKER_COMMAND.replace(workflow.PYTHON_PATH, '/usr/bin/python3')
    elif damage == 'missing_digest': item['aggregated_output'] = 'SYNTHETIC no digest\n'
    elif damage == 'wrong_path': item['aggregated_output'] = CHECKER_SHA + '  /tmp/.aml-public-contract-checker.py\n'
    elif damage == 'duplicate_digest': item['aggregated_output'] += CHECKER_SHA + '  ' + workflow.CHECKER_PATH + '\n'
    elif damage == 'uppercase_digest': item['aggregated_output'] = CHECKER_SHA.upper() + '  ' + workflow.CHECKER_PATH + '\n'
    elif damage == 'boolean_exit': item['exit_code'] = True
    elif damage == 'wrong_exit': item['exit_code'] = 0
    elif damage == 'nonterminal': item['status'] = 'in_progress'
    elif damage == 'two_completed': events.append(_command_item())
    stdout = _jsonl(events)
    if damage == 'malformed_json': stdout += 'not-json\n'
    elif damage == 'duplicate_json_field': stdout = stdout.replace('"exit_code": 1', '"exit_code": 1, "exit_code": 1')
    with pytest.raises(CodingAgentError): workflow._command_observation(stdout, expected_exit=1)


def _host_workspace(directory):
    """Real typed manager over synthetic public files; no git subprocess needed."""
    candidate = directory / 'candidate'; candidate.mkdir(parents=True)
    (candidate / 'product.py').write_text('VALUE = 1\n')
    task = CodingTask('numeric-unrelated', 1, PurePosixPath('public.md'), PUBLIC)
    scenario = RepositoryScenario(1, 'public-test-first-synthetic', '1', 'synthetic-source', directory,
        PurePosixPath('repository'), CodeStatePolicy.RESET, (task,), (), EvaluationInvocationPlan.sequential(()))
    manager = WorkspaceManager(scenario=scenario, work_root=directory / 'work')
    materialized = MaterializedCodingTask(task, directory, candidate, directory / 'public.md', ())
    manager._last_materialized = materialized
    manager._record_materialized_identities(materialized)
    return manager


def _wrapper(directory, *, workspace=None, attempt='synthetic-formal-attempt', clock=None, cell=None):
    diagnostic_path = directory / 'diagnostics.json' if cell is None else directory / 'diagnostics' / (cell + '.json')
    receipt_path = directory / 'workflow.json' if cell is None else directory / 'workflow-receipts' / (cell + '.json')
    wrapper = workflow.CodexTestFirstWorkflowWrapper(dict(workflow.WORKFLOW_SELECTION),
        lambda agent: DiagnosticAgent(agent, diagnostic_path,
            observe_codex_items=True, observe_codex_public_argument=True), receipt_path=receipt_path)
    if workspace is not None:
        witness = TestFirstHostWitness(workspace=workspace, clock=(lambda: 1000.0) if clock is None else clock, frozen_spec=host_witness_spec())
        witness.bind_phase(attempt, 1900.0)
        wrapper.bind_host_witness(witness)
    return wrapper


class CheckerTransport(ScriptedTransport):
    def __init__(self, workspace, *, failure=None, clock=None, **kwargs):
        super().__init__(**kwargs)
        self.workspace, self.failure, self.clock = workspace, failure, clock

    def execute_agent_process(self, request):
        result = super().execute_agent_process(request)
        index = len(self.requests); candidate = self.workspace.candidate_source
        checker = candidate / workflow.CHECKER_RELATIVE_PATH
        if index == 1:
            checker.write_bytes(CHECKER); checker.chmod(0o644)
            if self.failure == 'author_mutation': (candidate / 'product.py').write_text('VALUE = 999\n')
        else:
            (candidate / 'product.py').write_text('VALUE = 2\n')
            if self.failure == 'checker_mutation': checker.write_bytes(CHECKER + b'# changed\n')
        events = [json.loads(line) for line in result.stdout.splitlines()]
        for event in events:
            item = event.get('item', {})
            if item.get('type') == 'command_execution':
                item.update(command='/usr/bin/false', aggregated_output='SYNTHETIC unrelated local tool failure\n')
        code = 1 if index == 1 else 0
        if self.failure == 'author_passed' and index == 1: code = 0
        digest = '0' * 64 if self.failure == 'hash_mismatch' and index == 1 else CHECKER_SHA
        events.insert(-1, _command_item(code=code, digest=digest))
        if self.clock is not None: self.clock.now = 1011.0 + 15 * (index - 1)
        return AgentProcessResult(result.exit_code, _jsonl(events), result.stderr)


def test_real_public_two_child_path_joins_checker_reports_to_host_endpoints_and_inputs(tmp_path):
    workspace = _host_workspace(tmp_path / 'host')
    native = RecordingNativeCodex(); wrapper = _wrapper(tmp_path, workspace=workspace)
    start, phase = _start(PUBLIC), _phase(PUBLIC)
    session = wrapper.build(native, _legacy).start_coding_task_session(start)
    baseline = PUBLIC + workflow.FRAME + workflow.FRAME + workflow.GUIDANCE
    inputs = [baseline + workflow.AUTHOR_SUFFIX, baseline + workflow.IMPLEMENTER_SUFFIX]
    assert [request.initial_input for request in native.starts] == inputs  # Precommitted before any native output.
    assert inputs[0].startswith(baseline) and inputs[1].startswith(baseline)
    assert workflow.IMPLEMENTER_SUFFIX.startswith(policy.policy_suffix(dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)))
    transport = CheckerTransport(workspace, cap_after=2)
    result = session.run_agent_phase(phase, transport)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.agent_session_id == session.agent_session_id and result.attempt_id == phase.attempt_id
    assert len(transport.requests) == 2 and transport.model_request_limit_exhausted is True
    assert [request.arguments for request in transport.requests] == [(*workflow._NATIVE_PREFIX, '--', text) for text in inputs]
    assert native.sessions[0].calls[0][1].delegate is native.sessions[1].calls[0][1].delegate
    assert native.sessions[0].agent_session_id != native.sessions[1].agent_session_id
    assert session.agent_session_id not in {child.agent_session_id for child in native.sessions}
    summary = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert summary.finalized is True and summary.model_usage == 0 and summary.agent_session_id == session.agent_session_id
    assert session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport) is summary
    assert [len(child.finalizations) for child in native.sessions] == [1, 1]
    metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
    assert metadata['application_status'] == 'completed'
    assert receipt['stage_inputs_precommitted'] is True and receipt['author_output_forwarded'] is False
    assert receipt['formal_phase_call_count'] == 1 and receipt['completed'] is receipt['local_finalization_returned'] is True
    assert receipt['baseline_input_sha256'] == sha(baseline) and receipt['original_input_sha256'] == sha(PUBLIC)
    assert [row['role'] for row in receipt['stages']] == ['test_author', 'implementation']
    endpoints = receipt['host_endpoints']
    assert [row['stage'] for row in endpoints] == ['baseline', 'after_author', 'final']
    assert endpoints[0]['baseline_checker_absent'] is True and endpoints[0]['checker_sha256'] is None
    assert endpoints[1]['author_only_checker_added'] is endpoints[2]['final_checker_matches_author'] is True
    assert endpoints[1]['checker_sha256'] == endpoints[2]['checker_sha256'] == CHECKER_SHA
    assert endpoints[1]['checker_mode'] == endpoints[2]['checker_mode'] == 0o644
    diagnostics = json.loads((tmp_path / 'diagnostics.json').read_bytes())
    assert diagnostics['recording_failed'] is False and len(diagnostics['processes']) == 2
    for index, stage in enumerate(receipt['stages']):
        pairing, process = stage['input_pairing'], stage['native_process']
        assert stage['typed_completed'] is True
        assert pairing['baseline_input_sha256'] == sha(baseline)
        assert pairing['session_start_input_sha256'] == pairing['initial_phase_input_sha256'] == process['input_sha256'] == sha(inputs[index])
        assert process['input_bytes'] == len(inputs[index].encode())
        assert process['exit_code'] == 0 and process['transport_returned'] is True
        assert process['checker_command']['exit_code'] == (1 if index == 0 else 0)
        assert process['checker_command']['reported_checker_sha256'] == CHECKER_SHA
        assert diagnostics['processes'][index]['codex_public_native_argument']['input_sha256'] == sha(inputs[index])
    assert receipt['stages'][0]['native_process']['native_thread_sha256'] != receipt['stages'][1]['native_process']['native_thread_sha256']
    assert all(all(raw not in text for raw in (PUBLIC, inputs[0], inputs[1], CHECKER.decode(), 'SYNTHETIC_PROPOSER_OUTPUT_NOT_REVIEW_INPUT')) for text in _strings(metadata))
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(PUBLIC, attempt='no-replacement'), transport)
    assert len(transport.requests) == 2 and start.initial_input == phase.input_text == PUBLIC


@pytest.mark.parametrize('failure', ['author_passed', 'author_mutation', 'hash_mismatch', 'checker_mutation', 'capacity', 'same_thread'])
def test_observation_failure_is_closed_without_formal_success_or_replacement(tmp_path, failure):
    workspace = _host_workspace(tmp_path / 'host')
    native = RecordingNativeCodex(); wrapper = _wrapper(tmp_path, workspace=workspace)
    session = wrapper.build(native, _legacy).start_coding_task_session(_start(PUBLIC))
    transport = CheckerTransport(workspace, failure=failure, cap_after=1 if failure == 'capacity' else None,
        repeat_thread=failure == 'same_thread')
    with pytest.raises((CodingAgentError, TestFirstHostWitnessError)):
        session.run_agent_phase(_phase(PUBLIC), transport)
    expected = 2 if failure in ('checker_mutation', 'same_thread') else 1
    assert len(transport.requests) == expected
    assert wrapper.metadata()['observed_receipt']['completed'] is False
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert [len(child.finalizations) for child in native.sessions] == [1, 1]
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(PUBLIC, attempt='no-replacement'), transport)
    assert len(transport.requests) == expected


def test_unbound_or_replaced_host_witness_cannot_reach_native_process(tmp_path):
    wrapper = _wrapper(tmp_path); native = RecordingNativeCodex()
    session = wrapper.build(native, _legacy).start_coding_task_session(_start(PUBLIC))
    transport = ScriptedTransport()
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(PUBLIC), transport)
    assert transport.requests == []
    with pytest.raises(ValueError): wrapper.bind_host_witness(object())
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert [len(child.finalizations) for child in native.sessions] == [1, 1]


class SyntheticClock:
    now = 1000.0

    def __call__(self):
        return self.now


def _test_first_reporter_stage(fixture, kind, count):
    """Reuse generic closed B metadata, then replace every new-condition proof.

    No authoritative evidence is constructed here. Times, grants, transcripts,
    evaluations and wire records remain synthetic reporter fixtures throughout.
    """
    root, campaign, _ = fixture
    directory, name = _workflow_reporter_stage(fixture, kind, count)
    protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
    protocol.update(agent_workflow=dict(workflow.WORKFLOW_SELECTION),
        agent_variant_id=workflow.PROFILE_ID + '+' + workflow.WORKFLOW_ID)
    dump(protocol_path, protocol)
    request_path = directory / 'request.json'; request = json.loads(request_path.read_bytes())
    request['agent_workflow'] = dict(workflow.WORKFLOW_SELECTION)
    descriptor = workflow.workflow_descriptor(dict(workflow.WORKFLOW_SELECTION))
    descriptor_path = directory / 'agent-workflow.json'
    dump(descriptor_path, {'configured': descriptor, 'application_status': 'configured_only_not_application_proof'})
    plan_path = directory / name / 'plan.json'; plan = json.loads(plan_path.read_bytes())
    plan['config']['notes'].update(agent_workflow=descriptor,
        agent_workflow_descriptor_sha256=hashlib.sha256(descriptor_path.read_bytes()).hexdigest())
    plan['sha256'] = canonical(plan['config']); dump(plan_path, plan)
    rows = json.loads((directory / 'cells.json').read_bytes())
    for row in rows:
        cell = row['cell_id']; attempt = 'attempt-' + cell
        work = directory / name
        (work / 'workflow-receipts' / (cell + '.json')).unlink()
        (work / 'diagnostics' / (cell + '.json')).unlink()
        workspace = _host_workspace(work / 'synthetic-host' / cell)
        clock = SyntheticClock(); wrapper = _wrapper(work, workspace=workspace, attempt=attempt, clock=clock, cell=cell)
        path = work / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
        scenario = telemetry['provenance']['scenario_id']
        session = wrapper.build(RecordingNativeCodex(), _legacy).start_coding_task_session(_start(PUBLIC, run=row['run_id'], scenario=scenario))
        session.run_agent_phase(_phase(PUBLIC, attempt=attempt), CheckerTransport(workspace, namespace=cell, clock=clock))
        session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), ScriptedTransport())
        metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
        telemetry.update(session_id=session.agent_session_id, agent_workflow=metadata)
        telemetry['attempts'][0].update(agent_session_id=session.agent_session_id, attempt_id=attempt)
        shared = telemetry['phases'][0]['workflow_shared_phase']; shared['outer_session_id'] = session.agent_session_id
        for record, stage in zip(shared['transcripts'], receipt['stages'], strict=True):
            record.update(input_sha256=stage['native_process']['input_sha256'], input_bytes=stage['native_process']['input_bytes'])
        dump(path, telemetry)
    dump(request_path, request)
    source_path = root / (directory.name + '.json'); dump(source_path, request)
    dump(directory / 'request-seal.json', {'request_sha256': canonical(request),
        'source_config_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest()})
    return directory, name


def test_reporter_accepts_eight_synthetic_test_first_proofs_with_new_variant_only(evidence):
    root, campaign, _ = evidence
    _test_first_reporter_stage(evidence, 'screen', 3)
    _test_first_reporter_stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_agent_variants'] == [workflow.PROFILE_ID + '+' + workflow.WORKFLOW_ID]
    assert 'agent_policy' not in report
    assert all(row['agent_workflow']['observed']['workflow_verified'] is True for stage in report['stages'] for row in stage['cells'])


@pytest.mark.parametrize('damage', ['host_hash_unjoined', 'wrong_command_exit', 'endpoint_outside_gap', 'native_input_unjoined'])
def test_reporter_rejects_broken_host_command_timing_or_native_input_join(evidence, damage):
    root, campaign, _ = evidence
    directory, name = _test_first_reporter_stage(evidence, 'screen', 3); cell = 'screen-001-r0'
    path = directory / name / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
    receipt_path = directory / name / 'workflow-receipts' / (cell + '.json'); receipt = json.loads(receipt_path.read_bytes())
    if damage == 'host_hash_unjoined': receipt['host_endpoints'][2]['checker_sha256'] = '0' * 64
    elif damage == 'wrong_command_exit': receipt['stages'][0]['native_process']['checker_command']['exit_code'] = 0
    elif damage == 'endpoint_outside_gap':
        receipt['host_endpoints'][1].update(started_monotonic=1002.0, ended_monotonic=1002.0)
    else:
        diag_path = directory / name / 'diagnostics' / (cell + '.json'); diagnostic = json.loads(diag_path.read_bytes())
        diagnostic['processes'][1]['codex_public_native_argument']['input_sha256'] = '0' * 64
        dump(diag_path, diagnostic)
    dump(receipt_path, receipt)
    telemetry['agent_workflow'].update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    dump(path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['agent_workflow']['observed']['workflow_verified'] is False
    assert damaged['safe_completion_verified'] is False and report['stages'][0]['accepted'] is False
