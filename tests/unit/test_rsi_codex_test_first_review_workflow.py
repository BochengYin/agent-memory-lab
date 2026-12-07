"""E's third fresh session over real public Codex sessions and synthetic IO.

Imported fixtures contain only synthetic public inputs/files. Reporter close,
wire, evaluation and timing JSON remains synthetic validation data, not native
qualification, shared-ledger measurements, or checker semantic evidence.
"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_codex_test_first_workflow as workflow
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as phase_workflow
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentPhaseTerminationReason, AgentProcessResult, FinalizeCodingTaskSessionRequest
from agent_memory_lab.models.execution import AgentPhaseEvidence
from tests.unit.test_rsi_codex_independent_review_workflow import RecordingNativeCodex, _start, _phase, sha, canonical
from tests.unit.test_rsi_codex_test_first_observed_workflow import PUBLIC, CheckerTransport, SyntheticClock, _legacy, _host_workspace
from tests.unit.test_rsi_codex_test_first_oracle_workflow import _wrapper, _oracle_reporter_stage
from tests.unit.test_rsi_three_native_phase_projection import _phase as typed_phase
from tests.unit.test_memory_probe_runtime import fake_backend
from tests.unit.test_learning_evaluation_runner import FakeEvaluator, FakePositionSession
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.solver_calibration_report import build_report


REPO = Path(__file__).resolve().parents[2]
REVIEW_SHA = 'e0d5c9657576e1c6211168a1043d2d45a6158468f24dbc68ba98b6af8e20d41a'


class ReviewTransport(CheckerTransport):
    def __init__(self, workspace, *, damage=None, **kwargs):
        kwargs.setdefault('exit_codes', (0, 0, 0))
        super().__init__(workspace, **kwargs)
        self.damage = damage

    def execute_agent_process(self, request):
        result = super().execute_agent_process(request)
        index = len(self.requests)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        if index == 2 and self.damage == 'implementation_hash':
            for event in events:
                item = event.get('item', {})
                if item.get('command') == workflow.CHECKER_COMMAND:
                    item['aggregated_output'] = '0' * 64 + '  ' + workflow.CHECKER_PATH + '\n'
        if index == 3 and self.damage == 'third_thread':
            for event in events:
                if event.get('type') == 'thread.started':
                    event['thread_id'] = self.namespace + '-thread-2'
        return AgentProcessResult(result.exit_code, ''.join(json.dumps(row) + '\n' for row in events), result.stderr)


def _e_wrapper(directory, *, attempt='synthetic-formal-attempt', clock=None, cell=None):
    workspace = _host_workspace(directory / 'host')
    wrapper = _wrapper(directory, workflow.REVIEW_WORKFLOW_SELECTION, workspace=workspace,
        attempt=attempt, clock=clock, cell=cell)
    return wrapper, workspace


def test_e_addition_keeps_archived_c_d_and_two_native_b_descriptors_unchanged():
    archives = [
        ('artifacts/rsi-memory-v1/workflow-rsi-20261110-001/integration-007/agent-workflow-descriptor-002.json',
            'e34e3f744a4325b7cfeca109fc410f09e539753b1d01b905fd6954c4a82ec5e3', workflow.WORKFLOW_SELECTION),
        ('artifacts/rsi-memory-v1/workflow-rsi-20261110-001/integration-008/private-agent-workflow-descriptor-001.json',
            '463cbe79da3f4f2095ba978b787ba97930b48719a64d4553214d4ea368a7907a', workflow.ORACLE_WORKFLOW_SELECTION),
    ]
    for path, digest, selection in archives:
        descriptor = workflow.workflow_descriptor(dict(selection))
        serialized = (json.dumps(descriptor, indent=2) + '\n').encode()
        assert hashlib.sha256(serialized).hexdigest() == digest
        if (REPO / path).is_file():
            assert (REPO / path).read_bytes() == serialized
        assert descriptor['native_processes'] == descriptor['fresh_child_sessions'] == 2
        assert descriptor['stage_roles'] == ['test_author', 'implementation']
    b_archive = REPO / (
        'artifacts/rsi-memory-v1/workflow-rsi-codex-independent-review-qualification-20261110-001/'
        'agent-workflow-descriptor.json'
    )
    b_descriptor = phase_workflow.workflow_descriptor(dict(phase_workflow.WORKFLOW_SELECTION))
    assert b_descriptor['native_processes'] == 2
    b_serialized = (json.dumps(b_descriptor, indent=2) + '\n').encode()
    assert hashlib.sha256(b_serialized).hexdigest() == '774fd76a82d8c284ffe8350c24ccb84377c88228ed6dbccd1849a7d0446c3891'
    if b_archive.is_file():
        assert b_archive.read_bytes() == b_serialized
    descriptor = workflow.workflow_descriptor(dict(workflow.REVIEW_WORKFLOW_SELECTION))
    assert workflow.REVIEW_WORKFLOW_ID == descriptor['workflow_id'] == 'codex-test-first-oracle-review-observed-v1'
    assert descriptor['native_processes'] == descriptor['fresh_child_sessions'] == 3
    assert descriptor['stage_roles'] == ['test_author', 'implementation', 'independent_review']
    assert len(workflow.REVIEW_SUFFIX.encode()) == descriptor['review_suffix_bytes'] == 1522
    assert sha(workflow.REVIEW_SUFFIX) == descriptor['review_suffix_sha256'] == REVIEW_SHA
    assert descriptor['author_suffix_sha256'] == sha(workflow.ORACLE_AUTHOR_SUFFIX)
    assert descriptor['implementation_suffix_sha256'] == sha(workflow.IMPLEMENTER_SUFFIX)


def test_three_precommitted_real_sessions_preserve_d_first_inputs_and_finalize_after_review(tmp_path, monkeypatch):
    wrapper, workspace = _e_wrapper(tmp_path)
    native = RecordingNativeCodex(); start, phase = _start(PUBLIC), _phase(PUBLIC)
    session = wrapper.build(native, _legacy).start_coding_task_session(start)
    baseline = PUBLIC + workflow.FRAME + workflow.FRAME + workflow.GUIDANCE
    inputs = [baseline + workflow.ORACLE_AUTHOR_SUFFIX, baseline + workflow.IMPLEMENTER_SUFFIX, baseline + workflow.REVIEW_SUFFIX]
    assert [row.initial_input for row in native.starts] == inputs
    assert len({child.agent_session_id for child in native.sessions} | {session.agent_session_id}) == 4
    # This fake exhaustion flag is not a measurement of an actual 100-request ledger.
    transport = ReviewTransport(workspace, cap_after=3)
    calls = []; original_observe = wrapper.host_witness.observe
    def observe(stage, attempt):
        calls.append((stage, len(transport.requests)))
        return original_observe(stage, attempt)
    monkeypatch.setattr(wrapper.host_witness, 'observe', observe)
    result = session.run_agent_phase(phase, transport)
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert result.agent_session_id == session.agent_session_id and result.attempt_id == phase.attempt_id
    assert len(transport.requests) == 3 and transport.model_request_limit_exhausted is True
    assert calls == [('baseline', 0), ('after_author', 1), ('final', 3)]
    assert [row.arguments for row in transport.requests] == [(*workflow._NATIVE_PREFIX, '--', text) for text in inputs]
    assert len({id(child.calls[0][1].delegate) for child in native.sessions}) == 1
    summary = session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert summary.finalized is True and summary.model_usage == 0 and summary.agent_session_id == session.agent_session_id
    assert session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport) is summary
    assert [len(child.finalizations) for child in native.sessions] == [1, 1, 1]
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['completed'] is receipt['local_finalization_returned'] is True
    assert receipt['stage_inputs_precommitted'] is True and receipt['author_output_forwarded'] is False
    assert [row['role'] for row in receipt['stages']] == ['test_author', 'implementation', 'independent_review']
    assert [row['stage'] for row in receipt['host_endpoints']] == ['baseline', 'after_author', 'final']
    diagnostics = json.loads((tmp_path / 'diagnostics.json').read_bytes())
    threads = set()
    for index, stage in enumerate(receipt['stages']):
        pairing, process = stage['input_pairing'], stage['native_process']
        assert stage['typed_completed'] is True
        assert pairing['baseline_input_sha256'] == sha(baseline)
        assert pairing['session_start_input_sha256'] == pairing['initial_phase_input_sha256'] == process['input_sha256'] == sha(inputs[index])
        assert process['input_bytes'] == len(inputs[index].encode()) and process['process_ordinal'] == index + 1
        assert process['exit_code'] == 0 and process['checker_command']['exit_code'] == (1 if index == 0 else 0)
        assert process['checker_command']['reported_checker_sha256'] == receipt['host_endpoints'][1]['checker_sha256']
        assert diagnostics['processes'][index]['codex_public_native_argument']['input_sha256'] == sha(inputs[index])
        threads.add(process['native_thread_sha256'])
    assert len(threads) == 3
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(PUBLIC, attempt='no-fourth'), transport)
    assert len(transport.requests) == 3


@pytest.mark.parametrize('failure', ['native1', 'native2', 'native3', 'implementation_hash', 'capacity2', 'third_thread'])
def test_any_stage_failure_or_second_hash_mismatch_stops_without_aggregate_or_replacement(tmp_path, monkeypatch, failure):
    wrapper, workspace = _e_wrapper(tmp_path); native = RecordingNativeCodex()
    session = wrapper.build(native, _legacy).start_coding_task_session(_start(PUBLIC))
    exits = [0, 0, 0]
    if failure.startswith('native'): exits[int(failure[-1]) - 1] = 1
    transport = ReviewTransport(workspace, exit_codes=tuple(exits),
        damage=failure, cap_after=2 if failure == 'capacity2' else None)
    endpoints = []; original_observe = wrapper.host_witness.observe
    def observe(stage, attempt):
        endpoints.append(stage); return original_observe(stage, attempt)
    monkeypatch.setattr(wrapper.host_witness, 'observe', observe)
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(PUBLIC), transport)
    expected = int(failure[-1]) if failure.startswith('native') else 2 if failure in ('implementation_hash', 'capacity2') else 3
    assert len(transport.requests) == expected
    assert wrapper.metadata()['observed_receipt']['completed'] is False
    assert 'final' not in endpoints
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    assert [len(child.finalizations) for child in native.sessions] == [1, 1, 1]
    with pytest.raises(CodingAgentError): session.run_agent_phase(_phase(PUBLIC, attempt='no-rescue'), transport)
    assert len(transport.requests) == expected


def _review_reporter_stage(fixture, kind, count):
    """Regenerate E public IO over shared synthetic metadata, never real proof."""
    root, _campaign, _ = fixture; directory, name = _oracle_reporter_stage(fixture, kind, count)
    protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
    protocol.update(agent_workflow=dict(workflow.REVIEW_WORKFLOW_SELECTION),
        agent_variant_id=workflow.PROFILE_ID + '+' + workflow.REVIEW_WORKFLOW_ID)
    dump(protocol_path, protocol)
    request_path = directory / 'request.json'; request = json.loads(request_path.read_bytes())
    request['agent_workflow'] = dict(workflow.REVIEW_WORKFLOW_SELECTION)
    descriptor = workflow.workflow_descriptor(dict(workflow.REVIEW_WORKFLOW_SELECTION))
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
        clock = SyntheticClock(); workspace = _host_workspace(work / 'synthetic-review-host' / cell)
        wrapper = _wrapper(work, workflow.REVIEW_WORKFLOW_SELECTION, workspace=workspace, attempt=attempt, clock=clock, cell=cell)
        path = work / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
        session = wrapper.build(RecordingNativeCodex(), _legacy).start_coding_task_session(
            _start(PUBLIC, run=row['run_id'], scenario=telemetry['provenance']['scenario_id']))
        transport = ReviewTransport(workspace, namespace='review-' + cell, clock=clock)
        session.run_agent_phase(_phase(PUBLIC, attempt=attempt), transport)
        session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
        metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
        telemetry.update(session_id=session.agent_session_id, agent_workflow=metadata)
        telemetry['attempts'][0].update(agent_session_id=session.agent_session_id, attempt_id=attempt)
        shared = telemetry['phases'][0]['workflow_shared_phase']
        shared.update(outer_session_id=session.agent_session_id, agent_ended_monotonic=1060.0,
            transcripts=[{'sequence_number': index + 1, 'exit_code': 0, 'lifecycle_proven': True,
                'input_sha256': stage['native_process']['input_sha256'], 'input_bytes': stage['native_process']['input_bytes'],
                'started_monotonic': 1001.0 + 15 * index, 'ended_monotonic': 1010.0 + 15 * index}
                for index, stage in enumerate(receipt['stages'])])
        dump(path, telemetry)
    dump(request_path, request)
    source_path = root / (directory.name + '.json'); dump(source_path, request)
    dump(directory / 'request-seal.json', {'request_sha256': canonical(request),
        'source_config_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest()})
    return directory, name


def test_reporter_accepts_eight_synthetic_three_role_proofs_as_e_variant(evidence):
    root, campaign, _ = evidence
    _review_reporter_stage(evidence, 'screen', 3); _review_reporter_stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_agent_variants'] == [workflow.PROFILE_ID + '+' + workflow.REVIEW_WORKFLOW_ID]
    assert all(row['agent_workflow']['observed']['workflow_verified'] is True for group in report['stages'] for row in group['cells'])


@pytest.mark.parametrize('failure', ['third_role', 'third_native_input', 'final_before_review', 'e_with_two', 'd_with_three'])
def test_reporter_requires_e_third_role_input_final_endpoint_and_exact_process_count(evidence, failure):
    root, campaign, _ = evidence; directory, name = _review_reporter_stage(evidence, 'screen', 3)
    cell = 'screen-001-r0'; work = directory / name
    path = work / 'work' / cell / 'telemetry.json'; telemetry = json.loads(path.read_bytes())
    receipt_path = work / 'workflow-receipts' / (cell + '.json'); receipt = json.loads(receipt_path.read_bytes())
    if failure == 'third_role': receipt['stages'][2]['role'] = 'implementation'
    elif failure == 'third_native_input':
        diag_path = work / 'diagnostics' / (cell + '.json'); diagnostic = json.loads(diag_path.read_bytes())
        diagnostic['processes'][2]['codex_public_native_argument']['input_sha256'] = '0' * 64; dump(diag_path, diagnostic)
    elif failure == 'final_before_review': receipt['host_endpoints'][2].update(started_monotonic=1026.0, ended_monotonic=1026.0)
    elif failure == 'e_with_two':
        receipt['stages'].pop(); telemetry['phases'][0]['workflow_shared_phase']['transcripts'].pop()
        diag_path = work / 'diagnostics' / (cell + '.json'); diagnostic = json.loads(diag_path.read_bytes())
        diagnostic['processes'].pop(); dump(diag_path, diagnostic)
    else:
        protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
        protocol.update(agent_workflow=dict(workflow.ORACLE_WORKFLOW_SELECTION), agent_variant_id=workflow.PROFILE_ID + '+' + workflow.ORACLE_WORKFLOW_ID)
        dump(protocol_path, protocol)
    dump(receipt_path, receipt)
    telemetry['agent_workflow'].update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    dump(path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['agent_workflow']['observed']['workflow_verified'] is False
    assert damaged['safe_completion_verified'] is False and report['stages'][0]['accepted'] is False


@pytest.mark.parametrize('failure', ['typed_two', 'invalid_three'])
def test_runtime_e_candidate_completed_with_wrong_typed_close_never_evaluates(monkeypatch, tmp_path, failure):
    """Exercise the real runtime row route and pre-evaluation guard, not only projection."""
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.plan = replace(backend.plan, source_effort='medium', reader_effort='medium',
        source_timeout_seconds=900, reader_timeout_seconds=900, evaluation_timeout_seconds=120)
    backend.evaluation_cap_seconds = 120
    wrapper, _workspace = _e_wrapper(tmp_path / 'runtime-wrapper')
    assert wrapper.workflow_id == 'codex-test-first-oracle-review-observed-v1'  # Trusted finite E branch, not receipt data.
    backend.agent_wrapper = wrapper; backend.success_capture = False
    backend.diagnostic_idle_seconds = 800
    backend.runtime = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id=backend.plan.agent_id, image=backend.agent_runtime.image),))
    admission_calls = []
    monkeypatch.setattr(workflow, 'require_workflow_execution', lambda *args, **kwargs: admission_calls.append(args[0].workflow_id))
    monkeypatch.setattr(wrapper, 'build', lambda agent, legacy_composer: agent)
    # Admission/build are peripheral boundary fixtures. The actual typed E projection
    # and actual runtime CandidateCompleted -> zero-evaluation guard are not mocked.
    monkeypatch.setattr(FakePositionSession, 'create_test_first_host_witness', lambda self, spec: wrapper.host_witness, raising=False)
    monkeypatch.setattr(wrapper, 'bind_host_witness', lambda witness: None)
    original_run = FakePositionSession.run_diagnostic_attempt
    def run_with_phase(self, request):
        phase = typed_phase(2 if failure == 'typed_two' else 3)
        if failure == 'invalid_three':
            phase = replace(phase, process_transcript=(*phase.process_transcript[:2], replace(phase.process_transcript[2], exit_code=1)))
        close = replace(phase.authoritative_gateway_close, coding_task_id='numeric-unrelated',
            attempt_id=request.attempt_id, grant_id=request.attempt_id + ':grant')
        self._last_phase_evidence = replace(phase, attempt_id=request.attempt_id,
            grant_id=request.attempt_id + ':grant', authoritative_gateway_close=close)
        assert type(self._last_phase_evidence) is AgentPhaseEvidence
        return original_run(self, request)
    monkeypatch.setattr(FakePositionSession, 'run_diagnostic_attempt', run_with_phase)
    projection_calls = []; real_projection = phase_workflow.workflow_phase_projection_three
    def observe_projection(phase, **kwargs):
        projection_calls.append(len(phase.process_transcript)); return real_projection(phase, **kwargs)
    monkeypatch.setattr(phase_workflow, 'workflow_phase_projection_three', observe_projection)
    def wrong_two_process_route(*args, **kwargs):
        raise AssertionError('E must use the finite hard-three projection entrypoint')
    monkeypatch.setattr(phase_workflow, 'workflow_phase_projection', wrong_two_process_route)
    evaluations = []
    monkeypatch.setattr(FakeEvaluator, 'evaluate', lambda self, candidate: evaluations.append(candidate))
    result = backend.execute(task=ProbeTask('public-synthetic', 'numeric-unrelated'), run_id='runtime-e-negative',
        source=False, memory=None, memory_text=None, work_root=tmp_path / 'runtime-work')
    assert admission_calls == ['codex-test-first-oracle-review-observed-v1']
    assert projection_calls == [2 if failure == 'typed_two' else 3]
    diagnostic = [row for row in result.diagnostics['phases'] if row['stage'] == 'diagnostic']
    assert len(diagnostic) == 1 and diagnostic[0]['result'] == 'CandidateCompleted'
    assert diagnostic[0]['workflow_shared_phase']['status'] == 'unavailable_or_invalid'
    assert result.status == 'infrastructure_failed' and result.failure_reason == 'workflow_shared_phase_unproven'
    assert evaluations == [] and not any(row['stage'] == 'evaluation' for row in result.diagnostics['phases'])
