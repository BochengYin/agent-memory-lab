from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution import learning_production_source as source_module
from agent_memory_lab.execution.environment_cleanup import EnvironmentCleanupCommand
from agent_memory_lab.execution.learning_diagnostic_supervisor import CandidateCompleted
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationCompleted,
    LearningOperationPhase,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningCaptureReadOnlyWorkspaceLease,
    LearningDiagnosticAttemptRequest,
    LearningPositionOpenFailed,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import probe_policies
from agent_memory_lab.experiment_orchestrator.memory_probe_capture import ProbeSuccessCaptureRequest
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import build_success_capture_prompt
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeEpisode,
    ProbePlan,
    ProbeTask,
)
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.learning_protocol import (
    LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
    LearningPhaseEffort,
)
from agent_memory_lab.models.learning_execution import LearningPartialReason, LearningPartialSubreason
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
from tests.unit.test_learning_evaluation_runner import FakeEvaluator, FakePositionSession
from tests.unit.test_learning_production_adapters import ImmediateDiagnosticOperation
from tests.unit.test_memory_probe_memory import _card


def plan() -> ProbePlan:
    return ProbePlan("runtime-probe", (
        ProbeEpisode("one", ProbeTask("scenario", "source"), ProbeTask("scenario", "target")),
    ), arms=("none", "matched"))


class Agent:
    capabilities = frozenset()
    setup_renderer = None
    agent_session_id = "test-session"

    def __init__(self):
        self.starts, self.phases, self.finalizations = [], [], []

    def start_coding_task_session(self, request):
        self.starts.append(request)
        return self

    def run_agent_phase(self, request, transport):
        self.phases.append(request)
        return "result"

    def finalize(self, request, transport):
        self.finalizations.append(request)
        return "closed"


def test_memory_prompt_reaches_initial_input_and_first_request_exactly_once() -> None:
    agent = Agent()
    wrapper = runtime._PromptAgent(agent, "FROZEN SOURCE EXPERIENCE")
    request = StartCodingTaskSessionRequest("run", "scenario", "target", 1, "PUBLIC TARGET")
    session = wrapper.start_coding_task_session(request)
    initial = agent.starts[0].initial_input
    assert initial.startswith("PUBLIC TARGET\n\n")
    assert initial.count("FROZEN SOURCE EXPERIENCE") == 1
    policies, _ = probe_policies(plan(), False, 1)
    phase = AgentPhaseRequest("attempt-1", request.initial_input, policies.attempt_policy)
    assert session.run_agent_phase(phase, object()) == "result"
    assert agent.phases[0].input_text == initial
    session.run_agent_phase(replace(phase, attempt_id="attempt-2", input_text="FOLLOWUP"), object())
    assert agent.phases[1].input_text == "FOLLOWUP"
    assert request.initial_input == "PUBLIC TARGET"
    assert session.agent_session_id == agent.agent_session_id
    assert session.finalize(FinalizeCodingTaskSessionRequest("target"), object()) == "closed"


def test_prompt_wrapper_rejects_first_request_for_a_different_task() -> None:
    agent = Agent()
    session = runtime._PromptAgent(agent, "MEMORY").start_coding_task_session(
        StartCodingTaskSessionRequest("run", "scenario", "target", 1, "PUBLIC TARGET")
    )
    policies, _ = probe_policies(plan(), False, 1)
    with pytest.raises(ValueError, match="selected task"):
        session.run_agent_phase(
            AgentPhaseRequest("attempt", "UNRELATED FUTURE TARGET", policies.attempt_policy), object()
        )
    assert not agent.phases


@dataclass
class Spec:
    evaluator: object


@dataclass
class AgentRuntime:
    agent: object
    image: object


