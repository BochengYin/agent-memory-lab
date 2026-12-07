from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.pandas_goal_control import PandasGoalControl, _GoalAgent
from agent_memory_lab.experiment_orchestrator.pandas_goal_trace import GoalTraceRecorder
from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.models.agent import AgentPhaseRequest, StartCodingTaskSessionRequest
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
from tests.unit.test_memory_probe_runtime import Agent, fake_backend, plan
from tests.unit.test_learning_evaluation_runner import FakePositionSession
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import probe_policies


def control(tmp_path):
    now = [100.0]
    budget = {"status": "observed", "request_limit_reached": False,
              "wall_time_limit_reached": False, "forwarded_model_requests": 0}
    goal = PandasGoalControl(GoalTraceRecorder(tmp_path / "trace"),
                            clock=lambda: now[0], observe=lambda _: dict(budget))
    goal.start(RejectingExactValueRunRecordSecretFilter())
    return goal, now, budget


def test_total_budget_reserves_evaluation_and_cleanup_and_stops_before_new_turn(tmp_path):
    goal, now, _ = control(tmp_path)
    now[0] += 3000
    assert goal.begin_turn(1, None, 600) == 120
    now[0] += 121
    assert goal.begin_turn(2, None, 600) is None
    assert goal.stop_reason == "total_wall_reservation"
    assert goal.budget_outcome(ProbeExecution("completed", False, True)).target_pass is None


def test_unobserved_budget_fails_closed_and_evaluation_reserves_close(tmp_path):
    goal, now, budget = control(tmp_path)
    budget["status"] = "unknown"
    with pytest.raises(ValueError, match="budget evidence unavailable"):
        goal.begin_turn(1, None, 600)
    now[0] += 3400
    assert goal.evaluation_timeout(180) == 20
    now[0] += 20
    assert goal.evaluation_timeout(180) is None


def test_cumulative_request_budget_is_normal_stop_without_claiming_new_patch_verdict(tmp_path):
    goal, _, budget = control(tmp_path)
    assert goal.begin_turn(1, None, 600) == 600
    budget.update(request_limit_reached=True, forwarded_model_requests=120)
    goal.observe(None)
    outcome = goal.diagnostic_stopped(ProbeExecution("infrastructure_failed"))
    assert outcome.status == "budget_exhausted"
    assert outcome.failure_reason == "model_request_limit"
    assert outcome.target_pass is None and outcome.regression_pass is None


def test_cache_requires_identical_tree_and_semantics_and_never_reuses_infra(tmp_path):
    goal, _, _ = control(tmp_path)
    candidate = SimpleNamespace(evaluator_snapshot_tree_sha256="a" * 64,
                                semantic_commitment=FakePositionSession.semantic_commitment())
    evaluation = SimpleNamespace(infrastructure_failure=False,
                                evaluator_snapshot_tree_sha256="a" * 64)
    goal.remember_evaluation(candidate, evaluation)
    assert goal.cached_evaluation(candidate) is evaluation
    assert goal.cached_evaluation(SimpleNamespace(**{**vars(candidate),
        "evaluator_snapshot_tree_sha256": "b" * 64})) is None
    assert goal.cached_evaluation(SimpleNamespace(**{**vars(candidate),
        "semantic_commitment": replace(candidate.semantic_commitment,
                                       invocation_plan_sha256="b" * 64)})) is None
    with pytest.raises(ValueError, match="frozen candidate"):
        goal.remember_evaluation(candidate, SimpleNamespace(infrastructure_failure=False,
            evaluator_snapshot_tree_sha256="b" * 64))


def test_goal_prompt_composes_with_environment_prompt_and_reaches_continuations(tmp_path):
    goal, _, _ = control(tmp_path)
    agent = Agent()
    wrapped = _GoalAgent(runtime._PromptAgent(agent, "OFFLINE ENVIRONMENT"), goal)
    session = wrapped.start_coding_task_session(
        StartCodingTaskSessionRequest("run", "scenario", "task", 1, "PUBLIC TASK"))
    policies, _ = probe_policies(plan(), True, 1)
    goal.begin_turn(1, None, 600)
    request = AgentPhaseRequest("attempt-1", "PUBLIC TASK", policies.attempt_policy)
    session.run_agent_phase(request, object())
    assert agent.phases[0].input_text.count("Persistent task goal:") == 1
    assert "OFFLINE ENVIRONMENT" in agent.phases[0].input_text
    goal.begin_turn(2, None, 600)
    goal.last_reused = True
    session.run_agent_phase(replace(request, attempt_id="attempt-2", input_text="Target failed"), object())
    assert "outer turn 2" in agent.phases[1].input_text
    assert "prior verification was reused" in agent.phases[1].input_text
    assert agent.phases[1].input_text.startswith("Target failed")
    assert session.agent_session_id == agent.agent_session_id


def test_resource_sampling_is_inside_agent_phase_not_paused_turn_boundary(tmp_path):
    from tests.unit.test_pandas_goal_resources import evidence
    goal, _, _ = control(tmp_path)
    samples = []
    goal.resource_observer = lambda position: samples.append(position) or {"status": "observed", **evidence()}
    position = object()
    goal.begin_turn(1, position, 600)
    assert samples == []
    agent = Agent()
    session = _GoalAgent(agent, goal).start_coding_task_session(
        StartCodingTaskSessionRequest("run", "scenario", "task", 1, "PUBLIC TASK"))
    policies, _ = probe_policies(plan(), True, 1)
    session.run_agent_phase(AgentPhaseRequest("attempt-1", "PUBLIC TASK", policies.attempt_policy), object())
    assert samples == [position, position]
    assert goal.resource_failure is False
    goal.observe(position)
    assert samples == [position, position]


