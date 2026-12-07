"""Structural clean-NONE proofs through real public Claude and fake transport.

These are synthetic input/receipt tests, not CLI execution, provider wire proof,
or evidence that a model followed the unchanged contract-contrast instruction.
"""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as policy
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.execution.container_image_admission import ContainerImageAdmissionRequest, _inspect_and_admit_container_image
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.models.agent import FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest
from tests.unit.test_rsi_claude_low_contract_policy import (
    ClaudeTransport, GUIDANCE, NONE_MARKER, PROFILE, RecordingClaude,
    _claude_reporter_stage, _config, _execution, _two_none,
)
from tests.unit.test_rsi_codex_self_review_policy import _phase, _start, _string_values
from tests.unit.test_production_docker_runtime import _ImageAdmissionRunner
from tests.unit.test_solver_calibration_report import dump, evidence
from tools.rsi_memory_study.run_stage import cell_agent_wrapper, validate_config
from tools.rsi_memory_study.solver_calibration_report import build_report


# The frame is deliberately part of the public request. A global replacement
# would corrupt it and cannot pass the exact clean-input assertions below.
PUBLIC = 'PUBLIC literal frame follows:' + NONE_MARKER + 'Keep café, 中文, `ticks`, $(text), and this final character.'
SEPARATOR = '\n\n'


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def _selection():
    return dict(policy.NONE_RENDERING_SELECTION)


def _clean_config():
    config = _config()
    config['none_prompt_rendering'] = _selection()
    return config


def _wrapper(directory):
    config = _clean_config()
    return cell_agent_wrapper(config, config['cells'][0], directory)


def _session(directory, *, public=PUBLIC):
    agent = RecordingClaude()
    wrapper = _wrapper(directory)
    rendered = wrapper.render_none_agent(wrapper(agent), GUIDANCE)
    start = _start(public)
    session = rendered.start_coding_task_session(start)
    return agent, wrapper, start, session


def test_clean_selector_is_finite_and_only_admitted_with_existing_claude_low_contract(tmp_path):
    assert policy.NONE_RENDERING_ID == 'clean-none-context-v1'
    assert set(_selection()) == {'rendering_id', 'sha256'}
    assert policy._NONE_EXPERIENCE_FRAME == NONE_MARKER
    assert policy._NONE_RENDERING_SEPARATOR == SEPARATOR
    assert policy._CLAUDE_LOW_PY39_GUIDANCE == GUIDANCE
    descriptor = policy.none_rendering_descriptor(_selection())
    assert descriptor['rendering_id'] == policy.NONE_RENDERING_ID
    assert descriptor['sha256'] == _selection()['sha256']
    assert descriptor['frame_sha256'] == sha(NONE_MARKER)
    assert descriptor['frame_bytes'] == len(NONE_MARKER.encode())
    assert descriptor['guidance_sha256'] == sha(GUIDANCE)
    assert descriptor['guidance_bytes'] == len(GUIDANCE.encode())
    assert descriptor['suppressed_frame_count'] == 2
    assert descriptor['composition'] == 'P+S+G' and descriptor['separator'] == 'two_newlines'
    assert descriptor['separator_sha256'] == sha(SEPARATOR)
    assert descriptor['separator_bytes'] == len(SEPARATOR.encode()) == 2
    validate_config(_clean_config())
    validate_config(_config())
    wrapper = _wrapper(tmp_path)
    assert wrapper.none_prompt_rendering == _selection()
    assert policy.require_agent_policy_execution(wrapper, **_execution(tmp_path)) is None
    assert not wrapper.receipt_path.exists()
    assert cell_agent_wrapper(_config(), _config()['cells'][0], tmp_path / 'legacy').none_prompt_rendering is None


