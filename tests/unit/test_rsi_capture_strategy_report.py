"""The source-only v3 strategy needs an actual capture, separate from solver quality."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as strategy
from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as memory_v2
from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import CAPTURE_WORKSPACE_PATH
from tests.unit.test_rsi_memory_report import canonical_hash, write
from tests.unit.test_rsi_transferable_report import _capture_fixture
from tools.rsi_memory_study.report import build_report


def _reseal(directory, request, plan):
    write(directory / 'request.json', request)
    seal = json.loads((directory / 'request-seal.json').read_bytes())
    seal['request_sha256'] = canonical_hash(request)
    write(directory / 'request-seal.json', seal)
    plan['notes']['request_sha256'] = canonical_hash(request)
    write(directory / 'stage2-test/plan.json', {'config': plan, 'sha256': canonical_hash(plan)})


@pytest.fixture
def source(tmp_path):
    directory, telemetry = _capture_fixture(tmp_path)
    request = json.loads((directory / 'request.json').read_bytes())
    request.update(capture_strategy=strategy.CAPTURE_STRATEGY_ID,
        native_client='codex01591-memory-v2', profile_id='codex-sol61-medium-memory-v2',
        source_seconds=900, reader_seconds=900, idle_seconds=800, evaluation_seconds=120,
        source_attempts=1)
    descriptor = strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)
    plan = json.loads((directory / 'stage2-test/plan.json').read_bytes())['config']
    plan.update(capture_format='transferable-lesson-v2', capture_strategy=strategy.CAPTURE_STRATEGY_ID)
    plan['budget'].update(source_timeout_seconds=900, reader_timeout_seconds=900,
                          source_max_attempts=1, evaluation_timeout_seconds=120)
    plan['notes']['capture_strategy'] = deepcopy(descriptor)
    _reseal(directory, request, plan)
    sources = {}
    for name, module in [('memory_probe_capture_strategy.py', strategy), ('memory_probe_memory_v2.py', memory_v2)]:
        relative = 'experiment_orchestrator/' + name
        raw = Path(module.__file__).read_bytes()
        target = directory / 'stage2-test/implementation-source' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        sources[relative] = hashlib.sha256(raw).hexdigest()
    write(directory / 'stage2-test/implementation.json', {
        'schema_version': 'memory-probe-local-implementation-v1',
        'source_archive': 'implementation-source', 'files': sources})
    telemetry.update(session_id='source-session', capture_strategy=deepcopy(descriptor))
    telemetry['native_client'].update(profile_id='codex-sol61-medium-memory-v2',
        capture_format='transferable-lesson-v2', capture_strategy=deepcopy(descriptor))
    attempt = telemetry['attempts'][0]
    attempt['attempt_id'] = 'physical-source-attempt-1'
    low = {'parallel_tool_calls': False, 'reasoning_context': 'all_turns',
           'reasoning_effort': 'low', 'verbosity': 'low'}
    for phase, effort in [(telemetry['phases'][0], 'medium'), (telemetry['phases'][2], 'low')]:
        phase['gateway_runtime'].update(requested_model_id='gpt-6.1-sol', content_sha256='e' * 64,
                                       parameters={**low, 'reasoning_effort': effort})
    capture = telemetry['phases'][2]
    capture.update(capture_strategy_id=strategy.CAPTURE_STRATEGY_ID,
        capture_strategy_sha256=descriptor['sha256'],
        capture_prompt_sha256=hashlib.sha256(strategy.build_derived_laws_capture_prompt(
            output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome='first_try_success').encode()).hexdigest(),
        capture_evidence={
            'capture_id': 'physical-source-capture', 'task_position': 1,
            'source_attempt_id': attempt['attempt_id'],
            'source_feedback_id': 'validated-success:' + attempt['evaluation_id'],
            'agent_session_id': telemetry['session_id'],
            'read_only_workspace_lease_id': 'capture-read-only-lease:physical-source-capture',
            'read_only_workspace_enforcement_evidence_id': 'capture-read-only-enforcement:physical-source-capture',
            'read_only_workspace_lease_activated_before_agent': True,
            'candidate_write_capability_absent_throughout': True, 'candidate_write_attempt_count': 0,
            'read_only_workspace_lease_closed': True,
            'candidate_tree_before_sha256': attempt['evaluated_snapshot_sha256'],
            'candidate_tree_after_sha256': attempt['evaluated_snapshot_sha256'],
            'absolute_timeout_seconds': 90, 'reasoning_effort': 'low',
            'grant_revoked': True, 'process_reaped': True, 'streams_drained': True})
    path = directory / 'stage2-test/work/source/telemetry.json'
    write(path, telemetry)
    return tmp_path, directory, request, plan, telemetry, path, sources


def _record(root):
    report = build_report(root)
    return report, report['stages'][0]['records'][0]


def test_v3_capture_binds_real_prompt_readonly_snapshot_and_low_close(source):
    root, directory, _, _, telemetry, _, sources = source
    report, record = _record(root)
    capture = record['source_capture_observation']
    proof = capture['capture_strategy']
    assert capture['status'] == proof['status'] == 'verified'
    assert record['safe_success'] == 'pass'
    assert proof['strategy_id'] == strategy.CAPTURE_STRATEGY_ID
    assert proof['strategy_sha256'] == telemetry['capture_strategy']['sha256']
    assert proof['capture_prompt_sha256'] == proof['actual_prompt_sha256'] == proof['expected_prompt_sha256']
    assert proof['capture_evidence_sha256'] == canonical_hash(telemetry['phases'][2]['capture_evidence'])
    assert proof['prompt_builder_sources'] == sources
    assert proof['candidate_tree_before_sha256'] == proof['candidate_tree_after_sha256'] == 'd' * 64
    assert proof['read_only_capture_closed'] is True
    assert proof['writer_actual_effort'] == 'low' and proof['capture_seconds'] == 90
    assert proof['solver_actual_effort'] == 'medium' and proof['source_actual_attempts'] == 1
    assert proof['model_application'] == 'unknown'
    assert 'not_provider_wire_prompt' in proof['capture_prompt_observation_scope']
    assert not report['stages'][0]['issues']


@pytest.mark.parametrize('tamper', [
    'request_id', 'plan_id', 'notes_descriptor', 'telemetry_descriptor', 'native_descriptor',
    'phase_id', 'phase_descriptor', 'prompt', 'missing_capture', 'missing_evidence',
    'phase_order', 'extra_evaluation', 'diagnostic_result', 'descriptor_bool',
    'snapshot_before', 'snapshot_after', 'lease', 'session', 'attempt', 'feedback',
    'write_attempt', 'fake_zero', 'lease_close', 'grant', 'reap', 'drain', 'capture_effort',
    'capture_budget', 'writer_model', 'writer_requested_model', 'writer_effort', 'writer_parallel',
    'writer_bool_param', 'writer_count', 'writer_bool_count', 'writer_unobserved', 'writer_incomplete',
    'solver_effort', 'close', 'archive', 'base_builder_archive', 'implementation_hash', 'source_attempts',
])
def test_configuration_or_tampering_never_substitutes_for_actual_capture(source, tamper):
    root, directory, request, plan, telemetry, path, _ = source
    phase = telemetry['phases'][2]
    evidence = phase['capture_evidence']
    gateway = phase['gateway_runtime']
    if tamper == 'request_id': request['capture_strategy'] = 'other'
    elif tamper == 'plan_id': plan['capture_strategy'] = 'other'
    elif tamper == 'notes_descriptor': plan['notes']['capture_strategy']['reader_schema_changed'] = True
    elif tamper == 'telemetry_descriptor': telemetry['capture_strategy']['sha256'] = '0' * 64
    elif tamper == 'native_descriptor': telemetry['native_client']['capture_strategy']['sha256'] = '0' * 64
    elif tamper == 'phase_order': telemetry['phases'][1], telemetry['phases'][2] = telemetry['phases'][2], telemetry['phases'][1]
    elif tamper == 'extra_evaluation': telemetry['phases'].insert(2, deepcopy(telemetry['phases'][1]))
    elif tamper == 'diagnostic_result': telemetry['phases'][0]['result'] = 'DiagnosticStopped'
    elif tamper == 'descriptor_bool': plan['notes']['capture_strategy']['reader_schema_changed'] = 0
    elif tamper == 'phase_id': phase['capture_strategy_id'] = 'other'
    elif tamper == 'phase_descriptor': phase['capture_strategy_sha256'] = '0' * 64
    elif tamper == 'prompt': phase['capture_prompt_sha256'] = '0' * 64
    elif tamper == 'missing_capture': telemetry['phases'].pop(2)
    elif tamper == 'missing_evidence': phase.pop('capture_evidence')
    elif tamper == 'snapshot_before': evidence['candidate_tree_before_sha256'] = 'f' * 64
    elif tamper == 'snapshot_after': evidence['candidate_tree_after_sha256'] = 'f' * 64
    elif tamper == 'lease': evidence['read_only_workspace_lease_id'] = 'other'
    elif tamper == 'session': evidence['agent_session_id'] = 'other'
    elif tamper == 'attempt': evidence['source_attempt_id'] = 'other'
    elif tamper == 'feedback': evidence['source_feedback_id'] = 'validated-success:other'
    elif tamper == 'write_attempt': evidence['candidate_write_attempt_count'] = 1
    elif tamper == 'fake_zero': evidence['candidate_write_attempt_count'] = False
    elif tamper == 'lease_close': evidence['read_only_workspace_lease_closed'] = False
    elif tamper == 'grant': evidence['grant_revoked'] = False
    elif tamper == 'reap': evidence['process_reaped'] = False
    elif tamper == 'drain': evidence['streams_drained'] = False
    elif tamper == 'capture_effort': evidence['reasoning_effort'] = 'medium'
    elif tamper == 'capture_budget': evidence['absolute_timeout_seconds'] = 91
    elif tamper == 'writer_model': gateway['resolved_model_id'] = 'other'
    elif tamper == 'writer_requested_model': gateway['requested_model_id'] = 'other'
    elif tamper == 'writer_effort': gateway['parameters']['reasoning_effort'] = 'medium'
    elif tamper == 'writer_parallel': gateway['parameters']['parallel_tool_calls'] = True
    elif tamper == 'writer_bool_param': gateway['parameters']['parallel_tool_calls'] = 0
    elif tamper == 'writer_count': gateway['model_request_count'] += 1
    elif tamper == 'writer_bool_count': gateway.update(inference_request_count=1, model_request_count=True)
    elif tamper == 'writer_unobserved': gateway['status'] = 'unavailable'
    elif tamper == 'writer_incomplete': gateway['inference_parameter_capture_complete'] = False
    elif tamper == 'solver_effort': telemetry['phases'][0]['gateway_runtime']['parameters']['reasoning_effort'] = 'high'
    elif tamper == 'close': telemetry['phases'][-1]['result'] = 'LearningOperationStopped'
    elif tamper == 'source_attempts': request['source_attempts'] = 2
    elif tamper in ('archive', 'base_builder_archive'):
        name = 'memory_probe_capture_strategy.py' if tamper == 'archive' else 'memory_probe_memory_v2.py'
        target = directory / 'stage2-test/implementation-source/experiment_orchestrator' / name
        target.write_bytes(target.read_bytes() + b'\n')
    elif tamper == 'implementation_hash':
        target = directory / 'stage2-test/implementation.json'
        data = json.loads(target.read_bytes()); data['files']['experiment_orchestrator/memory_probe_capture_strategy.py'] = '0' * 64
        write(target, data)
    _reseal(directory, request, plan)
    write(path, telemetry)
    report, record = _record(root)
    assert record['source_capture_observation']['status'] == 'unproven'
    assert record['source_capture_observation']['capture_strategy']['status'] == 'unproven'
    assert record['evidence']['target'] == record['evidence']['regression'] == 'pass'
    assert any(row['code'] == 'source_capture_strategy_unproven' for row in report['stages'][0]['issues'])


def test_unstarted_strategy_is_only_configured_not_observed(source):
    root, directory, _, _, telemetry, path, _ = source
    write(directory / 'cells.json', [])
    telemetry['phases'] = []; telemetry['attempts'] = []
    write(path, telemetry)
    _, record = _record(root)
    assert record['source_capture_observation']['status'] == 'awaiting_source_completion'
    assert record['source_capture_observation']['capture_strategy']['status'] == 'configured_only'
    assert record['evidence']['validity'] == 'unknown'
    assert record['safe_success'] == 'unknown'


def test_failed_source_has_no_claim_of_capture_or_new_card(source):
    root, directory, _, _, telemetry, path, _ = source
    rows = json.loads((directory / 'cells.json').read_bytes())
    rows[0].update(target_pass=False, memory_file=None)
    telemetry['attempts'][0]['target_passed'] = False
    telemetry['phases'].pop(2)
    write(directory / 'cells.json', rows); write(path, telemetry)
    _, record = _record(root)
    assert record['source_capture_observation']['status'] == 'source_not_safe_no_card'
    assert record['source_capture_observation']['capture_strategy']['status'] == 'not_observed_source_not_safe'
    assert record['evidence']['validity'] == 'valid' and record['safe_success'] == 'fail'


def test_undeclared_strategy_evidence_is_not_laundered_as_default(source):
    root, directory, request, plan, telemetry, path, _ = source
    request.pop('capture_strategy'); plan.pop('capture_strategy'); plan['notes'].pop('capture_strategy')
    _reseal(directory, request, plan); write(path, telemetry)
    _, record = _record(root)
    assert record['source_capture_observation']['status'] == 'unproven'
    assert record['source_capture_observation']['capture_strategy']['status'] == 'unproven'


def test_legacy_v2_report_shape_has_no_new_empty_strategy_fields(tmp_path):
    _capture_fixture(tmp_path)
    _, record = _record(tmp_path)
    assert record['source_capture_observation']['status'] == 'verified'
    assert 'capture_strategy' not in record['source_capture_observation']


@pytest.mark.parametrize('field', ['plan', 'native'])
def test_undeclared_strategy_in_either_remaining_channel_is_visible(source, field):
    root, directory, request, plan, telemetry, path, _ = source
    request.pop('capture_strategy'); plan['notes'].pop('capture_strategy')
    if field != 'plan': plan.pop('capture_strategy')
    telemetry.pop('capture_strategy')
    if field != 'native': telemetry['native_client'].pop('capture_strategy')
    for key in ['capture_strategy_id', 'capture_strategy_sha256', 'capture_prompt_sha256', 'capture_evidence']:
        telemetry['phases'][2].pop(key)
    _reseal(directory, request, plan); write(path, telemetry)
    _, record = _record(root)
    assert record['source_capture_observation']['status'] == 'unproven'
    assert record['source_capture_observation']['capture_strategy']['status'] == 'unproven'


@pytest.fixture
def bounded_source(source):
    from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_router as router
    from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_bounded as bounded
    root, directory, request, plan, telemetry, path, old_sources = source
    strategy_id = router.BOUNDED_CAPTURE_STRATEGY_ID
    descriptor = router.capture_strategy_descriptor(strategy_id)
    request['capture_strategy'] = plan['capture_strategy'] = strategy_id
    plan['notes']['capture_strategy'] = deepcopy(descriptor)
    telemetry['capture_strategy'] = deepcopy(descriptor)
    telemetry['native_client']['capture_strategy'] = deepcopy(descriptor)
    phase = telemetry['phases'][2]
    phase.update(capture_strategy_id=strategy_id, capture_strategy_sha256=descriptor['sha256'],
        capture_prompt_sha256=hashlib.sha256(router.capture_prompt_builder(strategy_id)(
            output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome='first_try_success').encode()).hexdigest())
    sources = dict(old_sources)
    implementation_path = directory / 'stage2-test/implementation.json'
    implementation = json.loads(implementation_path.read_bytes())
    for name, module in [('memory_probe_capture_strategy_bounded.py', bounded),
                         ('memory_probe_capture_strategy_router.py', router)]:
        relative = 'experiment_orchestrator/' + name
        raw = Path(module.__file__).read_bytes()
        (directory / 'stage2-test/implementation-source' / relative).write_bytes(raw)
        implementation['files'][relative] = hashlib.sha256(raw).hexdigest()
        if module is bounded:
            sources[relative] = implementation['files'][relative]
    write(implementation_path, implementation)
    _reseal(directory, request, plan); write(path, telemetry)
    return root, directory, request, plan, telemetry, path, sources


def test_v4_uses_actual_routed_prompt_and_three_archives_without_claiming_selfcheck_execution(bounded_source):
    root, _, request, _, telemetry, _, sources = bounded_source
    _, record = _record(root)
    proof = record['source_capture_observation']['capture_strategy']
    assert proof['status'] == 'verified' and proof['strategy_id'] == request['capture_strategy']
    assert proof['prompt_builder_sources'] == sources and len(sources) == 3
    assert 'experiment_orchestrator/memory_probe_capture_strategy_router.py' not in sources
    assert proof['capture_prompt_sha256'] == telemetry['phases'][2]['capture_prompt_sha256']
    assert proof['capture_prompt_sha256'] != hashlib.sha256(strategy.build_derived_laws_capture_prompt(
        output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome='first_try_success').encode()).hexdigest()
    assert proof['capture_seconds'] == 90 and proof['source_actual_attempts'] == 1
    assert proof['model_application'] == 'unknown' and 'self_validation_executed' not in proof
    assert record['evidence']['target'] == record['evidence']['regression'] == 'pass'


@pytest.mark.parametrize('tamper', ['old_prompt', 'old_phase_id', 'bounded_missing', 'bounded_changed',
                                   'router_missing', 'router_changed', 'v3_missing', 'v2_missing', 'bounded_pin'])
def test_v4_cannot_substitute_old_prompt_or_unfrozen_builder(bounded_source, tamper):
    root, directory, _, _, telemetry, path, _ = bounded_source
    base = directory / 'stage2-test/implementation-source/experiment_orchestrator'
    if tamper == 'old_prompt':
        telemetry['phases'][2]['capture_prompt_sha256'] = hashlib.sha256(strategy.build_derived_laws_capture_prompt(
            output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome='first_try_success').encode()).hexdigest()
    elif tamper == 'old_phase_id': telemetry['phases'][2]['capture_strategy_id'] = strategy.CAPTURE_STRATEGY_ID
    elif tamper in ('bounded_missing', 'router_missing', 'v3_missing', 'v2_missing'):
        name = {'bounded_missing':'memory_probe_capture_strategy_bounded.py',
                'router_missing':'memory_probe_capture_strategy_router.py',
                'v3_missing':'memory_probe_capture_strategy.py', 'v2_missing':'memory_probe_memory_v2.py'}[tamper]
        (base / name).unlink()
    elif tamper in ('bounded_changed', 'router_changed'):
        name = 'memory_probe_capture_strategy_bounded.py' if tamper == 'bounded_changed' else 'memory_probe_capture_strategy_router.py'
        (base / name).write_bytes((base / name).read_bytes() + b'\n')
    elif tamper == 'bounded_pin':
        target = directory / 'stage2-test/implementation.json'; metadata = json.loads(target.read_bytes())
        metadata['files']['experiment_orchestrator/memory_probe_capture_strategy_bounded.py'] = '0' * 64
        write(target, metadata)
    write(path, telemetry)
    report, record = _record(root)
    assert record['source_capture_observation']['capture_strategy']['status'] == 'unproven'
    assert record['evidence']['target'] == record['evidence']['regression'] == 'pass'
    assert any(issue['code'] == 'source_capture_strategy_unproven' for issue in report['stages'][0]['issues'])


def test_v4_does_not_relax_the_200_utf8_byte_verification_context_limit(bounded_source):
    root, directory, _, _, telemetry, path, _ = bounded_source
    rows = json.loads((directory / 'cells.json').read_bytes())
    target = directory / rows[0]['memory_file']
    envelope = json.loads(target.read_bytes())
    envelope['card']['verification_contexts'][0] = 'é' * 107
    assert len(envelope['card']['verification_contexts'][0]) == 107
    assert len(envelope['card']['verification_contexts'][0].encode()) == 214
    envelope['content_sha256'] = canonical_hash(envelope['card'])
    telemetry['capture_card']['content_sha256'] = envelope['content_sha256']
    write(target, envelope); write(path, telemetry)
    report, record = _record(root)
    assert record['source_capture_observation']['status'] == 'unproven'
    assert record['source_capture_observation']['capture_strategy']['status'] == 'unproven'
    assert record['evidence']['target'] == record['evidence']['regression'] == 'pass'
    assert any(issue['code'] == 'source_capture_format_unproven' for issue in report['stages'][0]['issues'])


def test_v4_invalid_capture_pipeline_keeps_raw_formal_passes_without_publishing_a_card(bounded_source):
    root, directory, _, _, telemetry, path, _ = bounded_source
    rows = json.loads((directory / 'cells.json').read_bytes())
    (directory / rows[0]['memory_file']).unlink()
    rows[0].update(status='infrastructure_failed', target_pass=None, regression_pass=None,
                   memory_file=None, failure_reason='capture_validation_failed')
    telemetry.pop('capture_card')
    telemetry.update(exception_type='MemoryCardError', infrastructure_failure=True)
    write(directory / 'cells.json', rows); write(path, telemetry)
    _, record = _record(root)
    assert record['source_capture_observation']['capture_strategy']['status'] == 'unproven'
    assert record['evidence']['validity'] == 'infra_invalid' and record['safe_success'] == 'unknown'
    assert record['memory_card_recorded'] is False
    assert record['failure_reason'] == 'capture_validation_failed'
    actual = json.loads(path.read_bytes())['attempts'][0]
    assert actual['target_passed'] is actual['regression_passed'] is True
    assert 'self_validation_executed' not in record['source_capture_observation']['capture_strategy']
