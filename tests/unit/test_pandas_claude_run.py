"""The Claude replication changes only the solver binding of the sealed v5 contrasts."""
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import pandas_claude_run as run
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import claude_explicit_profile
from tests.unit.test_pandas_goal_gateway import _profile


def test_plan_binds_claude_high_reader_and_mirrored_cells():
    plan = run.plan()
    assert (plan.agent_id, plan.reader_effort, plan.writer_effort, plan.source_max_attempts) == ("claude-code", "high", "low", 1)
    assert plan.total_wall_seconds == plan.reader_timeout_seconds == 1800
    assert run.CELLS == ("r1-none", "r1-fixed", "r1-append", "r2-append", "r2-fixed", "r2-none")
    assert (run.MODEL, run.EFFORT, run.MAX_REQUESTS) == ("claude-sonnet-5", "max", 300)


def test_profile_composes_explicit_calibration_before_offline_budget_and_resource_policies(tmp_path):
    composed = run.profile(_profile(tmp_path, AgentProvider.CLAUDE_CODE))
    source = composed.sidecar_program.server_source
    assert claude_explicit_profile(composed)
    assert composed.profile_contract_id == "pandas-offline-minimum-v1"
    assert "function pandasNetworkEnvelopeRejection(" in source
    assert "createPandasGoalBudget(300, 1800000," in source
    assert source.count("// pandas-goal-resource-policy:") == 1
    assert composed.profile_content_sha256 == composed.expected_content_sha256()
    with pytest.raises(ValueError):
        run.profile(_profile(tmp_path))


def test_backend_admits_claude_probe_and_never_writes(monkeypatch):
    captured = {}

    def fake_backend(plan, **kwargs):
        captured["plan"], captured["kwargs"] = plan, kwargs
        return SimpleNamespace(plan=plan)

    monkeypatch.setattr(run, "ProductionProbeBackend", fake_backend)
    campaign = run.ClaudeCampaign.__new__(run.ClaudeCampaign)
    campaign.image = "admitted-image"
    backend = campaign.backend(goal="goal")
    assert backend.plan.agent_id == "claude-code"
    assert captured["kwargs"]["allow_claude_probe"] is True
    assert captured["kwargs"]["profile_transform"] is run.profile
    assert captured["kwargs"]["goal_control"] == "goal" and captured["kwargs"]["solver_image"] == "admitted-image"
    assert captured["kwargs"]["success_capture"] is False and captured["kwargs"]["diagnostic_idle_seconds"] == 1799
    with pytest.raises(RuntimeError):
        campaign.backend(writer=True)
