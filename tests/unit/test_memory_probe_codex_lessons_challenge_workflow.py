"""Synthetic source commitments and fake native/host IO; no real agent calls."""
import hashlib
import json

import pytest

from agent_memory_lab.execution.test_first_host_witness import TestFirstHostWitness as HostWitness, test_first_host_witness_spec as witness_spec
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow as original
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_lessons_challenge_workflow as workflow
from agent_memory_lab.experiment_orchestrator.memory_probe_workflow_lesson_context import WorkflowLessonContext, CONTEXT_PREFIX
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import StartCodingTaskSessionRequest, FinalizeCodingTaskSessionRequest, AgentPhaseTerminationReason
from tests.unit import test_memory_probe_codex_challenge_workflow as fixtures
from tools.rsi_memory_study.diagnostics import DiagnosticAgent

PUBLIC = fixtures.PUBLIC
BODY = 'SYNTHETIC source invariant café 中文; inspect the applicable public composition.'


def sha(value):
    return hashlib.sha256(value.encode() if type(value) is str else value).hexdigest()


def context(state, public=PUBLIC):
    common = dict(public_task_sha256=sha(public), manifest_path='workflow-contexts/synthetic-cell/manifest.json',
        manifest_sha256='1' * 64)
    if state == 'none':
        return WorkflowLessonContext(**common, mode='none', selection_status='not_assigned', body=None,
            bank_sha256=None, selected_memory_ids=(), selected_card_sha256s=(), source_admission_sha256=None,
            render_metadata_sha256=None)
    return WorkflowLessonContext(**common, mode='lesson', selection_status='selected' if state == 'selected' else 'abstained',
        body=BODY if state == 'selected' else None, bank_sha256='2' * 64,
        selected_memory_ids=('synthetic-lesson',) if state == 'selected' else (),
        selected_card_sha256s=('3' * 64,) if state == 'selected' else (),
        source_admission_sha256='4' * 64, render_metadata_sha256='5' * 64)


def fixture(directory, state='selected', *, bound_context=None, **kwargs):
    manager, candidate = fixtures.workspace(directory / 'host')
    assigned = bound_context or context(state)
    wrapper = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(),
        lambda agent: DiagnosticAgent(agent, directory / 'diagnostics.json', observe_codex_items=True,
            observe_codex_public_argument=True, observe_public_checker_challenges=True),
        receipt_path=directory / 'workflow.json', workflow_context=assigned)
    witness = HostWitness(workspace=manager, clock=lambda: 1000.0, frozen_spec=witness_spec())
    witness.bind_phase('attempt-1', 1900.0); wrapper.bind_host_witness(witness)
    native = fixtures.RecordingCodex()
    session = wrapper.build(native, lambda agent: (_ for _ in ()).throw(AssertionError('legacy composer used'))).start_coding_task_session(
        StartCodingTaskSessionRequest('synthetic-run', 'memory-probe-synthetic-v2', 'numeric-unrelated', 1, PUBLIC))
    return wrapper, native, session, fixtures.FakeTransport(candidate, **kwargs), assigned


@pytest.mark.parametrize('state', ['selected', 'none', 'abstained'])
def test_two_fresh_native_inputs_include_the_same_frozen_context_exactly_once(tmp_path, state):
    wrapper, native, session, transport, assigned = fixture(tmp_path, state)
    assert len(native.starts) == 1
    result = session.run_agent_phase(fixtures.phase(), transport)
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    common = PUBLIC + original.BASE_SUFFIX
    base = common + assigned.frame_text
    report = fixtures.host_result(transport.host_requests[0], registered_paths=transport.registered_paths).public_report
    host_context = original.HOST_CONTEXT_PREFIX + report + original.HOST_CONTEXT_SUFFIX
    assert result.termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert transport.order == ['native1', 'host-baseline', 'native2', 'host-final']
    assert native.starts[0].initial_input == base + workflow.AUTHOR_SUFFIX
    assert native.starts[1].initial_input == base + original.IMPLEMENTER_SUFFIX + host_context
    assert [r.arguments[-1] for r in transport.requests] == [s.initial_input for s in native.starts]
    if state == 'selected':
        assert all(r.arguments[-1].count(assigned.frame_text) == 1 for r in transport.requests)
    else:
        assert base == common and all(CONTEXT_PREFIX not in r.arguments[-1] for r in transport.requests)
    metadata = wrapper.metadata(); receipt = metadata['observed_receipt']
    assert metadata['application_status'] == 'completed' and receipt['schema'] == workflow.RECEIPT_SCHEMA
    assert receipt['baseline_descriptor'] == original.baseline_descriptor()
    assert receipt['common_base_input_sha256'] == sha(common) and receipt['common_base_input_bytes'] == len(common.encode())
    assert receipt['baseline_input_sha256'] == sha(base) and receipt['baseline_input_bytes'] == len(base.encode())
    assert receipt['workflow_context'] == assigned.metadata()
    assert receipt['workflow_context']['delivery_scope'] == 'native_argument_inclusion'
    assert receipt['workflow_context']['provider_user_message_observation'] == 'not_observed'
    assert receipt['workflow_context']['model_application'] == 'unknown'
    assert len(receipt['host_batches']) == len(receipt['stages']) == 2
    assert receipt['completed'] is receipt['mechanism_eligible'] is receipt['local_finalization_returned'] is True
    assert len({s['native_process']['native_thread_sha256'] for s in receipt['stages']}) == 2
    assert all(s['input_pairing']['baseline_input_sha256'] == sha(base) for s in receipt['stages'])
    assert BODY not in json.dumps(receipt, ensure_ascii=False)
    assert fixtures.AUTHOR_CHAT not in native.starts[1].initial_input


