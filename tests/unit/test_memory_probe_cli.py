from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_cli import (
    add_memory_probe_parser,
    handle_memory_probe,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import load_probe_plan


def invoke(argv: list[str]) -> dict:
    parser = argparse.ArgumentParser()
    add_memory_probe_parser(parser.add_subparsers(dest="command", required=True))
    output = io.StringIO()
    assert handle_memory_probe(parser.parse_args(["memory-probe", *argv]), stdout=output) == 0
    return json.loads(output.getvalue())


@pytest.mark.parametrize(("stage", "cells"), (("smoke", 2), ("pilot", 6)))
def test_builtin_plans_are_sealed_and_executable_structure_is_separately_validated(
    tmp_path: Path, stage: str, cells: int,
) -> None:
    path = tmp_path / stage / "plan.json"
    output = invoke(["plan", "--stage", stage, "--output", str(path)])
    assert output["assigned_cells"] == cells
    plan = load_probe_plan(path)
    assert plan.source_effort == plan.writer_effort == plan.reader_effort == "low"
    assert all(episode.relation == "related" for episode in plan.episodes)
    validation = invoke(["validate", "--plan", str(path)])
    assert validation["plan_seal"] == output["seal"]
    assert validation["validation"] == "structural_only"
    assert validation["provider_effort_verified"] is False
    assert validation["executable_runtime_verified"] is False
    assert len(validation["task_content_sha256"]) == cells // len(plan.arms) * 2


def test_cli_does_not_overwrite_an_existing_plan(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    invoke(["plan", "--output", str(path)])
    before = path.read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        invoke(["plan", "--output", str(path), "--seed", "1"])
    assert path.read_bytes() == before


def test_cli_report_keeps_unstarted_denominators_and_rejects_foreign_report(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    invoke(["plan", "--output", str(path)])
    results = tmp_path / "results.json"
    results.write_text("[]")
    output = tmp_path / "report.json"
    report = invoke(["report", "--plan", str(path), "--results", str(results),
                     "--output", str(output)])
    assert report["assigned_cells"] == 2
    assert report["per_arm"]["matched"]["evaluable"] == 0
    assert report["per_arm"]["matched"]["safe_success"]["rate_evaluable"] is None
    assert json.loads(output.read_text()) == report
    report["plan_seal"] = "0" * 64
    results.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="sealed plan"):
        invoke(["report", "--plan", str(path), "--results", str(results)])


def test_cli_seals_independent_effort_and_time_budgets(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    invoke(["plan", "--output", str(path), "--source-effort", "medium",
            "--source-max-attempts", "1", "--reader-timeout-seconds", "90",
            "--total-wall-seconds", "1800"])
    plan = load_probe_plan(path)
    assert plan.source_effort == "medium"
    assert plan.reader_effort == "low"
    assert plan.source_max_attempts == 1
    assert plan.reader_timeout_seconds == 90
    assert plan.total_wall_seconds == 1800


def test_cli_run_reports_preflight_failure_with_nonzero_exit(monkeypatch, tmp_path: Path) -> None:
    from agent_memory_lab.experiment_orchestrator import memory_probe_application

    monkeypatch.setattr(memory_probe_application, "run_memory_probe", lambda **kwargs: {
        "plan_id": "test", "stop_reason": "runtime_preflight_failed",
        "diagnostics": {"preflight": {"exception_type": "RuntimeError"}},
    })
    parser = argparse.ArgumentParser()
    add_memory_probe_parser(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args([
        "memory-probe", "run", "--plan", str(tmp_path / "plan.json"),
        "--output-dir", str(tmp_path / "output"),
    ])
    output = io.StringIO()
    assert handle_memory_probe(args, stdout=output) == 2
    value = json.loads(output.getvalue())
    assert value["stop_reason"] == "runtime_preflight_failed"
    assert value["preflight"] == {"exception_type": "RuntimeError"}
