"""Finite workflow integration with fake environment; no native/model execution.

Runtime admission/projection are substituted to test their routing. The actual
controller, CLI parser and report evidence have separate behavioral tests.
"""
from dataclasses import replace
import importlib
import json
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as old_review
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from tests.unit import test_memory_probe_runtime as fixtures
from tools.rsi_memory_study import report, run_stage


ID = 'codex-low-implement-review-v1'


@pytest.fixture
def workflow():
    return importlib.import_module(
        'agent_memory_lab.experiment_orchestrator.memory_probe_codex_low_review_workflow')


def backend_fixture(monkeypatch, tmp_path, workflow):
    backend, captures, factories, cleanups, closes = fixtures.fake_backend(
        monkeypatch, tmp_path, passing=(1,))
    backend.plan = replace(backend.plan, agent_id='codex', reader_effort='low',
        source_timeout_seconds=900, reader_timeout_seconds=900, evaluation_timeout_seconds=120)
    backend.native_client_id = 'codex01591-low-none-v1'
    backend.success_capture = False
    backend.diagnostic_idle_seconds = 800
    backend.runtime = SimpleNamespace(agents=(SimpleNamespace(
        coding_agent_id='codex', image=backend.agent_runtime.image),))
    wrapper = workflow.CodexLowReviewWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json')
    backend.agent_wrapper = wrapper
    return backend, wrapper, captures, factories, cleanups, closes


def execute(backend, tmp_path):
    return backend.execute(task=ProbeTask('swe-context-sympy-10', 'rel-19484'),
        run_id='codex-low-review-wiring', source=False, memory=None, memory_text=None,
        work_root=tmp_path / 'work')


def test_new_admission_refusal_precedes_environment_creation(monkeypatch, tmp_path, workflow):
    backend, wrapper, _, factories, cleanups, closes = backend_fixture(monkeypatch, tmp_path, workflow)
    seen = []

    def refuse(actual, **kwargs):
        seen.append((actual, kwargs))
        raise ValueError('synthetic LOW Codex review refusal')

    monkeypatch.setattr(workflow, 'require_workflow_execution', refuse)
    monkeypatch.setattr(old_review, 'require_workflow_execution',
        lambda *a, **k: pytest.fail('historical Codex workflow admission selected'))
    with pytest.raises(ValueError, match='synthetic LOW Codex review refusal'):
        execute(backend, tmp_path)
    assert len(seen) == 1 and seen[0][0] is wrapper
    assert seen[0][1]['native_client_id'] == 'codex01591-low-none-v1'
    assert seen[0][1]['source'] is seen[0][1]['success_capture'] is False
    assert seen[0][1]['memory'] is seen[0][1]['memory_text'] is None
    assert not factories and not cleanups and not closes and not (tmp_path / 'work').exists()


def test_runtime_uses_identity_composer_and_new_Codex_projection(monkeypatch, tmp_path, workflow):
    backend, wrapper, captures, factories, _, closes = backend_fixture(monkeypatch, tmp_path, workflow)
    original_agent = backend.agent_runtime.agent
    events = []
    monkeypatch.setattr(workflow, 'require_workflow_execution', lambda *a, **k: events.append('new_guard'))
    monkeypatch.setattr(old_review, 'require_workflow_execution',
        lambda *a, **k: pytest.fail('historical Codex workflow admission selected'))
    monkeypatch.setattr(runtime, '_PromptAgent',
        lambda *a, **k: pytest.fail('legacy frame/guidance composer selected'))

    def build(self, agent, composer):
        assert self is wrapper and agent is original_agent and composer(agent) is agent
        events.append('identity_build')
        return agent

    monkeypatch.setattr(workflow.CodexLowReviewWorkflowWrapper, 'build', build)
    evidence = object()
    monkeypatch.setattr(fixtures.FakePositionSession, '_last_phase_evidence', evidence, raising=False)

    def project(actual, **kwargs):
        assert actual is evidence and kwargs['coding_task_id'] == 'rel-19484'
        assert kwargs['attempt_id'] == 'codex-low-review-wiring-attempt-1'
        events.append('new_projection')
        return {'status': 'observed', 'scope': 'synthetic routing only'}

    monkeypatch.setattr(workflow, 'workflow_phase_projection', project)
    monkeypatch.setattr(old_review, 'workflow_phase_projection',
        lambda *a, **k: pytest.fail('historical Codex phase projection selected'))
    result = execute(backend, tmp_path)
    assert result.status == 'completed' and result.target_pass is result.regression_pass is True
    assert events == ['new_guard', 'identity_build', 'new_projection']
    assert result.diagnostics['phases'][0]['workflow_shared_phase']['scope'] == 'synthetic routing only'
    assert result.diagnostics['agent_workflow']['configured']['workflow_id'] == ID
    assert not captures and len(factories) == len(closes) == 1
    # FakePositionSession supplies the outcome without running the CodingAgent;
    # this test makes no claim of native delivery or two completed children.