def test_old_selector_and_prompts_remain_exact_and_do_not_gain_context_fields(tmp_path):
    assert original.workflow_selection() == {'workflow_id': 'codex-public-checker-challenges-v1',
        'sha256': 'c87cb3ce62da0b64d4c3954f7d71a31b85d4292fba41c509bbc5a8aba8fcf9cd'}
    assert sha(original.AUTHOR_SUFFIX) == '1e7e35362d9f275ca9606ed76370df8b22538c0747a027da6f5df95bd570b82b'
    assert sha(original.BASE_SUFFIX) == 'cec87b9308ebdc21dc148075102c4911c9d1001dca7b5719752069c393f99685'
    assert workflow.IMPLEMENTER_SUFFIX == original.IMPLEMENTER_SUFFIX
    assert workflow.AUTHOR_SUFFIX == original.AUTHOR_SUFFIX + workflow.AUTHOR_APPLICATION_SUFFIX
    assert 'execute at least one such composition check where the public contract permits' in workflow.AUTHOR_APPLICATION_TEXT
    assert 'combinations, nested forms, or calls through other public callers should preserve its invariant' in workflow.AUTHOR_APPLICATION_TEXT
    assert 'why its independently derived expected behavior follows from that contract' in workflow.AUTHOR_APPLICATION_TEXT
    assert not any(v in workflow.AUTHOR_APPLICATION_TEXT.lower() for v in ('sympy', 'django', 'sign(', 'abs(', 'simplify', 'rel-19484'))
    old, _, session, transport = fixtures.fixture(tmp_path)
    session.run_agent_phase(fixtures.phase(), transport)
    receipt = old.metadata()['observed_receipt']
    assert receipt['schema'] == original.RECEIPT_SCHEMA and 'workflow_context' not in receipt
    assert 'common_base_input_sha256' not in receipt
    assert workflow.workflow_phase_projection is original.workflow_phase_projection


def test_context_bound_to_wrong_public_task_is_rejected_before_child_start(tmp_path):
    assigned = context('selected', public='different original public input')
    wrapper = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json', workflow_context=assigned)
    native = fixtures.RecordingCodex()
    with pytest.raises(ValueError, match='another original public input'):
        wrapper.build(native).start_coding_task_session(StartCodingTaskSessionRequest('run', 'scenario', 'task', 1, PUBLIC))
    assert not native.starts and not wrapper.receipt_path.exists()


def test_non_dto_and_post_binding_mutation_cannot_change_the_bound_frame(tmp_path):
    with pytest.raises(ValueError, match='exact immutable'):
        workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
            receipt_path=tmp_path / 'bad.json', workflow_context={'body': BODY})
    assigned = context('selected')
    wrapper = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json', workflow_context=assigned)
    object.__setattr__(assigned, 'body', BODY + ' changed')
    with pytest.raises(ValueError, match='changed after binding'):
        wrapper.compose_baseline(StartCodingTaskSessionRequest('run', 'scenario', 'task', 1, PUBLIC))


def test_context_secret_filter_runs_before_a_native_child_receives_the_body(tmp_path):
    assigned = context('selected')
    wrapper = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json', workflow_context=assigned)
    def reject(raw):
        if BODY.encode() in raw:
            raise ValueError('synthetic denied source content')
    wrapper.bind_secret_filter(reject)
    native = fixtures.RecordingCodex()
    with pytest.raises(CodingAgentError):
        wrapper.build(native).start_coding_task_session(StartCodingTaskSessionRequest('run', 'scenario', 'task', 1, PUBLIC))
    assert not native.starts