@pytest.mark.parametrize('damage', ['orphan', 'other_profile', 'unknown_rendering', 'wrong_hash'])
def test_clean_config_rejects_missing_or_cross_condition_selection(damage):
    config = _clean_config()
    if damage == 'orphan':
        del config['agent_policy']
    elif damage == 'other_profile':
        config['profile_id'] = 'claude-sonnet5-medium'
    elif damage == 'unknown_rendering':
        config['none_prompt_rendering']['rendering_id'] = 'unknown-rendering'
    else:
        config['none_prompt_rendering']['sha256'] = '0' * 64
    with pytest.raises(ValueError):
        validate_config(config)


@pytest.mark.parametrize('guidance', ['', GUIDANCE + ' ', 'untrusted public hint'])
def test_wrong_guidance_is_rejected_before_delegate_session_start(tmp_path, guidance):
    agent, wrapper = RecordingClaude(), _wrapper(tmp_path)
    with pytest.raises(ValueError):
        wrapper.render_none_agent(wrapper(agent), guidance).start_coding_task_session(_start(PUBLIC))
    assert agent.starts == []
    assert not wrapper.receipt_path.exists()


def test_real_claude_clean_input_preserves_literal_frame_and_joins_all_three_receipts(tmp_path):
    legacy_agent = RecordingClaude()
    legacy_wrapper = cell_agent_wrapper(_config(), _config()['cells'][0], tmp_path / 'legacy')
    legacy = _two_none(legacy_wrapper(legacy_agent), GUIDANCE).start_coding_task_session(_start(PUBLIC))
    legacy_transport = ClaudeTransport()
    legacy.run_agent_phase(_phase(PUBLIC), legacy_transport)
    counterfactual = PUBLIC + NONE_MARKER + NONE_MARKER + GUIDANCE
    assert legacy_transport.requests[0].arguments[-1] == counterfactual + policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    assert legacy_wrapper.metadata()['observed_receipt']['baseline_input_sha256'] == sha(counterfactual)
    assert legacy_wrapper.metadata().get('none_prompt_rendering') is None

    agent, wrapper, start, session = _session(tmp_path)
    transport = ClaudeTransport()
    phase = _phase(PUBLIC)
    result = session.run_agent_phase(phase, transport)
    summary = session.finalize(FinalizeCodingTaskSessionRequest(start.coding_task_id), transport)
    clean = PUBLIC + SEPARATOR + GUIDANCE
    final_input = clean + policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    request = transport.requests[0]
    assert request.arguments[-2:] == ('--', final_input)
    assert request.arguments[:-3] == legacy_transport.requests[0].arguments[:-3]
    assert request.environment == legacy_transport.requests[0].environment
    assert request.working_directory == legacy_transport.requests[0].working_directory
    assert '--resume' not in request.arguments
    assert final_input.startswith(PUBLIC) and clean.count(NONE_MARKER) == PUBLIC.count(NONE_MARKER) == 1
    assert not PUBLIC.endswith('\n')
    assert clean[len(PUBLIC):len(PUBLIC) + 2] == SEPARATOR
    assert clean[len(PUBLIC) + 2:] == GUIDANCE
    assert agent.starts[0].initial_input == agent.sessions[0].calls[0][0].input_text == final_input
    assert result is agent.sessions[0].results[0] and summary is agent.sessions[0].summaries[0]
    assert start.initial_input == phase.input_text == PUBLIC

    metadata = wrapper.metadata()
    appended = metadata['observed_receipt']
    render_meta = metadata['none_prompt_rendering']
    render = render_meta['observed_receipt']
    assert render_meta['configured'] == render['rendering'] == policy.none_rendering_descriptor(_selection())
    assert render_meta['application_status'] == render['application_status'] == 'paired_initial_request_observed'
    assert render['schema'] == 'rsi-memory-v1.none-prompt-rendering-receipt/v1'
    assert render['run_id'] == appended['run_id'] == start.benchmark_run_id
    assert render['scenario_id'] == appended['scenario_id'] == start.scenario_id
    assert render['coding_task_id'] == appended['coding_task_id'] == start.coding_task_id
    assert render['task_position'] == appended['task_position'] == 1
    assert render['agent_session_id'] == appended['agent_session_id'] == result.agent_session_id == summary.agent_session_id
    assert render['attempt_id'] == appended['attempt_id'] == phase.attempt_id
    for name, text in (('original_input', PUBLIC), ('guidance', GUIDANCE), ('frame', NONE_MARKER), ('separator', SEPARATOR),
                       ('counterfactual_framed_input', counterfactual), ('clean_input', clean), ('session_start_input', clean)):
        assert render[name + '_sha256'] == sha(text)
        assert render[name + '_bytes'] == len(text.encode())
    assert render['initial_phase_input_sha256'] == sha(clean)
    assert render['clean_input_sha256'] == appended['baseline_input_sha256']
    assert render['clean_input_bytes'] == appended['baseline_input_bytes']
    assert render['counterfactual_framed_input_bytes'] == render['clean_input_bytes'] - render['separator_bytes'] + 2 * render['frame_bytes']
    assert render['suppressed_frame_count'] == 2
    assert render['render_count'] == render['phase_call_count'] == appended['phase_call_count'] == len(transport.requests) == 1
    assert all(render[key] is True for key in ('original_task_preserved', 'guidance_preserved',
        'initial_phase_request_observed', 'paired_input_hashes_match',
        'delegate_result_returned', 'local_finalization_returned'))
    assert appended['session_start_input_sha256'] == sha(final_input)
    assert appended['session_start_input_bytes'] == len(final_input.encode())
    diagnostic = json.loads((tmp_path / 'diagnostics' / 'claude-low-r1.json').read_bytes())
    assert diagnostic['recording_failed'] is False and len(diagnostic['processes']) == 1
    assert diagnostic['processes'][0]['claude_public_native_argument'] == {
        'schema': 'rsi-memory-v1.claude-public-native-argument/v1',
        'scope': 'public_native_argument_not_provider_wire_prompt',
        'input_sha256': appended['session_start_input_sha256'], 'input_bytes': appended['session_start_input_bytes']}
    assert all(all(raw not in value for raw in (PUBLIC, GUIDANCE, NONE_MARKER, final_input,
        policy.CONTRACT_CONTRASTS_POLICY_TEXT)) for value in _string_values(metadata))
    with pytest.raises(ValueError):
        session.run_agent_phase(_phase(PUBLIC, attempt='no-rescue'), transport)
    assert len(transport.requests) == 1


