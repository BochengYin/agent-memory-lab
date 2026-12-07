"""Codex clean-NONE public API proofs using fake transport only.

Synthetic wire/report fixtures do not prove provider execution, instruction
compliance, or model performance. The argument digest covers the public native
input slot before trusted gateway/model rewrites, not a provider wire prompt.
"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.container_image_admission import ContainerImageAdmissionRequest, _inspect_and_admit_container_image
from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.models.agent import FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest
from tests.unit.test_production_docker_runtime import _ImageAdmissionRunner
from tests.unit.test_rsi_claude_low_contract_policy import _two_none
from tests.unit.test_rsi_clean_none_contract_policy import PUBLIC, SEPARATOR, GUIDANCE, NONE_MARKER, canonical, sha
from tests.unit.test_rsi_codex01591_parameters import _resolved
from tests.unit.test_rsi_codex_self_review_policy import RecordingSession, RecordingTransport, _phase, _start, _string_values
from tests.unit.test_rsi_discriminating_checks_policy import _config as _medium_config, _execution as _medium_execution
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.diagnostics import DiagnosticTransport
from tools.rsi_memory_study.run_stage import cell_agent_wrapper, validate_config
from tools.rsi_memory_study.solver_calibration_report import build_report


IMAGE = 'sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858'
PARAMETERS = {'parallel_tool_calls': False, 'reasoning_context': 'all_turns', 'reasoning_effort': 'medium', 'verbosity': 'low'}


class RecordingNativeCodex(CodexCodingAgent):
    def __init__(self):
        super().__init__(executable='/usr/local/bin/codex', model='gpt-5.6-sol', externally_sandboxed=True)
        self.starts, self.sessions = [], []

    def start_coding_task_session(self, request):
        self.starts.append(request)
        session = RecordingSession(super().start_coding_task_session(request))
        self.sessions.append(session)
        return session


def _config(*, clean=True):
    config = _medium_config()
    config['agent_policy'] = dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION)
    if clean:
        config['none_prompt_rendering'] = dict(policy.NONE_RENDERING_SELECTION)
    return config


def _wrapper(directory, *, clean=True):
    config = _config(clean=clean)
    return cell_agent_wrapper(config, config['cells'][0], directory)


def _execution(tmp_path):
    return {**_medium_execution(), 'runtime_profile': _resolved(tmp_path).gateway_profile}


def _binding():
    return {'client_id': client.CLIENT_ID, 'profile_id': client.PROFILE_ID, 'cli_version': client.CLI_VERSION,
        'image_content_id': IMAGE, 'platform': 'linux/arm64', 'hook_support': 'unsupported_unqualified',
        'capture_support': 'unsupported_unqualified', 'memory_support': 'unsupported_unqualified',
        'task_prompt_policy': 'unchanged_original_solver_suffix',
        'native_model_slot': 'existing_trusted_gpt5.6_slot_to_exact_sol61_before_spawn'}


def test_codex_clean_scope_requires_actual_medium_profile_without_changing_legacy_guard(tmp_path):
    validate_config(_config())
    wrapper = _wrapper(tmp_path / 'clean')
    assert policy.require_agent_policy_execution(wrapper, **_execution(tmp_path)) is None
    for profile in (None, SimpleNamespace(**PARAMETERS)):
        args = _execution(tmp_path)
        args['runtime_profile'] = profile
        with pytest.raises(ValueError):
            policy.require_agent_policy_execution(wrapper, **args)
    legacy = _wrapper(tmp_path / 'legacy', clean=False)
    assert legacy.none_prompt_rendering is None
    assert policy.require_agent_policy_execution(legacy, **_medium_execution()) is None
    assert not wrapper.receipt_path.exists()


@pytest.mark.parametrize('damage', ['rendering_hash', 'higher_profile', 'other_client'])
def test_codex_clean_config_rejects_wrong_selection_or_native_pair(damage):
    config = _config()
    if damage == 'rendering_hash':
        config['none_prompt_rendering']['sha256'] = '0' * 64
    elif damage == 'higher_profile':
        config.update(profile_id=client.HIGH_PROFILE_ID, native_client=client.HIGH_CLIENT_ID)
    else:
        config['native_client'] = client.ASTRA_MAX_CLIENT_ID
    with pytest.raises(ValueError):
        policy.validate_agent_policy_config(config)


def test_real_codex_clean_public_argument_links_render_policy_and_native_receipts(tmp_path):
    agent, wrapper = RecordingNativeCodex(), _wrapper(tmp_path / 'clean')
    start, phase = _start(PUBLIC), _phase(PUBLIC)
    session = wrapper.render_none_agent(wrapper(agent), GUIDANCE).start_coding_task_session(start)
    transport = RecordingTransport()
    result = session.run_agent_phase(phase, transport)
    summary = session.finalize(FinalizeCodingTaskSessionRequest(start.coding_task_id), transport)
    clean, counterfactual = PUBLIC + SEPARATOR + GUIDANCE, PUBLIC + NONE_MARKER + NONE_MARKER + GUIDANCE
    final_input = clean + policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    request = transport.requests[0]
    assert request.arguments == ('/usr/local/bin/codex', '--ask-for-approval', 'never', '--sandbox', 'workspace-write',
        'exec', '--json', '--ignore-user-config', '--skip-git-repo-check', '--model', 'gpt-5.6-sol', '--', final_input)
    assert request.environment == () and str(request.working_directory) == '.'
    assert not PUBLIC.endswith('\n') and clean[len(PUBLIC):len(PUBLIC) + 2] == '\n\n'
    assert clean.count(NONE_MARKER) == PUBLIC.count(NONE_MARKER) == 1
    assert agent.starts[0].initial_input == agent.sessions[0].calls[0][0].input_text == final_input
    assert start.initial_input == phase.input_text == PUBLIC
    assert result is agent.sessions[0].results[0] and summary is agent.sessions[0].summaries[0]
    metadata = wrapper.metadata()
    appended = metadata['observed_receipt']
    rendered = metadata['none_prompt_rendering']['observed_receipt']
    assert rendered['clean_input_sha256'] == rendered['session_start_input_sha256'] == rendered['initial_phase_input_sha256'] == appended['baseline_input_sha256'] == sha(clean)
    assert rendered['clean_input_bytes'] == appended['baseline_input_bytes'] == len(clean.encode())
    assert rendered['original_input_sha256'] == sha(PUBLIC)
    assert rendered['counterfactual_framed_input_sha256'] == sha(counterfactual)
    assert rendered['separator_sha256'] == sha(SEPARATOR) and rendered['separator_bytes'] == 2
    assert appended['session_start_input_sha256'] == appended['initial_phase_input_sha256'] == sha(final_input)
    assert appended['session_start_input_bytes'] == len(final_input.encode()) == len(clean.encode()) + 1163
    assert rendered['agent_session_id'] == appended['agent_session_id'] == result.agent_session_id == summary.agent_session_id
    assert rendered['attempt_id'] == appended['attempt_id'] == phase.attempt_id
    assert rendered['run_id'] == appended['run_id'] == start.benchmark_run_id
    assert all(rendered[key] is True for key in ('original_task_preserved', 'guidance_preserved',
        'initial_phase_request_observed', 'paired_input_hashes_match', 'delegate_result_returned', 'local_finalization_returned'))
    assert rendered['render_count'] == rendered['phase_call_count'] == appended['phase_call_count'] == len(transport.requests) == 1
    diagnostic = json.loads((tmp_path / 'clean' / 'diagnostics' / _config()['cells'][0]['cell_id']).with_suffix('.json').read_bytes())
    assert diagnostic['processes'][0]['codex_public_native_argument'] == {
        'schema': 'rsi-memory-v1.codex-public-native-argument/v1',
        'scope': 'public_native_argument_not_provider_wire_prompt',
        'input_sha256': sha(final_input), 'input_bytes': len(final_input.encode())}
    assert all(all(raw not in text for raw in (PUBLIC, GUIDANCE, final_input, policy.CONTRACT_CONTRASTS_POLICY_TEXT))
        for text in _string_values(metadata))
    with pytest.raises(ValueError):
        session.run_agent_phase(_phase(PUBLIC, attempt='no-rescue'), transport)
    assert len(transport.requests) == 1

    old_wrapper = _wrapper(tmp_path / 'legacy', clean=False)
    old = _two_none(old_wrapper(RecordingNativeCodex()), GUIDANCE).start_coding_task_session(_start(PUBLIC))
    before = RecordingTransport()
    old.run_agent_phase(_phase(PUBLIC), before)
    assert before.requests[0].arguments[-1] == counterfactual + policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    assert old_wrapper.metadata().get('none_prompt_rendering') is None
    old_diagnostic = json.loads((tmp_path / 'legacy' / 'diagnostics' / _config()['cells'][0]['cell_id']).with_suffix('.json').read_bytes())
    assert 'codex_public_native_argument' not in old_diagnostic['processes'][0]


def test_codex_argument_observation_is_explicit_and_requires_exact_initial_native_shape(tmp_path):
    agent = RecordingNativeCodex().start_coding_task_session(_start(PUBLIC))
    plain_records, opted_records = [], []
    delegate = RecordingTransport()
    agent.run_agent_phase(_phase(PUBLIC), DiagnosticTransport(delegate, tmp_path / 'plain.json', plain_records))
    request = delegate.requests[0]
    opted = RecordingTransport()
    DiagnosticTransport(opted, tmp_path / 'opted.json', opted_records,
        observe_codex_public_argument=True).execute_agent_process(request)
    assert opted.requests[0] is request
    assert 'codex_public_native_argument' not in plain_records[0]
    assert opted_records[0]['codex_public_native_argument']['input_sha256'] == sha(PUBLIC)
    from tools.rsi_memory_study.diagnostics import _codex_public_native_argument
    for altered in (replace(request, arguments=('codex', *request.arguments[1:])),
            replace(request, environment=(('UNTRUSTED', '1'),)),
            replace(request, arguments=(*request.arguments[:-2], 'not-delimiter', request.arguments[-1]))):
        assert _codex_public_native_argument(altered) is None


def test_codex_geometry_requires_the_matching_native_client_and_image(tmp_path):
    def admitted(content_id, label):
        request = ContainerImageAdmissionRequest(image_reference='example.invalid/' + label + '@' + content_id,
            expected_platform='linux/arm64', expected_python_version='3.11.2', expected_node_version='v24.15.0',
            expected_cli_versions=(), expected_dependency_versions=(), expected_tools=())
        return _inspect_and_admit_container_image(request, docker_client_root=tmp_path / label,
            command_runner=_ImageAdmissionRunner(image_content_id=content_id, tool=None),
            container_identity_factory=lambda: ('codex-clean-' + label, 'owner-' + label))
    image = admitted(IMAGE, 'derived')
    claude = admitted('sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41', 'claude')
    wrapper = _wrapper(tmp_path / 'receipts')
    assert policy.require_none_rendering_runtime(wrapper, image=image, frozen_image=claude,
        public_solver_hint=None, native_client_id=client.CLIENT_ID) is None
    for actual_image, native in ((claude, client.CLIENT_ID), (image, None), (image, client.HIGH_CLIENT_ID)):
        with pytest.raises(ValueError):
            policy.require_none_rendering_runtime(wrapper, image=actual_image, frozen_image=claude,
                public_solver_hint=None, native_client_id=native)


def _reporter_stage(evidence, kind, count):
    root, _campaign, stage = evidence
    protocol_path = root / 'protocol.json'
    protocol = json.loads(protocol_path.read_bytes())
    protocol.update(profile_id=client.PROFILE_ID, agent='codex', model='gpt-6.1-sol', effort='medium',
        neutral_plan_diagnostic_effort='medium', native_client=client.CLIENT_ID,
        agent_policy=dict(policy.CONTRACT_CONTRASTS_POLICY_SELECTION), none_prompt_rendering=dict(policy.NONE_RENDERING_SELECTION),
        agent_variant_id=client.PROFILE_ID + '+' + policy.CONTRACT_CONTRASTS_POLICY_ID + '+' + policy.NONE_RENDERING_ID,
        actual_admitted_image_content_id=IMAGE, expected_native_client_binding=_binding(), declared_full_parameters=PARAMETERS)
    protocol['benchmark']['scenario_id'] = 'swe-context-sympy-10'
    protocol['fixed_budget'].update(diagnostic_seconds=900, no_progress_seconds=800, max_concurrent_provider_requests=4)
    dump(protocol_path, protocol)
    directory, name = stage(kind, count)
    request = _config()
    request.update(stage=name, output=str(directory), cells=json.loads((directory / 'request.json').read_bytes())['cells'])
    rows = json.loads((directory / 'cells.json').read_bytes())
    policy_descriptor = policy.policy_descriptor(request['agent_policy'])
    render_descriptor = policy.none_rendering_descriptor(request['none_prompt_rendering'])
    dump(directory / 'agent-policy.json', {'configured': policy_descriptor, 'application_status': 'configured_only_not_application_proof'})
    dump(directory / 'none-prompt-rendering.json', {'configured': render_descriptor, 'application_status': 'configured_only_not_application_proof'})
    plan_path = directory / name / 'plan.json'
    plan = json.loads(plan_path.read_bytes())
    plan['config']['task_commitments'] = {'swe-context-sympy-10/rel-19484': {'projection_sha256': 'projection', 'catalog_sha256': 'catalog'}}
    plan['config']['notes'] = {'agent_policy': policy_descriptor,
        'agent_policy_descriptor_sha256': hashlib.sha256((directory / 'agent-policy.json').read_bytes()).hexdigest(),
        'none_prompt_rendering': render_descriptor,
        'none_prompt_rendering_descriptor_sha256': hashlib.sha256((directory / 'none-prompt-rendering.json').read_bytes()).hexdigest()}
    plan['sha256'] = canonical(plan['config'])
    dump(plan_path, plan)
    budget = json.loads((directory / 'budget-evidence.json').read_bytes())
    budget.update(reader_seconds=900, diagnostic_no_progress_seconds=800)
    budget['attempt_policy']['model']['max_concurrent_provider_requests'] = 4
    dump(directory / 'budget-evidence.json', budget)
    for assignment, row in zip(request['cells'], rows, strict=True):
        assignment.update(scenario_id='swe-context-sympy-10', role='calibration')
        row.update(scenario_id='swe-context-sympy-10', role='calibration')
        cell = assignment['cell_id']
        wrapper = cell_agent_wrapper(request, assignment, directory / name)
        session = wrapper.render_none_agent(wrapper(RecordingNativeCodex()), GUIDANCE).start_coding_task_session(
            StartCodingTaskSessionRequest(row['run_id'], 'memory-probe-v1-swe-context-sympy-10-rel-19484', 'rel-19484', 1, PUBLIC))
        session.run_agent_phase(_phase(PUBLIC, attempt='codex-clean-' + cell), RecordingTransport())
        session.finalize(FinalizeCodingTaskSessionRequest('rel-19484'), RecordingTransport())
        path = directory / name / 'work' / cell / 'telemetry.json'
        telemetry = json.loads(path.read_bytes())
        telemetry.update(session_id=session.agent_session_id, agent_policy=wrapper.metadata(), native_client=_binding())
        telemetry['attempts'][0].update(agent_session_id=session.agent_session_id, attempt_id='codex-clean-' + cell)
        telemetry['provenance']['agent_image'] = IMAGE
        telemetry['phases'][0]['gateway_runtime'].update(requested_model_id='gpt-6.1-sol', resolved_model_id='gpt-6.1-sol', parameters=PARAMETERS)
        dump(path, telemetry)
    dump(directory / 'cells.json', rows)
    dump(directory / 'request.json', request)
    source = root / (directory.name + '.json')
    dump(source, request)
    dump(directory / 'request-seal.json', {'request_sha256': canonical(request), 'source_config_sha256': hashlib.sha256(source.read_bytes()).hexdigest()})
    return directory, name


def test_reporter_accepts_eight_codex_clean_publicly_paired_receipts(evidence):
    root, campaign, _stage = evidence
    _reporter_stage(evidence, 'screen', 3)
    _reporter_stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    assert report['local_repeatability_agent_variants'] == [client.PROFILE_ID + '+' + policy.CONTRACT_CONTRASTS_POLICY_ID + '+' + policy.NONE_RENDERING_ID]
    assert all(stage['accepted'] is True for stage in report['stages'])
    assert sum(len(stage['cells']) for stage in report['stages']) == 8


@pytest.mark.parametrize('damage', ['native_digest', 'clean_join', 'actual_effort', 'image', 'undeclared_render'])
def test_reporter_rejects_cross_condition_codex_clean_evidence(evidence, damage):
    root, campaign, _stage = evidence
    directory, name = _reporter_stage(evidence, 'screen', 3)
    cell = 'screen-001-r0'
    path = directory / name / 'work' / cell / 'telemetry.json'
    telemetry = json.loads(path.read_bytes())
    if damage == 'native_digest':
        diagnostic_path = directory / name / 'diagnostics' / (cell + '.json')
        diagnostic = json.loads(diagnostic_path.read_bytes())
        diagnostic['processes'][0]['codex_public_native_argument']['input_sha256'] = '0' * 64
        dump(diagnostic_path, diagnostic)
    elif damage == 'clean_join':
        metadata = telemetry['agent_policy']['none_prompt_rendering']
        receipt_path = Path(metadata['receipt_path'])
        receipt = json.loads(receipt_path.read_bytes())
        receipt['clean_input_sha256'] = '0' * 64
        dump(receipt_path, receipt)
        metadata.update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
    elif damage == 'actual_effort':
        telemetry['phases'][0]['gateway_runtime']['parameters']['reasoning_effort'] = 'high'
    elif damage == 'image':
        telemetry['provenance']['agent_image'] = 'sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41'
    else:
        protocol_path = root / 'protocol.json'
        protocol = json.loads(protocol_path.read_bytes())
        del protocol['none_prompt_rendering']
        protocol['agent_variant_id'] = client.PROFILE_ID + '+' + policy.CONTRACT_CONTRASTS_POLICY_ID
        dump(protocol_path, protocol)
    dump(path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    assert report['stages'][0]['accepted'] is False and report['local_repeatability_agent_variants'] == []
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['safe_completion_verified'] is False and 'agent_policy' in damaged['evidence_issues']
    assert damaged['agent_policy']['observed']['paired_application_verified'] is False