def fake_backend(monkeypatch, tmp_path, *, passing=(2,), opening_fails=False, close_safe=True,
                 diagnostic_failure=None, opening_error=None, capture_snapshot_pair=None):
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.plan = plan()
    backend.spec = Spec(SimpleNamespace(catalog=object(), evaluator=object()))
    backend.agent_runtime = AgentRuntime(Agent(), SimpleNamespace(image_content_id="sha256:" + "a" * 64))
    backend.profile = SimpleNamespace(model_runtime=SimpleNamespace(
        requested_model_id="model", resolved_model_id="model-exact"
    ))
    scenario = SimpleNamespace(
        scenario_id="probe-scenario", source_revision="revision",
        learning_evaluation_invocation_plan_for_task=lambda _: SimpleNamespace(required_invocation_count=1),
    )
    catalog = SimpleNamespace(content_sha256="b" * 64)
    captures, factories, cleanups, closes = [], [], [], []
    monkeypatch.setattr(runtime, "load_probe_task", lambda *args: scenario)
    monkeypatch.setattr(runtime, "project_probe_catalog", lambda *args: catalog)
    monkeypatch.setattr(runtime, "build_probe_run_plan", lambda *args: SimpleNamespace(
        variant_id="memory-probe-v1", scenario_content_sha256="c" * 64,
        positions=(SimpleNamespace(evaluation_semantic_commitment=FakePositionSession.semantic_commitment()),),
    ))
    monkeypatch.setattr(runtime, "learning_run_plan_payload", lambda _: {})
    monkeypatch.setattr(runtime, "ExecutionEvaluatorCatalogBinding", lambda **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(runtime, "LearningRunEnvironmentRequest", lambda **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(runtime, "build_learning_gateway_phase_profiles", lambda _: object())

    class EnvironmentRuntime:
        def __init__(self, spec):
            pass

        def create_learning(self, request):
            request.register_environment_cleanup(EnvironmentCleanupCommand("cleanup", ("/bin/true",)))
            return object()

    monkeypatch.setattr(runtime, "ProductionDockerExecutionEnvironmentRuntime", EnvironmentRuntime)

    class Factory:
        def __init__(self, **kwargs):
            factories.append(kwargs)
            kwargs["work_root"].mkdir()

        def open_position(self, request):
            if opening_error is not None:
                raise opening_error
            if opening_fails:
                raise RuntimeError("private setup detail must not be reported")
            session = FakePositionSession(request, ("a" * 64, "b" * 64))
            evaluator = FakeEvaluator({(1, attempt) for attempt in passing})

            def capture(value):
                captures.append(value)
                before, after = (capture_snapshot_pair or (
                    value.read_only_workspace_lease.candidate_tree_sha256,
                    value.read_only_workspace_lease.candidate_tree_sha256,
                ))
                return SimpleNamespace(
                    candidate_tree_before_sha256=before,
                    candidate_tree_after_sha256=after,
                )

            def close(lifecycle):
                closes.append(lifecycle)
                names = ("agent_write_grant_revoked", "agent_process_stopped", "agent_process_reaped",
                         "agent_streams_drained", "finalization_completed", "memory_cleanup_completed",
                         "environment_closed", "credential_state_destroyed", "isolation_proven")
                return SimpleNamespace(**dict.fromkeys(names, close_safe))

            session.start_diagnostic_operation = lambda request: ImmediateDiagnosticOperation(
                session.run_diagnostic_attempt(request)
            )
            session.start_evaluation_operation = evaluator.evaluate
            session.start_capture_operation = capture
            session.start_close_operation = close
            return session

        def probe_memory_scope_root(self, _):
            return tmp_path

    monkeypatch.setattr(runtime, "ProductionLearningPositionSourceFactory", Factory)

    class DiagnosticSupervisor:
        def supervise(self, operation, **kwargs):
            assert type(operation) is runtime.ProductionLearningDiagnosticHandleAdapter
            if diagnostic_failure is not None:
                return diagnostic_failure
            candidates = []
            operation.start_async(SimpleNamespace(candidate_completed=candidates.append))
            assert len(candidates) == 1
            return CandidateCompleted(candidates[0], "clock", 0, 1, 100, 90, ())

    class OperationSupervisor:
        def supervise(self, operation, **kwargs):
            return LearningOperationCompleted(kwargs["phase"], operation, "clock", 0, 1, 100)

    monkeypatch.setattr(runtime, "LearningDiagnosticSupervisor", DiagnosticSupervisor)
    monkeypatch.setattr(runtime, "LearningOperationSupervisor", OperationSupervisor)
    monkeypatch.setattr(runtime, "read_success_capture", lambda *args, **kwargs: _card(
        memory_id=kwargs["memory_id"], source_task_id=kwargs["source_task_id"],
        source_revision=kwargs["source_revision"], source_outcome=kwargs["source_outcome"],
    ))

    def cleanup(commands, **kwargs):
        cleanups.append((commands, kwargs))
        return SimpleNamespace(continuation_safe=True)

    monkeypatch.setattr(runtime, "execute_environment_cleanup_commands", cleanup)
    return backend, captures, factories, cleanups, closes


@pytest.mark.parametrize("case", [
    "typed", "lookalike", "subclass", "string_reason", "wrong_enum",
    "string_subreason", "wrong_subreason_enum", "non_environment_reason",
])
def test_position_open_diagnostics_export_only_exact_allowlisted_enums(
    monkeypatch, tmp_path, capsys, case,
):
    reason = LearningPartialReason.POSITION_ENVIRONMENT_OPEN_FAILED
    subreason = LearningPartialSubreason.CREDENTIAL_MATERIALIZATION_FAILED
    expected = {"position_open_failure_code": reason.value,
                "position_environment_open_failure_reason": subreason.value}

    class UntrustedSubclass(LearningPositionOpenFailed):
        def __str__(self):
            raise AssertionError("must not format arbitrary exception contents")

    error = LearningPositionOpenFailed(
        reason, position_environment_open_failure_reason=subreason,
    )
    if case == "lookalike":
        error = RuntimeError("private exception payload")
        error.failure_code = reason
        error.position_environment_open_failure_reason = subreason
        expected = {}
    elif case == "subclass":
        error = UntrustedSubclass(reason, position_environment_open_failure_reason=subreason)
        expected = {}
    elif case == "string_reason":
        error.failure_code = "private exception payload"
        expected = {}
    elif case == "wrong_enum":
        error.failure_code = LearningPartialReason.DIAGNOSTIC_INFRASTRUCTURE_FAILURE
        expected = {}
    elif case == "string_subreason":
        error.position_environment_open_failure_reason = "private exception payload"
        expected = {"position_open_failure_code": reason.value}
    elif case == "wrong_subreason_enum":
        error.position_environment_open_failure_reason = LearningPartialSubreason.DIAGNOSTIC_NO_PROGRESS_TIMEOUT
        expected = {"position_open_failure_code": reason.value}
    elif case == "non_environment_reason":
        error.failure_code = LearningPartialReason.POSITION_WORKSPACE_MATERIALIZATION_FAILED
        expected = {"position_open_failure_code": error.failure_code.value}
    error.args = ("private exception payload",)
    error.__cause__ = RuntimeError("private cause payload")
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path, opening_error=error)
    result = backend.execute(task=plan().episodes[0].target, run_id="probe-run", source=False,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed"
    assert {key: result.diagnostics[key] for key in expected} == expected
    exported = {key: value for key, value in result.diagnostics.items()
                if key in ("position_open_failure_code", "position_environment_open_failure_reason")}
    assert exported == expected
    output = capsys.readouterr().out
    artifact = (tmp_path / "work" / "telemetry.json").read_text()
    assert "private exception payload" not in output + artifact
    assert "private cause payload" not in output + artifact
    for value in expected.values():
        assert value in output and value in artifact


@pytest.mark.parametrize("passing", ((1,), (2,), ()))
def test_runtime_captures_only_successful_source_and_keeps_low_effort(
    monkeypatch, tmp_path, passing,
) -> None:
    backend, captures, factories, cleanups, _ = fake_backend(monkeypatch, tmp_path, passing=passing)
    result = backend.execute(task=plan().episodes[0].source, run_id="probe-run", source=True,
                             memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed"
    assert result.target_pass is bool(passing)
    assert bool(captures) is bool(passing)
    assert result.diagnostics["cleanup_proven"] is True
    assert result.diagnostics["exposure_status"] == "not_assigned"
    assert not cleanups
    assert factories[0]["probe_mode"] is True
    assert "probe_codex_cli_version" not in factories[0]
    assert factories[0]["learning_policies"].learning_policy.diagnostic.effort is LearningPhaseEffort.LOW
    assert all(item["requested_effort"] == "low" for item in result.diagnostics["attempts"])
    assert "candidate_snapshot_sha256" in result.diagnostics["attempts"][0]
    if passing:
        assert type(captures[0]) is ProbeSuccessCaptureRequest
        assert captures[0].phase_policy.effort is LearningPhaseEffort.LOW
        assert result.card.source_outcome == ("first_try_success" if passing == (1,) else "success_after_failure")
        assert "target hidden" not in captures[0].input_text


def test_successful_source_can_defer_capture_to_independent_writer(monkeypatch, tmp_path) -> None:
    backend, captures, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(2,))
    backend.success_capture = False
    result = backend.execute(task=plan().episodes[0].source, run_id="deferred-source", source=True,
                             memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed" and result.target_pass and result.regression_pass
    assert len(result.diagnostics["attempts"]) == 2
    assert result.card is None and not captures
    assert result.diagnostics["success_capture"] is False
    assert result.diagnostics["cleanup_proven"] is True


@pytest.mark.parametrize("passing", ((1,), (2,), ()))
def test_v2_capture_uses_success_only_source_session_and_caller_owned_identity(
    monkeypatch, tmp_path, passing,
):
    import json
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
        CAPTURE_SCHEMA_V2, MEMORY_SCHEMA_V2, TransferableLessonMemory,
    )
    from tests.unit.test_memory_probe_memory_v2 import CONTENT

    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=passing)
    backend.capture_format = "transferable-lesson-v2"
    (tmp_path / "capture.json").write_text(json.dumps({"schema": CAPTURE_SCHEMA_V2, **CONTENT}))
    result = backend.execute(task=plan().episodes[0].source, run_id="v2-source", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")

    assert result.status == "completed" and result.target_pass is bool(passing)
    assert result.diagnostics["capture_format"] == "transferable-lesson-v2"
    assert bool(captures) is bool(passing)
    assert result.diagnostics["cleanup_proven"] is True
    if passing:
        assert type(result.card) is TransferableLessonMemory
        assert result.card.memory_id == "v2-source-memory"
        assert result.card.source_task_id == "source" and result.card.source_revision == "revision"
        assert result.card.source_outcome == (
            "first_try_success" if passing == (1,) else "success_after_failure")
        assert CAPTURE_SCHEMA_V2 in captures[0].input_text
        assert "future, unknown task" in captures[0].input_text
        assert captures[0].phase_policy.effort is LearningPhaseEffort.LOW
        assert captures[0].read_only_workspace_lease.candidate_tree_sha256 == (
            result.diagnostics["attempts"][-1]["evaluated_snapshot_sha256"])
        assert result.diagnostics["capture_candidate_unchanged"] is True
        assert result.diagnostics["capture_card"] == {
            "schema": MEMORY_SCHEMA_V2, "memory_id": result.card.memory_id,
            "content_sha256": result.card.content_sha256,
            "source_task_id": "source", "source_revision": "revision",
        }
    else:
        assert result.card is None and "capture_card" not in result.diagnostics


@pytest.mark.parametrize("capture_format", runtime.CAPTURE_FORMATS)
@pytest.mark.parametrize("snapshots", (("a" * 64, "d" * 64), ("d" * 64, "d" * 64)))
def test_success_capture_rejects_changed_or_wrong_candidate_before_card_admission(
    monkeypatch, tmp_path, capture_format, snapshots,
):
    backend, captures, _, _, _ = fake_backend(
        monkeypatch, tmp_path, passing=(1,), capture_snapshot_pair=snapshots)
    backend.capture_format = capture_format
    reads = []
    monkeypatch.setattr(runtime, "read_success_capture", lambda *a, **kw: reads.append(kw))
    monkeypatch.setattr(runtime, "read_transferable_capture", lambda *a, **kw: reads.append(kw))
    result = backend.execute(task=plan().episodes[0].source, run_id="bad-capture", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed" and result.card is None
    assert result.failure_reason == "capture_validation_failed"
    assert captures and not reads
    assert result.diagnostics["capture_candidate_unchanged"] is False
    assert result.diagnostics["cleanup_proven"] is True


@pytest.mark.parametrize("capture_format", (None, "v2", True, "transferable-lesson-v3"))
def test_unknown_capture_format_stops_before_workspace_or_actor(
    monkeypatch, tmp_path, capture_format,
):
    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.capture_format = capture_format
    with pytest.raises(ValueError, match="capture format"):
        backend.execute(task=plan().episodes[0].source, run_id="unknown-capture", source=True,
            memory=None, memory_text=None, work_root=tmp_path / "work")
    assert not factories and not captures and not (tmp_path / "work").exists()


def test_v2_card_target_exposure_uses_validated_payload_free_events(monkeypatch, tmp_path):
    from tests.unit.test_memory_probe_memory_v2 import card
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt

    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    lesson = card()
    body = render_lessons_prompt((lesson,), "normalize_path")
    result = backend.execute(task=plan().episodes[0].target, run_id="v2-target", source=False,
        memory=lesson, memory_text=body, work_root=tmp_path / "work")
    assert result.status == "completed" and result.exposed is True
    assert result.card is None and not captures
    assert [e["event_type"] for e in result.diagnostics["events"]] == [
        "memory_selected", "memory_exposed"]
    for event in result.diagnostics["events"]:
        assert event["content_sha256"] == lesson.content_sha256
        assert event["memory_id"] == lesson.memory_id and event["task_id"] == "target"
        assert "invariant" not in event and "concepts" not in event


@pytest.mark.parametrize("source", (True, False))
def test_new_memory_native_client_uses_its_own_execution_gate(monkeypatch, tmp_path, source):
    import json
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as old_client
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_memory as memory_client
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import CAPTURE_SCHEMA_V2
    from tests.unit.test_memory_probe_memory_v2 import CONTENT

    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.plan = replace(backend.plan, reader_effort="medium", source_effort="medium")
    backend.runtime = SimpleNamespace(agents=(SimpleNamespace(
        coding_agent_id="codex", image=backend.agent_runtime.image),))
    backend.native_client_id = memory_client.CLIENT_ID
    backend.success_capture = source
    backend.capture_format = "transferable-lesson-v2" if source else "original-card-v1"
    if source:
        (tmp_path / "capture.json").write_text(json.dumps({"schema": CAPTURE_SCHEMA_V2, **CONTENT}))
    monkeypatch.setattr(old_client, "require_none_client_execution",
        lambda *a, **kw: pytest.fail("new memory client must not enter the old NONE gate"))
    actual_gate, calls = memory_client.require_memory_client_execution, []

    def observe_gate(task, **kwargs):
        calls.append((task, kwargs))
        return actual_gate(task, **kwargs)

    monkeypatch.setattr(memory_client, "require_memory_client_execution", observe_gate)
    task = ProbeTask("swe-context-sympy-10", "exp-19487" if source else "rel-19484")
    result = backend.execute(task=task, run_id="native-memory", source=source,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed" and result.target_pass is True
    assert len(calls) == 1 and calls[0][0] == task
    assert calls[0][1]["source"] is source
    assert calls[0][1]["capture_format"] == backend.capture_format
    assert bool(captures) is source
    assert (result.card is not None) is source
    assert factories[0]["probe_codex_cli_version"] == "0.159.1"


def test_optional_source_wrapper_receives_exact_dynamic_run_filter_before_wrapping(monkeypatch, tmp_path):
    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    guard = RejectingExactValueRunRecordSecretFilter()
    monkeypatch.setattr(runtime, "RejectingExactValueRunRecordSecretFilter", lambda: guard)
    calls = []

    class SourceWrapper:
        source_only = True

        def bind_secret_filter(self, value):
            assert value is guard
            calls.append("bind")

        def __call__(self, agent):
            assert calls == ["bind", "materialize"]
            with pytest.raises(RuntimeError):
                guard.reject_bytes(b"dynamic-owned-source-secret")
            calls.append("wrap")
            return agent

    class EnvironmentRuntime:
        def __init__(self, spec):
            pass

        def create_learning(self, request):
            assert request.register_secret_values.__self__ is guard
            assert request.register_owned_secret_values.__self__ is guard
            request.register_secret_values(("dynamic-owned-source-secret",))
            request.register_environment_cleanup(EnvironmentCleanupCommand("cleanup", ("/bin/true",)))
            calls.append("materialize")
            return object()

    monkeypatch.setattr(runtime, "ProductionDockerExecutionEnvironmentRuntime", EnvironmentRuntime)
    backend.agent_wrapper = SourceWrapper()
    result = backend.execute(task=plan().episodes[0].source, run_id="bound-source", source=True,
                             memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed"
    assert calls == ["bind", "materialize", "wrap"]
    assert factories[0]["agent_runtime"].agent is backend.agent_runtime.agent
    assert result.diagnostics["cleanup_proven"] is True


def test_source_only_wrapper_rejects_target_before_environment_or_wrapper_binding(monkeypatch, tmp_path):
    backend, captures, factories, _, closes = fake_backend(monkeypatch, tmp_path, passing=(1,))
    calls = []

    class SourceWrapper:
        source_only = True

        def bind_secret_filter(self, value):
            calls.append("bind")

        def __call__(self, agent):
            calls.append("wrap")
            return agent

    class ForbiddenEnvironment:
        def __init__(self, spec):
            pytest.fail("target tracing must be rejected before environment creation")

    backend.agent_wrapper = SourceWrapper()
    monkeypatch.setattr(runtime, "ProductionDockerExecutionEnvironmentRuntime", ForbiddenEnvironment)
    result = backend.execute(task=plan().episodes[0].target, run_id="wrong-role", source=False,
                             memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed"
    assert result.failure_reason == "setup_failed"
    assert result.diagnostics["exception_type"] == "ValueError"
    assert not calls and not factories and not captures and not closes


def test_existing_callable_agent_wrapper_needs_no_filter_binding_protocol(monkeypatch, tmp_path):
    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    wrapped = []
    backend.agent_wrapper = lambda agent: wrapped.append(agent) or agent
    result = backend.execute(task=plan().episodes[0].target, run_id="ordinary-wrapper", source=False,
                             memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed"
    assert wrapped == [backend.agent_runtime.agent]
    assert factories[0]["agent_runtime"].agent is backend.agent_runtime.agent


def test_target_receives_frozen_memory_but_never_captures(monkeypatch, tmp_path) -> None:
    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    result = backend.execute(task=plan().episodes[0].target, run_id="target-run", source=False,
                             memory=_card(), memory_text="FROZEN", work_root=tmp_path / "work")
    assert result.status == "completed"
    assert result.card is None and not captures
    assert type(factories[0]["agent_runtime"].agent) is runtime._PromptAgent
    assert result.exposed is True
    assert result.diagnostics["exposure_status"] == "confirmed"
    assert [event["event_type"] for event in result.diagnostics["events"]] == [
        "memory_selected", "memory_exposed",
    ]


@pytest.mark.parametrize("with_memory", (False, True))
def test_qualified_environment_hint_reaches_target_equally_and_overrides_legacy_python39(
    monkeypatch, tmp_path, with_memory,
):
    from tools.rsi_memory_study.task_environment import PUBLIC_SOLVER_HINT

    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.public_solver_hint = PUBLIC_SOLVER_HINT
    result = backend.execute(task=ProbeTask("swe-context-xarray-attrs-2", "rel-7220"),
        run_id="qualified-hint", source=False, memory=_card() if with_memory else None,
        memory_text="FROZEN" if with_memory else None, work_root=tmp_path / "work")
    assert result.status == "completed"
    agent, texts = factories[0]["agent_runtime"].agent, []
    while type(agent) is runtime._PromptAgent:
        texts.append(agent.memory_text)
        agent = agent.delegate
    assert texts.count(PUBLIC_SOLVER_HINT) == 1
    assert not any("Python 3.9" in text or "python3.9" in text for text in texts)


@pytest.mark.parametrize("scenario_id", ("swe-context-sympy-10", "swe-context-django-16"))
def test_unqualified_historical_environment_keeps_original_python39_hint(monkeypatch, tmp_path, scenario_id):
    backend, _, factories, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    backend.runtime = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id="codex",
        image=SimpleNamespace(image_content_id="sha256:" + "d" * 64)),))
    result = backend.execute(task=ProbeTask(scenario_id, "old-task"),
        run_id="historical-hint", source=False, memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed"
    hint = factories[0]["agent_runtime"].agent.memory_text
    assert "The diagnostic solver image provides Python 3.9" in hint
    assert ("python3.9 tests/runtests.py" if "django" in scenario_id else "python3.9 -m pytest") in hint


@pytest.mark.parametrize("opening_fails", (True, False))
def test_runtime_executes_registered_cleanup_commands_without_claiming_success(
    monkeypatch, tmp_path, opening_fails,
) -> None:
    backend, _, _, cleanups, _ = fake_backend(
        monkeypatch, tmp_path, opening_fails=opening_fails, close_safe=False,
    )
    result = backend.execute(task=plan().episodes[0].source, run_id="source-run", source=True,
                             memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed"
    assert len(cleanups) == 1
    commands, kwargs = cleanups[0]
    assert type(commands[0]) is EnvironmentCleanupCommand
    assert kwargs["resolved_timeout_seconds"] == 30
    assert result.diagnostics["cleanup_proven"] is False
    assert result.diagnostics["emergency_cleanup_continuation_safe"] is True
    assert "private setup detail" not in str(result.diagnostics)


def test_failed_diagnostic_retains_unknown_exposure_and_passes_lifecycle_to_close(
    monkeypatch, tmp_path,
) -> None:
    lifecycle = object()
    backend, _, _, _, closes = fake_backend(
        monkeypatch, tmp_path, diagnostic_failure=SimpleNamespace(lifecycle=lifecycle),
    )
    result = backend.execute(task=plan().episodes[0].target, run_id="target-run", source=False,
                             memory=_card(), memory_text="FROZEN", work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed"
    assert result.exposed is False
    assert result.diagnostics["exposure_status"] == "unknown"
    assert closes == [lifecycle]


def test_second_failed_diagnostic_does_not_reuse_first_gateway_counters(monkeypatch, tmp_path):
    backend, captures, _, _, closes = fake_backend(monkeypatch, tmp_path, passing=())
    successful_supervisor = runtime.LearningDiagnosticSupervisor()
    lifecycle = object()
    observed_positions = []

    def prior_seal(position):
        observed_positions.append(position)
        return {"status": "observed", "content_sha256": "d" * 64,
                "input_tokens": 100, "output_tokens": 20, "model_request_count": 2}

    class FirstCandidateThenFailure:
        calls = 0

        def supervise(self, operation, **kwargs):
            FirstCandidateThenFailure.calls += 1
            if FirstCandidateThenFailure.calls == 1:
                return successful_supervisor.supervise(operation, **kwargs)
            return SimpleNamespace(lifecycle=lifecycle)

    monkeypatch.setattr(runtime, "LearningDiagnosticSupervisor", FirstCandidateThenFailure)
    monkeypatch.setattr(runtime, "_observed_gateway_runtime", prior_seal)
    result = backend.execute(task=plan().episodes[0].source, run_id="second-phase-failure", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    phases = [phase for phase in result.diagnostics["phases"] if phase["stage"] == "diagnostic"]
    assert len(phases) == 2
    assert phases[0]["gateway_runtime"]["input_tokens"] == 100
    assert phases[1]["gateway_runtime"] == {
        "status": "unavailable", "reason": "diagnostic_not_completed",
    }
    assert len(observed_positions) == 1
    assert result.status == "infrastructure_failed"
    assert result.diagnostics["cleanup_proven"] is True
    assert not captures and closes == [lifecycle]


def test_successful_diagnostic_and_capture_keep_separate_gateway_counters(monkeypatch, tmp_path):
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    observations = iter([
        {"status": "observed", "input_tokens": 100, "output_tokens": 20, "model_request_count": 2},
        {"status": "observed", "input_tokens": 30, "output_tokens": 5, "model_request_count": 1},
    ])
    monkeypatch.setattr(runtime, "_observed_gateway_runtime", lambda position: next(observations))
    result = backend.execute(task=plan().episodes[0].source, run_id="capture-usage", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    phases = [phase for phase in result.diagnostics["phases"] if "gateway_runtime" in phase]
    assert result.status == "completed" and result.card is not None
    assert [(phase["stage"], phase["gateway_runtime"]["input_tokens"]) for phase in phases] == [
        ("diagnostic", 100), ("capture", 30),
    ]


def _timing_delivery(observation):
    return SimpleNamespace(
        spec=object(), event_stage="after_related_failure", prompt_suffix="public check protocol",
        build_profile=lambda profile: profile, observe=lambda position: observation,
    )


@pytest.mark.parametrize("status,exposed", (("intervention_error", True), ("unknown", None)))
@pytest.mark.parametrize("diagnostic_completed", (True, False))
def test_invalid_timing_takes_precedence_without_losing_exposure_or_stop_proof(
    monkeypatch, tmp_path, status, exposed, diagnostic_completed,
) -> None:
    lifecycle = object()
    backend, captures, _, _, closes = fake_backend(monkeypatch, tmp_path, passing=(1,),
        diagnostic_failure=None if diagnostic_completed else SimpleNamespace(lifecycle=lifecycle))
    observation = {"status": status, "exposed": exposed, "error": "input_history_anchor_changed"}
    result = backend.execute(task=plan().episodes[0].target, run_id="timing-failure", source=False,
        memory=_card(), memory_text="FROZEN", work_root=tmp_path / "work",
        delivery=_timing_delivery(observation))
    assert result.status == "infrastructure_failed"
    assert result.failure_reason == "memory_delivery_invalid"
    assert result.exposed is (exposed is True)
    assert result.diagnostics["delivery"] == observation
    assert result.diagnostics["exposure_status"] == ("confirmed" if exposed else "unknown")
    assert [event["event_type"] for event in result.diagnostics["events"]] == (
        ["memory_selected", "memory_exposed"] if exposed else ["memory_selected"])
    assert result.target_pass is None and result.regression_pass is None
    assert not result.diagnostics["attempts"] and not captures
    assert closes == [None if diagnostic_completed else lifecycle]
    assert result.diagnostics["cleanup_proven"] is True


def test_valid_forwarding_remains_observed_if_diagnostic_later_fails(monkeypatch, tmp_path) -> None:
    lifecycle = object()
    backend, _, _, _, closes = fake_backend(monkeypatch, tmp_path,
        diagnostic_failure=SimpleNamespace(lifecycle=lifecycle))
    result = backend.execute(task=plan().episodes[0].target, run_id="post-exposure-failure", source=False,
        memory=_card(), memory_text="FROZEN", work_root=tmp_path / "work",
        delivery=_timing_delivery({"status": "forwarded", "exposed": True}))
    assert result.failure_reason == "diagnostic_failed"
    assert result.exposed is True
    assert result.diagnostics["exposure_status"] == "confirmed"
    assert closes == [lifecycle]


def test_valid_untriggered_timing_keeps_evaluable_task_and_explicit_exposure_state(monkeypatch, tmp_path) -> None:
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    result = backend.execute(task=plan().episodes[0].target, run_id="untriggered", source=False,
        memory=_card(), memory_text="FROZEN", work_root=tmp_path / "work",
        delivery=_timing_delivery({"status": "not_triggered", "exposed": False}))
    assert result.status == "completed"
    assert result.target_pass is True and result.regression_pass is True
    assert result.exposed is False
    assert result.diagnostics["exposure_status"] == "not_triggered"
    assert [event["event_type"] for event in result.diagnostics["events"]] == ["memory_selected"]


def test_successful_timing_records_exactly_one_exposure_event(monkeypatch, tmp_path) -> None:
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    result = backend.execute(task=plan().episodes[0].target, run_id="timing-success", source=False,
        memory=_card(), memory_text="FROZEN", work_root=tmp_path / "work",
        delivery=_timing_delivery({"status": "forwarded", "exposed": True}))
    assert result.status == "completed" and result.exposed is True
    assert [event["event_type"] for event in result.diagnostics["events"]] == ["memory_selected", "memory_exposed"]


def test_runtime_exception_evidence_contains_only_code_locations(monkeypatch, tmp_path) -> None:
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path)
    def failing_loader(*_):
        private_local = "sensitive-local-value"
        raise AttributeError("sensitive-exception-message")
    monkeypatch.setattr(runtime, "load_probe_task", failing_loader)
    result = backend.execute(task=plan().episodes[0].target, run_id="diagnose-failure", source=False,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.diagnostics["exception_type"] == "AttributeError"
    frames = result.diagnostics["exception_frames"]
    assert frames[-1]["function"] == "failing_loader"
    assert frames[-1]["file"] == "test_memory_probe_runtime.py"
    assert all(set(frame) == {"file", "function", "line"} for frame in frames)
    assert all(type(frame["line"]) is int and frame["line"] > 0 for frame in frames)
    assert "sensitive" not in str(result.diagnostics)
    assert len(frames) <= 24


def test_production_source_passes_explicit_probe_effort_and_rejects_legacy_success_capture(
    monkeypatch,
) -> None:
    policies, learning = probe_policies(plan(), True, 1)
    source = object.__new__(source_module.ProductionLearningPositionSource)
    source._owner = SimpleNamespace(_probe_mode=True)
    source._request = SimpleNamespace(task_position=1)
    source._policies, source._learning_policies = policies, learning
    source._pause_signal, source._task_environment = Event(), object()
    source._closed = False
    source._memory_sha256 = lambda: "a" * 64
    source._session = Agent()
    monkeypatch.setattr(source_module, "DockerLearningDiagnosticOperation", lambda **kwargs: kwargs)
    monkeypatch.setattr(source_module, "DockerLearningCaptureOperation", lambda **kwargs: kwargs)
    diagnostic = LearningDiagnosticAttemptRequest("attempt", 1, 1, None, learning.learning_policy.diagnostic)
    opened = source.start_diagnostic_operation(diagnostic)
    assert opened["phase_request"].probe_effort is LearningPhaseEffort.LOW
    candidate = FakePositionSession(
        SimpleNamespace(task_position=1, prior_memory_state_sha256=None), ("a" * 64,)
    ).run_diagnostic_attempt(diagnostic)
    evaluation = FakeEvaluator({(1, 1)}).evaluate(candidate)
    capture = ProbeSuccessCaptureRequest(
        "capture", evaluation, learning.learning_policy.capture,
        LearningCaptureReadOnlyWorkspaceLease(
            LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID, "capture-read-only-lease:capture",
            "capture-read-only-enforcement:capture", "capture", 1, "session", "a" * 64, True, True,
        ),
        build_success_capture_prompt(output_path="/memory/capture.json", source_outcome="first_try_success"),
    )
    opened = source.start_capture_operation(capture)
    assert opened["phase_request"].probe_effort is LearningPhaseEffort.LOW
    source._owner._probe_mode = False
    assert source.start_diagnostic_operation(diagnostic)["phase_request"].probe_effort is None
    with pytest.raises(ValueError, match="restricted"):
        source.start_capture_operation(capture)
    with pytest.raises(ValueError, match="passing"):
        replace(capture, evaluation=FakeEvaluator(set()).evaluate(candidate))
