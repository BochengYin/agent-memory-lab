"""Finite C/D author variants over the real public Codex path and fake IO.

All task/files/output used by imported helpers are synthetic public fixtures.
Reporter closure JSON remains synthetic metadata, not production qualification.
No checker, native CLI, provider, or authoritative evaluator is executed here.
"""
import hashlib
import json
from pathlib import Path

import pytest

from agent_memory_lab.execution.test_first_host_witness import (
    TestFirstHostWitness, test_first_host_witness_spec as host_witness_spec,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_test_first_workflow as workflow
from agent_memory_lab.models.agent import AgentPhaseTerminationReason, FinalizeCodingTaskSessionRequest
from tests.unit.test_rsi_codex_independent_review_workflow import (
    RecordingNativeCodex, _start, _phase, _strings, sha, canonical,
)
from tests.unit.test_rsi_codex_test_first_observed_workflow import (
    PUBLIC, CheckerTransport, SyntheticClock, _legacy, _host_workspace,
    _config as c_config, _test_first_reporter_stage,
)
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.diagnostics import DiagnosticAgent
from tools.rsi_memory_study.run_stage import validate_config
from tools.rsi_memory_study.solver_calibration_report import build_report


C_SELECTION = {'workflow_id': 'codex-test-first-observed-v1',
    'sha256': '3bc62de33a5ee8411a09930e892462baf868e47bdc146f7de32a4679ed955627'}
C_ARCHIVE = Path(__file__).resolve().parents[2] / 'artifacts/rsi-memory-v1/workflow-rsi-20261110-001/integration-007/agent-workflow-descriptor-002.json'
C_ARCHIVE_SHA = 'e34e3f744a4325b7cfeca109fc410f09e539753b1d01b905fd6954c4a82ec5e3'


def _wrapper(directory, selection, *, workspace, attempt='synthetic-formal-attempt', clock=None, cell=None):
    diagnostic_path = directory / 'diagnostics.json' if cell is None else directory / 'diagnostics' / (cell + '.json')
    receipt_path = directory / 'workflow.json' if cell is None else directory / 'workflow-receipts' / (cell + '.json')
    wrapper = workflow.CodexTestFirstWorkflowWrapper(dict(selection),
        lambda agent: DiagnosticAgent(agent, diagnostic_path,
            observe_codex_items=True, observe_codex_public_argument=True), receipt_path=receipt_path)
    witness = TestFirstHostWitness(workspace=workspace, clock=(lambda: 1000.0) if clock is None else clock,
        frozen_spec=host_witness_spec())
    witness.bind_phase(attempt, 1900.0)
    wrapper.bind_host_witness(witness)
    return wrapper


def test_c_archive_is_unchanged_and_d_descriptor_changes_only_author_and_identity():
    raw = C_ARCHIVE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == C_ARCHIVE_SHA
    archived = json.loads(raw)
    assert workflow.WORKFLOW_SELECTION == C_SELECTION
    assert workflow.WORKFLOW_ID == C_SELECTION['workflow_id']
    assert workflow.workflow_descriptor(dict(C_SELECTION)) == archived
    current_pretty = (json.dumps(workflow.workflow_descriptor(dict(C_SELECTION)), indent=2) + '\n').encode()
    assert current_pretty == raw and hashlib.sha256(current_pretty).hexdigest() == C_ARCHIVE_SHA
    assert len(workflow.AUTHOR_SUFFIX.encode()) == 1520
    assert len(workflow.IMPLEMENTER_SUFFIX.encode()) == 2200
    assert sha(workflow.AUTHOR_SUFFIX) == archived['author_suffix_sha256']
    assert sha(workflow.IMPLEMENTER_SUFFIX) == archived['implementation_suffix_sha256']
    selection = dict(workflow.ORACLE_WORKFLOW_SELECTION)
    assert workflow.ORACLE_WORKFLOW_ID == selection['workflow_id'] == 'codex-test-first-oracle-observed-v1'
    assert selection['sha256'] != C_SELECTION['sha256']
    oracle = workflow.workflow_descriptor(selection)
    changed = {key for key in archived.keys() | oracle.keys() if key != 'sha256' and archived.get(key) != oracle.get(key)}
    assert changed == {'workflow_id', 'author_suffix_sha256', 'author_suffix_bytes'}
    assert oracle['author_suffix_sha256'] == sha(workflow.ORACLE_AUTHOR_SUFFIX)
    assert oracle['author_suffix_bytes'] == len(workflow.ORACLE_AUTHOR_SUFFIX.encode())
    assert workflow.ORACLE_AUTHOR_TEXT in workflow.ORACLE_AUTHOR_SUFFIX
    assert oracle['implementation_suffix_sha256'] == sha(workflow.IMPLEMENTER_SUFFIX)
    assert canonical({key: value for key, value in oracle.items() if key != 'sha256'}) == selection['sha256']


@pytest.mark.parametrize('workflow_id,digest', [
    ('codex-test-first-observed-v1', 'oracle'), ('codex-test-first-oracle-observed-v1', 'c'),
])
def test_crossed_or_mutated_c_d_selector_is_not_a_third_variant(workflow_id, digest):
    selection = {'workflow_id': workflow_id, 'sha256': workflow.ORACLE_WORKFLOW_SELECTION['sha256'] if digest == 'oracle' else C_SELECTION['sha256']}
    with pytest.raises(ValueError): workflow.workflow_descriptor(selection)
    config = c_config(); config['agent_workflow'] = selection
    with pytest.raises(ValueError): workflow.validate_workflow_config(config)


def test_real_c_and_d_paths_keep_implementation_and_baseline_identical_and_bind_author_inputs(tmp_path):
    baseline = PUBLIC + workflow.FRAME + workflow.FRAME + workflow.GUIDANCE
    collected = []
    for name, selection, suffix in (
            ('c', C_SELECTION, workflow.AUTHOR_SUFFIX),
            ('d', workflow.ORACLE_WORKFLOW_SELECTION, workflow.ORACLE_AUTHOR_SUFFIX)):
        config = c_config(); config['agent_workflow'] = dict(selection); validate_config(config)
        directory = tmp_path / name
        workspace = _host_workspace(directory / 'host')
        wrapper = _wrapper(directory, selection, workspace=workspace)
        assert wrapper.workflow_id == selection['workflow_id']
        # Public descriptor/selection copies cannot inject an executable suffix.
        descriptor_copy = workflow.workflow_descriptor(dict(selection))
        descriptor_copy['author_suffix_sha256'] = '0' * 64
        descriptor_copy['author_suffix_bytes'] = 0
        descriptor_copy['host_witness_spec']['max_checker_bytes'] = 0
        selection_copy = wrapper.selection; selection_copy['sha256'] = '0' * 64
        native = RecordingNativeCodex()
        start, phase = _start(PUBLIC), _phase(PUBLIC)
        session = wrapper.build(native, _legacy).start_coding_task_session(start)
        inputs = [baseline + suffix, baseline + workflow.IMPLEMENTER_SUFFIX]
        assert [row.initial_input for row in native.starts] == inputs  # Both inputs precede any author stdout.
        transport = CheckerTransport(workspace, namespace='oracle-variant-' + name)
        result = session.run_agent_phase(phase, transport)
        assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
        assert result.agent_session_id == session.agent_session_id and result.attempt_id == phase.attempt_id
        assert len(transport.requests) == 2
        assert [row.arguments for row in transport.requests] == [(*workflow._NATIVE_PREFIX, '--', text) for text in inputs]
        assert native.sessions[0].calls[0][1].delegate is native.sessions[1].calls[0][1].delegate
        assert native.sessions[0].agent_session_id != native.sessions[1].agent_session_id
        summary = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
        assert summary.finalized is True and summary.model_usage == 0
        assert [len(child.finalizations) for child in native.sessions] == [1, 1]
        metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
        assert metadata['application_status'] == 'completed'
        assert receipt['workflow'] == workflow.workflow_descriptor(dict(selection))
        assert receipt['baseline_input_sha256'] == sha(baseline)
        assert receipt['stage_inputs_precommitted'] is True and receipt['author_output_forwarded'] is False
        assert [row['role'] for row in receipt['stages']] == ['test_author', 'implementation']
        diagnostics = json.loads((directory / 'diagnostics.json').read_bytes())
        for index, stage in enumerate(receipt['stages']):
            pairing, process = stage['input_pairing'], stage['native_process']
            actual_suffix = suffix if index == 0 else workflow.IMPLEMENTER_SUFFIX
            assert stage['typed_completed'] is True
            assert pairing['baseline_input_sha256'] == sha(baseline)
            assert pairing['suffix_sha256'] == sha(actual_suffix) and pairing['suffix_bytes'] == len(actual_suffix.encode())
            assert pairing['session_start_input_sha256'] == pairing['initial_phase_input_sha256'] == process['input_sha256'] == sha(inputs[index])
            assert process['input_bytes'] == len(inputs[index].encode())
            assert diagnostics['processes'][index]['codex_public_native_argument']['input_sha256'] == sha(inputs[index])
        assert all(all(raw not in text for raw in (PUBLIC, inputs[0], inputs[1])) for text in _strings(metadata))
        collected.append((inputs, receipt))
    c_inputs, c_receipt = collected[0]; d_inputs, d_receipt = collected[1]
    assert c_inputs[0] != d_inputs[0] and c_inputs[1] == d_inputs[1]
    assert c_receipt['original_input_sha256'] == d_receipt['original_input_sha256']
    assert c_receipt['baseline_input_sha256'] == d_receipt['baseline_input_sha256']
    assert c_receipt['stages'][1]['input_pairing']['suffix_sha256'] == d_receipt['stages'][1]['input_pairing']['suffix_sha256']


def _oracle_reporter_stage(fixture, kind, count):
    """Reuse synthetic same-engine closure metadata; regenerate all D inputs."""
    root, _campaign, _ = fixture
    directory, name = _test_first_reporter_stage(fixture, kind, count)
    protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
    protocol.update(agent_workflow=dict(workflow.ORACLE_WORKFLOW_SELECTION),
        agent_variant_id=workflow.PROFILE_ID + '+' + workflow.ORACLE_WORKFLOW_ID)
    dump(protocol_path, protocol)
    request_path = directory / 'request.json'; request = json.loads(request_path.read_bytes())
    request['agent_workflow'] = dict(workflow.ORACLE_WORKFLOW_SELECTION)
    descriptor = workflow.workflow_descriptor(dict(workflow.ORACLE_WORKFLOW_SELECTION))
    descriptor_path = directory / 'agent-workflow.json'
    dump(descriptor_path, {'configured': descriptor, 'application_status': 'configured_only_not_application_proof'})
    plan_path = directory / name / 'plan.json'; plan = json.loads(plan_path.read_bytes())
    plan['config']['notes'].update(agent_workflow=descriptor,
        agent_workflow_descriptor_sha256=hashlib.sha256(descriptor_path.read_bytes()).hexdigest())
    plan['sha256'] = canonical(plan['config']); dump(plan_path, plan)
    for row in json.loads((directory / 'cells.json').read_bytes()):
        cell = row['cell_id']; attempt = 'attempt-' + cell; work = directory / name
        (work / 'workflow-receipts' / (cell + '.json')).unlink()
        (work / 'diagnostics' / (cell + '.json')).unlink()
        workspace = _host_workspace(work / 'synthetic-oracle-host' / cell)
        clock = SyntheticClock()
        wrapper = _wrapper(work, workflow.ORACLE_WORKFLOW_SELECTION, workspace=workspace, attempt=attempt, clock=clock, cell=cell)
        path = work / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
        session = wrapper.build(RecordingNativeCodex(), _legacy).start_coding_task_session(
            _start(PUBLIC, run=row['run_id'], scenario=telemetry['provenance']['scenario_id']))
        transport = CheckerTransport(workspace, namespace='oracle-' + cell, clock=clock)
        session.run_agent_phase(_phase(PUBLIC, attempt=attempt), transport)
        session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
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


@pytest.mark.parametrize('variant', ['c', 'd'])
def test_same_engine_reporter_accepts_eight_synthetic_proofs_for_each_declared_variant(evidence, variant):
    root, campaign, _ = evidence
    stage = _test_first_reporter_stage if variant == 'c' else _oracle_reporter_stage
    stage(evidence, 'screen', 3); stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    workflow_id = workflow.WORKFLOW_ID if variant == 'c' else workflow.ORACLE_WORKFLOW_ID
    assert report['local_repeatability_agent_variants'] == [workflow.PROFILE_ID + '+' + workflow_id]
    assert all(row['agent_workflow']['observed']['workflow_verified'] is True for group in report['stages'] for row in group['cells'])


@pytest.mark.parametrize('damage', ['c_protocol_for_d', 'c_receipt_for_d', 'c_author_native_input', 'c_author_hash'])
def test_reporter_rejects_c_d_identity_and_author_input_crosses(evidence, damage):
    root, campaign, _ = evidence
    directory, name = _oracle_reporter_stage(evidence, 'screen', 3); cell = 'screen-001-r0'
    path = directory / name / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
    receipt_path = directory / name / 'workflow-receipts' / (cell + '.json'); receipt = json.loads(receipt_path.read_bytes())
    if damage == 'c_protocol_for_d':
        protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
        protocol.update(agent_workflow=dict(C_SELECTION), agent_variant_id=workflow.PROFILE_ID + '+' + workflow.WORKFLOW_ID)
        dump(protocol_path, protocol)
    elif damage == 'c_receipt_for_d': receipt['workflow'] = workflow.workflow_descriptor(dict(C_SELECTION))
    elif damage == 'c_author_hash': receipt['stages'][0]['input_pairing']['suffix_sha256'] = sha(workflow.AUTHOR_SUFFIX)
    else:
        diag_path = directory / name / 'diagnostics' / (cell + '.json'); diagnostic = json.loads(diag_path.read_bytes())
        diagnostic['processes'][0]['codex_public_native_argument']['input_sha256'] = sha(
            PUBLIC + workflow.FRAME + workflow.FRAME + workflow.GUIDANCE + workflow.AUTHOR_SUFFIX)
        dump(diag_path, diagnostic)
    dump(receipt_path, receipt)
    telemetry['agent_workflow'].update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    dump(path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['agent_workflow']['observed']['workflow_verified'] is False
    assert damaged['safe_completion_verified'] is False and report['stages'][0]['accepted'] is False