@pytest.mark.parametrize('first_kind,final_kind', [('pass', None), (None, 'assertion_failure')])
def test_lesson_does_not_turn_a_mechanical_miss_into_an_infrastructure_failure(tmp_path, first_kind, final_kind):
    wrapper, _, session, transport, _ = fixture(tmp_path, first_kind=first_kind, final_kind=final_kind)
    assert session.run_agent_phase(fixtures.phase(), transport).termination_reason is AgentPhaseTerminationReason.COMPLETED
    receipt = wrapper.metadata()['observed_receipt']
    assert receipt['completed'] is True and receipt['mechanism_eligible'] is False and 'failed' not in receipt


@pytest.mark.parametrize('damage', ['missing_context', 'context_type', 'effort', 'budget', 'memory', 'source', 'old_policy', 'old_workflow'])
def test_configuration_keeps_independent_typed_context_and_original_none_limits(damage):
    config = {'agent_workflow': workflow.workflow_selection(), 'workflow_context': {'mode': 'none'},
        'profile_id': workflow.PROFILE_ID, 'native_client': workflow.CLIENT_ID,
        'native_client_solver_lock': {'path': 'synthetic-lock.json', 'sha256': 'a' * 64},
        'source_seconds': 900, 'reader_seconds': 900, 'idle_seconds': 800, 'evaluation_seconds': 120, 'source_attempts': 2,
        'cells': [{'role': 'calibration', 'arm': 'none', 'scenario_id': 'memory-probe-synthetic-v2', 'task_id': 'numeric-unrelated'}]}
    workflow.validate_workflow_config(config)
    if damage == 'missing_context': del config['workflow_context']
    elif damage == 'context_type': config['workflow_context'] = None
    elif damage == 'effort': config['profile_id'] = 'codex-sol61-low-cli01591'
    elif damage == 'budget': config['reader_seconds'] = 901
    elif damage == 'memory': config['cells'][0]['memory'] = None
    elif damage == 'source': config['cells'][0]['role'] = 'source'
    elif damage == 'old_policy': config['agent_policy'] = original.CONTRACT_CONTRASTS_POLICY_SELECTION
    else: config['agent_workflow'] = original.workflow_selection()
    with pytest.raises(ValueError): workflow.validate_workflow_config(config)


def test_new_and_old_execution_guards_reject_each_others_typed_wrapper(tmp_path):
    args = dict(task=None, plan=None, runtime_profile=None, agent_runtime=None, frozen_image=None,
        native_client_id=workflow.CLIENT_ID, source=False, memory=None, memory_text=None, success_capture=False,
        allow_source_memory=False, delivery=None, diagnostic_idle_seconds=800, public_solver_hint=None, goal_control=None)
    new = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'new.json', workflow_context=context('none'))
    old = original.CodexPublicCheckerChallengesWorkflowWrapper(original.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'old.json')
    with pytest.raises(ValueError, match='exact public challenges wrapper'): original.require_workflow_execution(new, **args)
    with pytest.raises(ValueError, match='exact source-lesson public-challenges wrapper'): workflow.require_workflow_execution(old, **args)


def test_large_full_host_manifests_still_fit_the_separately_bound_receipt_cap(tmp_path):
    registered = {f'package/subpackage_{i % 10}/tests/test_public_contract_{i:04d}_preservation_boundary_case.py':
        {'sha256': 'b' * 64, 'bytes': 12, 'mode': 0o644} for i in range(1000)}
    wrapper, _, session, transport, _ = fixture(tmp_path, registered_paths=registered)
    session.run_agent_phase(fixtures.phase(), transport)
    session.finalize(FinalizeCodingTaskSessionRequest('numeric-unrelated'), transport)
    raw = wrapper.receipt_path.read_bytes(); receipt = wrapper.metadata()['observed_receipt']
    assert 262144 < len(raw) <= workflow.MAX_WORKFLOW_RECEIPT_BYTES == 1048576
    assert all(b['registered_test_paths_manifest'] == registered for b in receipt['host_batches'])
    assert receipt['workflow_context']['selected'] is True


def test_combined_frame_and_role_still_obey_original_native_input_bound(tmp_path):
    public = 'p' * 119000
    wrapper = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json', workflow_context=context('selected', public=public))
    native = fixtures.RecordingCodex()
    with pytest.raises(CodingAgentError, match='native argument budget'):
        wrapper.build(native).start_coding_task_session(StartCodingTaskSessionRequest('run', 'scenario', 'task', 1, public))
    assert not native.starts
