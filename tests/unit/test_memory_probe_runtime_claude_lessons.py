"""The new reader must use its explicit delivery proof, including for NONE."""
import pytest
from types import SimpleNamespace

from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from tests.unit.test_memory_probe_runtime import fake_backend


@pytest.mark.parametrize("observed", [True, False])
def test_new_reader_checks_typed_delivery_before_formal_evaluation(monkeypatch, tmp_path, observed):
    from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lessons as client
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import ClaudeLessonDelivery

    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.native_client_id = "claude2185-lessons-v1"
    backend.success_capture = False
    backend.diagnostic_idle_seconds = 800
    gates = []
    monkeypatch.setattr(client, "require_runtime", lambda *a, **k: gates.append("runtime"))
    monkeypatch.setattr(client, "require_execution", lambda *a, **k: gates.append("execution"))

    class Wrapper:
        claude_lesson_client_id = "claude2185-lessons-v1"

        def __init__(self):
            self.wrapped = None

        def __call__(self, agent):
            self.wrapped = agent
            return agent

        def metadata(self):
            return {"application_status": "fixture-paired-receipt"}

    wrapper = Wrapper()
    backend.agent_wrapper = wrapper
    delivery = ClaudeLessonDelivery(None)
    monkeypatch.setattr(ClaudeLessonDelivery, "build_profile", lambda self, profile: profile)
    monkeypatch.setattr(ClaudeLessonDelivery, "observe", lambda self, position: {
        "status": "not_assigned", "assigned": False, "exposed": False})
    checks = []

    def validate(self, value):
        checks.append(value)
        return observed

    monkeypatch.setattr(ClaudeLessonDelivery, "validate_observation", validate)
    outcome = backend.execute(task=runtime.ProbeTask("scenario", "target"), run_id="run",
        source=False, memory=None, memory_text=None, work_root=tmp_path / "work", delivery=delivery)
    assert gates == ["runtime", "execution"]
    assert len(checks) == 1
    assert factories[0]["agent_runtime"].agent is wrapper.wrapped
    assert not isinstance(factories[0]["agent_runtime"].agent, runtime._PromptAgent)
    assert outcome.diagnostics["claude_lesson_input"]["application_status"] == "fixture-paired-receipt"
    if observed:
        assert outcome.status == "completed"
        assert len(outcome.diagnostics["attempts"]) == 1
    else:
        assert outcome.status == "infrastructure_failed"
        assert outcome.failure_reason == "memory_delivery_invalid"
        assert outcome.diagnostics["attempts"] == []


def test_new_reader_rejects_execution_before_constructing_workspace(monkeypatch, tmp_path):
    from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lessons as client

    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path)
    backend.native_client_id = "claude2185-lessons-v1"
    backend.success_capture = False
    backend.diagnostic_idle_seconds = 800
    monkeypatch.setattr(client, "require_runtime", lambda *a, **k: None)

    def reject(*a, **k):
        raise ValueError("unadmitted reader input")

    monkeypatch.setattr(client, "require_execution", reject)
    work = tmp_path / "not-created"
    with pytest.raises(ValueError, match="unadmitted reader input"):
        backend.execute(task=runtime.ProbeTask("scenario", "target"), run_id="run",
            source=False, memory=None, memory_text=None, work_root=work)
    assert not work.exists()
    assert factories == []


def test_marked_reader_profile_cannot_execute_without_finite_client(monkeypatch, tmp_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import CLIENT_MARKER
    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path)
    backend.profile.sidecar_program = SimpleNamespace(server_source=CLIENT_MARKER + 'body')
    backend.native_client_id = None
    with pytest.raises(ValueError, match="separately admitted reader client"):
        backend.execute(task=runtime.ProbeTask("scenario", "target"), run_id="run",
            source=False, memory=None, memory_text=None, work_root=tmp_path / "not-created")
    assert factories == []