def test_runtime_continues_six_turns_reuses_identical_evaluation_and_preserves_cleanup(monkeypatch, tmp_path):
    backend, captures, _, _, closes = fake_backend(monkeypatch, tmp_path, passing=())
    backend.plan = replace(backend.plan, source_max_attempts=6)
    backend.success_capture = False
    goal, _, _ = control(tmp_path)
    # Backend owns the one-time start binding.
    goal.started = None
    goal.recorder = GoalTraceRecorder(tmp_path / "runtime-trace")
    backend.goal_control = goal
    original = FakePositionSession.run_diagnostic_attempt

    def same_candidate(self, request):
        self.candidate_trees = ("a" * 64,) * 6
        return original(self, request)

    monkeypatch.setattr(FakePositionSession, "run_diagnostic_attempt", same_candidate)
    result = backend.execute(task=plan().episodes[0].source, run_id="goal-run", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "completed" and result.target_pass is False
    assert len(result.diagnostics["attempts"]) == 6
    assert len([p for p in result.diagnostics["phases"] if p["stage"] == "evaluation"]) == 1
    assert [a["evaluation_reused"] for a in result.diagnostics["attempts"]] == [False] + [True] * 5
    assert result.diagnostics["goal"]["stop_reason"] == "outer_turn_limit"
    assert len({a["agent_session_id"] for a in result.diagnostics["attempts"]}) == 1
    assert result.diagnostics["cleanup_proven"] and len(closes) == 1 and not captures


def test_runtime_goal_stops_on_both_partitions_and_cleanup_failure_stays_failure(monkeypatch, tmp_path):
    backend, _, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,), close_safe=False)
    backend.success_capture = False
    goal, _, _ = control(tmp_path)
    goal.started = None
    goal.recorder = GoalTraceRecorder(tmp_path / "runtime-trace")
    backend.goal_control = goal
    result = backend.execute(task=plan().episodes[0].source, run_id="goal-run", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert result.status == "infrastructure_failed"
    assert result.failure_reason == "cleanup_unproven"
    assert len(result.diagnostics["attempts"]) == 1
    assert result.diagnostics["goal"]["stop_reason"] == "goal_satisfied"
    assert result.diagnostics["cleanup_proven"] is False


def test_cumulative_limit_reaches_native_parser_without_altering_process_result(tmp_path):
    from agent_memory_lab.experiment_orchestrator.pandas_goal_control import _GoalBudgetTransport
    goal, _, budget = control(tmp_path)
    result = object()
    delegate = SimpleNamespace(model_request_limit_exhausted=False,
                                execute_agent_process=lambda request: result)
    transport = _GoalBudgetTransport(delegate, goal)
    assert transport.model_request_limit_exhausted is False
    budget.update(request_limit_reached=True, forwarded_model_requests=120)
    assert transport.execute_agent_process(object()) is result
    assert transport.model_request_limit_exhausted is True


def test_lost_gateway_at_phase_end_keeps_stale_budget_distinct_and_forbids_resume(tmp_path):
    goal, _, budget = control(tmp_path)
    goal.begin_turn(1, None, 600)
    budget.update(forwarded_model_requests=43)
    goal.observe(None)
    budget.clear()
    budget.update(status='unknown', reason='gateway_owner_unproven')
    assert goal.observe(None, required=False)['status'] == 'unknown'
    assert goal.metadata()['last_observed_budget']['forwarded_model_requests'] == 43
    assert goal.metadata()['budget']['status'] == 'unknown'
    assert goal.diagnostic_stopped(ProbeExecution('timeout')).failure_reason == 'goal_budget_unproven'
    with pytest.raises(ValueError, match='budget evidence unavailable'):
        goal.begin_turn(2, None, 600)


def test_failure_lifecycle_survives_unavailable_post_phase_budget(monkeypatch, tmp_path):
    from tests.unit.test_memory_probe_runtime import fake_backend
    lifecycle = object()
    backend, _, _, _, closes = fake_backend(monkeypatch, tmp_path,
        diagnostic_failure=SimpleNamespace(lifecycle=lifecycle))
    backend.success_capture = False
    readings = iter([{'status':'observed','forwarded_model_requests':0},
                     {'status':'unknown','reason':'gateway_owner_unproven'}])
    backend.goal_control = PandasGoalControl(GoalTraceRecorder(tmp_path/'trace'),
        observe=lambda _:next(readings))
    result = backend.execute(task=plan().episodes[0].source, run_id='lost-gateway', source=True,
        memory=None, memory_text=None, work_root=tmp_path/'work')
    assert closes == [lifecycle]
    assert result.failure_reason == 'goal_budget_unproven'
    assert result.diagnostics['phases'][0]['goal_budget']['status'] == 'unknown'
    assert result.diagnostics['goal']['last_observed_budget']['forwarded_model_requests'] == 0