def test_renderer_rejects_mismatched_phase_without_forwarding_and_uses_original_pair_once(tmp_path):
    _agent, wrapper, _start_request, session = _session(tmp_path)
    transport = ClaudeTransport()
    with pytest.raises(ValueError):
        session.run_agent_phase(_phase(PUBLIC + 'changed'), transport)
    assert transport.requests == []
    session.run_agent_phase(_phase(PUBLIC), transport)
    assert len(transport.requests) == 1
    assert wrapper.metadata()['none_prompt_rendering']['observed_receipt']['phase_call_count'] == 1


def test_renderer_preserves_delegate_error_and_never_enables_a_rescue(tmp_path):
    _agent, wrapper, _start_request, session = _session(tmp_path)
    failure = ExecutionEnvironmentError('synthetic clean-render delegate failure')
    transport = ClaudeTransport(failure)
    with pytest.raises(ExecutionEnvironmentError) as raised:
        session.run_agent_phase(_phase(PUBLIC), transport)
    assert raised.value is failure
    transport.failure = None
    with pytest.raises(ValueError):
        session.run_agent_phase(_phase(PUBLIC, attempt='no-rescue'), transport)
    assert len(transport.requests) == 1
    assert wrapper.metadata()['none_prompt_rendering']['observed_receipt']['delegate_failed'] is True


def test_runtime_geometry_rejects_missing_or_metadata_only_image_admission(tmp_path):
    wrapper = _wrapper(tmp_path)
    for image in (None, SimpleNamespace(image_content_id='sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41')):
        with pytest.raises(ValueError):
            policy.require_none_rendering_runtime(wrapper, image=image, frozen_image=None, public_solver_hint=None)