def test_stage_constructor_opts_in_to_LOW_Codex_native_evidence(monkeypatch, tmp_path, workflow):
    config = {'schema': 'rsi-memory-v1.stage-config/v1', 'stage': 'stage2-codex-low-review-fixture',
        'output': 'artifacts/rsi-memory-v1/codex-low-review-fixture', 'purpose': 'unit fixture only',
        'source_seconds': 900, 'reader_seconds': 900, 'idle_seconds': 800,
        'evaluation_seconds': 120, 'source_attempts': 2, 'profile_id': 'codex-sol61-low-cli01591',
        'native_client': 'codex01591-low-none-v1',
        'native_client_solver_lock': {'path':'artifacts/rsi-memory-v1/unit-fixture/solver-lock.json','sha256':'a'*64},
        'agent_workflow': workflow.workflow_selection(), 'cells': [{
            'cell_id': 'fixture-r1', 'scenario_id': 'swe-context-sympy-10', 'task_id': 'rel-19484',
            'role': 'target', 'arm': 'none', 'family': 'fixture', 'repetition': 1}]}
    seen = []
    # Admission itself is independently exercised by finite module tests; this
    # fixture checks runner routing without a real image lock or runtime.
    validated = []
    monkeypatch.setattr(workflow, 'validate_workflow_config', lambda value: validated.append(value))
    monkeypatch.setattr(run_stage, 'DiagnosticAgent',
        lambda agent, path, **kwargs: seen.append((agent, path, kwargs)) or agent)
    wrapper = run_stage.cell_agent_wrapper(config, config['cells'][0], tmp_path)
    assert type(wrapper) is workflow.CodexLowReviewWorkflowWrapper
    assert validated == [config]
    sentinel = object()
    assert wrapper.diagnostic_wrapper(sentinel) is sentinel
    assert seen[0][2]['observe_codex_low_review_workflow'] is True
    assert seen[0][2]['observe_codex_items'] is True


@pytest.mark.parametrize('new_workflow', [False, True])
def test_main_report_gates_new_chain_and_preserves_raw_verdicts(
        monkeypatch, tmp_path, new_workflow):
    helper = importlib.import_module('tools.rsi_memory_study.codex_low_review_workflow_report')
    directory = tmp_path / 'stage-output'
    stage, cid = 'stage2-fixture', 'fixture-r1'
    work = directory / stage / 'work' / cid
    work.mkdir(parents=True)
    (work / 'telemetry.json').write_text(json.dumps({'cleanup_proven': True, 'phases': []}))
    request = {'stage': stage}
    if new_workflow:
        request['agent_workflow'] = {'workflow_id': ID}
    proof = {'status': 'unproven', 'evidence_issues': ['synthetic_missing_second_native']}
    calls = []

    def verify(**kwargs):
        calls.append(kwargs)
        return proof

    monkeypatch.setattr(helper, 'verify_codex_low_review_workflow_chain', verify)
    assignment = {'cell_id': cid, 'scenario_id': 'swe-context-sympy-10', 'task_id': 'rel-19484',
        'role': 'target', 'arm': 'none', 'family': 'fixture', 'repetition': 1}
    actual = {'status': 'completed', 'run_id': 'fixture-run', 'target_pass': False,
        'regression_pass': True, 'cleanup_proven': True}
    issues = []
    _, record, _ = report._map_cell(assignment, actual, root=tmp_path, directory=directory,
        request=request, plan={}, seal={}, render_index=None,
        task_origin={'kind': 'upstream_public', 'repository': 'sympy'}, seals_valid=False,
        assignment_valid=True, repo_names={}, verified_budget=None, issues=issues)
    assert record['cell_recorded_target'] == 'fail' and record['cell_recorded_regression'] == 'pass'
    if new_workflow:
        assert len(calls) == 1 and record['codex_low_review_workflow_chain'] is proof
        assert 'codex_low_review_workflow_chain_unproven' in record['exclusion_reasons']
        assert any(row['code'] == 'codex_low_review_workflow_synthetic_missing_second_native' for row in issues)
    else:
        assert not calls and 'codex_low_review_workflow_chain' not in record


def test_low_client_without_its_workflow_refused_before_environment(monkeypatch, tmp_path, workflow):
    backend, _, _, factories, cleanups, closes = backend_fixture(monkeypatch, tmp_path, workflow)
    backend.agent_wrapper = None
    with pytest.raises(ValueError, match='LOW native client execution requires its finite two-role workflow'):
        execute(backend, tmp_path)
    assert not factories and not cleanups and not closes and not (tmp_path / 'work').exists()
