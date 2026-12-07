from copy import deepcopy

import pytest

from agent_memory_lab.experiment_orchestrator.pandas_goal_run import recovery_budget


def previous():
    return {"cleanup_proven": True, "source_gate_passed": False, "elapsed_seconds": 595.13087,
            "goal": {"max_outer_turns": 6, "max_model_requests": 120, "max_total_seconds": 3600,
                     "turns": [{}, {}], "budget": {"status": "observed", "forwarded_model_requests": 46}}}


def test_recovery_spends_only_remaining_authorized_budget():
    assert recovery_budget(previous()) == {"turns": 4, "requests": 74, "seconds": 3004}


@pytest.mark.parametrize("change", ("cleanup", "success", "unknown_requests", "spent_turns", "spent_requests", "spent_wall"))
def test_unproven_or_exhausted_runs_cannot_restart_with_fresh_budget(change):
    p = deepcopy(previous())
    if change == "cleanup": p["cleanup_proven"] = False
    if change == "success": p["source_gate_passed"] = True
    if change == "unknown_requests": p["goal"]["budget"]["status"] = "unknown"
    if change == "spent_turns": p["goal"]["turns"] = [{}] * 6
    if change == "spent_requests": p["goal"]["budget"]["forwarded_model_requests"] = 120
    if change == "spent_wall": p["elapsed_seconds"] = 3599
    with pytest.raises(ValueError): recovery_budget(p)


def test_controller_accepts_300_and_rejects_301():
    from agent_memory_lab.experiment_orchestrator.pandas_goal_control import PandasGoalControl
    assert PandasGoalControl(None, max_requests=300).MAX_REQUESTS == 300
    with pytest.raises(ValueError):
        PandasGoalControl(None, max_requests=301)


def test_1800_total_budget_bounds_the_actual_turn_and_reserves_cleanup():
    from types import SimpleNamespace
    from agent_memory_lab.experiment_orchestrator.pandas_goal_control import PandasGoalControl
    clock = [0.0]
    recorder = SimpleNamespace(bind_secret_filter=lambda _: None, begin_turn=lambda _: None)
    goal = PandasGoalControl(recorder, max_seconds=1800, max_requests=300,
        clock=lambda: clock[0], observe=lambda _: {"status": "observed"})
    goal.start(None)
    assert goal.begin_turn(1, None, 1800) == 1320
    clock[0] = 1320
    assert goal.begin_turn(2, None, 1800) is None
    assert goal.stop_reason == "total_wall_reservation"