def test_typed_synthetic_geometry_admits_only_expected_image_and_is_checked_before_workspace(tmp_path, monkeypatch):
    # Existing fake admission transport returns typed capabilities without Docker
    # or CLI execution. This checks geometry, not real image assets or versions.
    def admitted(content_id, label):
        request = ContainerImageAdmissionRequest(image_reference='example.invalid/' + label + '@' + content_id,
            expected_platform='linux/arm64', expected_python_version='3.11.2', expected_node_version='v24.15.0',
            expected_cli_versions=(), expected_dependency_versions=(), expected_tools=())
        return _inspect_and_admit_container_image(request, docker_client_root=tmp_path / label,
            command_runner=_ImageAdmissionRunner(image_content_id=content_id, tool=None),
            container_identity_factory=lambda: ('clean-' + label, 'clean-owner-' + label))

    image = admitted('sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41', 'derived')
    frozen = admitted('sha256:' + 'a' * 64, 'frozen')
    wrapper = _wrapper(tmp_path / 'geometry')
    original_guard = policy.require_none_rendering_runtime
    assert original_guard(wrapper, image=image, frozen_image=frozen, public_solver_hint=None) is None
    for actual_image, frozen_image, hint in ((image, image, None), (frozen, image, None), (image, frozen, 'custom hint')):
        with pytest.raises(ValueError):
            original_guard(wrapper, image=actual_image, frozen_image=frozen_image, public_solver_hint=hint)

    class GeometryObserved(Exception):
        pass

    def observed(actual_wrapper, **geometry):
        assert actual_wrapper is wrapper
        assert geometry == {'image': image, 'frozen_image': frozen, 'public_solver_hint': None}
        original_guard(actual_wrapper, **geometry)
        raise GeometryObserved

    monkeypatch.setattr(policy, 'require_none_rendering_runtime', observed)
    args = _execution(tmp_path)
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.profile, backend.plan = args['runtime_profile'], args['plan']
    backend.agent_wrapper, backend.agent_runtime = wrapper, SimpleNamespace(image=image)
    backend.runtime = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id='claude-code', image=frozen),))
    backend.native_client_id, backend.success_capture, backend.diagnostic_idle_seconds = None, False, 800
    work = tmp_path / 'workspace-must-not-exist' / 'work'
    with pytest.raises(GeometryObserved):
        backend.execute(task=args['task'], run_id='synthetic-geometry', source=False, memory=None, memory_text=None,
            work_root=work, delivery=args['delivery'], allow_source_memory=False)
    assert not work.parent.exists()


