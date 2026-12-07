"""Public Claude pairing and synthetic report proofs; no CLI/provider execution.

These tests establish input transformation, argument observation and finite scope,
not that a model performed contract contrasts or that synthetic wire data is real.
"""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentProcessResult, FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest
from tests.unit.test_rsi_codex_self_review_policy import RecordingSession, _phase, _start, _string_values
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.diagnostics import DiagnosticTransport
from tools.rsi_memory_study.profiles import build_rsi_profile
from tools.rsi_memory_study.run_stage import cell_agent_wrapper, validate_config
from tools.rsi_memory_study.solver_calibration_report import build_report


PROFILE = 'claude-sonnet5-low'
IMAGE = 'sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41'
PARAMETERS = {'effort': 'low', 'max_tokens': 32000, 'thinking_type': 'adaptive'}
BASELINE = 'PUBLIC synthetic request. Preserve `ticks`, $(text), café and 中文.\n'
GUIDANCE = ('The diagnostic solver image provides Python 3.9 with public test dependencies. '
    'For this historical repository, use python3.9 -m pytest for visible tests. '
    'Do not change production code to work around the default Python 3.11 interpreter.')
NONE_MARKER = '\n\nPrior source experience follows. Verify its scope against this task before using it; preserve existing behavior.\n'


def _selection():
    return dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)


def _config():
    return {'schema': 'rsi-memory-v1.stage-config/v1', 'stage': 'stage2-claude-low-screen-001',
        'output': 'artifacts/rsi-memory-v1/synthetic-claude-low/screen-001', 'purpose': 'synthetic only',
        'profile_id': PROFILE, 'agent_policy': _selection(), 'source_seconds': 900,
        'reader_seconds': 900, 'source_attempts': 2, 'idle_seconds': 800, 'evaluation_seconds': 120,
        'cells': [{'cell_id': 'claude-low-r1', 'scenario_id': 'swe-context-sympy-10', 'task_id': 'rel-19484',
            'family': 'synthetic', 'role': 'calibration', 'arm': 'none', 'repetition': 1}]}


def _low_profile(tmp_path, profile=PROFILE):
    return build_rsi_profile(_base(tmp_path, profile), profile).gateway_profile


def _plan():
    return ProbePlan('synthetic-claude-low',
        (ProbeEpisode('episode', ProbeTask('synthetic-source', 'source'), ProbeTask('swe-context-sympy-10', 'rel-19484')),),
        agent_id='claude-code', arms=('none',), reader_effort='high', source_timeout_seconds=900,
        reader_timeout_seconds=900, evaluation_timeout_seconds=120, source_max_attempts=2)


def _execution(tmp_path):
    return dict(task=ProbeTask('swe-context-sympy-10', 'rel-19484'), source=False, memory=None,
        memory_text=None, success_capture=False, allow_source_memory=False, native_client_id=None,
        plan=_plan(), diagnostic_idle_seconds=800, runtime_profile=_low_profile(tmp_path),
        delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, 'synthetic-claude-low', None), prompt_suffix=''))


class RecordingClaude(ClaudeCodeAgent):
    def __init__(self):
        super().__init__(executable='/usr/local/bin/claude', model='claude-sonnet-4-5', externally_sandboxed=True)
        self.starts, self.sessions = [], []

    def start_coding_task_session(self, request):
        self.starts.append(request)
        session = RecordingSession(super().start_coding_task_session(request))
        self.sessions.append(session)
        return session


