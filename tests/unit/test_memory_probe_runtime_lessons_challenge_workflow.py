"""Execute the backend's workflow wiring with fake environment/evaluation.

Admission and phase projection are explicitly substituted here. Native/model
execution and strict client/profile proof are covered by their own tests.
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as native_client
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow as original
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_lessons_challenge_workflow as workflow
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow as review
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from tests.unit import test_memory_probe_runtime as fixtures
from tests.unit import test_memory_probe_codex_challenge_workflow as native_fixtures
from tests.unit.test_memory_probe_codex_lessons_challenge_workflow import context


def configured_backend(monkeypatch, tmp_path):
    backend, captures, factories, cleanups, closes = fixtures.fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.plan = replace(backend.plan, reader_effort='medium', source_timeout_seconds=900,
        reader_timeout_seconds=900, evaluation_timeout_seconds=120)
    backend.native_client_id = workflow.CLIENT_ID
    backend.success_capture = False
    backend.diagnostic_idle_seconds = 800
    backend.runtime = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id='codex', image=backend.agent_runtime.image),))
    wrapper = workflow.CodexLessonsPublicChallengesWorkflowWrapper(workflow.workflow_selection(), lambda agent: agent,
        receipt_path=tmp_path / 'workflow.json', workflow_context=context('none'))
    backend.agent_wrapper = wrapper
    return backend, wrapper, captures, factories, cleanups, closes


def execute(backend, tmp_path):
    return backend.execute(task=ProbeTask('swe-context-sympy-10', 'rel-19484'), run_id='lesson-wiring', source=False,
        memory=None, memory_text=None, work_root=tmp_path / 'work')


def test_new_workflow_guard_refusal_precedes_workspace_or_environment_creation(monkeypatch, tmp_path):
    backend, wrapper, _, factories, cleanups, closes = configured_backend(monkeypatch, tmp_path)
    seen = []
    def refuse(actual, **kwargs):
        seen.append((actual, kwargs))
        raise ValueError('synthetic new-workflow admission refusal')
    monkeypatch.setattr(workflow, 'require_workflow_execution', refuse)
    monkeypatch.setattr(original, 'require_workflow_execution', lambda *a, **k: pytest.fail('old workflow guard selected'))
    with pytest.raises(ValueError, match='synthetic new-workflow admission refusal'):
        execute(backend, tmp_path)
    assert len(seen) == 1 and seen[0][0] is wrapper
    assert seen[0][1]['native_client_id'] == workflow.CLIENT_ID
    assert seen[0][1]['source'] is seen[0][1]['success_capture'] is False
    assert seen[0][1]['memory'] is seen[0][1]['memory_text'] is None
    assert seen[0][1]['diagnostic_idle_seconds'] == 800
    assert not factories and not cleanups and not closes and not (tmp_path / 'work').exists()


def test_backend_executes_identity_build_witness_and_new_projection_dispatch(monkeypatch, tmp_path):
    backend, wrapper, captures, factories, cleanups, closes = configured_backend(monkeypatch, tmp_path)
    native = native_fixtures.RecordingCodex()
    backend.agent_runtime = replace(backend.agent_runtime, agent=native)
    events = []
    monkeypatch.setattr(workflow, 'require_workflow_execution', lambda *a, **k: events.append('new_guard'))
    monkeypatch.setattr(original, 'require_workflow_execution', lambda *a, **k: pytest.fail('old workflow guard selected'))
    monkeypatch.setattr(native_client, 'require_none_client_execution', lambda *a, **k: pytest.fail('legacy NONE gate selected'))
    monkeypatch.setattr(runtime, '_PromptAgent', lambda *a, **k: pytest.fail('legacy prompt wrapper composed'))

    actual_build = workflow.CodexLessonsPublicChallengesWorkflowWrapper.build
    def build(self, agent, composer=None):
        events.append('identity_build')
        assert self is wrapper and agent is native and callable(composer)
        assert composer(agent) is agent
        return actual_build(self, agent, composer)
    monkeypatch.setattr(workflow.CodexLessonsPublicChallengesWorkflowWrapper, 'build', build)

    manager, _ = native_fixtures.workspace(tmp_path / 'witness-workspace')
    from agent_memory_lab.execution.test_first_host_witness import TestFirstHostWitness as HostWitness, test_first_host_witness_spec as witness_spec
    witness = HostWitness(workspace=manager, clock=lambda: 1000.0, frozen_spec=witness_spec())
    def create_witness(position, spec):
        events.append('witness_bound')
        assert spec == witness_spec()
        return witness
    monkeypatch.setattr(fixtures.FakePositionSession, 'create_test_first_host_witness', create_witness, raising=False)
    evidence = object()
    monkeypatch.setattr(fixtures.FakePositionSession, '_last_phase_evidence', evidence, raising=False)
    projected = []
    def projection(actual, **kwargs):
        events.append('new_projection')
        assert actual is evidence and wrapper.host_witness is witness
        projected.append(kwargs)
        return {'status': 'observed', 'scope': 'synthetic dispatch observation only'}
    monkeypatch.setattr(workflow, 'workflow_phase_projection', projection)
    monkeypatch.setattr(original, 'workflow_phase_projection', lambda *a, **k: pytest.fail('old public projection selected'))
    monkeypatch.setattr(review, 'workflow_phase_projection', lambda *a, **k: pytest.fail('legacy review projection selected'))

    result = execute(backend, tmp_path)
    assert result.status == 'completed' and result.target_pass is result.regression_pass is True
    assert result.diagnostics['cleanup_proven'] is True
    assert events == ['new_guard', 'identity_build', 'witness_bound', 'new_projection']
    assert len(projected) == 1
    assert projected[0]['attempt_id'] == 'lesson-wiring-attempt-1'
    assert projected[0]['outer_session_id'] == projected[0]['position_session_id'] == 'session-position-1'
    assert projected[0]['coding_task_id'] == 'rel-19484'
    assert wrapper.host_witness is witness and len(factories) == 1
    assert factories[0]['agent_runtime'].agent.delegate is native
    assert not captures and len(closes) == 1
    assert result.diagnostics['phases'][0]['workflow_shared_phase']['scope'] == 'synthetic dispatch observation only'
    assert result.diagnostics['agent_workflow']['configured']['workflow_id'] == workflow.WORKFLOW_ID
    # The existing fake position supplies a candidate/evaluation without calling
    # its CodingAgent, so this test deliberately makes no native delivery claim.
    assert not native.starts and result.diagnostics['agent_workflow']['application_status'] == 'not_observed'