def _clean_reporter_stage(evidence, kind, count):
    root, _campaign, _stage = evidence
    directory, name = _claude_reporter_stage(evidence, kind, count)
    protocol_path = root / 'protocol.json'
    protocol = json.loads(protocol_path.read_bytes())
    protocol.update(none_prompt_rendering=_selection(),
        agent_variant_id=PROFILE + '+' + policy.CONTRACT_CONTRASTS_POLICY_ID + '+' + policy.NONE_RENDERING_ID)
    dump(protocol_path, protocol)
    request = json.loads((directory / 'request.json').read_bytes())
    request['none_prompt_rendering'] = _selection()
    descriptor = policy.none_rendering_descriptor(_selection())
    descriptor_path = directory / 'none-prompt-rendering.json'
    dump(descriptor_path, {'configured': descriptor, 'application_status': 'configured_only_not_application_proof'})
    plan_path = directory / name / 'plan.json'
    plan = json.loads(plan_path.read_bytes())
    plan['config']['notes'].update(none_prompt_rendering=descriptor,
        none_prompt_rendering_descriptor_sha256=hashlib.sha256(descriptor_path.read_bytes()).hexdigest())
    plan['sha256'] = canonical(plan['config'])
    dump(plan_path, plan)
    rows = json.loads((directory / 'cells.json').read_bytes())
    for assignment, row in zip(request['cells'], rows, strict=True):
        cell = assignment['cell_id']
        # Replace only this synthetic fixture's old framed receipt/diagnostics.
        (directory / name / 'agent-policy-receipts' / (cell + '.json')).unlink()
        (directory / name / 'diagnostics' / (cell + '.json')).unlink()
        wrapper = cell_agent_wrapper(request, assignment, directory / name)
        session = wrapper.render_none_agent(wrapper(RecordingClaude()), GUIDANCE).start_coding_task_session(
            StartCodingTaskSessionRequest(row['run_id'], 'memory-probe-v1-swe-context-sympy-10-rel-19484', 'rel-19484', 1, PUBLIC))
        session.run_agent_phase(_phase(PUBLIC, attempt='clean-attempt-' + cell), ClaudeTransport())
        session.finalize(FinalizeCodingTaskSessionRequest('rel-19484'), ClaudeTransport())
        path = directory / name / 'work' / cell / 'telemetry.json'
        telemetry = json.loads(path.read_bytes())
        telemetry.update(session_id=session.agent_session_id, agent_policy=wrapper.metadata())
        telemetry['attempts'][0].update(agent_session_id=session.agent_session_id, attempt_id='clean-attempt-' + cell)
        dump(path, telemetry)
    dump(directory / 'request.json', request)
    source_path = root / (directory.name + '.json')
    dump(source_path, request)
    dump(directory / 'request-seal.json', {'request_sha256': canonical(request),
        'source_config_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest()})
    return directory, name


def test_reporter_accepts_eight_clean_paired_receipts_as_a_separate_variant(evidence):
    root, campaign, _stage = evidence
    _clean_reporter_stage(evidence, 'screen', 3)
    _clean_reporter_stage(evidence, 'confirm', 5)
    report = build_report(campaign, root / 'protocol.json')
    variant = PROFILE + '+' + policy.CONTRACT_CONTRASTS_POLICY_ID + '+' + policy.NONE_RENDERING_ID
    assert report['local_repeatability_agent_variants'] == [variant]
    assert len([cell for stage in report['stages'] for cell in stage['cells']]) == 8
    assert all(stage['accepted'] is True for stage in report['stages'])


@pytest.mark.parametrize('damage', ['missing', 'clean_join', 'guidance', 'frame_count', 'separator'])
def test_reporter_rejects_missing_or_unjoined_render_receipt_even_when_policy_and_wire_pass(evidence, damage):
    root, campaign, _stage = evidence
    directory, name = _clean_reporter_stage(evidence, 'screen', 3)
    cell = 'screen-001-r0'
    telemetry_path = directory / name / 'work' / cell / 'telemetry.json'
    telemetry = json.loads(telemetry_path.read_bytes())
    metadata = telemetry['agent_policy']['none_prompt_rendering']
    receipt_path = Path(metadata['receipt_path'])
    receipt = json.loads(receipt_path.read_bytes())
    if damage == 'missing':
        receipt_path.unlink()
    else:
        if damage == 'clean_join':
            receipt['clean_input_sha256'] = '0' * 64
        elif damage == 'guidance':
            receipt['guidance_sha256'] = '0' * 64
        elif damage == 'frame_count':
            receipt['suppressed_frame_count'] = 1
        else:
            receipt['separator_bytes'] = 0
        dump(receipt_path, receipt)
        metadata.update(observed_receipt=receipt, receipt_sha256=hashlib.sha256(receipt_path.read_bytes()).hexdigest())
        dump(telemetry_path, telemetry)
    report = build_report(campaign, root / 'protocol.json')
    assert report['stages'][0]['accepted'] is False
    damaged = next(row for row in report['stages'][0]['cells'] if row['cell_id'] == cell)
    assert damaged['safe_completion_verified'] is False
    assert report['local_repeatability_agent_variants'] == []