class ClaudeTransport(AgentProcessTransport):
    def __init__(self, failure=None):
        self.requests, self.failure = [], failure

    def execute_agent_process(self, request):
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        session_id = request.arguments[request.arguments.index('--session-id') + 1]
        events = [{'type': 'system', 'subtype': 'init', 'session_id': session_id},
            {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'synthetic-tool', 'name': 'Bash', 'input': {}}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': session_id, 'num_turns': 1}]
        return AgentProcessResult(0, ''.join(json.dumps(event) + '\n' for event in events), '')


def _two_none(agent, guidance=''):
    return runtime._PromptAgent(runtime._PromptAgent(agent, guidance), '')


def test_same_policy_identity_and_only_claude_low_fixed_scope_are_admitted(tmp_path):
    assert policy.CONTRACT_CONTRASTS_POLICY_SHA256 == 'fbf51944d2bb4417d73c423f122ca8713c981a235d5e6c1d3ac61647840a698d'
    assert len(policy.CONTRACT_CONTRASTS_POLICY_TEXT.encode()) == 1068
    assert len(policy.policy_suffix(_selection()).encode()) == 1163
    validate_config(_config())
    wrapper = cell_agent_wrapper(_config(), _config()['cells'][0], tmp_path / 'stage')
    assert policy.require_agent_policy_execution(wrapper, **_execution(tmp_path)) is None
    assert not wrapper.receipt_path.exists()


@pytest.mark.parametrize('damage', ['medium', 'high', 'max', 'other_policy', 'native', 'lock', 'budget',
    'idle', 'source', 'memory', 'task', 'trace', 'environment'])
def test_claude_config_rejects_other_conditions(damage):
    config = _config()
    if damage in ('medium', 'high', 'max'): config['profile_id'] = 'claude-sonnet5-' + damage
    elif damage == 'other_policy': config['agent_policy'] = dict(policy.POLICY_SELECTION)
    elif damage == 'native': config['native_client'] = None
    elif damage == 'lock': config['native_client_solver_lock'] = {}
    elif damage == 'budget': config['reader_seconds'] = 901
    elif damage == 'idle': config['idle_seconds'] = 799
    elif damage == 'source': config['cells'][0]['role'] = 'source'
    elif damage == 'memory': config['cells'][0]['memory'] = None
    elif damage == 'task': config['cells'][0]['task_id'] = 'other'
    elif damage == 'trace': config['source_trace'] = True
    elif damage == 'environment': config['task_environment'] = {}
    with pytest.raises(ValueError): policy.validate_agent_policy_config(config)


@pytest.mark.parametrize('damage', ['missing_profile', 'metadata_only', 'actual_medium', 'neutral_low', 'native',
    'budget', 'idle', 'source', 'capture', 'memory', 'delivery'])
def test_execution_requires_actual_typed_low_profile_before_receipt_or_process(tmp_path, damage):
    args = _execution(tmp_path)
    if damage == 'missing_profile': args['runtime_profile'] = None
    elif damage == 'metadata_only': args['runtime_profile'] = SimpleNamespace(**PARAMETERS)
    elif damage == 'actual_medium': args['runtime_profile'] = _low_profile(tmp_path, 'claude-sonnet5-medium')
    elif damage == 'neutral_low': args['plan'] = replace(args['plan'], reader_effort='low')
    elif damage == 'native': args['native_client_id'] = 'codex01591-none-v1'
    elif damage == 'budget': args['plan'] = replace(args['plan'], reader_timeout_seconds=901)
    elif damage == 'idle': args['diagnostic_idle_seconds'] = 799
    elif damage == 'source': args['source'] = True
    elif damage == 'capture': args['success_capture'] = True
    elif damage == 'memory': args['memory_text'] = 'forbidden synthetic memory'
    elif damage == 'delivery': args['delivery'] = None
    wrapper = cell_agent_wrapper(_config(), _config()['cells'][0], tmp_path / 'stage')
    with pytest.raises(ValueError): policy.require_agent_policy_execution(wrapper, **args)
    assert not wrapper.receipt_path.exists()


def test_backend_forwards_actual_profile_to_policy_guard_before_workspace(tmp_path, monkeypatch):
    args = _execution(tmp_path); seen = {}
    class GuardObserved(Exception):
        pass
    def guard(wrapper, **actual):
        seen.update(actual)
        raise GuardObserved
    monkeypatch.setattr(policy, 'require_agent_policy_execution', guard)
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.profile, backend.plan = args['runtime_profile'], args['plan']
    backend.agent_wrapper = cell_agent_wrapper(_config(), _config()['cells'][0], tmp_path / 'stage')
    backend.native_client_id, backend.success_capture, backend.diagnostic_idle_seconds = None, False, 800
    work = tmp_path / 'must-not-be-created' / 'work'
    with pytest.raises(GuardObserved):
        backend.execute(task=args['task'], run_id='synthetic-run', source=False, memory=None, memory_text=None,
            work_root=work, delivery=args['delivery'], allow_source_memory=False)
    assert seen['runtime_profile'] is backend.profile
    assert not work.parent.exists()


@pytest.mark.parametrize('guidance', ['', GUIDANCE])
def test_real_claude_public_pair_native_digest_receipt_and_single_process(tmp_path, guidance):
    plain_agent = RecordingClaude(); plain = _two_none(plain_agent, guidance).start_coding_task_session(_start(BASELINE))
    before = ClaudeTransport(); plain.run_agent_phase(_phase(BASELINE), before)
    agent = RecordingClaude(); directory = tmp_path / 'selected'
    config = _config(); wrapper = cell_agent_wrapper(config, config['cells'][0], directory)
    variant = _two_none(wrapper(agent), guidance); start = _start(BASELINE); phase = _phase(BASELINE)
    session = variant.start_coding_task_session(start); transport = ClaudeTransport()
    result = session.run_agent_phase(phase, transport)
    final_request = FinalizeCodingTaskSessionRequest(start.coding_task_id)
    summary = session.finalize(final_request, transport)
    original, actual = before.requests[0], transport.requests[0]
    composed = original.arguments[-1] + policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    assert original.arguments[-1] == BASELINE + NONE_MARKER + NONE_MARKER + guidance
    assert actual.arguments[:-3] == original.arguments[:-3]
    assert actual.arguments[-2:] == ('--', composed)
    assert '--resume' not in actual.arguments
    assert actual.environment == original.environment and actual.working_directory == original.working_directory
    assert agent.starts[0].initial_input == agent.sessions[0].calls[0][0].input_text == composed
    assert composed.startswith(original.arguments[-1]) and composed.count(policy.CONTRACT_CONTRASTS_POLICY_SUFFIX) == 1
    assert result is agent.sessions[0].results[0] and summary is agent.sessions[0].summaries[0]
    assert summary.model_usage == 0 and summary.finalized is True
    assert start.initial_input == phase.input_text == BASELINE
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['baseline_input_sha256'] == hashlib.sha256(original.arguments[-1].encode()).hexdigest()
    assert receipt['session_start_input_sha256'] == receipt['initial_phase_input_sha256'] == hashlib.sha256(composed.encode()).hexdigest()
    assert receipt['agent_session_id'] == result.agent_session_id == summary.agent_session_id
    assert receipt['attempt_id'] == phase.attempt_id and receipt['run_id'] == start.benchmark_run_id
    assert receipt['phase_call_count'] == receipt['policy_append_count'] == len(transport.requests) == 1
    assert receipt['paired_input_hashes_match'] is receipt['original_prefix_preserved'] is receipt['local_finalization_returned'] is True
    diagnostic = json.loads((directory / 'diagnostics' / 'claude-low-r1.json').read_bytes())
    record = diagnostic['processes'][0]
    assert diagnostic['recording_failed'] is False and record['status'] == 'returned' and record['exit_code'] == 0
    assert record['event_counts'] == {}  # Claude stream is not Codex JSONL.
    assert record['claude_public_native_argument'] == {
        'schema': 'rsi-memory-v1.claude-public-native-argument/v1',
        'scope': 'public_native_argument_not_provider_wire_prompt',
        'input_sha256': receipt['session_start_input_sha256'], 'input_bytes': receipt['session_start_input_bytes']}
    assert all(BASELINE.strip() not in text and composed not in text and policy.CONTRACT_CONTRASTS_POLICY_TEXT not in text
        for text in _string_values({'receipt': receipt, 'diagnostic': diagnostic}))
    with pytest.raises(ValueError): session.run_agent_phase(_phase(BASELINE, attempt='no-rescue'), transport)
    assert len(transport.requests) == 1


def test_diagnostic_forwards_same_typed_request_and_rejects_untrusted_digest_shapes(tmp_path):
    requests = ClaudeTransport(); session = RecordingClaude().start_coding_task_session(_start(BASELINE))
    records = []; diagnostic = DiagnosticTransport(requests, tmp_path / 'diag.json', records)
    session.run_agent_phase(_phase(BASELINE), diagnostic)
    original = requests.requests[0]
    assert records[0]['claude_public_native_argument']['input_sha256'] == hashlib.sha256(original.arguments[-1].encode()).hexdigest()
    forwarded = ClaudeTransport(); forwarded_records = []
    observed = DiagnosticTransport(forwarded, tmp_path / 'forwarded.json', forwarded_records)
    observed.execute_agent_process(original)
    assert forwarded.requests[0] is original
    assert forwarded_records[0]['claude_public_native_argument'] == records[0]['claude_public_native_argument']
    for altered in (replace(original, arguments=('/tmp/claude', *original.arguments[1:])),
            replace(original, arguments=(*original.arguments[:-2], 'not-delimiter', original.arguments[-1])),
            replace(original, environment=())):
        # Only the observer is exercised; an untrusted request is not executed.
        from tools.rsi_memory_study.diagnostics import _claude_public_native_argument
        assert _claude_public_native_argument(altered) is None
    assert original.arguments[-1] == BASELINE and requests.requests == [original]


def test_delegate_failure_preserves_error_consumes_slot_and_records_no_raw_input(tmp_path):
    error = ExecutionEnvironmentError('synthetic failure')
    wrapper = cell_agent_wrapper(_config(), _config()['cells'][0], tmp_path)
    session = wrapper(RecordingClaude()).start_coding_task_session(_start(BASELINE))
    transport = ClaudeTransport(error)
    with pytest.raises(ExecutionEnvironmentError) as raised: session.run_agent_phase(_phase(BASELINE), transport)
    assert raised.value is error
    transport.failure = None
    with pytest.raises(ValueError): session.run_agent_phase(_phase(BASELINE, attempt='no-rescue'), transport)
    assert len(transport.requests) == 1
    assert wrapper.metadata()['observed_receipt']['delegate_failed'] is True


def _claude_reporter_stage(evidence, kind, count):
    root, campaign, stage = evidence
    protocol_path = root / 'protocol.json'; protocol = json.loads(protocol_path.read_bytes())
    protocol.update(profile_id=PROFILE, agent='claude-code', model='claude-sonnet-5', effort='low',
        neutral_plan_diagnostic_effort='high', agent_policy=_selection(), agent_variant_id=PROFILE + '+' + _selection()['policy_id'],
        expected_provider_parameters=PARAMETERS, image={'image_content_id': IMAGE,
            'image_reference': 'agent-memory-lab-memory-probe-solver@' + IMAGE,
            'pinned_cli_version': '2.1.185 (Claude Code)', 'new_native_client_or_catalog': False})
    protocol['benchmark']['scenario_id'] = 'swe-context-sympy-10'
    protocol['fixed_budget'].update(diagnostic_seconds=900, no_progress_seconds=800, max_concurrent_provider_requests=4)
    dump(protocol_path, protocol); directory, name = stage(kind, count)
    request = _config(); request.update(stage=name, output=str(directory))
    original_request = json.loads((directory / 'request.json').read_bytes()); request['cells'] = original_request['cells']
    rows = json.loads((directory / 'cells.json').read_bytes())
    descriptor = policy.policy_descriptor(_selection())
    dump(directory / 'agent-policy.json', {'configured': descriptor, 'application_status': 'configured_only_not_application_proof'})
    plan = json.loads((directory / name / 'plan.json').read_bytes())
    plan['config']['task_commitments'] = {'swe-context-sympy-10/rel-19484': {'projection_sha256': 'projection', 'catalog_sha256': 'catalog'}}
    plan['config']['notes'] = {'agent_policy': descriptor,
        'agent_policy_descriptor_sha256': hashlib.sha256((directory / 'agent-policy.json').read_bytes()).hexdigest()}
    canonical = lambda obj: hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
    plan['sha256'] = canonical(plan['config']); dump(directory / name / 'plan.json', plan)
    budget = json.loads((directory / 'budget-evidence.json').read_bytes())
    budget.update(reader_seconds=900, diagnostic_no_progress_seconds=800)
    budget['attempt_policy']['model']['max_concurrent_provider_requests'] = 4
    dump(directory / 'budget-evidence.json', budget)
    for assignment, row in zip(request['cells'], rows, strict=True):
        assignment.update(scenario_id='swe-context-sympy-10', role='calibration')
        row.update(scenario_id='swe-context-sympy-10', role='calibration')
        cell = assignment['cell_id']; path = directory / name / 'work' / cell / 'telemetry.json'
        telemetry = json.loads(path.read_bytes())
        wrapper = cell_agent_wrapper({**request, 'cells': [assignment]}, assignment, directory / name)
        start = StartCodingTaskSessionRequest(row['run_id'], 'memory-probe-v1-swe-context-sympy-10-rel-19484', 'rel-19484', 1, BASELINE)
        session = _two_none(wrapper(RecordingClaude())).start_coding_task_session(start)
        session.run_agent_phase(_phase(BASELINE, attempt='attempt-' + cell), ClaudeTransport())
        session.finalize(FinalizeCodingTaskSessionRequest('rel-19484'), ClaudeTransport())
        telemetry['session_id'] = session.agent_session_id
        telemetry['agent_policy'] = wrapper.metadata()
        telemetry['attempts'][0].update(agent_session_id=session.agent_session_id, attempt_id='attempt-' + cell)
        telemetry['provenance']['agent_image'] = IMAGE
        telemetry['phases'][0]['gateway_runtime'].update(requested_model_id='claude-sonnet-5', resolved_model_id='claude-sonnet-5', parameters=PARAMETERS)
        dump(path, telemetry)
    dump(directory / 'cells.json', rows); dump(directory / 'request.json', request)
    source_path = root / (directory.name + '.json'); dump(source_path, request)
    dump(directory / 'request-seal.json', {'request_sha256': canonical(request), 'source_config_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest()})
    return directory, name


def test_reporter_accepts_eight_publicly_paired_claude_receipts_and_argument_digests(evidence):
    root, campaign, _ = evidence
    _claude_reporter_stage(evidence, 'screen', 3); _claude_reporter_stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_profiles'] == [PROFILE]
    assert all(cell['agent_policy']['observed']['paired_application_verified'] is True
        for stage in report['stages'] for cell in stage['cells'])


@pytest.mark.parametrize('damage', ['missing_digest', 'wrong_digest', 'old_suffix', 'actual_medium', 'extra_parameter',
    'image77', 'two_processes', 'nonzero_exit', 'native_override', 'concurrency', 'wrong_session'])
def test_reporter_rejects_missing_or_cross_condition_claude_evidence(evidence, damage):
    root, campaign, _ = evidence
    directory, name = _claude_reporter_stage(evidence, 'screen', 3)
    cell = 'screen-001-r0'; path = directory / name / 'work' / cell / 'telemetry.json'
    telemetry = json.loads(path.read_bytes())
    diag_path = directory / name / 'diagnostics' / (cell + '.json'); diagnostic = json.loads(diag_path.read_bytes())
    receipt_path = directory / name / 'agent-policy-receipts' / (cell + '.json'); receipt = json.loads(receipt_path.read_bytes())
    if damage == 'missing_digest': del diagnostic['processes'][0]['claude_public_native_argument']
    elif damage == 'wrong_digest': diagnostic['processes'][0]['claude_public_native_argument']['input_sha256'] = '0' * 64
    elif damage == 'old_suffix':
        receipt['session_start_input_bytes'] = receipt['baseline_input_bytes'] + len(policy.POLICY_SUFFIX.encode())
        diagnostic['processes'][0]['claude_public_native_argument']['input_bytes'] = receipt['session_start_input_bytes']
    elif damage == 'actual_medium': telemetry['phases'][0]['gateway_runtime']['parameters']['effort'] = 'medium'
    elif damage == 'extra_parameter': telemetry['phases'][0]['gateway_runtime']['parameters']['reasoning_effort'] = 'low'
    elif damage == 'image77': telemetry['provenance']['agent_image'] = 'sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858'
    elif damage == 'two_processes': diagnostic['processes'].append(deepcopy(diagnostic['processes'][0]))
    elif damage == 'nonzero_exit': diagnostic['processes'][0]['exit_code'] = 1
    elif damage == 'native_override': telemetry['native_client'] = {'client_id': 'codex01591-none-v1'}
    elif damage == 'concurrency':
        budget = json.loads((directory / 'budget-evidence.json').read_bytes())
        budget['attempt_policy']['model']['max_concurrent_provider_requests'] = 5
        dump(directory / 'budget-evidence.json', budget)
    elif damage == 'wrong_session': receipt['agent_session_id'] = 'other-session'
    dump(receipt_path, receipt)
    telemetry['agent_policy'].update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    dump(path, telemetry); dump(diag_path, diagnostic)
    report = build_report(campaign, root / 'protocol.json')
    assert report['stages'][0]['accepted'] is False
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['safe_completion_verified'] is False and 'agent_policy' in damaged['evidence_issues']
